"""Observe tool receipts and detect repeated work within a query."""

import hashlib
import json
import os


class ProgressHook:
    def __init__(self):
        self.limit = max(1, int(os.getenv("MERCURY_STALL_LIMIT", "8")))
        self.stalled = 0
        self.seen = set()
        self.verification_focus = False

    def focus_verification(self):
        if not self.verification_focus:
            self.verification_focus = True
            self.stalled = 0

    def release_verification(self):
        self.verification_focus = False

    def observe(self, request, result, *, inspection=False):
        if request is not None and result.status == "completed":
            evidence = {
                key: value for key, value in result.data.items()
                if key not in {"duration", "durationMs", "elapsedMs"}
            }
            if request.tool == "run_command":
                evidence = {key: evidence.get(key) for key in ("status", "exitCode")}
            payload = [request.tool, None if inspection else request.arguments, evidence]
            fingerprint = hashlib.sha256(
                json.dumps(payload, sort_keys=True, ensure_ascii=True).encode()
            ).digest()
            if fingerprint not in self.seen:
                self.seen.add(fingerprint)
                self.stalled = 0
                return True
        self.stalled += 1
        return False
