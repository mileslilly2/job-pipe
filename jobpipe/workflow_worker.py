"""Compatibility exports for :mod:`jobpipe.workers.workflow`. Canonical code imports the subsystem module directly."""

from jobpipe.workers.workflow import json as json
from jobpipe.workers.workflow import main as main
from jobpipe.workers.workflow import os as os
from jobpipe.workers.workflow import run_worker as run_worker
from jobpipe.workers.workflow import signal as signal
from jobpipe.workers.workflow import sys as sys

if __name__ == "__main__":
    main()
