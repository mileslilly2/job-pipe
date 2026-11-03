"""Private subprocess entry point for the hard-bounded Gmail sync."""
import json
import sys

from . import inbox
from .services import ServiceError


def main() -> None:
    try:
        options = json.load(sys.stdin)
        provider = inbox.GmailProvider(inbox._load_credentials())
        data = inbox.sync(**options, provider=provider)
        result = {"ok": True, "data": data}
    except ServiceError as exc:
        result = {"ok": False, "code": exc.code, "message": str(exc)}
    except Exception:
        result = {"ok": False, "code": "configuration_error", "message": "Inbox synchronization failed; check local connection and try again."}
    json.dump(result, sys.stdout)


if __name__ == "__main__":
    main()
