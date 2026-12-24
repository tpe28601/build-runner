"""Submit several jobs as one unit, once per request.

Jobs are staged as ``status.pending.json``, which nothing dispatches. Writing the batch
record is the single moment the submission takes effect; from then on it is always
completed, by this call or by whoever takes the job lock next. Callers hold that lock.
"""

import hashlib
import json
import re
import time

from .paths import ToolError, read_json, replace, write_json

KEEP_SEC = 7 * 24 * 3600   # a retry comes seconds later; days cover a machine left asleep


def folder(data):
    return data / "jobs" / ".batches"


def check_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", value):
        raise ToolError("INVALID_REQUEST_ID", "requestId 必須是 1 到 128 個英數字或 . _ : - 字元。")
    return value


def key_of(request_id):
    return hashlib.sha256(request_id.encode()).hexdigest()[:32]


def digest(content):
    return hashlib.sha256(json.dumps(content, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()


def find(data, request_id, content):
    """The jobs this request already made, or None. Refuses the same ID with other content."""
    key = key_of(request_id)
    record = read_json(folder(data) / f"{key}.json") or read_json(folder(data) / f"{key}.new.json")
    if record and record["digest"] != content:
        raise ToolError("REQUEST_ID_CONFLICT", "同一個 requestId 已經用在不同內容的送出，請換一個新的 requestId。")
    return record and record["jobIds"]


def commit(data, request_id, content, job_ids):
    record = {"requestId": request_id, "digest": content, "jobIds": job_ids, "at": time.time()}
    write_json(folder(data) / f"{key_of(request_id)}.new.json", record)
    return record


def promote(data, record, *, patient=False):
    """Make the staged jobs visible to the dispatcher. Safe to repeat."""
    for job_id in record["jobIds"]:
        pending = data / "jobs" / job_id / "status.pending.json"
        if pending.is_file():
            replace(pending, pending.with_name("status.json"), patient=patient)
    path = folder(data) / f"{key_of(record['requestId'])}.new.json"
    if path.is_file():
        replace(path, path.with_name(path.name.replace(".new.json", ".json")), patient=patient)


def unfinished(data):
    return list(folder(data).glob("*.new.json"))


def publishing(data):
    """{job ID: its status row, or None once published} for accepted batches that still have a staged job."""
    found = {}
    for path in unfinished(data):
        try:
            ids = read_json(path, {}).get("jobIds", ())
            rows = {job_id: read_json(data / "jobs" / job_id / "status.pending.json") for job_id in ids}
        except (OSError, ToolError):
            continue
        if any(rows.values()):
            found.update({job_id: row and {**row, "publishing": True} for job_id, row in rows.items()})
    return found


def settle(data):
    """Complete submissions that were recorded but interrupted."""
    for path in unfinished(data):
        try:
            record = read_json(path)
            if record:
                promote(data, record)
        except (OSError, ToolError, KeyError):
            continue   # one bad or locked record must not stop the queue


def purge(data):
    cutoff = time.time() - KEEP_SEC
    for path in folder(data).glob("*.json"):
        try:
            if not path.name.endswith(".new.json") and path.stat().st_mtime < cutoff:
                path.unlink()
        except OSError:
            pass
