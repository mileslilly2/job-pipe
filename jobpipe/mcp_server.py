"""Compatibility exports for :mod:`jobpipe.interfaces.mcp_server`. Canonical code imports the subsystem module directly."""

from jobpipe.interfaces.mcp_server import Any as Any
from jobpipe.interfaces.mcp_server import CapabilityPolicy as CapabilityPolicy
from jobpipe.interfaces.mcp_server import LOG as LOG
from jobpipe.interfaces.mcp_server import Path as Path
from jobpipe.interfaces.mcp_server import argparse as argparse
from jobpipe.interfaces.mcp_server import asyncio as asyncio
from jobpipe.interfaces.mcp_server import create_server as create_server
from jobpipe.interfaces.mcp_server import dataclass as dataclass
from jobpipe.interfaces.mcp_server import json as json
from jobpipe.interfaces.mcp_server import logging as logging
from jobpipe.interfaces.mcp_server import main as main
from jobpipe.interfaces.mcp_server import os as os
from jobpipe.interfaces.mcp_server import sqlite3 as sqlite3
from jobpipe.interfaces.mcp_server import sys as sys

if __name__ == "__main__":
    main()
