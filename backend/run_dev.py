from __future__ import annotations

import argparse
import asyncio
import os
import signal
import socket
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import uvicorn

BACKEND_ROOT = Path(__file__).resolve().parent


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run backend dev server.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument(
        "--reload",
        action="store_true",
        help="Enable uvicorn reload mode. Disabled by default because reload on Windows is prone to hanging on Ctrl+C.",
    )
    parser.add_argument(
        "--no-clean-port",
        action="store_true",
        help="Do not clean existing backend processes that already listen on the target port.",
    )
    return parser.parse_args()


@dataclass
class _PortProcess:
    pid: int
    command_line: str


def _port_in_use(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.2)
        return sock.connect_ex((host, port)) == 0


def _listening_pids_for_port(port: int) -> list[int]:
    try:
        result = subprocess.run(
            ["netstat", "-ano", "-p", "tcp"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
            check=False,
        )
    except Exception:
        return []
    pids: list[int] = []
    for line in result.stdout.splitlines():
        parts = line.split()
        if len(parts) < 5:
            continue
        local_addr, state, pid_text = parts[1], parts[3], parts[4]
        if state.upper() != "LISTENING":
            continue
        if not local_addr.endswith(f":{port}"):
            continue
        try:
            pid = int(pid_text)
        except ValueError:
            continue
        if pid not in pids:
            pids.append(pid)
    return pids


def _read_process_info(pid: int) -> _PortProcess | None:
    ps_script = (
        "$p = Get-CimInstance Win32_Process -Filter \"ProcessId = "
        + str(pid)
        + "\"; "
        "if ($null -eq $p) { exit 1 }; "
        "Write-Output ($p.CommandLine)"
    )
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
            check=False,
        )
    except Exception:
        return None
    cmdline = (result.stdout or "").strip()
    if not cmdline:
        return None
    return _PortProcess(pid=pid, command_line=cmdline)


def _is_our_backend_process(proc: _PortProcess) -> bool:
    cmd = proc.command_line.lower()
    markers = [
        str(BACKEND_ROOT).lower(),
        "run_dev.py",
        "app.main:app",
        "limitless-world-agent\\backend",
    ]
    return any(marker in cmd for marker in markers)


def _kill_pid_tree(pid: int) -> bool:
    try:
        result = subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
            check=False,
        )
    except Exception:
        return False
    return result.returncode == 0


def _cleanup_stale_backend_processes(host: str, port: int) -> None:
    if not _port_in_use(host, port):
        return
    killed_any = False
    for pid in _listening_pids_for_port(port):
        proc = _read_process_info(pid)
        if proc is None or not _is_our_backend_process(proc):
            continue
        if _kill_pid_tree(pid):
            killed_any = True
            print(f"stopped stale backend process on port {port}: pid={pid}")
    if killed_any:
        for _ in range(20):
            if not _port_in_use(host, port):
                break
            import time

            time.sleep(0.1)


class _DevServer(uvicorn.Server):
    def install_signal_handlers(self) -> None:  # pragma: no cover - explicit external signal wiring
        return


async def _serve(args: argparse.Namespace) -> int:
    config = uvicorn.Config(
        "app.main:app",
        host=args.host,
        port=args.port,
        reload=args.reload,
        timeout_graceful_shutdown=1,
        log_level="info",
    )
    server = _DevServer(config)

    stop_count = 0

    def _request_stop(signum: int, _frame) -> None:
        nonlocal stop_count
        stop_count += 1
        if stop_count == 1:
            print(f"\nreceived signal {signum}, shutting down backend...")
            server.should_exit = True
            return
        print("\nforcing backend exit...")
        server.force_exit = True
        server.should_exit = True

    signal.signal(signal.SIGINT, _request_stop)
    signal.signal(signal.SIGTERM, _request_stop)

    await server.serve()
    return 0


def main() -> None:
    args = parse_args()
    if not args.no_clean_port:
        _cleanup_stale_backend_processes(args.host, args.port)
    try:
        raise SystemExit(asyncio.run(_serve(args)))
    except KeyboardInterrupt:
        print("\nbackend stopped")
        raise SystemExit(0)
    finally:
        sys.stdout.flush()
        sys.stderr.flush()
        if os.name == "nt":
            try:
                os.system("")
            except Exception:
                pass


if __name__ == "__main__":
    main()
