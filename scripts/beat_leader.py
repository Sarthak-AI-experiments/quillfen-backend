"""Run Celery beat on exactly one instance of a multi-instance environment.

Every instance starts this wrapper. It takes a Redis lock (SET NX with a TTL)
and only the holder spawns `celery beat`; the others wait and retry. The holder
renews the lock every few seconds and kills beat the moment renewal fails, so a
network blip can never leave two schedulers alive at once — a second beat
means every reminder and digest goes out twice.

Broker URL comes from the same settings the app uses (CELERY_BROKER_URL).
"""
import os
import signal
import socket
import subprocess
import sys
import time

import redis

LOCK_KEY = "crm:celery-beat:leader"
TTL = 60            # seconds the lock lives without renewal
RENEW_EVERY = 15    # seconds between renewals (well under TTL)
RETRY_EVERY = 20    # seconds a non-leader waits before trying again

# Lua: release only if we still own it.
_RELEASE = "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('del', KEYS[1]) else return 0 end"
# Lua: extend only if we still own it.
_RENEW = "if redis.call('get', KEYS[1]) == ARGV[1] then return redis.call('expire', KEYS[1], ARGV[2]) else return 0 end"


def main() -> int:
    sys.path.insert(0, os.getcwd())
    from app.config import get_settings
    url = get_settings().celery_broker_url
    me = f"{socket.gethostname()}:{os.getpid()}"
    r = redis.Redis.from_url(url, socket_timeout=5, socket_connect_timeout=5)
    celery = sys.argv[1] if len(sys.argv) > 1 else "celery"
    beat_cmd = [celery, "-A", "app.celery_app.celery_app", "beat", "-l", "info", "-s", "/var/tmp/celerybeat-schedule"]
    child: subprocess.Popen | None = None
    stopping = False

    def stop(*_a):
        nonlocal stopping
        stopping = True
        if child and child.poll() is None:
            child.terminate()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    while not stopping:
        try:
            got = r.set(LOCK_KEY, me, nx=True, ex=TTL)
        except redis.RedisError as e:
            print(f"[beat-leader] redis unavailable ({e}); retrying", flush=True)
            time.sleep(RETRY_EVERY)
            continue
        if not got:
            time.sleep(RETRY_EVERY)
            continue
        print(f"[beat-leader] {me} is the scheduler", flush=True)
        child = subprocess.Popen(beat_cmd)
        try:
            while not stopping and child.poll() is None:
                time.sleep(RENEW_EVERY)
                try:
                    ok = r.eval(_RENEW, 1, LOCK_KEY, me, TTL)
                except redis.RedisError:
                    ok = 0
                if not ok:
                    print("[beat-leader] lost the lock — stopping beat", flush=True)
                    child.terminate()
                    break
            if child.poll() is None:
                child.wait(timeout=30)
        finally:
            try:
                r.eval(_RELEASE, 1, LOCK_KEY, me)
            except redis.RedisError:
                pass
        if not stopping:
            print("[beat-leader] beat exited; standing by", flush=True)
            time.sleep(RETRY_EVERY)
    return 0


if __name__ == "__main__":
    sys.exit(main())
