"""Sandboxed code execution for the AI screener's coding exercise.

Each run is a throwaway Docker container: no network, capped memory/CPU/pids,
read-only bind of a temp dir holding just the candidate's file, hard wall-clock
timeout. Output is truncated server-side so a print-loop can't flood the DB.

This is deliberately synchronous and boring — one run at a time per request,
~1-3s for python/js, up to ~15s for javac+java cold starts.
"""
import logging
import shutil
import subprocess
import time

log = logging.getLogger(__name__)

_OUT_CAP = 4000          # chars of stdout/stderr kept
_CODE_CAP = 20_000       # max source size

LANGS = {
    # Code arrives on stdin and is written inside the container's tmpfs —
    # no bind mounts, so this works identically under colima/Docker Desktop/CI.
    "python": {
        "image": "python:3.12-alpine",
        "cmd": ["sh", "-c", "cat > /tmp/main.py && python /tmp/main.py"],
        "timeout": 10,
    },
    "javascript": {
        "image": "node:20-alpine",
        "cmd": ["sh", "-c", "cat > /tmp/main.js && node /tmp/main.js"],
        "timeout": 10,
    },
    "java": {
        "image": "amazoncorretto:21-alpine",
        "cmd": ["sh", "-c", "cat > /tmp/Main.java && cd /tmp && javac Main.java && java -Xmx128m Main"],
        "timeout": 25,
    },
}


def run_code(language: str, code: str) -> dict:
    """Returns {stdout, stderr, exit_code, duration_ms, timed_out}."""
    spec = LANGS.get(language)
    if spec is None:
        raise ValueError(f"language must be one of {sorted(LANGS)}")
    if len(code) > _CODE_CAP:
        raise ValueError("code too large")
    if shutil.which("docker") is None:
        raise RuntimeError("docker is not available on this host")

    cmd = [
        "docker", "run", "--rm", "-i",
        "--network", "none",
        "--memory", "256m", "--cpus", "1",
        "--pids-limit", "128",
        "--read-only", "--tmpfs", "/tmp:size=64m,exec",
        spec["image"], *spec["cmd"],
    ]
    t0 = time.monotonic()
    try:
        p = subprocess.run(
            cmd, input=code, capture_output=True, text=True,
            timeout=spec["timeout"] + 10,  # + container startup slack
        )
        timed_out = False
        out, err, rc = p.stdout, p.stderr, p.returncode
    except subprocess.TimeoutExpired as e:
        timed_out = True
        out = (e.stdout or b"").decode() if isinstance(e.stdout, bytes) else (e.stdout or "")
        err = "Execution timed out."
        rc = -1
    dur = int((time.monotonic() - t0) * 1000)
    return {
        "stdout": out[:_OUT_CAP],
        "stderr": err[:_OUT_CAP],
        "exit_code": rc,
        "duration_ms": dur,
        "timed_out": timed_out,
    }
