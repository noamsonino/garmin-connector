"""Command line: log in, run the server, keep it running."""

import argparse
import getpass
import os
import plistlib
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import config

LABEL = "local.garmin-connector"
PLIST = Path("~/Library/LaunchAgents").expanduser() / f"{LABEL}.plist"
UNIT = Path("~/.config/systemd/user").expanduser() / "garmin-connector.service"


def login() -> None:
    from garminconnect import Garmin

    print("Log in to Garmin Connect. Your password goes to Garmin only and is not saved.")
    email = input("Garmin email: ").strip()
    password = getpass.getpass("Garmin password (hidden): ")
    api = Garmin(
        email, password, prompt_mfa=lambda: input("Code Garmin sent you: ").strip()
    )
    # No token path here: with one, saved tokens would win over a new login.
    api.login()
    api.client.dump(str(config.token_dir()))
    print("Logged in. Tokens saved in", config.token_dir())


def check() -> None:
    from datetime import date

    from .garmin import session

    session.call("get_user_summary", date.today().isoformat())
    print("Garmin answered. The connector is logged in.")


def serve(host: str, port: int) -> None:
    import uvicorn

    from .server import create_app

    uvicorn.run(create_app(config.api_key()), host=host, port=port, access_log=False)


def _run(*command: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, capture_output=True, text=True)


def _program() -> str:
    """The installed command, by a path that will still exist after a reboot."""
    beside_python = Path(sys.executable).with_name("garmin-connector")
    program = shutil.which("garmin-connector") or (
        str(beside_python) if beside_python.exists() else None
    )
    if not program:
        sys.exit("Install it first (see the README), so it has a permanent location.")
    return os.path.abspath(program)


def _launchd(action: str, port: int) -> None:
    domain = f"gui/{os.getuid()}"
    _run("launchctl", "bootout", f"{domain}/{LABEL}")
    if action == "uninstall":
        PLIST.unlink(missing_ok=True)
        return
    log = str(config.home() / "server.log")
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    PLIST.write_bytes(
        plistlib.dumps(
            {
                "Label": LABEL,
                "ProgramArguments": [_program(), "serve", "--port", str(port)],
                "RunAtLoad": True,
                "KeepAlive": True,
                "EnvironmentVariables": {"GARMIN_CONNECTOR_HOME": str(config.home())},
                "ThrottleInterval": 30,
                "StandardOutPath": log,
                "StandardErrorPath": log,
            }
        )
    )
    for _ in range(10):  # launchd may still be stopping the previous copy
        result = _run("launchctl", "bootstrap", domain, str(PLIST))
        if result.returncode == 0:
            break
        time.sleep(0.5)
    if result.returncode:
        sys.exit(f"launchd refused the service: {result.stderr.strip()}")
    print("Log:", log)


def _systemd(action: str, port: int) -> None:
    if action == "uninstall":
        _run("systemctl", "--user", "disable", "--now", UNIT.name)
        UNIT.unlink(missing_ok=True)
        _run("systemctl", "--user", "daemon-reload")
        return
    UNIT.parent.mkdir(parents=True, exist_ok=True)
    UNIT.write_text(
        f"""[Unit]
Description=Garmin connector for Claude

[Service]
ExecStart="{_program()}" serve --port {port}
Environment="GARMIN_CONNECTOR_HOME={config.home()}"
Restart=always
RestartSec=10
NoNewPrivileges=true
UMask=0077

[Install]
WantedBy=default.target
"""
    )
    for step in (("daemon-reload",), ("enable", UNIT.name), ("restart", UNIT.name)):
        result = _run("systemctl", "--user", *step)
        if result.returncode:
            sys.exit(f"systemd refused the service: {result.stderr.strip()}")
    print(f"Log: journalctl --user -u {UNIT.stem}")
    if "Linger=yes" not in _run("loginctl", "show-user", str(os.getuid()), "-p", "Linger").stdout:
        print("To start it at boot without anyone logging in, run: loginctl enable-linger")


def service(action: str, port: int) -> None:
    if sys.platform == "darwin":
        _launchd(action, port)
    elif shutil.which("systemctl"):
        _systemd(action, port)
    else:
        sys.exit("No launchd or systemd here. Run `garmin-connector serve` instead.")
    if action == "uninstall":
        print("Background service removed.")
    else:
        print(f"Running in the background on port {port}. It restarts on its own.")


def main() -> None:
    parser = argparse.ArgumentParser(prog="garmin-connector", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("login", help="log in to Garmin (asks for your password)")
    sub.add_parser("check", help="check that Garmin answers")
    key = sub.add_parser("key", help="print the API key to give Claude")
    key.add_argument("--rotate", action="store_true", help="replace it with a new one")
    run = sub.add_parser("serve", help="run the server in this terminal")
    run.add_argument("--host", default="127.0.0.1")
    run.add_argument("--port", type=int, default=config.DEFAULT_PORT)
    svc = sub.add_parser("service", help="keep the server running in the background")
    svc.add_argument("action", choices=["install", "uninstall"])
    svc.add_argument("--port", type=int, default=config.DEFAULT_PORT)
    args = parser.parse_args()

    try:
        if args.command == "login":
            login()
        elif args.command == "check":
            check()
        elif args.command == "key":
            print(config.api_key(rotate=args.rotate))
            if args.rotate:
                print("Restart the server for this to take effect.", file=sys.stderr)
        elif args.command == "serve":
            serve(args.host, args.port)
        else:
            service(args.action, args.port)
    except KeyboardInterrupt:
        sys.exit(130)
    except Exception as e:
        sys.exit(f"Failed: {e}")


if __name__ == "__main__":
    main()
