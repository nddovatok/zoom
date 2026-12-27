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
COMMIT_URL = f"https://api.github.com/repos/{REPOSITORY}/commits/main"
VERSION_URL = f"https://raw.githubusercontent.com/{REPOSITORY}/{{commit}}/app_version.json"
ARCHIVE_URL = f"https://codeload.github.com/{REPOSITORY}/zip/{{commit}}"
MAX_ARCHIVE_BYTES = 40 * 1024 * 1024
MAX_EXTRACTED_BYTES = 100 * 1024 * 1024
MAX_ARCHIVE_FILES = 5000
SKIP_PARTS = {".git", "__pycache__", ".venv", "venv", "logs", "diagnostics", "test-results"}
REQUIRED_FILES = {
    "app_version.json",
    "desktop_app.py",
    "bot.py",
    "updater_runner.py",
    "self_update.py",
    "app_logging.py",
    "invitation.py",
    "configure_meetings.py",
    "Запустить Zoom Attendance.bat",
    "README.md",
    "requirements.txt",
}


def version_key(value: str) -> tuple[int, ...]:
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}\.\d{1,2}\.\d{1,2}(?:\.\d+)?", value):
        raise ValueError("Invalid application version")
    return tuple(int(part) for part in value.split("."))


def read_local_version(root: Path) -> str:
    try:
        payload = json.loads((root / "app_version.json").read_text(encoding="utf-8"))
        value = payload.get("version")
        version_key(value)
        return value
    except (OSError, ValueError, TypeError, AttributeError):
        return "0.0.0"


def _request(url: str, timeout: int, limit: int) -> bytes:
    request = Request(
        url,
        headers={
            "User-Agent": "Zoom-Attendance-Updater",
            "Accept": "application/vnd.github+json",
            "Cache-Control": "no-cache",
        },
    )
    with urlopen(request, timeout=timeout) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Update download exceeds the configured size limit")
    return data


def _load_manifest(commit_sha: str, timeout: int) -> dict[str, str]:
    raw = _request(VERSION_URL.format(commit=commit_sha), timeout, 64 * 1024)
    payload = json.loads(raw.decode("utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("Update metadata is not an object")
    version = payload.get("version")
    version_key(version)
    if payload.get("repository") != REPOSITORY or payload.get("channel") != "stable":
        raise ValueError("Update metadata repository or channel mismatch")
    return {"version": version, "repository": REPOSITORY, "channel": "stable"}


def check_latest_version(timeout: int = 12, root: Path | None = None) -> dict[str, str | bool]:
    """Pin metadata and archive to one immutable main-branch commit."""
    commit_payload = json.loads(_request(COMMIT_URL, timeout, 256 * 1024).decode("utf-8"))
    commit_sha = str(commit_payload.get("sha", "")) if isinstance(commit_payload, dict) else ""
    if not re.fullmatch(r"[0-9a-f]{40}", commit_sha):
        raise ValueError("GitHub returned an invalid commit identifier")
    manifest = _load_manifest(commit_sha, timeout)
    local_version = read_local_version(root or Path(__file__).resolve().parent)
    remote_version = manifest["version"]
    return {
        "current_version": local_version,
        "latest_version": remote_version,
        "available": version_key(remote_version) > version_key(local_version),
        "commit_sha": commit_sha,
    }


def _validate_staged_tree(stage: Path, expected_version: str, repository: str) -> None:
    required = REQUIRED_FILES
    missing = sorted(name for name in required if not (stage / name).is_file())
    if missing:
        raise ValueError("Update archive is incomplete: " + ", ".join(missing))
    manifest = json.loads((stage / "app_version.json").read_text(encoding="utf-8"))
    version = manifest.get("version") if isinstance(manifest, dict) else None
    version_key(version)
    if version != expected_version or manifest.get("repository") != repository:
        raise ValueError("Update archive metadata does not match the checked version")
    # Syntax-check every bundled Python source before any installation file changes.
    for source in stage.rglob("*.py"):
        if any(part in SKIP_PARTS for part in source.relative_to(stage).parts):
            continue
        compile(source.read_text(encoding="utf-8"), str(source), "exec")


def stage_update(
    commit_sha: str,
    expected_version: str,
    timeout: int = 90,
    *,
    repository: str = REPOSITORY,
) -> Path:
    """Download an immutable repository snapshot and validate it in a temp folder."""
    if repository != REPOSITORY or not re.fullmatch(r"[0-9a-f]{40}", commit_sha):
        raise ValueError("Invalid update source")
    version_key(expected_version)
    archive = _request(ARCHIVE_URL.format(commit=commit_sha), timeout, MAX_ARCHIVE_BYTES)
    stage = Path(tempfile.mkdtemp(prefix="zoom-attendance-update-"))
    try:
        with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
            members = bundle.infolist()
            if not members or len(members) > MAX_ARCHIVE_FILES:
                raise ValueError("Update archive is empty or contains too many entries")
            roots: set[str] = set()
            total = 0
            seen: set[str] = set()
            for item in members:
                name = item.filename
                if not name or "\\" in name or name.startswith("/") or any(":" in part for part in PurePosixPath(name).parts):
                    raise ValueError("Update archive contains an unsafe path")
                parts = PurePosixPath(name).parts
                if not parts or any(part in {"", ".", ".."} for part in parts):
                    raise ValueError("Update archive contains an unsafe path")
                roots.add(parts[0])
                if len(parts) < 2:
                    continue
                relative_parts = parts[1:]
                if any(part in SKIP_PARTS for part in relative_parts):
                    continue
                relative = Path(*relative_parts)
                normalized = relative.as_posix().casefold()
                if normalized in seen:
                    raise ValueError("Update archive contains duplicate file paths")
                seen.add(normalized)
                mode = (item.external_attr >> 16) & 0o170000
                if mode == 0o120000 or (mode not in (0, 0o100000, 0o040000)):
                    raise ValueError("Update archive contains a link or special file")
                if item.flag_bits & 1:
                    raise ValueError("Encrypted update archive entries are not supported")
                if item.is_dir():
                    (stage / relative).mkdir(parents=True, exist_ok=True)
                    continue
                total += item.file_size
                if total > MAX_EXTRACTED_BYTES:
                    raise ValueError("Unpacked update is too large")
                if item.file_size > 0 and item.compress_size == 0:
                    raise ValueError("Update archive contains an invalid compressed entry")
                if item.compress_size and item.file_size / item.compress_size > 250:
                    raise ValueError("Update archive contains an excessive compression ratio")
                target = stage / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                with bundle.open(item) as source, target.open("xb") as output:
                    copied = 0
                    while True:
                        chunk = source.read(1024 * 1024)
                        if not chunk:
                            break
                        copied += len(chunk)
                        output.write(chunk)
                    if copied != item.file_size:
                        raise ValueError("Update archive entry size mismatch")
            if len(roots) != 1 or not next(iter(roots), "").casefold().startswith("zoom-"):
                raise ValueError("Unexpected update archive layout")
            bad_entry = bundle.testzip()
            if bad_entry is not None:
                raise ValueError("Update archive CRC validation failed")
        _validate_staged_tree(stage, expected_version, repository)
        return stage
    except Exception:
        shutil.rmtree(stage, ignore_errors=True)
        raise


def launch_updater(stage: Path, root: Path, python_executable: str, parent_pid: int) -> subprocess.Popen[str]:
    """Launch the detached transactional installer; the app must pass startup health."""
    runner = stage / "updater_runner.py"
    if not runner.is_file():
        raise FileNotFoundError("Updater runner is missing")
    health_marker = stage / "app-started.marker"
    health_marker.unlink(missing_ok=True)
    args = [
        python_executable, str(runner), str(root), str(stage),
        str(parent_pid), python_executable, str(health_marker),
    ]
    flags = 0
    if os.name == "nt":
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
    return subprocess.Popen(
        args,
        cwd=str(stage),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        creationflags=flags,
        start_new_session=(os.name != "nt"),
    )
