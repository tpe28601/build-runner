"""Build history, filtering, retention and export."""

import csv
from datetime import date, datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import re
import tempfile
import time

from .paths import ToolError


def list_history(data):
    """All rows, oldest build first."""
    try:
        with (data / "history.jsonl").open(encoding="utf-8") as stream:
            rows = [json.loads(line) for line in stream if line.strip()]
        if not all(isinstance(row, dict) and isinstance(row.get("id", ""), str) for row in rows):
            raise ValueError("not a job record")
        return by_end_time(rows)
    except FileNotFoundError:
        return []
    except (ValueError, UnicodeError) as exc:
        raise ToolError("INVALID_HISTORY", "history.jsonl contains an invalid record.", 1) from exc


def valid_rows(data):
    """Rows that can be used even when other lines are damaged. Raises OSError when the file cannot be read."""
    try:
        lines = (data / "history.jsonl").read_bytes().splitlines()
    except FileNotFoundError:
        return []
    rows = []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and isinstance(row.get("id"), str):
            rows.append(row)
    return rows


def find(data, job_ids):
    """Map job ID to its row. Raises OSError when the file cannot be read."""
    found = {}
    for row in valid_rows(data):
        if row["id"] in job_ids:
            found.setdefault(row["id"], row)
    return found


def last_results(data):
    """Map workspace ID to the state of its last build. Only a hint, so a bad history never raises."""
    try:
        rows = valid_rows(data)
    except OSError:
        return {}
    return {row["workspaceId"]: row["state"] for row in by_end_time(rows)
            if isinstance(row.get("workspaceId"), str) and isinstance(row.get("state"), str)}


def append(data, record):
    # Job finalization holds the job lock, so only one writer appends at a time.
    with (data / "history.jsonl").open("ab") as stream:
        stream.write((json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8"))


def replace(data, rows):
    """Replace history atomically. Caller holds the job lock."""
    fd, name = tempfile.mkstemp(dir=data, suffix=".tmp")
    temporary = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            for row in rows:
                stream.write(json.dumps(row, ensure_ascii=False) + "\n")
        deadline = time.monotonic() + 1
        while True:
            try:
                os.replace(temporary, data / "history.jsonl")
                break
            except PermissionError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.02)
    finally:
        temporary.unlink(missing_ok=True)


def timestamp(row):
    try:
        value = datetime.fromisoformat(row.get("endedAt") or "")
        return value if value.tzinfo else value.astimezone()
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def by_end_time(rows):
    """Order rows by the time builds ended: a row that could not be written at once is appended late.

    A row without a usable time stays right behind the one before it.
    """
    keyed, last = [], datetime.min.replace(tzinfo=timezone.utc)
    for row in rows:
        last = timestamp(row) or last
        keyed.append((last, row))
    return [row for _, row in sorted(keyed, key=lambda item: item[0])]


def filtered(rows, workspace=None, state=None, start=None, end=None):
    try:
        start = date.fromisoformat(start) if start else None
        end = date.fromisoformat(end) if end else None
    except (TypeError, ValueError) as exc:
        raise ToolError("INVALID_HISTORY_FILTER", "Dates must use YYYY-MM-DD.") from exc
    if start and end and start > end:
        raise ToolError("INVALID_HISTORY_FILTER", "Start date must precede the end date.")
    if state and state not in ("success", "failed", "stopped"):
        raise ToolError("INVALID_HISTORY_FILTER", "Unknown build result.")
    selected = []
    for row in rows:
        if workspace and workspace not in (row.get("workspaceId"), row.get("workspace")):
            continue
        if state and state != row.get("state"):
            continue
        if start or end:
            stamp = timestamp(row)
            if stamp is None:
                continue
            day = stamp.astimezone().date()
            if (start and day < start) or (end and day > end):
                continue
        selected.append(row)
    return selected


def retained(rows, days, count, *, now=None):
    if days:
        cutoff = (now or datetime.now(timezone.utc)) - timedelta(days=days)
        rows = [row for row in rows if (timestamp(row) or cutoff) >= cutoff]
    return rows[-count:] if count else rows


def prune(data, rules):
    """Drop rows past retention. Returns pruned job ids so callers can delete job folders."""
    days, count = rules.get("days", 0), rules.get("count", 0)
    if not (days or count):
        return []
    current = list_history(data)
    remaining = retained(current, days, count)
    if len(current) == len(remaining):
        return []
    replace(data, remaining)
    kept = {row.get("id") for row in remaining}
    return [row["id"] for row in current
            if isinstance(row.get("id"), str) and row["id"] not in kept and re.fullmatch(r"[a-f0-9]{32}", row["id"])]


def export(rows, format):
    if format == "json":
        return json.dumps(rows, ensure_ascii=False, indent=2) + "\n"
    fields = ("id", "endedAt", "workspace", "branch", "commit", "recipe", "argv", "state",
              "durationSec", "exitCode", "rootError", "logPath", "artifacts")
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fields, extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        values = {}
        for key, value in row.items():
            if isinstance(value, (dict, list)):
                value = json.dumps(value, ensure_ascii=False)
            elif isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
                value = "'" + value
            values[key] = value
        writer.writerow(values)
    return output.getvalue()


def write_export(path, content, overwrite=False):
    try:
        with Path(path).open("w" if overwrite else "x", encoding="utf-8", newline="") as stream:
            stream.write(content)
    except FileExistsError as exc:
        raise ToolError("CONFIRM_REQUIRED", "Export exists. Pass --yes to overwrite it.", 4) from exc
