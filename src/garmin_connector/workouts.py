"""Turns a simple workout description into Garmin's workout format."""

import re
from itertools import count
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

SPORTS = {
    "running": {"sportTypeId": 1, "sportTypeKey": "running", "displayOrder": 1},
    "cycling": {"sportTypeId": 2, "sportTypeKey": "cycling", "displayOrder": 2},
}
_STEP_TYPES = {
    "warmup": (1, 1),
    "cooldown": (2, 2),
    "interval": (3, 3),
    "recovery": (4, 4),
    "rest": (5, 5),
}
# Only used to estimate the total time of steps measured in distance.
_DEFAULT_MPS = {"running": 3.0, "cycling": 8.0}

Pace = Annotated[str, Field(pattern=r"^\d{1,2}:[0-5]\d$")]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Step(_Strict):
    """One step. Give at most one length; with none, it lasts until the lap button."""

    kind: Literal["warmup", "interval", "recovery", "rest", "cooldown"]
    seconds: float | None = Field(None, gt=0, le=86400)
    meters: float | None = Field(None, gt=0, le=1_000_000)
    heart_rate_zone: int | None = Field(None, ge=1, le=5)
    heart_rate_bpm: tuple[int, int] | None = Field(None, description="[low, high] in bpm")
    power_zone: int | None = Field(None, ge=1, le=7)
    power_watts: tuple[int, int] | None = Field(None, description="[low, high] in watts")
    pace_per_km: tuple[Pace, Pace] | None = Field(
        None, description='Two paces in min:sec per km, such as ["4:30", "4:45"]'
    )
    note: str | None = Field(None, max_length=200)

    @model_validator(mode="after")
    def _check(self) -> "Step":
        if self.seconds and self.meters:
            raise ValueError("give seconds or meters, not both")
        targets = (
            self.heart_rate_zone,
            self.heart_rate_bpm,
            self.power_zone,
            self.power_watts,
            self.pace_per_km,
        )
        if sum(t is not None for t in targets) > 1:
            raise ValueError("a step can have only one target")
        if self.pace_per_km and any(not re.search(r"[1-9]", p) for p in self.pace_per_km):
            raise ValueError("pace cannot be 0:00")
        return self


class Repeat(_Strict):
    """A block of steps done several times."""

    repeat: int = Field(ge=2, le=99)
    steps: list[Step] = Field(min_length=1, max_length=20)


def _mps(pace: str) -> float:
    minutes, seconds = pace.split(":")
    return 1000 / (int(minutes) * 60 + int(seconds))


def _target(step: Step) -> dict[str, Any]:
    def kind(type_id: int, key: str) -> dict[str, Any]:
        return {
            "targetType": {
                "workoutTargetTypeId": type_id,
                "workoutTargetTypeKey": key,
                "displayOrder": 1,
            }
        }

    def between(values: tuple[float, float]) -> dict[str, float]:
        return {"targetValueOne": min(values), "targetValueTwo": max(values)}

    if step.heart_rate_zone:
        return kind(4, "heart.rate.zone") | {"zoneNumber": step.heart_rate_zone}
    if step.heart_rate_bpm:
        return kind(4, "heart.rate.zone") | between(step.heart_rate_bpm)
    if step.power_zone:
        return kind(2, "power.zone") | {"zoneNumber": step.power_zone}
    if step.power_watts:
        return kind(2, "power.zone") | between(step.power_watts)
    if step.pace_per_km:
        fast, slow = (_mps(p) for p in step.pace_per_km)
        return kind(6, "pace.zone") | between((fast, slow))
    return kind(1, "no.target")


def _end(step: Step) -> dict[str, Any]:
    if step.seconds:
        type_id, key, order, value = 2, "time", 2, step.seconds
    elif step.meters:
        type_id, key, order, value = 3, "distance", 3, step.meters
    else:
        type_id, key, order, value = 1, "lap.button", 1, None
    end = {
        "conditionTypeId": type_id,
        "conditionTypeKey": key,
        "displayOrder": order,
        "displayable": True,
    }
    return {"endCondition": end} | ({} if value is None else {"endConditionValue": float(value)})


def _estimate(step: Step, sport: str) -> float:
    if step.seconds:
        return step.seconds
    if step.meters:
        speed = _DEFAULT_MPS[sport]
        if step.pace_per_km:
            speed = sum(_mps(p) for p in step.pace_per_km) / 2
        return step.meters / speed
    return 0


def build(
    name: str, sport: str, steps: list[Step | Repeat], description: str | None = None
) -> dict[str, Any]:
    order, group_ids = count(1), count(1)

    def one(step: Step, group: int | None) -> dict[str, Any]:
        type_id, display = _STEP_TYPES[step.kind]
        out: dict[str, Any] = {
            "type": "ExecutableStepDTO",
            "stepOrder": next(order),
            "stepType": {
                "stepTypeId": type_id,
                "stepTypeKey": step.kind,
                "displayOrder": display,
            },
            **_end(step),
            **_target(step),
        }
        if group is not None:
            out["childStepId"] = group
        if step.note:
            out["description"] = step.note
        return out

    built, total = [], 0.0
    for item in steps:
        if isinstance(item, Step):
            built.append(one(item, None))
            total += _estimate(item, sport)
            continue
        group = next(group_ids)
        built.append(
            {
                "type": "RepeatGroupDTO",
                "stepOrder": next(order),
                "stepType": {"stepTypeId": 6, "stepTypeKey": "repeat", "displayOrder": 6},
                "childStepId": group,
                "numberOfIterations": item.repeat,
                "smartRepeat": False,
                "endCondition": {
                    "conditionTypeId": 7,
                    "conditionTypeKey": "iterations",
                    "displayOrder": 7,
                    "displayable": False,
                },
                "endConditionValue": float(item.repeat),
                "workoutSteps": [one(step, group) for step in item.steps],
            }
        )
        total += item.repeat * sum(_estimate(step, sport) for step in item.steps)

    workout = {
        "workoutName": name,
        "sportType": SPORTS[sport],
        "estimatedDurationInSecs": round(total),
        "workoutSegments": [
            {"segmentOrder": 1, "sportType": SPORTS[sport], "workoutSteps": built}
        ],
    }
    if description:
        workout["description"] = description
    return workout
