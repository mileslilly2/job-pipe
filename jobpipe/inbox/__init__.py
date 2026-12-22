"""Compatibility exports for the former inbox service module.

Canonical code imports :mod:`jobpipe.inbox.service` or
:mod:`jobpipe.inbox.extraction` directly. Explicit aliases preserve the old
module-level namespace while keeping implementations in their subsystem files.
"""

from jobpipe.inbox.extraction import extract as extract
from jobpipe.inbox.extraction import normalize_card as normalize_card
from jobpipe.inbox.service import Any as Any
from jobpipe.inbox.service import DEFAULT_QUERY as DEFAULT_QUERY
from jobpipe.inbox.service import EVENT_TYPES as EVENT_TYPES
from jobpipe.inbox.service import ExitStack as ExitStack
from jobpipe.inbox.service import GmailProvider as GmailProvider
from jobpipe.inbox.service import Path as Path
from jobpipe.inbox.service import SCOPE as SCOPE
from jobpipe.inbox.service import _alert_identity as _alert_identity
from jobpipe.inbox.service import _error as _error
from jobpipe.inbox.service import _inbox_lock as _inbox_lock
from jobpipe.inbox.service import _load_credentials as _load_credentials
from jobpipe.inbox.service import _locked as _locked
from jobpipe.inbox.service import _match_event as _match_event
from jobpipe.inbox.service import _possible_duplicates as _possible_duplicates
from jobpipe.inbox.service import _process as _process
from jobpipe.inbox.service import _retained_card_candidate as _retained_card_candidate
from jobpipe.inbox.service import _secure_parent as _secure_parent
from jobpipe.inbox.service import _sync as _sync
from jobpipe.inbox.service import _workers as _workers
from jobpipe.inbox.service import _workers_lock as _workers_lock
from jobpipe.inbox.service import _write_credentials as _write_credentials
from jobpipe.inbox.service import add_observation as add_observation
from jobpipe.inbox.service import closing as closing
from jobpipe.inbox.service import configure as configure
from jobpipe.inbox.service import contextmanager as contextmanager
from jobpipe.inbox.service import connect as connect
from jobpipe.inbox.service import credential_path as credential_path
from jobpipe.inbox.service import datetime as datetime
from jobpipe.inbox.service import db as db
from jobpipe.inbox.service import disconnect as disconnect
from jobpipe.inbox.service import events as events
from jobpipe.inbox.service import extraction_audit as extraction_audit
from jobpipe.inbox.service import hashlib as hashlib
from jobpipe.inbox.service import json as json
from jobpipe.inbox.service import messages as messages
from jobpipe.inbox.service import normalize_url as normalize_url
from jobpipe.inbox.service import now_iso as now_iso
from jobpipe.inbox.service import os as os
from jobpipe.inbox.service import parseaddr as parseaddr
from jobpipe.inbox.service import purge as purge
from jobpipe.inbox.service import re as re
from jobpipe.inbox.service import reprocess as reprocess
from jobpipe.inbox.service import refresh_projection as refresh_projection
from jobpipe.inbox.service import reset as reset
from jobpipe.inbox.service import root_dir as root_dir
from jobpipe.inbox.service import sqlite3 as sqlite3
from jobpipe.inbox.service import status as status
from jobpipe.inbox.service import stop_workers as stop_workers
from jobpipe.inbox.service import sync as sync
from jobpipe.inbox.service import tempfile as tempfile
from jobpipe.inbox.service import threading as threading
from jobpipe.inbox.service import time as time
from jobpipe.inbox.service import timedelta as timedelta
from jobpipe.inbox.service import timezone as timezone
from jobpipe.inbox.service import wraps as wraps
