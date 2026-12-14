"""Parallel accounts as isolated app processes with their own ports and data folders."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import signal
import subprocess
import sys
from pathlib import Path
from typing import Any

from src.config.paths import DATA_DIR, PROJECT_ROOT

from .runtime import _CREATE_NEW_PROCESS_GROUP, RESTART_PARENT_ENV, RESTARTED_ENV, port_in_use


logger = logging.getLogger("TwitchDrops")

# Set on the copies we start: only the copy the user started themselves relaunches the others.
SPAWNED_ENV = "TDM_SPAWNED"
FIRST_PORT = 8081
MAX_SPAWNED = 5
_INHERITED_FLAGS = {"--no-tray", "--no-browser", "--browser-tab"}


def pick_slot(instances: list[dict[str, Any]]) -> tuple[int, Path]:
    """Next free port from 8081 up and the next unused ``TwitchDropsMiner<N>`` folder beside DATA_DIR."""
    taken = {i["port"] for i in instances if "port" in i}
    port = FIRST_PORT
    while port in taken or port_in_use(port):
        port += 1
    n = 2
    while (DATA_DIR.parent / f"TwitchDropsMiner{n}").exists():
        n += 1
    return port, DATA_DIR.parent / f"TwitchDropsMiner{n}"


def launch(
    port: int,
    data_dir: Path,
    label: str,
    minimized: bool = False,
    *,
    instances_file: Path | None = None,
    web_auth_file: Path | None = None,
    instance_n: int | None = None,
    bind_host: str | None = None,
    source: bool = False,
) -> int:
    """Start a child copy that the parent can stop and relaunch on restart."""
    env = {
        **os.environ,
        "TDM_PORT": str(port),
        "TDM_DATA_DIR": str(data_dir),
        "TDM_LABEL": label,
        "TDM_HOST": "127.0.0.1",  # a fresh copy has no dashboard password: never reachable from the network
        SPAWNED_ENV: "1",
        "PYINSTALLER_RESET_ENVIRONMENT": "1",  # a new app, not a child of this one
    }
    if instances_file is not None:
        env["TDM_INSTANCES_FILE"] = str(instances_file)
    if web_auth_file is not None:
        env["TDM_WEB_AUTH_FILE"] = str(web_auth_file)
    if instance_n is not None:
        env["TDM_INSTANCE_N"] = str(instance_n)
    if bind_host is not None:
        env["TDM_HOST"] = bind_host
    env.pop(RESTART_PARENT_ENV, None)
    env.pop(RESTARTED_ENV, None)
    # --minimized is only for a start at login; the window flags carry over from this copy
    if source:
        args = [sys.executable, str(PROJECT_ROOT / "main.py")]
        cwd = str(PROJECT_ROOT)
    else:
        args = [
            sys.executable,
            *(a for a in sys.argv[1:] if a in _INHERITED_FLAGS),
            *(["--minimized"] if minimized else []),
        ]
        cwd = str(data_dir)
    extra: dict[str, Any] = {"creationflags": _CREATE_NEW_PROCESS_GROUP} if sys.platform == "win32" else {"start_new_session": True}
    if source and sys.platform == "linux":
        extra.update(
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    data_dir.mkdir(parents=True, exist_ok=True)  # also its working directory
    proc = subprocess.Popen(args, env=env, close_fds=True, cwd=cwd, **extra)  # noqa: S603
    logger.info(f"Started parallel account '{label}' on port {port} ({data_dir})")
    return proc.pid


def autostart(
    instances: list[dict[str, Any]],
    minimized: bool,
    *,
    instances_file: Path | None = None,
    web_auth_file: Path | None = None,
) -> None:
    """Relaunch the spawned copies that are not running (after a reboot or a quit of the whole app)."""
    for inst in instances:
        if inst.get("spawned") and not port_in_use(inst["port"]):
            if instances_file is None:
                inst["pid"] = launch(inst["port"], Path(inst["data_dir"]), inst["label"], minimized)
            else:
                inst["pid"] = launch(
                    inst["port"],
                    Path(inst["data_dir"]),
                    inst["label"],
                    minimized,
                    instances_file=instances_file,
                    web_auth_file=web_auth_file,
                    instance_n=inst["n"],
                    bind_host="127.0.0.1",
                    source=True,
                )


def _image_path(pid: int) -> str | None:
    """Executable path of a running process, None if it is gone."""
    if sys.platform == "win32":
        import ctypes  # noqa: PLC0415

        kernel32: Any = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return None
        try:
            size = ctypes.c_uint32(32768)
            buf = ctypes.create_unicode_buffer(size.value)
            ok = kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size))
            return buf.value if ok else None
        finally:
            kernel32.CloseHandle(handle)
    if sys.platform == "linux":
        try:
            return os.readlink(f"/proc/{pid}/exe")
        except OSError:
            return None
    out = subprocess.run(["ps", "-o", "comm=", "-p", str(pid)], capture_output=True, text=True, check=False)  # noqa: S603, S607
    return out.stdout.strip() or None


def is_our_copy(pid: Any) -> bool:
    """True only for a live process running this very executable (a recycled PID is not ours)."""
    if not isinstance(pid, int) or pid <= 0 or pid == os.getpid():
        return False
    path = _image_path(pid)
    if path is None or os.path.normcase(os.path.realpath(path)) != os.path.normcase(os.path.realpath(sys.executable)):
        return False
    if sys.platform == "linux":
        try:
            cmdline = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
            environ = Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
        except OSError:
            return False
        return (
            os.fsencode(str(PROJECT_ROOT / "main.py")) in cmdline
            and b"TDM_SPAWNED=1" in environ
        )
    return True


def terminate(pid: Any) -> None:
    if is_our_copy(pid):
        with contextlib.suppress(OSError):
            if sys.platform == "linux" and os.getpgid(pid) == pid:
                os.killpg(pid, signal.SIGTERM)
            else:
                os.kill(pid, signal.SIGTERM)  # TerminateProcess on Windows


def _process_group_exists(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    if sys.platform == "linux":
        states = []
        try:
            processes = list(Path("/proc").iterdir())
        except OSError:
            return True
        for process in processes:
            if not process.name.isdecimal():
                continue
            try:
                fields = (process / "stat").read_text().rsplit(")", 1)[1].split()
                if int(fields[2]) == pgid:
                    states.append(fields[0])
            except (IndexError, OSError, ValueError):
                continue
        if states:
            return any(state not in {"Z", "X"} for state in states)
    return True


async def stop_managed_instances(instances: list[dict[str, Any]], timeout: float = 5.0) -> None:
    """Stop managed VPS process groups without blocking the parent's event loop."""
    if sys.platform != "linux":
        return

    targets: list[tuple[int, bool]] = []
    for instance in instances:
        if not (instance.get("spawned") and instance.get("managed")):
            continue
        pid = instance.get("pid")
        if not is_our_copy(pid):
            logger.warning(f"Could not verify managed Instance process {pid}; leaving it untouched")
            continue
        try:
            is_group = os.getpgid(pid) == pid
        except OSError:
            continue
        terminate(pid)
        targets.append((pid, is_group))

    deadline = asyncio.get_running_loop().time() + max(timeout, 0)
    while targets and asyncio.get_running_loop().time() < deadline:
        remaining = []
        for pid, is_group in targets:
            still_running = _process_group_exists(pid) if is_group else is_our_copy(pid)
            if still_running:
                remaining.append((pid, is_group))
        targets = remaining
        if targets:
            await asyncio.sleep(0.1)

    for pid, is_group in targets:
        still_running = _process_group_exists(pid) if is_group else is_our_copy(pid)
        if not still_running:
            continue
        logger.warning(f"Managed Instance process group {pid} did not stop gracefully; forcing shutdown")
        kill_signal = getattr(signal, "SIGKILL", signal.SIGTERM)
        with contextlib.suppress(OSError):
            if is_group:
                os.killpg(pid, kill_signal)
            elif is_our_copy(pid):
                os.kill(pid, kill_signal)
