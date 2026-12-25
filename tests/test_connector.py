import json
import socket
import threading
import time
from datetime import date, timedelta

import httpx
import pytest
import uvicorn
from garminconnect import GarminConnectAuthenticationError, GarminConnectConnectionError
from garminconnect.workout import (
    HeartRateZoneTarget,
    RunningWorkout,
    create_distance_interval_step,
    create_repeat_group,
    create_targeted_interval_step,
)
from mcp.server.mcpserver.exceptions import ToolError

from garmin_connector import garmin, server, workouts
from garmin_connector.workouts import Repeat, Step

KEY = "test-key"


class FakeGarmin:
    """Stands in for a Garmin account. Unknown methods return a small row."""

    overrides: dict = {}
    calls: list = []
    logins = 0

    def login(self, tokenstore):
        type(self).logins += 1

    def __getattr__(self, name):
        def method(*args):
            self.calls.append((name, args))
            value = self.overrides.get(name, {"calendarDate": "2026-01-01", "value": 1})
            if isinstance(value, list) and value and isinstance(value[0], Exception):
                raise value.pop(0)
            if isinstance(value, Exception):
                raise value
            return value

        return method


@pytest.fixture(autouse=True)
def fake(monkeypatch, tmp_path):
    monkeypatch.setenv("GARMIN_CONNECTOR_HOME", str(tmp_path))
    FakeGarmin.overrides, FakeGarmin.calls, FakeGarmin.logins = {}, [], 0
    monkeypatch.setattr(garmin.session, "_factory", FakeGarmin)
    monkeypatch.setattr(garmin.session, "_api", None)
    return FakeGarmin


@pytest.fixture(scope="module")
def url():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    srv = uvicorn.Server(uvicorn.Config(server.create_app(KEY), port=port, log_level="error"))
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()
    while not srv.started:
        time.sleep(0.02)
    yield f"http://127.0.0.1:{port}"
    srv.should_exit = True
    thread.join(5)


def rpc(url, method, params=None, key=KEY, host="garmin.example.com"):
    """A raw MCP request, sent as a proxy would: with the public hostname."""
    return httpx.post(
        f"{url}/mcp",
        headers={
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": "2025-11-25",
            "Host": host,
        }
        | ({"Authorization": f"Bearer {key}"} if key else {}),
        json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
    )


def call(url, tool, **arguments):
    result = rpc(url, "tools/call", {"name": tool, "arguments": arguments}).json()["result"]
    text = result["content"][0]["text"]
    return result.get("isError", False), text if result.get("isError") else json.loads(text)


@pytest.mark.parametrize("key", [None, "wrong", "", KEY + "x"])
def test_refuses_without_the_key(url, key):
    r = rpc(url, "tools/list", key=key)
    assert r.status_code == 401
    assert "tools" not in r.text


def test_public_paths_reveal_nothing(url):
    assert httpx.get(f"{url}/healthz").json() == {"ok": True}
    assert httpx.get(f"{url}/.well-known/oauth-protected-resource/mcp").status_code == 404
    assert httpx.get(f"{url}/mcp/").status_code == 401


def test_initialize_and_list_tools_through_a_public_hostname(url):
    r = rpc(url, "initialize", {
        "protocolVersion": "2025-11-25", "capabilities": {},
        "clientInfo": {"name": "t", "version": "1"},
    })  # fmt: skip
    assert r.status_code == 200, r.text
    tools = {t["name"]: t for t in rpc(url, "tools/list").json()["result"]["tools"]}
    writes = {n for n, t in tools.items() if not t["annotations"]["readOnlyHint"]}
    assert writes == {
        "create_workout", "schedule_workout", "unschedule_workout", "delete_workout",
    }  # fmt: skip
    assert all(t["description"] for t in tools.values())


def test_every_read_tool_answers(url):
    for tool, args in {
        "get_daily_overview": {}, "get_sleep": {"day": "2026-01-01"},
        "get_health_trends": {"metrics": ["sleep", "hrv", "resting_heart_rate", "stress",
                                          "body_battery", "steps"]},
        "get_training_status": {}, "get_personal_records": {}, "get_body_composition": {},
        "get_activity": {"activity_id": 5}, "list_workouts": {},
    }.items():  # fmt: skip
        error, data = call(url, tool, **args)
        assert not error, (tool, data)
        assert "unavailable" not in data, (tool, data)


def test_one_failing_metric_does_not_hide_the_rest(url, fake):
    fake.overrides = {"get_hrv_data_range": GarminConnectConnectionError("boom"),
                      "get_training_readiness": []}  # fmt: skip
    error, data = call(url, "get_daily_overview")
    assert not error
    assert data["summary"]["value"] == 1
    assert data["unavailable"]["training_readiness"] == "no data"
    assert "boom" in data["unavailable"]["hrv"]


def test_expired_login_is_an_error_not_missing_data(url, fake):
    fake.overrides = {"get_user_summary": GarminConnectAuthenticationError("x")}
    error, text = call(url, "get_daily_overview")
    assert error and "garmin-connector login" in text


def test_reloads_saved_tokens_once_after_an_auth_error(fake):
    fake.overrides = {"get_user_summary": [GarminConnectAuthenticationError("x")]}
    garmin.session.call("get_user_summary", "2026-01-01")
    assert fake.logins == 2


def test_activities_are_summarised_and_limited(url, fake):
    row = {"activityId": 1, "activityName": "Run", "distance": 5000.0, "ownerFullName": "N",
           "startLatitude": 1.0, "activityType": {"typeKey": "running"}}  # fmt: skip
    fake.overrides = {"get_activities_by_date": [dict(row, activityId=i) for i in range(5)]}
    _, data = call(url, "list_activities", limit=2)
    assert data["total"] == 5
    assert data["activities"] == [
        {"type": "running", "activityId": i, "activityName": "Run", "distance": 5000.0}
        for i in (0, 1)
    ]


def test_bad_ranges_are_refused(url):
    assert call(url, "list_activities", start="2026-02-01", end="2026-01-01")[0]
    assert call(url, "list_activities", start="2025-01-01", end="2026-01-01")[0]
    assert call(url, "get_sleep", day="yesterday")[0]


def test_trim():
    raw = {
        "sleepScore": 80, "nothing": None, "userProfilePK": 7, "ownerFullName": "N",
        "userId": 7, "profileImgNameSmall": "a.png", "author": {"userPro": False},
        "heartRateValues": [[i, 60] for i in range(500)],
        "movement": [{"startGMT": i, "level": 1} for i in range(500)],
        "days": [{"calendarDate": str(i), "startGMT": i} for i in range(60)],
    }  # fmt: skip
    out = garmin.trim(raw)
    assert set(out) == {"sleepScore", "heartRateValues", "movement", "days"}
    assert out["heartRateValues"] == out["movement"] == "[500 samples omitted]"
    assert len(out["days"]) == 60


def test_oversized_sections_are_reported(url, fake):
    fake.overrides = {"get_sleep_daily": [{"calendarDate": str(i), "x": "y" * 2000} for i in range(90)]}
    _, data = call(url, "get_health_trends", metrics=["sleep", "steps"])
    assert "too much data" in data["unavailable"]["sleep"] and data["steps"]


PLAN = [
    Step(kind="warmup", seconds=600),
    Repeat(repeat=4, steps=[
        Step(kind="interval", meters=1000, pace_per_km=("4:00", "4:15")),
        Step(kind="recovery", seconds=90),
    ]),
    Step(kind="cooldown"),
]  # fmt: skip


def test_workout_matches_garmin_format():
    built = workouts.build("Test", "running", PLAN)
    RunningWorkout.model_validate(built)
    warmup, block, cooldown = built["workoutSegments"][0]["workoutSteps"]
    interval, recovery = block["workoutSteps"]
    assert [s["stepOrder"] for s in (warmup, block, interval, recovery, cooldown)] == [1, 2, 3, 4, 5]
    assert interval["targetValueOne"] < interval["targetValueTwo"] == pytest.approx(1000 / 240)
    assert cooldown["endCondition"]["conditionTypeKey"] == "lap.button"
    assert built["estimatedDurationInSecs"] == pytest.approx(600 + 4 * (247 + 90), abs=5)

    # The same steps as the library's own builders produce.
    def plain(step):
        return step.model_dump(exclude_none=True)

    ours = workouts.build("x", "running", [Step(kind="interval", seconds=60, heart_rate_zone=3)])
    assert ours["workoutSegments"][0]["workoutSteps"][0] == plain(
        create_targeted_interval_step(60, 1, HeartRateZoneTarget(zone_number=3))
    )
    ours = workouts.build("x", "running", [Step(kind="interval", meters=400)])
    assert ours["workoutSegments"][0]["workoutSteps"][0] == plain(
        create_distance_interval_step(400, 1)
    )
    theirs = plain(create_repeat_group(4, [], 2))
    assert {k: v for k, v in block.items() if k not in ("workoutSteps", "childStepId")} == {
        k: v for k, v in theirs.items() if k != "workoutSteps"
    }


@pytest.mark.parametrize("bad", [
    {"kind": "interval", "seconds": 5, "meters": 5},
    {"kind": "interval", "heart_rate_zone": 2, "power_zone": 2},
    {"kind": "interval", "pace_per_km": ["0:00", "4:00"]},
    {"kind": "interval", "minutes": 5},
])  # fmt: skip
def test_bad_steps_are_refused(url, fake, bad):
    assert call(url, "create_workout", name="x", sport="running", steps=[bad])[0]
    assert not fake.calls


def test_create_and_schedule(url, fake):
    fake.overrides = {"upload_workout": {"workoutId": 9}, "schedule_workout": {"workoutScheduleId": 3}}
    day = (date.today() + timedelta(days=1)).isoformat()
    steps = [s.model_dump(exclude_none=True) for s in PLAN]
    _, data = call(url, "create_workout", name="x", sport="running", steps=steps, schedule_on=day)
    assert data == {"workout_id": 9, "name": "x", "scheduled": True, "date": day, "schedule_id": 3}
    assert ("schedule_workout", (9, day)) in fake.calls


def test_failed_scheduling_still_reports_the_saved_workout(url, fake):
    fake.overrides = {"upload_workout": {"workoutId": 9},
                      "schedule_workout": GarminConnectConnectionError("down")}  # fmt: skip
    error, data = call(url, "create_workout", name="x", sport="cycling",
                       steps=[{"kind": "warmup", "seconds": 60}], schedule_on="2026-01-01")  # fmt: skip
    assert not error and data["workout_id"] == 9 and data["scheduled"] is False


def test_unexpected_auth_failure_raises_tool_error(fake):
    fake.overrides = {"get_stats": GarminConnectAuthenticationError("x")}
    with pytest.raises(ToolError):
        garmin.session.call("get_stats", "2026-01-01")
