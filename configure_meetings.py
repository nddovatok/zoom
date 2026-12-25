from __future__ import annotations

import argparse
import getpass
import json
import shutil
import subprocess
import sys
from pathlib import Path

from bot import ConfigError, validate_config


def ask(prompt: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    value = input(f"{prompt}{suffix}: ").strip()
    return value or default


def ask_int(prompt: str, default: int, low: int, high: int) -> int:
    while True:
        raw = ask(prompt, str(default))
        try:
            value = int(raw)
        except ValueError:
            print("Enter a whole number.")
            continue
        if low <= value <= high:
            return value
        print(f"Choose a value from {low} to {high}.")


def build_config() -> dict:
    timezone = ask("Time zone", "Europe/Kyiv")
    meetings = []
    while True:
        number = len(meetings) + 1
        print(f"\nMeeting {number}")
        zoom_url = getpass.getpass("Zoom invitation URL (hidden input): ").strip()
        start = ask("Start time (HH:MM weekly, or YYYY-MM-DD HH:MM once)")
        days = []
        if " " not in start:  # weekly: "HH:MM" or "H:MM"
            raw_days = ask("Days (mon,tue,wed,thu,fri,sat,sun)", "mon,tue,wed,thu,fri")
            days = [part.strip().lower() for part in raw_days.split(",") if part.strip()]
        duration = ask_int("Duration in minutes", 60, 1, 180)
        lead = ask_int("Join lead time in minutes", 5, 0, 15)
        grace = ask_int("Late-start grace period in minutes", 5, 0, 15)
        display_name = getpass.getpass("Zoom display name (hidden input; blank uses Guest): ").strip() or "Guest"
        passcode = getpass.getpass("Separate passcode, if required (hidden; blank if embedded in URL): ").strip()
        meeting = {
            "zoom_url": zoom_url,
            "start": start,
            "days": days,
            "duration_min": duration,
            "join_lead_min": lead,
            "join_grace_min": grace,
            "display_name": display_name,
            "passcode": passcode,
        }
        meetings.append(meeting)
        if ask("Add another meeting?", "no").lower() not in {"y", "yes"}:
            break

    config = {"timezone": timezone, "meetings": meetings}
    return validate_config(config)


def upload_secret(config: dict) -> None:
    if shutil.which("gh") is None:
        raise RuntimeError

    repo_result = subprocess.run(
        ["gh", "repo", "view", "--json", "nameWithOwner", "--jq", ".nameWithOwner"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=True,
        text=True,
    )
    repository = repo_result.stdout.strip()
    if not repository or "/" not in repository:
        raise RuntimeError

    payload = json.dumps(config, ensure_ascii=False, separators=(",", ":"))
    if len(payload.encode("utf-8")) > 48000:
        raise RuntimeError

    subprocess.run(
        ["gh", "secret", "set", "ZOOM_MEETINGS_JSON", "--repo", repository],
        input=payload,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        text=True,
        check=True,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Configure Zoom meetings for GitHub Actions.")
    parser.add_argument("--save-local", action="store_true", help="Also save a local config.json for desktop manual launch.")
    args = parser.parse_args()
    try:
        config = build_config()
        upload_secret(config)
        if args.save_local:
            Path("config.json").write_text(
                json.dumps(config, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
    except (ConfigError, OSError, RuntimeError, subprocess.CalledProcessError, KeyboardInterrupt):
        print("Setup was not completed. Check GitHub CLI authentication and the input values.", file=sys.stderr)
        return 1

    print("ZOOM_MEETINGS_JSON was saved as a repository secret.")
    if args.save_local:
        print("A local config.json was also created. It contains meeting links and passcodes; keep it private.")
    else:
        print("No local configuration file was created.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
