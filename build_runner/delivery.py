"""Tie delivered files to the Job that built them.

Before the first step the old files a required rule would pick are noted. After the last
step the picked files are copied into the Job folder with their SHA-256, and only those
copies are delivered, then and when an older Job is packaged again.
"""

import os
from pathlib import Path
import re

from . import artifacts, jobs, workspaces
from .paths import ToolError, read_json, write_json

MANIFEST = "manifest.json"
OUTPUTS = "outputs"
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


def begin(folder, plan, row):
    """Note the state before the first step. Raises when a required rule can never be met."""
    workspace, context = Path(plan["workspacePath"]).resolve(), context_of(plan, row)
    before = {}
    for rule in plan["artifactRules"]["rules"]:
        if rule.get("required"):
            base = artifacts.rule_base(rule, workspace, context)
            for relative, path in artifacts.select_sources(base, rule).items():
                before[rule["root"], relative] = identity(path)
    marker = folder / "steps.started"
    marker.write_bytes(b"")   # the file system's own clock, not the one Python reads
    return {"source": workspaces.source_state(workspace), "before": before, "started": marker.stat().st_mtime_ns}


def is_fresh(key, path, begun, required):
    """Whether the steps wrote this file. Unchanged or older files give no such proof."""
    now = identity(path)
    return now != begun["before"].get(key) and now[1] >= begun["started"] - (CLOCK_SLACK_NS if required else 0)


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
        old, fresh_count = [], 0
        for relative, path in found.items():
            key = (rule["root"], relative)
            fresh = files[key]["fresh"] if key in files else is_fresh(key, path, begun, required)
            fresh_count += fresh
            if not fresh:
                old.append(relative)
                if required:
                    continue   # a required rule delivers nothing it cannot vouch for
            if key not in files:
                files[key] = {"root": rule["root"], "path": relative, "fresh": fresh, **save(store, relative, path)}
        names = "、".join(old[:5]) + (f" 等 {len(old)} 個" if len(old) > 5 else "")
        if required and not fresh_count:
            problems.append({"rule": number, "message": f"規則 {number} 找不到這次建置寫入的檔案"
                             + (f"，符合的都是舊檔：{names}。" if old else "，也沒有任何符合的檔案。")})
        elif old:
            warnings.append(f"規則 {number}：不是這次建置寫入的檔案" + ("已略過" if required else "也收進來了")
                            + f"：{names}")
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


def saved_sources(folder, files):
    """A sources() for artifacts.preview that reads the Job's own copies."""
    def sources(rule):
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
        files, problems, warnings = collect(folder, plan, context, begun)
        if warnings:
            row["artifactWarnings"] = warnings
        needed = [problem["message"] for problem in problems
                  if plan["artifactRules"]["rules"][problem["rule"] - 1].get("required")]
        if needed:
            row["artifactErrors"] = problems
            return "；".join(needed)
        manifest = {"version": 1, "jobId": row["id"], "workspace": row.get("workspace"), "recipe": row.get("recipe"),
                    "source": begun["source"], "checkoutTarget": row.get("checkoutTarget"),
                    "steps": [mask(argv) for argv in row["argv"]], "startedAt": row.get("startedAt"),
                    "stepsEndedAt": jobs.now(),
                    "files": files, "delivered": []}
        rules = plan["artifactRules"]
        broken = {problem["rule"] for problem in problems}
        rules = {**rules, "rules": [rule for number, rule in enumerate(rules["rules"], 1) if number not in broken]}
        outcome = artifacts.execute(artifacts.preview(plan["workspacePath"], rules, context, saved_sources(folder, files)))
        row["artifactErrors"] = [*problems, *outcome["errors"]]
        if required and outcome["errors"] and not (outcome["files"] or outcome["archives"]):
            return "；".join(error["message"] for error in outcome["errors"][:3])
        row["artifacts"] = [item["destination"] for item in (*outcome["files"], *outcome["archives"])]
        write_json(folder / MANIFEST, {**manifest, "delivered": row["artifacts"]})
        row["artifactSnapshot"] = True
    except (OSError, ToolError) as exc:
        row["artifactErrors"].append({"message": str(exc)})
        if required and not row["artifacts"]:
            return str(exc)
    return None


def load(folder):
    """The saved outputs of a Job, or None when it has none (older Jobs, or no rule)."""
    manifest = read_json(folder / MANIFEST)
    return manifest if isinstance(manifest, dict) and isinstance(manifest.get("files"), list) else None
