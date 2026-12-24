"""Tie delivered files to the Job that built them.

Before the first step the old files the rules would pick are noted. After the last
step the picked files are copied into the Job folder with their SHA-256, and only those
copies are delivered, then and when an older Job is packaged again.
"""

import os
from pathlib import Path
import re
import tempfile

from . import artifacts, jobs, workspaces
from .paths import ToolError, read_json, write_json

MANIFEST = "manifest.json"
OUTPUTS = "outputs"
VERSION = 2   # since 2, "fresh" is proven for the files of optional rules as well
CLOCK_SLACK_NS = 2_000_000_000   # FAT and network drives round file times
SECRET = re.compile(r"pass(?:word|wd|phrase)|(?<![a-z])(?:pass|pwd)(?![a-z])|secret|token|api[-_]?key|credential", re.I)


def mask(argv):
    """The command line for the manifest, without passwords and tokens."""
    result, hide = [], False
    for arg in argv:
        name, mark, value = (re.match(r"([^=:\s]*)([=:]?)(.*)", arg, re.S)).groups()
        if hide:
            arg = "***"
        elif mark and value and SECRET.search(name):
            arg = name + mark + "***"
        else:
            arg = re.sub(r"(\w+://)[^/@\s]+@", r"\1***@", arg)
        hide = not hide and not mark and name[:1] in ("-", "/") and bool(SECRET.search(name))
        result.append(arg)
    return result


def context_of(plan, row):
    return {**row, "jobId": row["id"], "repoRoot": workspaces.repo_root(plan["workspacePath"])}


def identity(path):
    info = path.stat()
    return info.st_size, info.st_mtime_ns, info.st_ino


def clock(base):
    """The time now as the drive with the outputs writes it, rounding included, or None."""
    try:
        fd, name = tempfile.mkstemp(dir=base, prefix=".build-runner-", suffix=".tmp")
        try:
            return os.fstat(fd).st_mtime_ns
        finally:
            os.close(fd)
            os.unlink(name)
    except OSError:
        return None


def begin(folder, plan, row):
    """Note the state before the first step. Raises when a required rule can never be met."""
    workspace, context = Path(plan["workspacePath"]).resolve(), context_of(plan, row)
    before, contents, bases, unknown = {}, {}, {}, set()
    for number, rule in enumerate(plan["artifactRules"]["rules"], 1):
        try:
            base = bases[rule["root"]] = artifacts.rule_base(rule, workspace, context)
            for relative, path in artifacts.select_sources(base, rule).items():
                key = rule["root"], relative
                before[key] = identity(path)
                if rule.get("required") and key not in contents:
                    contents[key] = artifacts.fingerprint(path)["sha256"]
        except (OSError, ToolError):
            if rule.get("required"):
                raise
            unknown.add(number)   # without a baseline nothing can be called new
    source = workspaces.source_state(workspace)
    marker = folder / "steps.started"
    marker.write_bytes(b"")
    fallback = marker.stat().st_mtime_ns - CLOCK_SLACK_NS
    return {"source": source, "before": before, "contents": contents, "unknown": unknown,
            "started": {root: clock(base) or fallback for root, base in bases.items()}}


def is_fresh(key, path, begun):
    """Whether the steps wrote this file. Unchanged or older files give no such proof."""
    now = identity(path)
    return now != begun["before"].get(key) and now[1] >= begun["started"][key[0]]


def source_change(before, after):
    """(whether the outputs can no longer be tied to one version, why), or None when nothing changed."""
    if not before["commit"]:
        return None
    if not after["commit"]:
        return False, "建置後讀不到來源版本，無法確認建置途中有沒有切換版本"
    if after["commit"] != before["commit"]:
        return True, f"建置途中來源版本從 {before['commit'][:7]} 變成 {after['commit'][:7]}"
    old, new = ({row["path"]: row for row in state["submodules"] or ()} for state in (before, after))
    moved = [path for path in old.keys() | new.keys()
             if (old.get(path) or {}).get("commit") != (new.get(path) or {}).get("commit")]
    if not moved:
        return None
    # Updating to the version the repository records is an ordinary build step.
    wrong = sorted(path for path in moved if not (new.get(path) or {}).get("matches"))
    return bool(wrong), f"建置途中子模組的版本改變了：{'、'.join(wrong or sorted(moved))}"


def collect(folder, plan, context, begun):
    """Copy the picked files into the Job folder. Returns (files, problems, warnings)."""
    workspace = Path(plan["workspacePath"]).resolve()
    store = folder / OUTPUTS
    files, problems, warnings = {}, [], []
    for number, rule in enumerate(plan["artifactRules"]["rules"], 1):
        required = bool(rule.get("required"))
        try:
            found = artifacts.select_sources(artifacts.rule_base(rule, workspace, context), rule)
        except ToolError as exc:
            problems.append({"rule": number, "message": str(exc)})
            continue
        old, same, fresh_count = [], [], 0
        for relative, path in found.items():
            key = (rule["root"], relative)
            fresh = files[key]["fresh"] if key in files else number not in begun["unknown"] and is_fresh(key, path, begun)
            fresh_count += fresh
            if not fresh:
                old.append(relative)
                if required:
                    continue   # a required rule delivers nothing it cannot vouch for
            if key not in files:
                files[key] = {"root": rule["root"], "path": relative, "fresh": fresh, **save(store, relative, path)}
            if required:
                files[key]["sameAsBefore"] = files[key]["sha256"] == begun["contents"].get(key)
                if files[key]["sameAsBefore"]:
                    same.append(relative)
        names = "、".join(old[:5]) + (f" 等 {len(old)} 個" if len(old) > 5 else "")
        if required and not fresh_count:
            problems.append({"rule": number, "message": f"規則 {number} 找不到這次建置寫入的檔案"
                             + (f"，符合的都是舊檔：{names}。" if old else "，也沒有任何符合的檔案。")})
        elif old:
            warnings.append(f"規則 {number}：不是這次建置寫入的檔案" + ("已略過" if required else "也收進來了")
                            + f"：{names}")
        if same:
            warnings.append(f"規則 {number}：內容和建置前的舊檔完全相同，只能確認這次有寫入，不能確認是重新建出來的："
                            + "、".join(same[:5]) + (f" 等 {len(same)} 個" if len(same) > 5 else ""))
    return list(files.values()), problems, warnings


def save(store, relative, path):
    """Copy one file into the Job folder, named by its SHA-256."""
    state = identity(path)
    entry = artifacts.fingerprint(path)
    target = store / entry["sha256"]
    if not target.exists():
        tmp = artifacts.stage(store, lambda stream: artifacts.copy_checked(entry, relative, path, stream))
        os.utime(tmp, ns=(state[1], state[1]))
        os.replace(tmp, target)
    if identity(path) != state:
        raise artifacts.SourceChanged(relative)
    return entry


def saved_sources(folder, files, version=VERSION):
    """A sources() for artifacts.preview that reads the Job's own copies."""
    def sources(rule):
        if rule.get("required") and version < 2:
            raise ToolError("ARTIFACT_REQUIRED", "這個 Job 的紀錄是舊格式，無法證明檔案是當次建出的，"
                            "不能用在「必須有這次建出的檔案」的規則。請重新建置。", 1)
        chosen = {row["path"]: {"file": str(folder / OUTPUTS / row["sha256"]), "size": row["size"], "sha256": row["sha256"]}
                  for row in files if row["root"] == rule["root"] and (row["fresh"] or not rule.get("required"))
                  and artifacts.selected(rule, row["path"])}
        if rule.get("required") and not chosen:
            raise ToolError("ARTIFACT_REQUIRED", "這個 Job 沒有保存這條規則必要的產出物。", 1)
        return chosen
    return sources


def deliver(folder, plan, row, begun):
    """Save, check and deliver the outputs. Updates *row*; returns why the delivery failed, or None."""
    context = context_of(plan, row)
    required = any(rule.get("required") for rule in plan["artifactRules"]["rules"])
    row.update(artifacts=[], artifactErrors=[])
    try:
        after = workspaces.source_state(plan["workspacePath"])
        stops, change = source_change(begun["source"], after) or (False, None)
        if stops and required:
            message = f"{change}，無法確認產出物屬於哪一版。要建別的版本請用「Build 目標」，不要在步驟裡切換"
            row["artifactErrors"].append({"message": message})
            return message
        files, problems, warnings = collect(folder, plan, context, begun)
        if change:
            warnings.insert(0, change)
        if warnings:
            row["artifactWarnings"] = warnings
        needed = [problem["message"] for problem in problems
                  if plan["artifactRules"]["rules"][problem["rule"] - 1].get("required")]
        if needed:
            row["artifactErrors"] = problems
            return "；".join(needed)
        manifest = {"version": VERSION, "jobId": row["id"], "workspace": row.get("workspace"), "recipe": row.get("recipe"),
                    "source": begun["source"], "sourceAtDelivery": after, "checkoutTarget": row.get("checkoutTarget"),
                    "steps": [mask(argv) for argv in row["argv"]], "startedAt": row.get("startedAt"),
                    "stepsEndedAt": jobs.now(),
                    "files": files, "delivered": []}
        write_json(folder / MANIFEST, manifest)   # nothing is delivered that could not be traced later
        rules = plan["artifactRules"]
        broken = {problem["rule"] for problem in problems}
        rules = {**rules, "rules": [rule for number, rule in enumerate(rules["rules"], 1) if number not in broken]}
        outcome = artifacts.execute(artifacts.preview(plan["workspacePath"], rules, context, saved_sources(folder, files)))
        row["artifactErrors"] = [*problems, *outcome["errors"]]
        if required and outcome["errors"] and not (outcome["files"] or outcome["archives"]):
            return "；".join(error["message"] for error in outcome["errors"][:3])
        row["artifacts"] = [item["destination"] for item in (*outcome["files"], *outcome["archives"])]
        try:
            write_json(folder / MANIFEST, {**manifest, "delivered": row["artifacts"]})
        except OSError:
            if required:
                take_back(row)
            raise
        row["artifactSnapshot"] = True
    except (OSError, ToolError) as exc:
        row["artifactErrors"].append({"message": str(exc)})
        if required and not row["artifacts"]:
            return str(exc)
    return None


def take_back(row):
    """Remove what this delivery created a moment ago."""
    for path in row["artifacts"]:
        try:
            os.unlink(path)
        except OSError as exc:
            row["artifactErrors"].append({"destination": path, "message": f"無法收回未完成的產出物：{exc}"})
    row["artifacts"] = []


def load(folder):
    """The saved outputs of a Job, or None when it has none (older Jobs, or no rule)."""
    manifest = read_json(folder / MANIFEST)
    return manifest if isinstance(manifest, dict) and isinstance(manifest.get("files"), list) else None
