"""Compatibility exports for :mod:`jobpipe.workers.inbox`. Canonical code imports the subsystem module directly."""

from jobpipe.workers.inbox import ServiceError as ServiceError
from jobpipe.workers.inbox import inbox as inbox
from jobpipe.workers.inbox import json as json
from jobpipe.workers.inbox import main as main
from jobpipe.workers.inbox import sys as sys

if __name__ == "__main__":
    main()
