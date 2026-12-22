"""Compatibility exports for :mod:`jobpipe.workers.discovery`. Canonical code imports the subsystem module directly."""

from jobpipe.workers.discovery import closing as closing
from jobpipe.workers.discovery import json as json
from jobpipe.workers.discovery import main as main
from jobpipe.workers.discovery import os as os
from jobpipe.workers.discovery import signal as signal
from jobpipe.workers.discovery import sys as sys

if __name__ == "__main__":
    main()
