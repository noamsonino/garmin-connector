"""Where the connector keeps its private files, and its API key."""

import os
import secrets
from pathlib import Path

DEFAULT_PORT = 8787


def home() -> Path:
    path = Path(os.environ.get("GARMIN_CONNECTOR_HOME", "~/.garmin-connector")).expanduser()
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def token_dir() -> Path:
    """Garmin login tokens. The password itself is never stored."""
    return home() / "tokens"


def _write_key(path: Path) -> str:
    key = secrets.token_urlsafe(32)
    tmp = path.with_suffix(".new")
    tmp.unlink(missing_ok=True)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(key)
    tmp.replace(path)
    return key


def api_key(rotate: bool = False) -> str:
    """The key Claude must send. Created on first use."""
    path = home() / "api_key"
    if not rotate and path.exists():
        key = path.read_text().strip()
        if key:
            return key
    return _write_key(path)
