"""G — explicit approval and scoped access, not arbitrary model execution."""

from urllib.parse import urlsplit
from mercury.execution.runtime import HarnessError


def record(state, collection, key):
    item = next((x for x in state[collection] if x["id"] == key), None)
    if item is None:
        raise HarnessError(f"{collection.capitalize()} record not found.", 404)
    return item


def safe_url(value):
    if not value:
        return ""
    try:
        parsed = urlsplit(value)
        if (
            parsed.scheme not in ("http", "https")
            or not parsed.hostname
            or parsed.username
            or parsed.password
        ):
            raise ValueError()
    except ValueError:
        raise HarnessError("Enter a valid HTTP or HTTPS job URL.")
    return value


def require_approval(approved):
    if approved is not True:
        raise HarnessError("Explicit confirmation is required.")


def verify_origin(origin, host):
    if origin and origin not in (f"http://{host}", f"https://{host}"):
        raise HarnessError("Invalid origin.", 403)
