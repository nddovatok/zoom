from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SKIP_PARTS = {".git", "__pycache__", ".venv", "venv", "logs", "diagnostics", "test-results"}
STARTUP_TIMEOUT_S = 25


def wait_for_parent(pid: int, timeout_s: float = 180) -> None:
    """Wait a bounded time for the old server process to release its files."""
    deadline = time.monotonic() + timeout_s
    if os.name == "nt":
        import ctypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.restype = ctypes.c_void_p
        handle = kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        if handle:
            try:
                while time.monotonic() < deadline:
                    result = kernel.WaitForSingleObject(ctypes.c_void_p(handle), 250)
                    if result == 0:
                        return
                    if result not in (0x00000102,):
                        raise OSError(ctypes.get_last_error(), "Could not wait for previous app process")
                raise TimeoutError("Previous application process did not stop")
            finally:
                kernel.CloseHandle(ctypes.c_void_p(handle))
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        except PermissionError as exc:
            raise RuntimeError("Cannot verify that the previous app process has stopped") from exc
        time.sleep(0.25)
    raise TimeoutError("Previous application process did not stop")


def _safe_relative(source: Path, stage: Path) -> Path:
    relative = source.relative_to(stage)
    if relative.is_absolute() or any(part in {"", ".", ".."} for part in relative.parts):
        raise ValueError("Unsafe staged path")
    if any(part in SKIP_PARTS for part in relative.parts):
        raise ValueError("Staged path is excluded from updates")
    return relative


def install(stage: Path, root: Path, backup: Path, journal: list[tuple[Path, bool]]) -> None:
    """Replace files one at a time while recording enough state to roll back."""
    root = root.resolve()
    for source in sorted(stage.rglob("*")):
        if source.is_dir() or source.name == "app-started.marker":
            continue
        relative = _safe_relative(source, stage)
        destination = (root / relative).resolve()
        if root not in destination.parents:
            raise ValueError("Update destination escapes the application directory")
        destination.parent.mkdir(parents=True, exist_ok=True)
        had_previous = destination.is_file()
        saved = backup / relative
        if had_previous:
            saved.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(destination, saved)
        temporary = destination.with_name(destination.name + f".update-tmp-{os.getpid()}")
        try:
            shutil.copy2(source, temporary)
            os.replace(temporary, destination)
            journal.append((relative, had_previous))
        finally:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass


def rollback(root: Path, backup: Path, journal: list[tuple[Path, bool]]) -> None:
    """Restore every replaced file in reverse order."""
    for relative, had_previous in reversed(journal):
        destination = root / relative
        saved = backup / relative
        if had_previous:
            if not saved.is_file():
                raise RuntimeError("An update rollback copy is missing")
            destination.parent.mkdir(parents=True, exist_ok=True)
            temporary = destination.with_name(destination.name + f".rollback-tmp-{os.getpid()}")
            try:
                shutil.copy2(saved, temporary)
                os.replace(temporary, destination)
            finally:
                temporary.unlink(missing_ok=True)
        else:
            destination.unlink(missing_ok=True)


def _launch_and_check(python_executable: str, root: Path, marker: Path) -> subprocess.Popen[bytes]:
    app = root / "desktop_app.py"
    if not app.is_file():
        raise FileNotFoundError("Updated desktop_app.py is missing")
    env = os.environ.copy()
    env["ZOOM_UPDATE_HEALTHCHECK"] = str(marker)
    flags = 0
    if os.name == "nt":
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
    process = subprocess.Popen(
        [python_executable, str(app)],
        cwd=str(root),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        creationflags=flags,
        start_new_session=(os.name != "nt"),
        env=env,
    )
    deadline = time.monotonic() + STARTUP_TIMEOUT_S
    try:
        while time.monotonic() < deadline:
            if marker.is_file() and process.poll() is None:
                return process
            code = process.poll()
            if code is not None:
                raise RuntimeError(f"Updated application exited before readiness (exit code {code})")
            time.sleep(0.2)
        raise TimeoutError("Updated application did not pass its startup health check")
    except Exception:
        _terminate_quietly(process)
        raise


def _terminate_quietly(process: subprocess.Popen[bytes] | None) -> None:
    if process is None or process.poll() is not None:
        return
    try:
        process.terminate()
        process.wait(timeout=5)
    except Exception:
        try:
            process.kill()
        except Exception:
            pass


def _write_failure(root: Path, message: str) -> None:
    try:
        log_dir = root / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        (log_dir / "update-error.log").write_text(message + "\n", encoding="utf-8")
    except OSError:
        pass


def main() -> int:
    if len(sys.argv) != 6:
        return 2
    root = Path(sys.argv[1]).resolve()
    stage = Path(sys.argv[2]).resolve()
    parent_pid = int(sys.argv[3])
    python_executable = sys.argv[4]
    marker = Path(sys.argv[5]).resolve()
    backup: Path | None = None
    journal: list[tuple[Path, bool]] = []
    updated_process: subprocess.Popen[bytes] | None = None
    parent_stopped = False
    rollback_complete = True
    try:
        wait_for_parent(parent_pid)
        parent_stopped = True
        backup = Path(tempfile.mkdtemp(prefix="zoom-attendance-rollback-"))
        install(stage, root, backup, journal)
        shutil.rmtree(root / "__pycache__", ignore_errors=True)
        marker.unlink(missing_ok=True)
        updated_process = _launch_and_check(python_executable, root, marker)
        try:
            (root / "logs" / "update-error.log").unlink(missing_ok=True)
        except OSError:
            pass
        return 0
    except Exception as exc:
        _terminate_quietly(updated_process)
        rollback_error = ""
        if backup is not None:
            try:
                rollback(root, backup, journal)
            except Exception as rollback_exc:
                rollback_complete = False
                rollback_error = (
                    f"; rollback incomplete ({type(rollback_exc).__name__}); "
                    f"recovery backup retained at {backup}"
                )
        shutil.rmtree(root / "__pycache__", ignore_errors=True)
        restored = "the previous application version was restored" if rollback_complete else "the previous version could not be fully restored"
        message = f"Automatic update failed ({type(exc).__name__}); {restored}{rollback_error}."
        _write_failure(root, message)
        if parent_stopped and rollback_complete:
            try:
                old_app = root / "desktop_app.py"
                if old_app.is_file():
                    flags = 0
                    if os.name == "nt":
                        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
                    subprocess.Popen(
                        [python_executable, str(old_app)],
                        cwd=str(root),
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        close_fds=True,
                        creationflags=flags,
                        start_new_session=(os.name != "nt"),
                    )
            except Exception as restart_exc:
                _write_failure(
                    root,
                    message + f" Previous version could not be restarted ({type(restart_exc).__name__}).",
                )
    
        return 1
    finally:
        if backup is not None and rollback_complete:
            shutil.rmtree(backup, ignore_errors=True)
        # Incomplete rollback data is deliberately retained for manual recovery.
        # The updater script is running from this directory; Windows may refuse
        # to delete it until process exit. Failure to clean temp data is harmless.
        try:
            shutil.rmtree(stage, ignore_errors=True)
        except OSError:
            pass


if __name__ == "__main__":
    raise SystemExit(main())
