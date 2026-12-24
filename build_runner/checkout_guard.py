"""Find local work that switching branches would destroy, and bind a forced switch to what was agreed."""

from datetime import datetime
import errno
import hashlib
import json
import os
from pathlib import Path
import shutil
import time

from . import artifacts, workspaces
from .paths import ToolError, write_json

GITLINK = "160000"
TIMEOUT = 120
RAW = ("--raw", "-z", "--no-renames", "--no-abbrev", "--ignore-submodules=all")
DROPPED = "build-runner-dropped"   # in the Git folder, so never tracked
KEEP_DROPPED_SEC = 14 * 24 * 3600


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


def mark(index, file):
    return hashlib.sha256(json.dumps([*index, content_id(file)]).encode()).hexdigest()


def edits(path):
    """{relative path: (staged state, fingerprint)} of staged and unstaged edits.

    A staged submodule version counts too. Edits inside a submodule are left to Git, which keeps them.
    """
    top = Path(read(path, "rev-parse", "--show-toplevel"))
    found = {}
    for _, mode, blob, status, name in raw_entries(
            read(path, "diff", "--no-ext-diff", "--cached", *RAW[:-1], "--ignore-submodules=dirty", "HEAD")):
        found[name] = [mode, blob, status]
    for *_, name in raw_entries(read(path, "diff", "--no-ext-diff", *RAW)):
        found.setdefault(name, [])
    return {name: (index, mark(index, top / name)) for name, index in found.items()}


def tracked_changes(path):
    return {name: fingerprint for name, (_, fingerprint) in edits(path).items()}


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


def local_files_in_the_way(path, target, force=False):
    """Paths whose local content is in no commit and would be replaced by switching to *target*."""
    top = Path(read(path, "rev-parse", "--show-toplevel"))
    entries = list(raw_entries(read(path, "diff-index", "--cached", *RAW[:-1], target, "--")))
    leaving = {name.casefold() for _, _, _, status, name in entries if status == "A"}   # tracked now, not in target
    changed = {entry[4] for entry in entries}
    blocked, folders = set(hidden_changes(path, top, changed)), {}
    # What the target needs but is not there now: files the index does not have, and tracked
    # files that are gone. A folder or file put in their place is local work too.
    needed = [(mode, name) for mode, _, _, status, name in entries if status == "D"]
    needed += [("", name) for *_, name in raw_entries(read(path, "diff", "--no-ext-diff", "--diff-filter=D", *RAW))
               if name.casefold() not in leaving and (force or name in changed)]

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

    for mode, name in needed:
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


def updates_submodules(path, spec):
    return bool(spec.get("submodule")) or workspaces.git(path, "config", "--type=bool", "submodule.recurse") == "true"


def gitlinks(top, target):
    """{submodule path: commit} of a version, or of the index when *target* is None."""
    if target is None:
        if not read(top, "ls-files", "--", ".gitmodules"):
            return {}
        rows = read(top, "ls-files", "-s", "-z").split("\0")
    else:
        if not read(top, "ls-tree", "--name-only", target, "--", ".gitmodules"):
            return {}
        rows = read(top, "ls-tree", "-r", "-z", "--full-tree", target).split("\0")
    pairs = (row.split("\t", 1) for row in rows if row.startswith(GITLINK))
    return {name: next(part for part in info.split(" ")[1:] if len(part) >= 40) for info, name in pairs}


def has_commit(path, commit):
    return workspaces.git(path, "cat-file", "-e", commit + "^{commit}", timeout=TIMEOUT) is not None


def submodule_files_in_the_way(path, target, fetch=False):
    """Local files that ``git submodule update --init --recursive`` for *target* would replace.

    Git refuses to replace edits and plain untracked files there, but not ignored ones. A
    commit that is not here yet is fetched first, as the update would, or left out of a preview.
    """
    top = Path(read(path, "rev-parse", "--show-toplevel"))
    blocked, present = [], None
    for name, commit in gitlinks(top, target).items():
        here = top / name
        if not (here / ".git").exists():
            if present is None:
                present = gitlinks(top, None)
            if not os.path.lexists(here):
                continue
            if name in present or not here.is_dir():
                local = not here.is_dir() or any(here.iterdir())
            else:   # tracked files may still stand there; the switch removes those
                local = read(top, "ls-files", "-o", "-z", "--", ":(literal)" + name)
            if local:
                blocked.append(name)
            continue
        if not has_commit(here, commit):
            if not fetch:
                continue
            workspaces.git(here, "fetch", "--quiet", "--no-recurse-submodules", timeout=1800)
            if not has_commit(here, commit):
                workspaces.git(here, "fetch", "--quiet", "--no-recurse-submodules", "origin", commit, timeout=1800)
            if not has_commit(here, commit):
                raise ToolError("CHECKOUT_STATE_UNKNOWN", f"沒有切換版本：子模組「{name}」找不到需要的 commit {commit[:12]}，"
                                "無法確認會不會蓋掉本機檔案。", 1)
        if read(here, "rev-parse", "HEAD") != commit:
            blocked += [f"{name}/{inner}" for inner in local_files_in_the_way(here, commit)]
        blocked += [f"{name}/{inner}" for inner in submodule_files_in_the_way(here, commit, fetch)]
    return blocked


def files_in_the_way(path, target, spec, *, fetch=False):
    blocked = local_files_in_the_way(path, target, bool(spec.get("force")))
    if updates_submodules(path, spec):
        blocked += submodule_files_in_the_way(path, target, fetch)
    return sorted(set(blocked))


def protect(path, target, spec, *, fetch=False):
    """Stop before a switch that would replace files Git cannot give back."""
    refuse(files_in_the_way(path, target, spec, fetch=fetch))


def protect_submodules(path):
    """The same check right before updating the submodules to what the index says."""
    refuse(submodule_files_in_the_way(path, None, fetch=True), "沒有更新子模組")


def refuse(blocked, what="沒有切換版本"):
    if blocked:
        raise ToolError("CHECKOUT_UNTRACKED_CONFLICT",
                        f"{what}：目標版本會蓋掉 {len(blocked)} 個只存在本機的檔案或修改（{names(blocked)}）。"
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
    """Check, right before switching, that a forced switch drops nothing beyond its approval. Returns the edits."""
    found = edits(path)
    now, agreed = approval(path, spec, {name: fingerprint for name, (_, fingerprint) in found.items()}), spec.get("approved")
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
    return found


def batches(items, size=80):
    items = list(items)
    return (items[start:start + size] for start in range(0, len(items), size))


def drop_and_switch(path, found, switch, note=lambda text: None):
    """Drop the agreed edits, then run *switch*, which must not force anything.

    ``git switch -f`` drops whatever is on disk at that moment. So the agreed edits are put
    aside first, each checked again after it was moved, and Git itself then refuses the
    switch when a file changed in the meantime. A refused switch gets everything back.
    """
    if not found:
        return switch()
    top = Path(read(path, "rev-parse", "--show-toplevel"))
    git_dir = Path(read(path, "rev-parse", "--absolute-git-dir"))
    index = Path(read(path, "rev-parse", "--path-format=absolute", "--git-path", "index"))
    head = read(path, "rev-parse", "HEAD")
    root = git_dir / DROPPED
    clean_dropped(root)
    store = root / f"{datetime.now():%Y%m%d-%H%M%S-%f}"
    store.mkdir(parents=True)
    moved = {}
    write_json(store / "files.json", {str(number): name for number, name in enumerate(sorted(found, reverse=True), 1)})
    shutil.copyfile(index, store / "index")
    try:
        for number, name in enumerate(sorted(found, reverse=True), 1):   # what is inside a folder comes before it
            here, aside = top / name, store / str(number)
            staged, agreed = found[name]
            if staged[:1] == [GITLINK] or not os.path.lexists(here):
                continue
            if here.is_dir() and not here.is_symlink():
                remove_empty(here)
                continue
            move_aside(here, aside)
            moved[name] = aside
            if mark(staged, aside) != agreed:
                raise ToolError("CHECKOUT_CONFIRM_REQUIRED",
                                f"沒有切換版本：{name} 在確認之後又有新的修改。請重新建置並再確認一次。", 1)
        for part in batches(found):
            workspaces.git(top, "reset", "-q", "HEAD", "--", *(":(literal)" + name for name in part), required=True, timeout=600)
        switch()
    except BaseException:
        if read(path, "rev-parse", "HEAD") == head:
            left = give_back(top, moved)
            restore_index(index, store / "index")
            if left:
                note(f"這些檔案的位置已經有新檔案，原本的修改保留在 {store}：{names(left)}")
            elif not any(aside.exists() for aside in moved.values()):
                shutil.rmtree(store, ignore_errors=True)
        raise
    # Files that are the same in both versions are still missing. Without -f this never replaces a new one.
    missing = set(read(top, "ls-files", "-d", "-z").split("\0")) & found.keys()
    for part in batches(missing):
        workspaces.git(top, "checkout-index", "-u", "--", *part, required=True, timeout=600)
    if moved:
        note(f"丟棄的修改保留 {KEEP_DROPPED_SEC // 86400} 天：{store}（檔名對照在 files.json）")


def other_drive(exc):
    return exc.errno == errno.EXDEV or getattr(exc, "winerror", None) == 17   # ERROR_NOT_SAME_DEVICE


def move_aside(here, aside):
    """Take a file away in one step, so an editor cannot save into it in between."""
    try:
        os.replace(here, aside)
    except OSError as exc:
        if not other_drive(exc):
            raise
        near = here.with_name(f"{here.name}.{aside.parent.name}.tmp")   # a linked worktree can be on another drive
        os.replace(here, near)
        try:
            shutil.move(near, aside)
        except BaseException:
            if near.exists() and not here.exists():
                os.rename(near, here)
            raise


def move_back(aside, here):
    """Never replaces a new file: on Windows a rename to an existing name fails."""
    try:
        os.rename(aside, here)
    except OSError as exc:
        if not other_drive(exc):
            raise
        near = here.with_name(f"{here.name}.{aside.parent.name}.tmp")
        shutil.copy2(aside, near, follow_symlinks=False)
        try:
            os.rename(near, here)
        finally:
            near.unlink(missing_ok=True)
        aside.unlink()


def remove_empty(folder):
    """Remove a folder tree without files. Fails, and keeps the files, when one appeared."""
    for parent, _, _ in os.walk(folder, topdown=False):
        os.rmdir(parent)


def give_back(top, moved):
    left = []
    for name, aside in moved.items():
        here = top / name
        try:
            here.parent.mkdir(parents=True, exist_ok=True)
            move_back(aside, here)
        except OSError:
            left.append(name)
    return left


def restore_index(index, saved):
    """Put the staged state back under Git's own lock file."""
    lock = index.with_name(index.name + ".lock")
    try:
        with lock.open("xb") as stream:
            stream.write(saved.read_bytes())
    except FileExistsError:
        return   # another Git command is writing it right now
    os.replace(lock, index)


def clean_dropped(root):
    for folder in root.iterdir() if root.is_dir() else ():
        try:
            if time.time() - folder.stat().st_mtime > KEEP_DROPPED_SEC:
                shutil.rmtree(folder, ignore_errors=True)
        except OSError:
            pass
