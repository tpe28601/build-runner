"""Workspace registry and local Git metadata."""

import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import re
import stat
import subprocess
from uuid import uuid4

from .junctions import normalize_short_path
from .paths import ToolError, file_lock, read_json, write_json


def local_roots():
    if os.name != "nt":
        return [Path("/")]
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32")
    kernel.GetDriveTypeW.argtypes = (wintypes.LPCWSTR,)
    mask = kernel.GetLogicalDrives()
    roots = [f"{chr(65 + index)}:\\" for index in range(26) if mask & (1 << index)]
    return [Path(root) for root in roots if kernel.GetDriveTypeW(root) in (2, 3, 6)]


def browse_folder(path, scope=None):
    if not path and scope is None:
        return {"current": None, "parent": None, "selection": None, "truncated": False,
                "items": [{"name": str(root), "path": str(root)} for root in local_roots()]}
    roots = local_roots() if os.name == "nt" else None
    try:
        root = Path(scope).expanduser() if scope is not None else None
        if root is not None:
            if not root.is_absolute() or (roots is not None and Path(root.anchor) not in roots):
                raise ToolError("INVALID_FOLDER", "Workspace 必須在本機磁碟。")
            root = root.resolve()
        folder = Path(path).expanduser() if path else root
        if root is not None and not folder.is_absolute():
            folder = root / folder
        if not folder.is_absolute() or (roots is not None and Path(folder.anchor) not in roots):
            raise ToolError("INVALID_FOLDER", "請輸入有效的本機資料夾路徑。")
        folder = folder.resolve()
        if (root is not None and not folder.is_relative_to(root)
                or roots is not None and Path(folder.anchor) not in roots):
            raise ToolError("INVALID_FOLDER", "此資料夾超出可瀏覽範圍。")
        items = []
        truncated = False
        with os.scandir(folder) as entries:
            for entry in entries:
                if not entry.is_dir(follow_symlinks=False):
                    continue
                if len(items) == 500:
                    truncated = True
                    break
                child = Path(entry.path)
                try:
                    attributes = getattr(entry.stat(follow_symlinks=False), "st_file_attributes", 0)
                    has_git = not (attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT) and (child / ".git").exists()
                except OSError:
                    has_git = False
                items.append({"name": entry.name, "path": str(child), "hasGit": has_git})
    except (OSError, RuntimeError) as exc:
        raise ToolError("FOLDER_UNAVAILABLE", "無法讀取此資料夾。") from exc
    return {"current": str(folder), "parent": None if folder in (root, folder.parent) else str(folder.parent),
            "selection": folder.relative_to(root).as_posix() if root is not None else str(folder),
            "rootPath": str(root) if root is not None else None,
            "items": sorted(items, key=lambda item: item["name"].casefold()), "truncated": truncated}


# 掃描 Git Repo 時略過的系統／依賴目錄（與 Git Ref Manager Browse-Filesystem 一致）
SKIP_SCAN_DIRS = {"$RECYCLE.BIN", "System Volume Information", "Windows",
                  "Program Files", "Program Files (x86)", "ProgramData", "node_modules"}


def scan_repos(path, scope=None, depth=2, limit=50):
    """在 path 底下以 BFS 找 .git 目錄（深度 depth、最多 limit 個），scope 限制瀏覽範圍。"""
    try:
        start = Path(path).expanduser().resolve()
    except OSError as exc:
        raise ToolError("FOLDER_UNAVAILABLE", "無法讀取此資料夾。") from exc
    root = Path(scope).expanduser().resolve() if scope is not None else None
    if root is not None and not start.is_relative_to(root):
        raise ToolError("INVALID_FOLDER", "此資料夾超出可瀏覽範圍。")
    found, stack = [], [(start, 0)]
    while stack and len(found) < limit:
        current, level = stack.pop()
        try:
            with os.scandir(current) as entries:
                children = sorted((e for e in entries if e.is_dir(follow_symlinks=False)),
                                  key=lambda e: e.name.casefold())
        except OSError:
            continue
        for entry in children:
            if len(found) >= limit:
                break
            if entry.name in SKIP_SCAN_DIRS:
                continue
            child = Path(entry.path)
            if root is not None and not child.is_relative_to(root):
                continue
            if (child / ".git").exists():
                found.append({"path": str(child), "name": entry.name})
            if level < depth:
                stack.append((child, level + 1))
    return {"repos": found}


def list_workspaces(data):
    rows = read_json(data / "workspaces.json", [])
    if not isinstance(rows, list) or any(
        not isinstance(row, dict)
        or any(not isinstance(row.get(key), str) or not row[key] for key in ("id", "name", "path"))
        for row in rows
    ):
        raise ToolError("INVALID_WORKSPACES", "workspaces.json must contain a list of workspace records.")
    return rows


def get_workspace(data, name):
    rows = list_workspaces(data)
    for key in ("id", "name"):
        match = next((row for row in rows if row[key].casefold() == name.casefold()), None)
        if match is not None:
            return match
    raise ToolError("WORKSPACE_NOT_FOUND", f"找不到 Workspace：{name}")


def path_key(path):
    return os.path.normcase(str(Path(path).resolve()))


def add_workspace(data, name, path, *, short_path=None):
    name = name.strip()
    path = Path(path).expanduser().resolve()
    if not name or not path.is_dir():
        raise ToolError("INVALID_WORKSPACE", "請輸入名稱，並選擇已存在的 Workspace 資料夾。")
    short_path = normalize_short_path(short_path)
    with file_lock(data / ".workspaces.lock"):
        rows = list_workspaces(data)
        if any(row["name"].casefold() == name.casefold() or path_key(row["path"]) == path_key(path)
               for row in rows):
            raise ToolError("WORKSPACE_EXISTS", "已有相同名稱或資料夾的 Workspace。")
        row = {"id": uuid4().hex, "name": name, "path": str(path)}
        if short_path:
            row["shortPath"] = short_path
        write_json(data / "workspaces.json", [*rows, row])
    return row


def git(path, *args, required=False, timeout=10):
    try:
        run = subprocess.run(
            ["git", "-C", str(path), *args], shell=False, capture_output=True,
            stdin=subprocess.DEVNULL, encoding="utf-8", errors="replace", timeout=timeout,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired as exc:
        # The kill on timeout leaves the git child (and any index.lock it held)
        # in an unknown state; surface that instead of "git not installed".
        message = f"Git command timed out after {timeout}s; a background Git process may still be running."
        if required:
            raise ToolError("GIT_TIMEOUT", message, 5) from exc
        return None
    except OSError as exc:
        # Broad on purpose: besides "no git installed", spawning can fail with
        # transient OS errors (e.g. 0x800700E8 ERROR_NO_DATA when a pseudo
        # console tears down) - workspace badges must degrade, jobs must not die.
        if required:
            raise ToolError("GIT_UNAVAILABLE", str(exc), 5) from exc
        return None
    if run.returncode:
        if required:
            raise ToolError("GIT_FAILED", run.stderr.strip() or "Git command failed.", 1)
        return None
    return run.stdout.rstrip("\r\n")


# In-progress operation markers, checked in this order. They live in the
# per-worktree gitdir. Multi-commit revert/cherry-pick reuse the rebase-merge
# sequencer dir, so revert (REVERT_HEAD) must match before rebase, while an
# interactive rebase (CHERRY_PICK_HEAD without REVERT_HEAD) stays "rebase".
# Verified on git 2.55: bisect leaves BISECT_LOG without creating rebase-merge.
OPERATION_MARKERS = (
    ("bisect", ("BISECT_LOG",)),
    ("revert", ("REVERT_HEAD",)),
    ("rebase", ("rebase-merge", "rebase-apply")),
    ("cherry-pick", ("CHERRY_PICK_HEAD",)),
    ("merge", ("MERGE_HEAD",)),
)


def in_repository(path):
    """Whether a .git exists here or above, without asking Git. True when that cannot be read."""
    try:
        folder = Path(path).resolve()
        return any(os.path.lexists(parent / ".git") for parent in (folder, *folder.parents))
    except OSError:
        return True


def git_state(path, include_dirty=True, *, patient=False):
    # --absolute-git-dir costs nothing extra here and yields the per-worktree
    # dir where revert/cherry-pick/merge state files live.
    ask = ("rev-parse", "--path-format=absolute", "--git-common-dir", "--absolute-git-dir")
    dirs = git(path, *ask)
    unknown = not dirs and in_repository(path)   # no answer is not the same as no repository
    if unknown and patient:
        dirs = git(path, *ask, timeout=30)
    common, _, gitdir = (dirs or "").partition("\n")
    if not common:
        return {"gitCommonDir": None, "gitUnknown": unknown, "branch": None, "commit": None, "subject": None, "dirty": None,
                "gitOperation": None}
    branch = git(path, "symbolic-ref", "--quiet", "--short", "HEAD")
    head = git(path, "log", "-1", "--format=%h%n%s")
    commit, _, subject = (head or "").partition("\n")
    dirty = git(path, "status", "--porcelain") if include_dirty else None
    operation = None
    if gitdir:
        marker = Path(gitdir.strip())
        for name, files in OPERATION_MARKERS:
            if any((marker / file).exists() for file in files):
                operation = name
                break
    return {
        "gitCommonDir": path_key(common),
        "gitUnknown": False,
        "branch": branch,
        "commit": commit or None,
        "subject": subject or None,
        "dirty": bool(dirty) if dirty is not None else None,
        "gitOperation": operation,
    }


def is_dirty(path, timeout=120):
    """Whether the folder has uncommitted changes or new files. None means unknown, never clean."""
    changes = git(path, "--no-optional-locks", "status", "--porcelain", timeout=timeout)
    return None if changes is None else bool(changes)


def source_state(path, timeout=120):
    """What a build is about to read, for its manifest. None means unknown, never clean."""
    commit = git(path, "rev-parse", "HEAD", timeout=timeout)
    if commit is None:
        return {"commit": None, "branch": None, "detached": None, "dirty": None, "submodules": None}
    branch = git(path, "symbolic-ref", "--quiet", "--short", "HEAD", timeout=timeout)
    listing = git(path, "submodule", "status", "--recursive", timeout=timeout)
    submodules = None if listing is None else [
        {"path": match[3], "commit": match[2], "matches": match[1] == " "}
        for match in re.finditer(r"^([ +\-U])([0-9a-f]+) (.+?)(?: \([^()]*\))?$", listing, re.M)]
    return {"commit": commit, "branch": branch, "detached": branch is None,
            "dirty": is_dirty(path, timeout), "submodules": submodules}


def dirty_flags(data):
    """Check every workspace for uncommitted changes in parallel.

    ``git status`` is slow on large trees, so the workspace list answers
    without it and the page fills its badges from this map.
    """
    rows = list_workspaces(data)
    if not rows:
        return {}

    def check(row):
        outcome = git(row["path"], "status", "--porcelain")
        return row["id"], None if outcome is None else bool(outcome)

    with ThreadPoolExecutor(max_workers=min(4, len(rows))) as pool:
        return dict(pool.map(check, rows))


def repo_root(path):
    """Working tree top level, or None when the folder is not a checkout."""
    return git(path, "rev-parse", "--show-toplevel") or None


SHA_RE = re.compile(r"[0-9a-fA-F]{4,40}")


def resolve_checkout(path, target):
    """Map a free-form checkout target to ("sha", full-sha) or ("ref", full-ref).

    Accepts full refs (refs/heads/x), display names (x, origin/x) and commit
    SHAs. A name that matches both a local and a remote branch resolves to the
    local one, matching the Workspace page switch box. Returns None when the
    repo has nothing that fits.
    """
    target = (target or "").strip()
    if not target or re.search(r"[\s\x00]", target):
        return None
    if SHA_RE.fullmatch(target):
        sha = git(path, "rev-parse", "--verify", "-q", target + "^{commit}")
        if sha:
            return ("sha", sha)
    out = git(path, "for-each-ref", "--format=%(refname)", "refs/heads", "refs/remotes")
    hits = []
    for ref in (out or "").splitlines():
        if ref.startswith("refs/heads/"):
            display = ref[len("refs/heads/"):]
        elif ref.startswith("refs/remotes/"):
            display = ref[len("refs/remotes/"):]
        else:
            display = ref
        if ref == target or display == target:
            hits.append(ref)
    if not hits:
        return None
    return "ref", next((ref for ref in hits if ref.startswith("refs/heads/")), hits[0])


def list_worktrees(path):
    output = git(path, "worktree", "list", "--porcelain", "-z", required=True)
    return [field[len("worktree "):] for field in output.split("\0") if field.startswith("worktree ")]
