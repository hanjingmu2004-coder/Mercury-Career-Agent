"""Pagination and source locations for Git's unified diff output."""

import codecs
from hashlib import sha256
import re


HUNK = re.compile(rb"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def diff_page(stream, offset, count, expected):
    stream.seek(0)
    digest = sha256()
    for chunk in iter(lambda: stream.read(65536), b""):
        digest.update(chunk)
    snapshot = digest.hexdigest()
    if expected is not None and expected != snapshot:
        raise ValueError("Git diff changed while paging. Start again at offset 0.")

    stream.seek(offset)
    data = stream.read(count + 1)
    page = data[:count]
    if len(data) > count:
        # Prefer a full diff line. Long lines still advance by complete UTF-8 characters.
        boundary = page.rfind(b"\n") + 1
        if boundary >= count // 2:
            page = page[:boundary]
        else:
            while page:
                try:
                    page.decode("utf-8")
                    break
                except UnicodeDecodeError as error:
                    if error.end != len(page) or error.reason != "unexpected end of data":
                        break
                    page = page[: error.start]

    end = offset + len(page)
    return {
        "diff": page.decode("utf-8", "replace"),
        "nextOffset": end if len(data) > count else None,
        "snapshot": snapshot,
        "locations": diff_locations(stream, offset, end) if page else [],
    }


def header_path(line):
    value = line[4:].rstrip(b"\n").split(b"\t", 1)[0]
    if value == b"/dev/null":
        return None
    if value.startswith(b'"') and value.endswith(b'"'):
        value = codecs.escape_decode(value[1:-1])[0]
    return value[2:].decode("utf-8", "replace")


def diff_locations(stream, start, end):
    stream.seek(0)
    old_path = new_path = None
    location = None
    locations = []
    position = 0
    for line in stream:
        previous, position = position, position + len(line)
        if previous >= end:
            break
        if line.startswith(b"diff --git "):
            old_path = new_path = None
            location = None
        elif match := HUNK.match(line):
            old_start, old_count, new_start, new_count = match.groups()
            location = {
                "path": new_path or old_path,
                "oldStart": int(old_start),
                "oldCount": int(old_count or 1),
                "newStart": int(new_start),
                "newCount": int(new_count or 1),
            }
        elif location is None:
            if line.startswith(b"--- "):
                old_path = header_path(line)
            elif line.startswith(b"+++ "):
                new_path = header_path(line)
        if position > start and location is not None:
            if not locations or locations[-1] != location:
                locations.append(location)
    return locations
