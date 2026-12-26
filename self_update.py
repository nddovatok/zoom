from __future__ import annotations

import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path, PurePosixPath
from urllib.request import Request, urlopen

REPOSITORY = "nddovatok/zoom"
VERSION_URL = f"https://raw.githubusercontent.com/{REPOSITORY}/main/app_version.json"
ARCHIVE_URL = f"https://codeload.github.com/{REPOSITORY}/zip/refs/heads/main"
MAX_ARCHIVE_BYTES = 40 * 1024 * 1024
MAX_EXTRACTED_BYTES = 100 * 1024 * 1024
SKIP_PARTS = {".git", "__pycache__", ".venv", "venv", "logs", "diagnostics", "test-results"}


def read_local_version(root: Path) -> str:
    try:
        payload = json.loads((root / "app_version.json").read_text(encoding="utf-8"))
        value = str(payload.get("version", "0.0.0"))
        return value if re.fullmatch(r"\d{4}\.\d{1,2}\.\d{1,2}(?:\.\d+)?", value) else "0.0.0"
    except (OSError, ValueError, TypeError):
        return "0.0.0"


def version_key(value: str) -> tuple[int, ...]:
    if not re.fullmatch(r"\d{4}\.\d{1,2}\.\d{1,2}(?:\.\d+)?", value):
        raise ValueError("Invalid application version")
    return tuple(int(part) for part in value.split("."))


def _request(url: str, timeout: int) -> bytes:
    request = Request(
        url,
        headers={
            "User-Agent": "Zoom-Attendance-Updater",
            "Accept": "application/vnd.github+json",
            "Cache-Control": "no-cache",
        },
    )
    with urlopen(request, timeout=timeout) as response:
        data = response.read(MAX_ARCHIVE_BYTES + 1)
    if len(data) > MAX_ARCHIVE_BYTES:
        raise ValueError("Update archive is too large")
    return data


def check_latest_version(timeout: int = 12) -> dict[str, str | bool]:
    raw = _request(VERSION_URL, timeout).decode("utf-8")
    payload = json.loads(raw)
    remote_version = str(payload.get("version", ""))
    version_key(remote_version)
    if payload.get("repository") != REPOSITORY:
        raise ValueError("Update metadata repository mismatch")
    local_version = read_local_version(Path(__file__).resolve().parent)
    return {
        "current_version": local_version,
        "latest_version": remote_version,
        "available": version_key(remote_version) > version_key(local_version),
    }


def stage_update(timeout: int = 90) -> Path:
    archive = _request(ARCHIVE_URL, timeout)
    stage = Path(tempfile.mkdtemp(prefix="zoom-attendance-update-"))
    try:
        with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
            members = bundle.infolist()
            if not members:
                raise ValueError("Update archive is empty")
            roots = {PurePosixPath(item.filename).parts[0] for item in members if PurePosixPath(item.filename).parts}
            if len(roots) != 1:
                raise ValueError("Unexpected update archive layout")
            extracted = 0
            for item in members:
                parts = PurePosixPath(item.filename).parts
                if len(parts) < 2 or any(part in {"", ".", ".."} for part in parts):
                    continue
                relative = Path(*parts[1:])
                if any(part in SKIP_PARTS for part in relative.parts):
                    continue
                mode = (item.external_attr >> 16) & 0o170000
                if mode == 0o120000:
                    continue
                target = stage / relative
                if item.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                extracted += item.file_size
                if extracted > MAX_EXTRACTED_BYTES:
                    raise ValueError("Unpacked update is too large")
                target.parent.mkdir(parents=True, exist_ok=True)
                with bundle.open(item) as source, target.open("wb") as output:
                    shutil.copyfileobj(source, output)
        version_file = stage / "app_version.json"
        main_file = stage / "desktop_app.py"
        runner_file = stage / "updater_runner.py"
        if not version_file.is_file() or not main_file.is_file() or not runner_file.is_file():
            raise ValueError("Update archive is missing required files")
        json.loads(version_file.read_text(encoding="utf-8"))
        return stage
    except Exception:
        shutil.rmtree(stage, ignore_errors=True)
        raise


def launch_updater(stage: Path, root: Path, python_executable: str, parent_pid: int) -> None:
    runner = stage / "updater_runner.py"
    if not runner.is_file():
        raise FileNotFoundError("Updater runner is missing")
    args = [python_executable, str(runner), str(root), str(stage), str(parent_pid), python_executable]
    flags = 0
    if os.name == "nt":
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
    subprocess.Popen(
        args,
        cwd=str(stage),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        creationflags=flags,
        start_new_session=(os.name != "nt"),
    )
