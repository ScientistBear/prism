"""What differs between Linux and Windows: starting and stopping processes, the shell, Python inside a
virtual environment, memory and CPU readouts, and where programs like Tailscale live."""

from __future__ import annotations

import os
import platform
import shutil
import signal
import subprocess
import sys
from pathlib import Path

WINDOWS = os.name == "nt"
# Windows: no console window for engines and tools, and their own process group so a stop takes the tree
NEW_GROUP = (subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW) if WINDOWS else 0


def detached() -> dict:
    """Popen / create_subprocess_exec arguments for a child that gets its own process group."""
    return {"creationflags": NEW_GROUP} if WINDOWS else {"start_new_session": True}


def kill_tree(pid: int, force: bool = True) -> None:
    """Stop a process and everything it started (it was started with detached())."""
    if not pid:
        return
    if WINDOWS:
        subprocess.run(["taskkill", "/PID", str(pid), "/T"] + (["/F"] if force else []),
                       capture_output=True, timeout=15, creationflags=subprocess.CREATE_NO_WINDOW)
        return
    try:
        os.killpg(pid, signal.SIGKILL if force else signal.SIGTERM)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            os.kill(pid, signal.SIGKILL if force else signal.SIGTERM)
        except OSError:
            pass


def pid_alive(pid: int) -> bool:
    if not pid:
        return False
    if WINDOWS:
        r = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH", "/FO", "CSV"], capture_output=True, text=True,
                           creationflags=subprocess.CREATE_NO_WINDOW)
        return f'"{pid}"' in r.stdout
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def venv_python(folder: Path) -> Path:
    """The Python of a virtual environment in `folder` (.venv), on this system's layout."""
    return Path(folder) / ".venv" / ("Scripts/python.exe" if WINDOWS else "bin/python")


def shell() -> tuple[list[str], str]:
    """How to run one command line: the argv prefix, and the shell's name for the agent.

    Linux: bash. Windows: Git for Windows' bash when it's installed (so the same commands work),
    otherwise PowerShell."""
    if not WINDOWS:
        return ["bash", "-c"], "bash"
    bash = _git_bash()
    if bash:
        return [bash, "-c"], "bash (Git for Windows)"
    ps = shutil.which("pwsh") or shutil.which("powershell") or "powershell"
    return [ps, "-NoProfile", "-NonInteractive", "-Command"], "PowerShell"


def _git_bash() -> str | None:
    for c in [shutil.which("bash")] + [str(Path(p) / "Git" / "bin" / "bash.exe") for p in
                                       (os.environ.get("ProgramFiles", r"C:\Program Files"), os.environ.get("ProgramFiles(x86)", ""),
                                        os.environ.get("LOCALAPPDATA", "") + r"\Programs") if p]:
        # WSL's bash.exe (System32) runs Linux, not this computer's Windows tools
        if c and Path(c).exists() and "system32" not in c.lower():
            return c
    return None


def find_program(name: str, windows_dirs: tuple[str, ...] = ()) -> str | None:
    """A program on PATH, or (Windows) in its usual install folder."""
    p = shutil.which(name)
    if p:
        return p
    if WINDOWS:
        for d in windows_dirs:
            exe = Path(os.path.expandvars(d)) / f"{name}.exe"
            if exe.exists():
                return str(exe)
    return None


def tailscale() -> str:
    return find_program("tailscale", (r"%ProgramFiles%\Tailscale", r"%ProgramFiles(x86)%\Tailscale")) or "tailscale"


def ram_info() -> dict:
    if WINDOWS:
        import ctypes

        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong), ("ullTotalPhys", ctypes.c_ulonglong),
                        ("ullAvailPhys", ctypes.c_ulonglong), ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong), ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
        m = MEMORYSTATUSEX()
        m.dwLength = ctypes.sizeof(m)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
            return {"total": int(m.ullTotalPhys), "available": int(m.ullAvailPhys)}
        return {}
    try:
        info = {}
        with open("/proc/meminfo") as f:
            for line in f:
                k, v = line.split(":", 1)
                info[k] = int(v.strip().split()[0]) * 1024
        return {"total": info.get("MemTotal", 0), "available": info.get("MemAvailable", 0)}
    except Exception:  # noqa: BLE001
        return {}


def cpu_name() -> str:
    if WINDOWS:
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
                return str(winreg.QueryValueEx(k, "ProcessorNameString")[0]).strip()
        except OSError:
            return platform.processor() or ""
    try:
        with open("/proc/cpuinfo") as f:
            for line in f:
                if line.startswith("model name"):
                    return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return platform.processor() or ""


def os_name() -> str:
    if WINDOWS:
        return f"Windows {platform.release()}"
    return f"{platform.system()} {platform.release()}"


def restart_self() -> None:
    """Start this same program again (after an update) and leave. On Linux it's replaced in place."""
    if WINDOWS:  # exec on Windows starts a new process anyway: do it plainly, without a console window
        subprocess.Popen(sys.orig_argv, cwd=os.getcwd(), close_fds=True,
                         creationflags=subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS)
        os._exit(0)
    os.execv(sys.executable, sys.orig_argv)


# ---------------------------------------------------------------- is anything listening?
# On Windows a connection to a port nobody listens on isn't refused straight away: the system
# tries again for about 2 seconds first. Prism checks its engines every few seconds, so every
# engine that isn't running cost 2 s per check and kept the browser's few connections busy.
# Windows keeps a table of listening ports: looking there first answers at once.
_listen_cache: tuple[float, frozenset[int]] = (0.0, frozenset())


def _listening_ports() -> frozenset[int]:
    import ctypes
    import struct
    import time
    global _listen_cache
    at, ports = _listen_cache
    if time.monotonic() - at < 0.25:  # shared by the checks one request makes at once
        return ports
    get = ctypes.WinDLL("iphlpapi").GetExtendedTcpTable
    found: set[int] = set()
    # (address family, row size, where the local port sits in a row): MIB_TCPROW_OWNER_PID, MIB_TCP6ROW_OWNER_PID
    for family, row, at_port in ((2, 24, 8), (23, 56, 20)):
        size = ctypes.c_ulong(0)
        get(None, ctypes.byref(size), False, family, 3, 0)  # 3 = TCP_TABLE_OWNER_PID_LISTENER
        for _ in range(3):  # the table can grow between asking its size and reading it
            buf = ctypes.create_string_buffer(size.value + 2048)
            size = ctypes.c_ulong(len(buf))
            if get(buf, ctypes.byref(size), False, family, 3, 0) == 0:
                (n,) = struct.unpack_from("<I", buf, 0)
                for i in range(n):
                    (raw,) = struct.unpack_from("<I", buf, 4 + i * row + at_port)
                    found.add(((raw & 0xFF) << 8) | ((raw >> 8) & 0xFF))  # network byte order
                break
    ports = frozenset(found)
    _listen_cache = (time.monotonic(), ports)
    return ports


def port_closed(url: str) -> bool:
    """True when the address is on this computer and certainly nothing listens there (Windows only:
    elsewhere a closed port is refused at once anyway, so this always says False)."""
    if not WINDOWS:
        return False
    from urllib.parse import urlsplit
    try:
        u = urlsplit(url)
        if u.hostname not in ("127.0.0.1", "localhost", "::1"):
            return False
        port = u.port or (443 if u.scheme == "https" else 80)
        return port not in _listening_ports()
    except Exception:  # noqa: BLE001 - never stop a real check from happening
        return False
