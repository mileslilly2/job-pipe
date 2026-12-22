"""Private subprocess entry point for the hard-bounded Gmail sync."""
import json
import sys

import jobpipe.inbox.service as inbox
from jobpipe.core.errors import ServiceError


def main() -> None:
    """Run one JSON-described bounded read-only inbox sync in the child."""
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
