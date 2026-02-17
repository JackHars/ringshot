#!/usr/bin/env python3
"""
RingShot – OpenClaw Entry Point
===============================
OpenClaw dispatches this file to start the voice agent.
It ensures only one instance runs at a time and validates
the environment before launching.
"""
from __future__ import annotations

import os
import sys
import subprocess
import signal
import time
from pathlib import Path

SKILL_DIR = Path(__file__).parent
PID_FILE = SKILL_DIR / ".ringshot.pid"
LOG_FILE = SKILL_DIR / "logs" / "ringshot.log"

# ── Load .env ────────────────────────────────────────────
_env_path = SKILL_DIR / ".env"
if _env_path.exists():
    for line in _env_path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, _, val = line.partition("=")
            os.environ.setdefault(key.strip(), val.strip())


# ── Helpers ──────────────────────────────────────────────

def _is_running(pid: int) -> bool:
    """Check if a process with the given PID is alive."""
    try:
        os.kill(pid, 0)
        return True
    except (OSError, ProcessLookupError):
        return False


def _read_pid() -> int | None:
    """Read PID from lockfile, return None if stale or missing."""
    if not PID_FILE.exists():
        return None
    try:
        pid = int(PID_FILE.read_text().strip())
        if _is_running(pid):
            return pid
        # Stale PID file — clean it up
        PID_FILE.unlink(missing_ok=True)
        return None
    except (ValueError, FileNotFoundError):
        return None


def _write_pid(pid: int) -> None:
    PID_FILE.write_text(str(pid))


def _validate_env() -> list[str]:
    """Return a list of missing required env vars."""
    required = [
        "LIVEKIT_URL",
        "LIVEKIT_API_KEY",
        "LIVEKIT_API_SECRET",
        "LIVEKIT_SIP_TRUNK_ID",
        "GROQ_API_KEY",
    ]
    return [k for k in required if not os.environ.get(k)]


def _ensure_logs_dir() -> None:
    (SKILL_DIR / "logs").mkdir(exist_ok=True)


# ── Commands ─────────────────────────────────────────────

def start() -> None:
    """Start the RingShot agent if not already running."""
    existing = _read_pid()
    if existing:
        print(f"[ringshot] Already running (PID {existing})")
        return

    missing = _validate_env()
    if missing:
        print(f"[ringshot] ✗ Missing env vars: {', '.join(missing)}")
        print(f"[ringshot]   Fill them in: {_env_path}")
        sys.exit(1)

    _ensure_logs_dir()

    print("[ringshot] Starting agent...")
    log_handle = open(LOG_FILE, "a")
    proc = subprocess.Popen(
        [sys.executable, str(SKILL_DIR / "server.py"), "dev"],
        cwd=str(SKILL_DIR),
        stdout=log_handle,
        stderr=subprocess.STDOUT,
        start_new_session=True,  # detach from parent
    )
    _write_pid(proc.pid)
    # Give it a moment to crash-check
    time.sleep(2)
    if proc.poll() is not None:
        print(f"[ringshot] ✗ Agent exited immediately (code {proc.returncode})")
        print(f"[ringshot]   Check logs: {LOG_FILE}")
        PID_FILE.unlink(missing_ok=True)
        sys.exit(1)

    print(f"[ringshot] ✓ Agent running (PID {proc.pid})")
    print(f"[ringshot]   Logs: {LOG_FILE}")


def stop() -> None:
    """Stop the running RingShot agent."""
    pid = _read_pid()
    if not pid:
        print("[ringshot] Not running")
        return

    print(f"[ringshot] Stopping agent (PID {pid})...")
    try:
        os.kill(pid, signal.SIGTERM)
        # Wait up to 5s for graceful shutdown
        for _ in range(10):
            if not _is_running(pid):
                break
            time.sleep(0.5)
        else:
            print("[ringshot] Force killing...")
            os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass

    PID_FILE.unlink(missing_ok=True)
    print("[ringshot] ✓ Stopped")


def restart() -> None:
    """Restart the RingShot agent."""
    stop()
    time.sleep(1)
    start()


def status() -> None:
    """Print whether the agent is running."""
    pid = _read_pid()
    if pid:
        print(f"[ringshot] Running (PID {pid})")
    else:
        print("[ringshot] Not running")


# ── Entry Point ──────────────────────────────────────────

COMMANDS = {
    "start": start,
    "stop": stop,
    "restart": restart,
    "status": status,
}

if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "start"
    if cmd in COMMANDS:
        COMMANDS[cmd]()
    else:
        print(f"Usage: python main.py [{' | '.join(COMMANDS)}]")
        sys.exit(1)
