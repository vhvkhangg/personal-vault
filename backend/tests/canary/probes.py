"""How the canary scan calls every URL. Adding an endpoint means adding a probe here (or an
allow-list reason); otherwise `test_every_url_is_probed_or_allowlisted` fails.
"""

from __future__ import annotations

from dataclasses import dataclass

ID = "{id}"  # replaced by a PRIVATE id, a PUBLIC id and a random id


@dataclass(frozen=True)
class Probe:
    pattern: str  # as the URL resolver spells it
    path: str  # GET request path; may contain ID (unsafe methods are allow-listed for now)
    returns_data: bool = False  # in PRIVATE mode it must show PRIVATE data (positive control)
    leaky: bool = False  # deliberately wrong; only the self-test uses it


PROBES = [
    Probe("api/entries", "/api/entries", returns_data=True),
    Probe("api/entries/<entry_id>", f"/api/entries/{ID}", returns_data=True),
    Probe("api/canary-test/notes", "/api/canary-test/notes", returns_data=True),
    Probe("api/canary-test/notes/<note_id>", f"/api/canary-test/notes/{ID}", returns_data=True),
    Probe("api/canary-test/lines", "/api/canary-test/lines", returns_data=True),
    Probe("api/canary-leaky/notes/<note_id>", f"/api/canary-leaky/notes/{ID}", leaky=True),
    Probe("api/health", "/api/health"),
    Probe("api/auth/me", "/api/auth/me"),
    Probe("api/auth/csrf", "/api/auth/csrf"),
    Probe("api/privacy/status", "/api/privacy/status"),
    Probe("api/openapi.json", "/api/openapi.json"),
    Probe("api/docs", "/api/docs"),
    Probe("privacy/unlock/", "/privacy/unlock/"),
    Probe("privacy/pin/", "/privacy/pin/"),
]

# URL patterns the scan does not call, with the reason.
ALLOWLIST_PREFIXES = {
    "admin/": "PRIVATE-mode tool; the gate that sends PUBLIC mode to the PIN page is "
    "tested in apps/users (test_privacy_http). Its redirect may carry a record UUID.",
}
ALLOWLIST = {
    "api/": "ninja's API root: not a page",
    "api/auth/login": "changes the session (login): tested in apps/users",
    "api/auth/logout": "ends the session: tested in apps/users",
    "api/privacy/unlock": "changes the mode: tested in apps/users",
    "api/privacy/lock": "changes the mode: tested in apps/users",
    "privacy/lock/": "POST only, changes the mode: tested in apps/users",
}
