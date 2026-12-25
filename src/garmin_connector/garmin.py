"""One shared, self-healing Garmin session, plus response trimming."""

import threading
from collections.abc import Callable
from typing import Any

from garminconnect import (
    Garmin,
    GarminConnectAuthenticationError,
    GarminConnectConnectionError,
    GarminConnectTooManyRequestsError,
)
from garminconnect.exceptions import (
    GarminConnectConsentRequiredError,
    GarminConnectNotFoundError,
)
from mcp.server.mcpserver.exceptions import ToolError

from . import config

LOGIN_HINT = (
    "Garmin is not logged in, or the login expired. The owner must run "
    "`garmin-connector login` on the computer that hosts this connector."
)


class Session:
    """Runs Garmin calls one at a time.

    Garmin replaces the refresh token on every refresh, so a second copy of the
    session (such as a new `garmin-connector login`) can invalidate this one.
    On an auth error the saved tokens are therefore reloaded once before
    giving up.
    """

    def __init__(self, factory: Callable[[], Garmin] = Garmin) -> None:
        self._factory = factory
        self._api: Garmin | None = None
        self._lock = threading.RLock()

    def _connect(self) -> Garmin:
        if self._api is None:
            api = self._factory()
            api.login(str(config.token_dir()))
            self._api = api
        return self._api

    def call(self, method: str, *args: Any, **kwargs: Any) -> Any:
        with self._lock:
            for attempt in (1, 2):
                try:
                    return getattr(self._connect(), method)(*args, **kwargs)
                except GarminConnectAuthenticationError as e:
                    self._api = None
                    if attempt == 2:
                        raise ToolError(LOGIN_HINT) from e
                except GarminConnectTooManyRequestsError as e:
                    raise ToolError(
                        "Garmin is rate limiting this account. Wait a while before trying again."
                    ) from e
                except GarminConnectConsentRequiredError as e:
                    raise ToolError(
                        "Garmin refused the upload because upload consent is not granted. "
                        "The owner can grant it in the Garmin Connect app."
                    ) from e
                except GarminConnectNotFoundError as e:
                    raise ToolError("Garmin has no such item.") from e
                except GarminConnectConnectionError as e:
                    raise ToolError(f"Garmin request failed: {e}") from e
                except ValueError as e:
                    raise ToolError(str(e)) from e
        raise AssertionError("unreachable")


MAX_SERIES = 40

# Account identifiers and images Claude has no use for.
_NOISE = (
    "userprofile", "userid", "profileim", "thumbnail", "author", "owner", "displayname", "fullname", "uuid",
    "userroles", "polyline", "privacy", "hasimages", "hasvideo", "rule",
)  # fmt: skip


def trim(value: Any) -> Any:
    """Drop empty fields, account identifiers and minute-by-minute series."""
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if any(noise in str(key).casefold().replace("_", "") for noise in _NOISE):
                continue
            item = trim(item)
            if item is None or item == {} or item == []:
                continue
            out[key] = item
        return out
    if isinstance(value, list):
        if len(value) > MAX_SERIES and isinstance(value[0], list | int | float):
            return f"[{len(value)} samples omitted]"
        # Dict rows that are readings within a day, not one row per day.
        if len(value) > MAX_SERIES and isinstance(value[0], dict) and _is_sample(value[0]):
            return f"[{len(value)} samples omitted]"
        return [trim(item) for item in value]
    return value


def _is_sample(row: dict[str, Any]) -> bool:
    keys = {key.casefold() for key in row}
    return "calendardate" not in keys and bool(
        keys & {"startgmt", "epochtimestamp", "readingtimegmt", "timestampgmt"}
    )


session = Session()
