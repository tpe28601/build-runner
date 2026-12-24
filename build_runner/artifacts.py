"""Plan and copy Workspace artifacts without overwriting existing files."""

from datetime import datetime
from fnmatch import fnmatchcase
from functools import lru_cache
import hashlib
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import stat
import tempfile
import zipfile

from .paths import ROOT, ToolError, named_file, read_json

MAX_FILES = 10000
BUILTIN_ROM_ID = "@builtin:bios-rom-package"
VARIABLE = re.compile(r"\{([^{}]+)\}")
UNSAFE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
DEVICES = re.compile(r"^(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])$", re.I)


def invalid(message):
    return ToolError("INVALID_ARTIFACT_RULE", message)


def required_text(value, field):
    if not isinstance(value, str) or not value.strip() or "\0" in value:
        raise invalid(f"Provide a valid {field}.")
    return value.strip()


def patterns(value, field):
    if not isinstance(value, list) or len(value) > 100:
        raise invalid(f"{field} must be an array of relative glob patterns.")
    result = []
    for item in value:
        pattern = required_text(item, field).replace("\\", "/")
        path = PurePosixPath(pattern)
        if path.is_absolute() or ".." in path.parts or ":" in pattern or not path.parts:
            raise invalid(f"{field} cannot leave the artifact root.")
        components = []
        for part in path.parts:
            if part != "**" or not components or components[-1] != "**":
                components.append(part)
        result.append("/".join(components))
    return result


def normalize(config):
    if not isinstance(config, dict):
        raise invalid("Artifact rules must be a JSON object.")
    name = required_text(config.get("name"), "name")
    rules = config.get("rules")
    if not isinstance(rules, list) or not 1 <= len(rules) <= 100:
        raise invalid("Provide 1 to 100 artifact rules.")
    rows = []
    for row in rules:
        if not isinstance(row, dict) or row.get("when", "success") != "success":
            raise invalid("Artifact rules must run after success.")
        source_root = row.get("root", "workspace")
        if source_root not in ("workspace", "repo"):
            raise invalid("Artifact rule root must be workspace or repo.")
        select = patterns(row.get("select"), "select")
        if not select:
            raise invalid("An artifact rule needs at least one selection pattern.")
        zipped = row.get("zip", {})
        if not isinstance(zipped, dict) or type(zipped.get("enabled", False)) is not bool:
            raise invalid("zip.enabled must be a boolean.")
        archive = {"enabled": zipped.get("enabled", False)}
        if archive["enabled"]:
            archive["file"] = required_text(zipped.get("file"), "zip.file")
            only = zipped.get("only", False)
            if type(only) is not bool:
                raise invalid("zip.only must be a boolean.")
            if only:
                archive["only"] = True
        required = row.get("required", False)
        if type(required) is not bool:
            raise invalid("required must be a boolean.")
        rows.append({
            **({"required": True} if required else {}),
            "select": select,
            "exclude": patterns(row.get("exclude", []), "exclude"),
            "rename": required_text(row.get("rename", "{name}{ext}"), "rename"),
            "dest": required_text(row.get("dest"), "dest"),
            "zip": archive, "when": "success", "root": source_root,
        })
    return {"name": name, "rules": rows}


def builtin_rom_rule():
    config = read_json(ROOT / "examples" / "artifacts-bios-rom-sample.json")
    if not isinstance(config, dict):
        raise ToolError("ARTIFACT_RULE_NOT_FOUND", "Built-in artifact sample is missing.")
    return {**normalize(config), "id": BUILTIN_ROM_ID, "builtIn": True}


def load(data, name):
    if name == BUILTIN_ROM_ID:
        return builtin_rom_rule()
    source = read_json(named_file(data, "artifacts", name))
    if source is None:
        raise ToolError("ARTIFACT_RULE_NOT_FOUND", f"Artifact rule not found: {name}")
    return normalize(source)


def segment_match(value, pattern):
    return fnmatchcase(os.path.normcase(value), os.path.normcase(pattern))


def matches(parts, pattern):
    @lru_cache(maxsize=None)
    def match(index, token):
        if token == len(pattern):
            return index == len(parts)
        if pattern[token] == "**":
            return match(index, token + 1) or (index < len(parts) and match(index + 1, token))
        return index < len(parts) and segment_match(parts[index], pattern[token]) and match(index + 1, token + 1)
    return match(0, 0)


def safe_entry(entry):
    attributes = getattr(entry.lstat(), "st_file_attributes", 0)
    return not entry.is_symlink() and not attributes & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)


def candidates(folder, parts, excluded, prefix=()):
    if not parts:
        if folder.is_file():
            yield folder
        return
    head, *tail = parts
    if head == "**":
        yield from candidates(folder, tail, excluded, prefix)
    if not folder.is_dir():
        return
    # Resolve literal components directly instead of walking unrelated trees.
    if head != "**" and not any(char in head for char in "*?["):
        direct = folder / head
        entries = [direct] if direct.exists() else []
    else:
        entries = sorted(folder.iterdir(), key=lambda path: os.path.normcase(path.name))
    for entry in entries:
        relative = (*prefix, entry.name)
        if (head != "**" and not segment_match(entry.name, head)
                or any(matches(relative, pattern) for pattern in excluded)):
            continue
        if not safe_entry(entry):
            continue
        if head == "**":
            if entry.is_dir():
                yield from candidates(entry, parts, excluded, relative)
            elif not tail and entry.is_file():
                yield entry
        else:
            yield from candidates(entry, tail, excluded, relative)


def clean_variable(value):
    if value is None or value is False:
        return ""
    text = UNSAFE.sub("_", str(value)).strip()
    # Preserve the leading dot in an extension, while avoiding special segments.
    return "_" if text in (".", "..") else text


def render(template, values):
    def substitute(match):
        name = match[1]
        if name not in values:
            raise ToolError("INVALID_ARTIFACT_VARIABLE", f"Unknown artifact variable: {name}")
        return values[name]

    if any(char in VARIABLE.sub("", template) for char in "{}"):
        raise invalid("Unbalanced artifact variable braces.")
    return VARIABLE.sub(substitute, template)


def filename(value):
    if (not value or value in (".", "..") or value.endswith((" ", "."))
            or UNSAFE.search(value) or DEVICES.fullmatch(value.partition(".")[0])):
        raise invalid(f"Invalid output filename: {value}")
    return value


def destination(root, value):
    value = required_text(value, "destination")
    windows = PureWindowsPath(value)
    path = Path(value)
    if windows.drive and not path.is_absolute():
        raise invalid("A destination with a drive must be absolute.")
    if not path.is_absolute():
        path = (root / path).resolve()
        if not path.is_relative_to(root):
            raise invalid("Relative destinations must stay inside the artifact root.")
    return path.resolve()


def available(path, reserved):
    candidate = path
    for number in range(2, MAX_FILES + 2):
        key = os.path.normcase(str(candidate))
        if key not in reserved and not os.path.lexists(candidate):
            reserved.add(key)
            return candidate
        candidate = path.with_name(f"{path.stem}_{number}{path.suffix}")
    raise ToolError("ARTIFACT_COLLISION_LIMIT", "Too many output filename collisions.", 1)


def rule_base(rule, workspace, context):
    """Folder a rule's patterns and relative destination are anchored to."""
    if rule.get("root", "workspace") != "repo":
        return workspace
    repo = context.get("repoRoot")
    base = Path(repo).resolve() if isinstance(repo, str) and repo.strip() else None
    if base is None or not base.is_dir():
        raise invalid("The rule uses the Git repository root, but the Workspace is not inside a checkout.")
    return base


def selection_folder_depth(select):
    """Number of literal folders shared by all source patterns."""
    depth = 0
    for parts in zip(*(pattern.split("/")[:-1] for pattern in select)):
        if any(mark in parts[0] for mark in "*?[") or len({os.path.normcase(part) for part in parts}) != 1:
            break
        depth += 1
    return depth


def select_sources(base, rule):
    """Files under *base* picked by the rule, by relative path."""
    excludes = [tuple(pattern.split("/")) for pattern in rule["exclude"]]
    sources = {}
    for pattern in rule["select"]:
        for path in candidates(base, tuple(pattern.split("/")), excludes):
            relative = path.relative_to(base).as_posix()
            if any(matches(tuple(relative.split("/")), exclude) for exclude in excludes):
                continue
            sources[relative] = path
            if len(sources) > MAX_FILES:
                raise invalid(f"An artifact operation supports up to {MAX_FILES} files.")
    return sources


def selected(rule, relative):
    """Whether the rule picks this relative path. Same result as select_sources, without a folder."""
    parts = tuple(relative.split("/"))
    return (any(matches(parts, tuple(pattern.split("/"))) for pattern in rule["select"])
            and not any(matches(parts[:end], tuple(pattern.split("/")))
                        for pattern in rule["exclude"] for end in range(1, len(parts) + 1)))


def preview(workspace, config, context, sources=None):
    """Plan every copy and ZIP. The plan holds each file's size and SHA-256, and execute() delivers nothing else.

    *sources*(rule) gives {relative path: {"file", "size", "sha256"}} from a saved Job
    instead of the files that are in the folder now.
    """
    root = Path(workspace).resolve()
    if not root.is_dir():
        raise invalid("Workspace directory does not exist.")
    moment = datetime.now().astimezone()
    values = {key: clean_variable(context.get(key)) for key in ("workspace", "branch", "recipe", "jobId")}
    values["workspace"] = values["workspace"] or clean_variable(root.name)
    values.update(commit7=clean_variable((context.get("commit") or "")[:7]),
                  date=moment.strftime("%Y-%m-%d"), time=moment.strftime("%H%M%S"), name="", ext="")
    values.update({f"param.{key}": clean_variable(value) for key, value in context.get("params", {}).items()})
    plan = {"workspacePath": str(root), "files": [], "archives": [],
            "required": [index for index, rule in enumerate(config["rules"], 1) if rule.get("required")]}
    reserved = set()
    total_files = 0
    for index, rule in enumerate(config["rules"], 1):
        base = rule_base(rule, root, context)
        if sources is None:
            chosen = {relative: fingerprint(path) for relative, path in select_sources(base, rule).items()}
        else:
            chosen = sources(rule)
        total_files += len(chosen)
        if total_files > MAX_FILES:
            raise invalid(f"An artifact operation supports up to {MAX_FILES} files.")
        groups = {}
        zip_only = rule["zip"].get("only", False)
        for relative, origin in sorted(chosen.items()):
            path = PurePosixPath(relative)
            file_values = {**values, "name": clean_variable(path.stem), "ext": clean_variable(path.suffix)}
            dest = destination(base, render(rule["dest"], file_values))
            if zip_only:
                groups.setdefault(dest, []).append(relative)
                continue
            target = dest / filename(render(rule["rename"], file_values))
            output = available(target, reserved)
            plan["files"].append({"id": len(plan["files"]), "rule": index, "source": relative, "base": str(base), **origin,
                                  "destination": str(output), "requested": str(target)})
            groups.setdefault(dest, []).append(plan["files"][-1]["id"])
        if rule["zip"]["enabled"]:
            for dest, entries in groups.items():
                archive_name = filename(render(rule["zip"]["file"], values))
                if not archive_name.lower().endswith(".zip"):
                    raise invalid("Archive filenames must end in .zip.")
                target = dest / archive_name
                archive = {"rule": index, "destination": str(available(target, reserved)),
                           "requested": str(target), "entries": entries}
                if zip_only:
                    archive.update(base=str(base), sourceFolderDepth=selection_folder_depth(rule["select"]),
                                   sources={relative: chosen[relative] for relative in entries})
                plan["archives"].append(archive)
    return plan


def read_blocks(path):
    with path.open("rb") as stream:
        while block := stream.read(1024 * 1024):
            yield block


def fingerprint(path):
    digest, size = hashlib.sha256(), 0
    for block in read_blocks(path):
        digest.update(block)
        size += len(block)
    return {"size": size, "sha256": digest.hexdigest()}


class SourceChanged(ToolError):
    def __init__(self, relative):
        super().__init__("ARTIFACT_SOURCE_CHANGED", f"{relative} 在預覽後改變了，請重新預覽。", 1)


def copy_checked(entry, relative, source, stream):
    """Copy a source and make sure the bytes are the ones in the plan."""
    digest, size = hashlib.sha256(), 0
    for block in read_blocks(source):
        digest.update(block)
        size += len(block)
        stream.write(block)
    if (size, digest.hexdigest()) != (entry["size"], entry["sha256"]):
        raise SourceChanged(relative)


def stage(folder, writer):
    """Write a complete temporary file next to its destination."""
    folder.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=folder, prefix=".build-runner-", suffix=".tmp")
    tmp = Path(name)
    try:
        with os.fdopen(fd, "w+b") as stream:
            writer(stream)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return tmp


def publish(tmp, path, fallback):
    """Give a staged file its name without overwriting. Returns the name it got."""
    try:
        for _ in range(MAX_FILES):
            try:
                # Windows rename fails if the destination exists. On POSIX
                # link provides the same atomic no-overwrite publication.
                if os.name == "nt":
                    os.rename(tmp, path)
                else:
                    os.link(tmp, path)
            except FileExistsError:
                path = available(fallback, set())
                continue
            return path
    finally:
        tmp.unlink(missing_ok=True)
    raise ToolError("ARTIFACT_COLLISION_LIMIT", "Too many output filename collisions.", 1)


def artifact_source(base, relative):
    source = base / relative
    if not source.resolve().is_relative_to(base) or not source.is_file() or not safe_entry(source):
        raise invalid("Source no longer exists at the artifact root.")
    return source


def plan_source(entry, base, relative):
    return Path(entry["file"]) if "file" in entry else artifact_source(Path(base).resolve(), relative)


def zip_checked(members, stream):
    """members: (plan entry, relative path, source path, name in the archive)."""
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED, strict_timestamps=False) as archive:
        for entry, relative, source, name in members:
            info = zipfile.ZipInfo.from_file(source, name, strict_timestamps=False)
            info.compress_type = zipfile.ZIP_DEFLATED
            with archive.open(info, "w") as target:
                copy_checked(entry, relative, source, target)
    with zipfile.ZipFile(stream) as archive:
        if len(archive.infolist()) != len(members) or archive.testzip() is not None:
            raise ToolError("ARTIFACT_ZIP_DAMAGED", "ZIP 寫入後檢查失敗，沒有交付。", 1)


def execute(plan):
    """Deliver the plan. Everything is staged and checked first, then renamed into place.

    Nothing is delivered when a source no longer matches the plan or a required rule
    has an error. Otherwise the files that work are delivered and the rest reported.
    """
    result = {"files": [], "archives": [], "errors": []}
    staged, delivered, stop = [], [], False
    failures = (OSError, ToolError, zipfile.BadZipFile)

    def failed(entry, exc, **where):
        nonlocal stop
        result["errors"].append({**where, "message": str(exc)})
        stop = stop or isinstance(exc, SourceChanged) or entry["rule"] in plan.get("required", ())

    def deliver(tmp, entry):
        actual = publish(tmp, Path(entry["destination"]), Path(entry["requested"]))
        delivered.append(actual)
        return actual

    try:
        for entry in plan["files"]:
            try:
                source = plan_source(entry, entry["base"], entry["source"])
                staged.append((entry, source, stage(Path(entry["destination"]).parent,
                               lambda stream: copy_checked(entry, entry["source"], source, stream))))
            except failures as exc:
                failed(entry, exc, source=entry["source"])
        archives = []
        for entry in plan["archives"]:
            if "sources" not in entry:
                continue
            try:
                depth = entry["sourceFolderDepth"]
                members = [(origin, relative, plan_source(origin, entry["base"], relative),
                            "/".join(relative.split("/")[depth:])) for relative, origin in entry["sources"].items()]
                archives.append((entry, len(members), stage(Path(entry["destination"]).parent,
                                 lambda stream: zip_checked(members, stream))))
                staged.append((None, None, archives[-1][2]))
            except failures as exc:
                failed(entry, exc, destination=entry["destination"])
        copied = {}
        for entry, source, tmp in staged:
            if stop or entry is None:
                continue
            try:
                copied[entry["id"]] = (entry, entry["source"], source, deliver(tmp, entry))
                result["files"].append({"source": entry["source"], "destination": str(copied[entry["id"]][3]),
                                        "size": entry["size"], "sha256": entry["sha256"]})
            except failures as exc:
                failed(entry, exc, source=entry["source"])
        for entry in plan["archives"]:
            # A ZIP of the copies uses the names they really got.
            if stop or "sources" in entry:
                continue
            try:
                members = [(*copied[index][:3], copied[index][3].name) for index in entry["entries"] if index in copied]
                if members:
                    archives.append((entry, len(members), stage(Path(entry["destination"]).parent,
                                     lambda stream: zip_checked(members, stream))))
                    staged.append((None, None, archives[-1][2]))
            except failures as exc:
                failed(entry, exc, destination=entry["destination"])
        for entry, count, tmp in archives:
            if stop:
                break
            try:
                result["archives"].append({"destination": str(deliver(tmp, entry)), "count": count})
            except failures as exc:
                failed(entry, exc, destination=entry["destination"])
    finally:
        for _, _, tmp in staged:
            tmp.unlink(missing_ok=True)
    if stop:
        for path in delivered:   # only files this call created a moment ago
            try:
                path.unlink()
            except OSError as exc:
                result["errors"].append({"destination": str(path), "message": f"無法收回未完成的產出物：{exc}"})
        result["files"], result["archives"] = [], []
    return result
