"""The MCP tools Claude sees, and the HTTP app that guards them."""

import hmac
import json
from datetime import date, timedelta
from typing import Annotated, Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from pydantic import Field
from starlette.requests import Request
from starlette.responses import JSONResponse

from . import workouts
from .garmin import LOGIN_HINT, session, trim

mcp = MCPServer(
    "Garmin",
    instructions=(
        "The owner's own Garmin Connect data: activities, sleep, recovery, training status, "
        "body composition, and planned workouts. Start with get_daily_overview for how a day "
        "looks and get_health_trends for anything over time. Distances are in meters, "
        "durations in seconds and speeds in meters per second unless a field says otherwise. "
        "A section under 'unavailable' was not returned by Garmin: say so, never fill it in."
    ),
)

Day = Annotated[date | None, Field(description="YYYY-MM-DD. Defaults to today.")]
Id = Annotated[int, Field(gt=0)]
MAX_DAYS = 90
MAX_CHARS = 70_000  # Claude cuts off tool results at about 150,000 characters.


def _read(title: str) -> ToolAnnotations:
    return ToolAnnotations(title=title, readOnlyHint=True, openWorldHint=True)


def _write(title: str, destructive: bool = False) -> ToolAnnotations:
    return ToolAnnotations(
        title=title, readOnlyHint=False, destructiveHint=destructive, openWorldHint=True
    )


def _day(day: date | None) -> str:
    return (day or date.today()).isoformat()


def _range(start: date | None, end: date | None, default_days: int) -> tuple[str, str]:
    last = end or date.today()
    first = start or last - timedelta(days=default_days - 1)
    if first > last:
        raise ToolError("start must not be after end.")
    if (last - first).days >= MAX_DAYS:
        raise ToolError(f"Ask for at most {MAX_DAYS} days at a time.")
    return first.isoformat(), last.isoformat()


def _gather(**calls: tuple[Any, ...]) -> dict[str, Any]:
    """Run several Garmin calls; one missing metric must not hide the rest."""
    result: dict[str, Any] = {}
    unavailable: dict[str, str] = {}
    room = MAX_CHARS
    for section, (method, *args) in calls.items():
        try:
            data = trim(session.call(method, *args))
        except ToolError as e:
            if str(e) == LOGIN_HINT or "rate limiting" in str(e):
                raise
            unavailable[section] = str(e)
            continue
        if data in (None, {}, []):
            unavailable[section] = "no data"
            continue
        size = len(json.dumps(data, default=str))
        if size > room:
            unavailable[section] = "too much data for one answer; ask for fewer days or metrics"
            continue
        room -= size
        result[section] = data
    if unavailable:
        result["unavailable"] = unavailable
    return result


# --- Reading ---------------------------------------------------------------


@mcp.tool(annotations=_read("Daily overview"))
def get_daily_overview(day: Day = None) -> dict[str, Any]:
    """One day at a glance: steps, calories, resting heart rate, stress, body battery,
    sleep, overnight HRV and training readiness."""
    d = _day(day)
    return {"date": d} | _gather(
        summary=("get_user_summary", d),
        sleep=("get_sleep_daily", d, d),
        hrv=("get_hrv_data_range", d, d),
        training_readiness=("get_training_readiness", d),
    )


@mcp.tool(annotations=_read("Sleep detail"))
def get_sleep(day: Day = None) -> dict[str, Any]:
    """One night in detail: stages, score and its factors, breathing, and overnight HRV.
    The date is the morning the owner woke up."""
    d = _day(day)
    return {"date": d} | _gather(sleep=("get_sleep_data", d), hrv=("get_hrv_data", d))


@mcp.tool(annotations=_read("Health trends"))
def get_health_trends(
    metrics: Annotated[
        list[Literal["sleep", "hrv", "resting_heart_rate", "stress", "body_battery", "steps"]],
        Field(min_length=1),
    ],
    start: date | None = None,
    end: date | None = None,
) -> dict[str, Any]:
    """Day-by-day values for one or more health metrics. Defaults to the last 14 days;
    up to 90 days per call."""
    s, e = _range(start, end, 14)
    methods = {
        "sleep": "get_sleep_daily",
        "hrv": "get_hrv_data_range",
        "resting_heart_rate": "get_rhr_daily",
        "stress": "get_daily_stress_stats",
        "body_battery": "get_body_battery",
        "steps": "get_daily_steps",
    }
    return {"start": s, "end": e} | _gather(**{m: (methods[m], s, e) for m in metrics})


@mcp.tool(annotations=_read("Training status"))
def get_training_status(day: Day = None) -> dict[str, Any]:
    """Training status and load, training readiness, VO2 max and race time predictions.
    Race predictions are always the current ones, whatever the date."""
    d = _day(day)
    return {"date": d} | _gather(
        training_status=("get_training_status", d),
        training_readiness=("get_training_readiness", d),
        vo2_max=("get_max_metrics_latest", d),
        race_predictions_now=("get_race_predictions",),
    )


@mcp.tool(annotations=_read("Personal records"))
def get_personal_records() -> dict[str, Any]:
    """Personal records. For running, typeId means: 1 = 1 km, 2 = 1 mile, 3 = 5 km,
    4 = 10 km, 5 = half marathon, 6 = marathon, 7 = longest run (meters)."""
    return _gather(records=("get_personal_record",))


@mcp.tool(annotations=_read("Body composition"))
def get_body_composition(start: date | None = None, end: date | None = None) -> dict[str, Any]:
    """Weigh-ins: weight (in grams), body fat, muscle mass, BMI. Defaults to the last 30 days."""
    s, e = _range(start, end, 30)
    return {"start": s, "end": e} | _gather(body_composition=("get_body_composition", s, e))


_ACTIVITY_FIELDS = (
    "activityId", "activityName", "startTimeLocal", "distance", "duration", "movingDuration",
    "elevationGain", "averageSpeed", "averageHR", "maxHR", "calories", "avgPower", "normPower",
    "averageRunningCadenceInStepsPerMinute", "aerobicTrainingEffect", "anaerobicTrainingEffect",
    "activityTrainingLoad", "vO2MaxValue", "locationName", "totalSets", "totalReps",
)  # fmt: skip


@mcp.tool(annotations=_read("List activities"))
def list_activities(
    start: date | None = None,
    end: date | None = None,
    activity_type: Annotated[
        Literal[
            "running", "cycling", "swimming", "walking", "hiking",
            "fitness_equipment", "multi_sport", "other",
        ] | None,
        Field(description="Strength training is under fitness_equipment."),
    ] = None,
    limit: Annotated[int, Field(ge=1, le=100)] = 30,
) -> dict[str, Any]:  # fmt: skip
    """Recorded activities, newest first, with key numbers. Defaults to the last 30 days;
    up to 90 days per call. Use the activityId with get_activity for more."""
    s, e = _range(start, end, 30)
    rows = session.call("get_activities_by_date", s, e, activity_type) or []
    activities = [
        {"type": (row.get("activityType") or {}).get("typeKey")}
        | {f: row[f] for f in _ACTIVITY_FIELDS if row.get(f) is not None}
        for row in rows[:limit]
    ]
    return {"start": s, "end": e, "total": len(rows), "activities": activities}


@mcp.tool(annotations=_read("Activity detail"))
def get_activity(activity_id: Id) -> dict[str, Any]:
    """One activity in detail: summary, laps or splits, and time in heart rate zones."""
    a = str(activity_id)
    return _gather(
        activity=("get_activity", a),
        splits=("get_activity_splits", a),
        heart_rate_zones=("get_activity_hr_in_timezones", a),
    )


# --- Workouts --------------------------------------------------------------


@mcp.tool(annotations=_read("Workouts and plan"))
def list_workouts(start: date | None = None, end: date | None = None) -> dict[str, Any]:
    """Saved workouts, and those on the Garmin calendar between two dates (default: the next
    14 days). A saved workout's id is used to schedule or delete it; a calendar entry has its
    own schedule id, used to unschedule it."""
    first = start or date.today()
    s, e = _range(first, end or first + timedelta(days=13), 14)
    return {"start": s, "end": e} | _gather(
        saved=("get_workouts", 0, 50),
        scheduled=("get_scheduled_workouts_by_period", s, e),
    )


@mcp.tool(annotations=_write("Create workout"))
def create_workout(
    name: Annotated[str, Field(min_length=1, max_length=80)],
    sport: Literal["running", "cycling"],
    steps: Annotated[list[workouts.Step | workouts.Repeat], Field(min_length=1, max_length=50)],
    description: Annotated[str | None, Field(max_length=500)] = None,
    schedule_on: Annotated[
        date | None, Field(description="Also put it on the calendar on this date.")
    ] = None,
) -> dict[str, Any]:
    """Save a structured running or cycling workout in Garmin Connect, optionally on a date.
    The watch picks it up at its next sync. Confirm the plan with the owner first."""
    saved = session.call("upload_workout", workouts.build(name, sport, steps, description))
    workout_id = (saved or {}).get("workoutId")
    if not workout_id:
        raise ToolError("Garmin did not confirm the workout. Check list_workouts before retrying.")
    result: dict[str, Any] = {"workout_id": workout_id, "name": name}
    if schedule_on:
        try:
            entry = session.call("schedule_workout", workout_id, schedule_on.isoformat())
        except ToolError as e:
            # Saved already: a plain error would invite a retry and a duplicate.
            return result | {
                "scheduled": False,
                "problem": f"Saved, but not scheduled: {e} Use schedule_workout, do not recreate.",
            }
        result |= {
            "scheduled": True,
            "date": schedule_on.isoformat(),
            "schedule_id": (entry or {}).get("workoutScheduleId"),
        }
    return result


@mcp.tool(annotations=_write("Schedule workout"))
def schedule_workout(workout_id: Id, day: date) -> dict[str, Any]:
    """Put a saved workout on the Garmin calendar."""
    entry = session.call("schedule_workout", workout_id, day.isoformat())
    return {
        "workout_id": workout_id,
        "date": day.isoformat(),
        "schedule_id": (entry or {}).get("workoutScheduleId"),
    }


@mcp.tool(annotations=_write("Unschedule workout", destructive=True))
def unschedule_workout(schedule_id: Id) -> dict[str, Any]:
    """Take a workout off the calendar. The saved workout stays."""
    session.call("unschedule_workout", schedule_id)
    return {"unscheduled": schedule_id}


@mcp.tool(annotations=_write("Delete workout", destructive=True))
def delete_workout(workout_id: Id) -> dict[str, Any]:
    """Permanently delete a saved workout. Confirm with the owner first. Recorded
    activities are never affected."""
    session.call("delete_workout", workout_id)
    return {"deleted": workout_id}


# --- HTTP ------------------------------------------------------------------


@mcp.custom_route("/healthz", methods=["GET"])
async def healthz(_: Request) -> JSONResponse:
    return JSONResponse({"ok": True})


class RequireKey:
    """Refuses every request without the API key, except the health check."""

    def __init__(self, app: Any, key: str) -> None:
        self.app = app
        self.expected = f"Bearer {key}".encode()

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] == "http":
            # Discovery probes get the app's 404, meaning "no OAuth here".
            public = scope["path"] == "/healthz" or scope["path"].startswith("/.well-known/")
            sent = dict(scope["headers"]).get(b"authorization", b"")
            if not public and not hmac.compare_digest(sent, self.expected):
                response = JSONResponse(
                    {"error": "missing or wrong API key"},
                    status_code=401,
                    headers={"WWW-Authenticate": "Bearer"},
                )
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


def create_app(key: str) -> RequireKey:
    app = mcp.streamable_http_app(
        stateless_http=True,
        json_response=True,
        # The public hostname is the tunnel's, not localhost. The host check guards
        # servers without a login against hostile web pages; those lack the key.
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    return RequireKey(app, key)
