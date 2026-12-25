"""One full test run at a time on a developer machine.

A full run starts a worker per core and holds several gigabytes. Two at once
finish no sooner than one after the other, and the overload times out tests
that pass alone. Runs from every StatsPlus checkout therefore share one lock
file; statsplus-backend and statsplus-frontend use the same path.

The kernel drops the lock when the holder exits, however it dies.
"""

import fcntl
import os
import sys
import time

LOCK_PATH = f"/tmp/statsplus-gate-{os.getuid()}.lock"
# After this long, run anyway: a hung holder must not block every checkout.
MAX_WAIT_SECONDS = 20 * 60
POLL_SECONDS = 1


def _say(message):
    print(f"gate slot: {message}", file=sys.stderr, flush=True)


def take(path=LOCK_PATH, max_wait=MAX_WAIT_SECONDS):
    """Wait for the slot and return the open lock file, which holds it until closed.

    Returns None when the run should go ahead without the slot.
    """
    try:
        lock = open(path, "a+")  # noqa: SIM115 -- open for as long as the run holds the slot
    except OSError as error:  # a sandboxed reviewer may not write here
        _say(f"running without it, {error}")
        return None
    started = time.monotonic()
    waiting = False
    while True:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except BlockingIOError:
            if not waiting:
                lock.seek(0)
                _say(f"waiting for the full run in {lock.read().strip() or 'another checkout'}")
                waiting = True
            if time.monotonic() - started > max_wait:
                _say(f"running without it after {max_wait:.0f} s")
                lock.close()
                return None
            time.sleep(POLL_SECONDS)
    if waiting:
        _say(f"taken after {time.monotonic() - started:.0f} s")
    lock.truncate(0)
    lock.write(f"{os.getcwd()} (pid {os.getpid()}, since {time.strftime('%H:%M:%S')})\n")
    lock.flush()
    return lock
