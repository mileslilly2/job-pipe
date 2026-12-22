"""Fixed-purpose local workflow worker; authority is checked before process creation."""
import json
import os
import signal
import sys
from jobpipe.workflows.runs import run_worker


def main() -> None:
    """Run one bounded persistent workflow stage in the isolated child process."""
    run_id, task, fd, seconds, sessions = sys.argv[1:]
    signal.signal(signal.SIGALRM, lambda *_: os._exit(124))
    signal.alarm(int(seconds))
    try:
        run_worker(run_id, task, int(seconds), json.loads(sessions))
    finally:
        os.close(int(fd))


if __name__ == "__main__":
    main()
