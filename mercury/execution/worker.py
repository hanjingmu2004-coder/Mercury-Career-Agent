"""Fixed-function match worker: JSON in, JSON out; no plugin loading or shell."""

import json
import re
import sys


def keyword_match(resume, job):
    a = set(re.findall(r"[a-z][a-z0-9+#.\-]{2,}", resume.lower()))
    b = set(re.findall(r"[a-z][a-z0-9+#.\-]{2,}", job.lower()))
    common = sorted(a & b)
    return {
        "score": round(len(common) / len(b) * 100) if b else 0,
        "matched": common[:18],
        "method": "Keyword overlap; not a hiring prediction",
    }


if __name__ == "__main__":
    raw = sys.stdin.buffer.read(240001)
    if len(raw) > 240000:
        sys.exit(2)
    data = json.loads(raw)
    if set(data) != {"resume", "job"} or not all(isinstance(v, str) for v in data.values()):
        sys.exit(2)
    sys.stdout.buffer.write(
        json.dumps(keyword_match(data["resume"], data["job"]), ensure_ascii=False).encode("utf-8")
    )
