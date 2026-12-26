from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

SKIP_PARTS = {".git", "__pycache__", ".venv", "venv", "logs", "diagnostics", "test-results"}


def wait_for_parent(pid: int) -> None:
    if os.name == "nt":
        import ctypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.restype = ctypes.c_void_p
        handle = kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        if handle:
            try:
                kernel.WaitForSingleObject(ctypes.c_void_p(handle), 0xFFFFFFFF)
            finally:
                kernel.CloseHandle(ctypes.c_void_p(handle))
            return
    while True:
        try:
            os.kill(pid, 0)
        except OSError:
            return
        time.sleep(0.25)


def install(stage: Path, root: Path) -> None:
    for source in stage.rglob("*"):
        relative = source.relative_to(stage)
        if any(part in SKIP_PARTS for part in relative.parts):
            continue
        if source.is_dir():
            continue
        destination = root / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.with_name(destination.name + ".update-tmp")
        shutil.copy2(source, temporary)
        os.replace(temporary, destination)


def main() -> int:
    if len(sys.argv) != 5:
        return 2
    root = Path(sys.argv[1]).resolve()
    stage = Path(sys.argv[2]).resolve()
    parent_pid = int(sys.argv[3])
    python_executable = sys.argv[4]
    try:
        wait_for_parent(parent_pid)
        install(stage, root)
        # Remove bytecode generated from the previous source files before relaunch.
        shutil.rmtree(root / "__pycache__", ignore_errors=True)
        app = root / "desktop_app.py"
        if not app.is_file():
            raise FileNotFoundError("desktop_app.py missing after update")
        flags = 0
        if os.name == "nt":
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
        subprocess.Popen(
            [python_executable, str(app)],
            cwd=str(root),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            creationflags=flags,
            start_new_session=(os.name != "nt"),
        )
        return 0
    except Exception as exc:
        report = Path(os.environ.get("TEMP", str(root))) / "zoom-attendance-update-error.txt"
        report.write_text(type(exc).__name__ + ": update failed\n", encoding="utf-8")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
