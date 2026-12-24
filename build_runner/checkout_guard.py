"""Find local work that switching branches would destroy, and bind a forced switch to what was agreed."""

import hashlib
import json
import os
from pathlib import Path

from . import artifacts, workspaces
from .paths import ToolError

GITLINK = "160000"
TIMEOUT = 120
RAW = ("--raw", "-z", "--no-renames", "--no-abbrev", "--ignore-submodules=all")


def read(path, *args):
    """Git output, or an error: an unknown state is never treated as clean."""
    try:
        return workspaces.git(path, *args, required=True, timeout=TIMEOUT)
    except ToolError as exc:
        raise ToolError("CHECKOUT_STATE_UNKNOWN", f"無法確認工作樹的狀態，沒有切換版本：{exc}", 1) from exc


def raw_entries(output):
    """(old mode, new mode, new blob, status, path) of ``git diff --raw -z``."""
    fields = output.split("\0")
    for meta, path in zip(fields[::2], fields[1::2]):
        old, new, _, blob, status = meta.lstrip(":").split(" ")
        yield old, new, blob, status, path


def names(paths, limit=8):
    paths = sorted(paths)
    return "、".join(paths[:limit]) + (f" 等 {len(paths)} 個" if len(paths) > limit else "")


def content_id(path):
    try:
        if path.is_symlink():
            return "link:" + os.readlink(path)
        return artifacts.fingerprint(path)["sha256"]
    except FileNotFoundError:
        return "missing"
    except OSError as exc:
        if path.is_dir():
            return "folder"
        raise ToolError("CHECKOUT_STATE_UNKNOWN", f"無法讀取 {path.name}，沒有切換版本：{exc}", 1) from exc


def tracked_changes(path):
    """{relative path: fingerprint} of staged and unstaged edits. Submodules are left to Git, which keeps them."""
    top = Path(read(path, "rev-parse", "--show-toplevel"))
    found = {}
    for _, mode, blob, status, name in raw_entries(read(path, "diff", "--no-ext-diff", "--cached", *RAW, "HEAD")):
        found[name] = [mode, blob, status]
    for *_, name in raw_entries(read(path, "diff", "--no-ext-diff", *RAW)):
        found.setdefault(name, [])
    return {name: hashlib.sha256(json.dumps([*index, content_id(top / name)]).encode()).hexdigest()
            for name, index in found.items()}


def hidden_changes(path, top, among):
    """Edited files among these that Git was told not to look at (assume-unchanged, skip-worktree)."""
    flagged = [row[2:] for row in read(path, "ls-files", "-v", "-z", "--full-name", ":/").split("\0")
               if row and (row[0].islower() or row[0] == "S") and row[2:] in among]
    present = [name for name in flagged if (top / name).is_file()]
    changed = []
    for start in range(0, len(present), 100):
        part = present[start:start + 100]
        now = read(top, "hash-object", "--", *part).split("\n")
        rows = [row.partition("\t") for row in read(top, "ls-files", "-s", "-z", "--", *part).split("\0") if row]
        kept = {name: info.split(" ")[1] for info, _, name in rows}
        changed += [name for name, blob in zip(part, now) if kept.get(name) != blob]
    return changed


def local_files_in_the_way(path, target):
    """Paths whose local content is in no commit and would be replaced by switching to *target*."""
    top = Path(read(path, "rev-parse", "--show-toplevel"))
    entries = list(raw_entries(read(path, "diff-index", "--cached", *RAW[:-1], target, "--")))
    leaving = {name.casefold() for _, _, _, status, name in entries if status == "A"}   # tracked now, not in target
    blocked, folders = set(hidden_changes(path, top, {entry[4] for entry in entries})), {}

    def blocking_parent(parts):
        """The first local file standing where the target needs a folder, or None. False: nothing is there yet."""
        key = "/".join(parts)
        if not key:
            return None
        if key not in folders:
            above = blocking_parent(parts[:-1])
            here = top / key
            folders[key] = (above if above is not None else
                            False if not os.path.lexists(here) else None if here.is_dir() else key)
        return folders[key]

    for mode, _, _, status, name in entries:
        if status != "D":   # only paths the target has and the index does not
            continue
        *parents, _ = name.split("/")
        parent = blocking_parent(parents)
        if parent:
            if parent.casefold() not in leaving:
                blocked.add(parent)
            continue
        here = top / name
        if parent is False or not os.path.lexists(here) or name.casefold() in leaving:
            continue
        if here.is_dir() and not here.is_symlink():
            if mode != GITLINK and read(top, "ls-files", "-o", "-z", "--", ":(literal)" + name):
                blocked.add(name)
        else:
            blocked.add(name)
    return sorted(blocked)


def protect_local_files(path, target):
    """Stop before a switch that would replace files Git cannot give back."""
    blocked = local_files_in_the_way(path, target)
    if blocked:
        raise ToolError("CHECKOUT_UNTRACKED_CONFLICT",
                        f"沒有切換版本：目標版本會蓋掉 {len(blocked)} 個只存在本機的檔案或修改（{names(blocked)}）。"
                        "請先移走、改名或提交這些檔案，再重新建置。", 1, untracked=blocked)


def commit_of(path, resolved):
    return workspaces.git(path, "rev-parse", "--verify", "-q", resolved[1] + "^{commit}") if resolved else None


def branch_reset(path, resolved):
    """The local branch a forced switch to a remote branch would move, when that loses commits."""
    if not resolved or not resolved[1].startswith("refs/remotes/"):
        return None
    name = resolved[1].removeprefix("refs/remotes/").partition("/")[2]
    tip = name and workspaces.git(path, "rev-parse", "--verify", "-q", f"refs/heads/{name}^{{commit}}")
    if not tip or read(path, "rev-list", "-n", "1", tip, "--not", resolved[1]) == "":
        return None
    return {"branch": name, "commit": tip}


def approval(path, spec, changes=None):
    """What a forced switch would drop right now. Saved with the plan as the limit of the permission."""
    resolved = workspaces.resolve_checkout(path, spec["target"])
    return {"target": spec["target"], "commit": commit_of(path, resolved),
            "changes": tracked_changes(path) if changes is None else changes, "resets": branch_reset(path, resolved)}


def token(approvals):
    return hashlib.sha256(json.dumps(approvals, sort_keys=True).encode()).hexdigest()


def describe(found):
    parts = []
    if found["changes"]:
        parts.append(f"{len(found['changes'])} 個檔案的未提交修改（{names(found['changes'])}）")
    if found["resets"]:
        parts.append(f"本機分支「{found['resets']['branch']}」還沒推送的 commit")
    return "，以及".join(parts)


def verify(path, spec):
    """Check, right before switching, that a forced switch drops nothing beyond its approval."""
    now, agreed = approval(path, spec), spec.get("approved")
    extra = {**now, "changes": {name: mark for name, mark in now["changes"].items()
                                if (agreed or {"changes": {}})["changes"].get(name) != mark}}
    if now["resets"] == (agreed or {}).get("resets"):
        extra["resets"] = None
    if extra["changes"] or extra["resets"]:
        raise ToolError("CHECKOUT_CONFIRM_REQUIRED",
                        f"沒有切換版本：強制切換會丟掉確認之後才出現的內容：{describe(extra)}。請重新建置並再確認一次。", 1)
    resolved = workspaces.resolve_checkout(path, spec["target"])
    fetched = spec.get("fetch") and resolved and resolved[1].startswith("refs/remotes/")   # moving is the point of a fetch
    if agreed and now["commit"] != agreed["commit"] and not fetched:
        raise ToolError("CHECKOUT_CONFIRM_REQUIRED",
                        f"沒有切換版本：「{spec['target']}」在確認之後指向了別的 commit。請重新建置並再確認一次。", 1)
