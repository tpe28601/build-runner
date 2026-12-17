"""Load recipes and resolve the exact steps a runner will execute."""

import os
from pathlib import Path
import re

from . import paramsets
from .paths import ROOT, ToolError, config_records, named_file, read_json

BUILTIN_ID = "@builtin:clean-build"
BUILTIN_NOU_ID = "@builtin:clean-build-nou"
BUILTIN_PACKAGE_ID = "@builtin:clean-build-package"
BUILTIN_RECIPES = (
    (BUILTIN_ID, "recipe-sample.json"),
    (BUILTIN_NOU_ID, "recipe-nou-sample.json"),
    (BUILTIN_PACKAGE_ID, "recipe-package-sample.json"),
)
BUILTIN_IDS = {builtin_id for builtin_id, _ in BUILTIN_RECIPES}


def builtin_recipe(record_id=BUILTIN_ID):
    sample = dict(BUILTIN_RECIPES)[record_id]
    config = read_json(ROOT / "examples" / sample)
    if config is None:
        raise ToolError("RECIPE_NOT_FOUND", f"找不到內建 Recipe 範本：{sample}")
    if not isinstance(config, dict):
        raise ToolError("INVALID_RECIPE", f"內建 Recipe 範本格式錯誤：{sample}")
    return {**config, "id": record_id, "builtIn": True}


def builtin_recipes():
    rows = []
    for builtin_id, _ in BUILTIN_RECIPES:
        try:
            rows.append(builtin_recipe(builtin_id))
        except ToolError:
            # A missing or broken sample drops that entry instead of failing the list.
            continue
    return rows


def list_recipes(data):
    return [*builtin_recipes(), *({**row, "builtIn": False} for row in config_records(data, "recipes"))]


def get_recipe(data, name):
    if name in BUILTIN_IDS:
        return builtin_recipe(name)
    # User files win over built-in display names so a same-named custom recipe
    # is never shadowed; built-ins stay reachable through their @builtin: IDs.
    path = named_file(data, "recipes", name)
    recipe = read_json(path)
    if recipe is None:
        for candidate in sorted(path.parent.glob("*.json")):
            record = read_json(candidate)
            if isinstance(record, dict) and str(record.get("name", "")).casefold() == name.casefold():
                recipe = record
                break
    if recipe is None:
        for builtin in builtin_recipes():
            if str(builtin.get("name", "")).casefold() == name.casefold():
                return builtin
        raise ToolError("RECIPE_NOT_FOUND", f"找不到 Recipe：{name}")
    if not isinstance(recipe, dict) or not isinstance(recipe.get("steps"), list):
        raise ToolError("INVALID_RECIPE", "Recipe 必須包含步驟清單。")
    return recipe


def validate(record):
    """Structural check for a saved or imported Recipe (no Workspace needed)."""
    if not isinstance(record, dict):
        raise ToolError("INVALID_RECIPE", "Recipe 必須是 JSON 物件。")
    steps = record.get("steps")
    if not isinstance(steps, list) or not steps or any(
            not isinstance(step, dict) or not isinstance(step.get("argv"), list) or not step["argv"]
            or any(not isinstance(arg, str) or "\0" in arg for arg in step["argv"]) or not step["argv"][0]
            for step in steps):
        raise ToolError("INVALID_RECIPE", "Recipe 的每個步驟都需要非空的 argv 陣列。")
    env = record.get("env", {})
    timeout = record.get("timeoutMin", 180)
    if (not isinstance(env, dict)
            or any(not key or "=" in key or "\0" in key or not isinstance(value, str) or "\0" in value
                   for key, value in env.items())
            or type(timeout) is not int or timeout < 1):
        raise ToolError("INVALID_RECIPE", "env 必須是「名稱 → 文字」的對應，timeoutMin 必須是正整數。")
    for field in ("paramset", "artifacts"):
        if record.get(field) is not None and not isinstance(record.get(field), str):
            raise ToolError("INVALID_RECIPE", f"{field} 必須是名稱。")
    return record


def normalize_tweaks(raw):
    """One-off argument edits for a single Build: {step index: (removed argv indexes, added args)}.

    Indexes count the Recipe's enabled steps from 0 and the step's own argv
    (argv[0], the executable, cannot be removed). Added args go after the
    parameter-table args. Nothing is saved back to the Recipe."""
    if raw in (None, [], {}):
        return {}
    if not isinstance(raw, list) or len(raw) > 32:
        raise ToolError("INVALID_TWEAKS", "tweaks 必須是陣列（最多 32 筆）。")
    result = {}
    for item in raw:
        if not isinstance(item, dict) or type(item.get("step")) is not int or item["step"] < 0:
            raise ToolError("INVALID_TWEAKS", "tweaks 每一筆都要有 step（從 0 起算的步驟序號）。")
        remove, add = item.get("remove", []), item.get("add", [])
        if (not isinstance(remove, list) or len(remove) > 64
                or any(type(index) is not int or index < 1 for index in remove)):
            raise ToolError("INVALID_TWEAKS", "remove 必須是參數位置（1 起算）的陣列。")
        if (not isinstance(add, list) or len(add) > 64
                or any(not isinstance(arg, str) or not arg or len(arg) > 1024 or "\0" in arg for arg in add)):
            raise ToolError("INVALID_TWEAKS", "add 必須是非空文字的陣列。")
        removed, added = result.get(item["step"], (set(), []))
        result[item["step"]] = (removed | set(remove), [*added, *add])
    return result


def prepare(workspace, recipe, preset=None, *, table=None, overrides=None, tweaks=None):
    root = Path(workspace["path"]).resolve()
    if not root.is_dir():
        raise ToolError("INVALID_WORKSPACE", f"Workspace 資料夾不存在：{root}")
    env = recipe.get("env", {})
    if not isinstance(env, dict) or any(
        not key or "=" in key or "\0" in key or not isinstance(value, str) or "\0" in value
        for key, value in env.items()
    ):
        raise ToolError("INVALID_RECIPE", "Recipe 的環境變數名稱必須有效，值必須是文字。")
    timeout = recipe.get("timeoutMin", 180)
    if type(timeout) is not int or timeout < 1:
        raise ToolError("INVALID_RECIPE", "timeoutMin 必須是正整數。")
    steps = []
    values = {}
    used_table = False
    tweaks = normalize_tweaks(tweaks)
    for index, step in enumerate(recipe["steps"], 1):
        if not isinstance(step, dict):
            raise ToolError("INVALID_RECIPE", f"第 {index} 個步驟格式錯誤。")
        if step.get("enabled") is False:
            continue
        argv = step.get("argv")
        if (not isinstance(argv, list) or not argv
                or any(not isinstance(arg, str) or "\0" in arg for arg in argv) or not argv[0]):
            raise ToolError("INVALID_RECIPE", f"第 {index} 個步驟必須提供非空的 argv 陣列。")
        removed, added = tweaks.pop(len(steps), (set(), []))
        if any(position >= len(argv) for position in removed):
            raise ToolError("INVALID_TWEAKS", f"第 {index} 個步驟沒有這個參數位置。")
        argv = [arg for position, arg in enumerate(argv) if position not in removed]
        if step.get("useParams") and table is not None:
            chosen = preset if preset is not None else step.get("preset")
            # An empty preset means the table's own defaults.
            args, values = paramsets.resolve(table, None if chosen == "" else chosen, overrides)
            argv = [*argv, *args]
            used_table = True
        elif step.get("useParams") and step.get("preset"):
            raise ToolError("PARAMSET_REQUIRED", "使用預設參數時必須選擇參數表。")
        argv = [*argv, *added]
        cwd = step.get("cwd", ".")
        if not isinstance(cwd, str):
            raise ToolError("INVALID_RECIPE", f"第 {index} 個步驟的工作資料夾（cwd）格式錯誤。")
        cwd = (root / cwd).resolve()
        if not cwd.is_relative_to(root) or not cwd.is_dir():
            raise ToolError("INVALID_RECIPE", f"第 {index} 個步驟的工作資料夾（cwd）必須是 Workspace 內已存在的資料夾。")
        if recipe.get("id") in BUILTIN_IDS:
            script = cwd / argv[0]
            if not script.is_file():
                raise ToolError("BUILTIN_SCRIPT_NOT_FOUND", "Clean + Build 需要 Workspace 根目錄有 builda.bat。")
            argv = [str(script), *argv[1:]]
        steps.append({
            "name": step.get("name") or f"Step {index}",
            "argv": argv,
            "batch": validate_batch(argv),
            "cwd": str(cwd),
            "continueOnFail": step.get("continueOnFail") is True,
        })
    if not steps:
        raise ToolError("INVALID_RECIPE", "這個 Recipe 沒有啟用的步驟。")
    if tweaks:
        raise ToolError("INVALID_TWEAKS", "tweaks 指到不存在的步驟。")
    if not used_table and (preset is not None or overrides):
        raise ToolError("PARAMSET_REQUIRED", "這個 Recipe 沒有使用參數表的啟用步驟。")
    return {"workspacePath": str(root), "steps": steps, "env": env, "timeoutSec": timeout * 60, "params": values}


def validate_batch(argv):
    if argv[0].endswith((" ", ".")):
        raise ToolError("INVALID_EXECUTABLE", "執行檔名稱不能以空白或句點結尾。")
    if Path(argv[0]).suffix.lower() not in (".bat", ".cmd"):
        return False
    if os.name != "nt":
        raise ToolError("WINDOWS_REQUIRED", "批次檔只能在 Windows 上執行。", 5)
    if any(re.search(r'["\r\n]', arg) for arg in argv):
        raise ToolError("UNSAFE_BATCH_ARGUMENT", "批次檔參數不能包含雙引號或換行。")
    return True


def launch_args(step, env):
    argv = step["argv"]
    if step["batch"]:
        # Expand each argument once inside cmd. An initial IF protects the first
        # argument's quotes, and delayed expansion must stay disabled for '!'.
        env = env.copy()
        command = ["cmd.exe", "/d", "/v:off", "/c", "if", "1==1"]
        for index, arg in enumerate(argv):
            key = f"DEVTOOLBOX_BUILD_ARG_{index}"
            env[key] = f'"{arg}"' if not arg or re.search(r'[\s&|<>()^,;=]', arg) else arg
            command.append(f"%{key}%")
        executable = Path(os.environ["SystemRoot"]) / "System32" / "cmd.exe"
        return command, str(executable), env

    # On Windows CreateProcess resolves the executable before changing cwd.
    cwd = Path(step["cwd"])
    name = Path(argv[0])
    if not name.suffix:
        name = name.with_name(name.name + ".exe")
    candidate = cwd / name
    if candidate.is_file() or Path(argv[0]).name != argv[0]:
        return argv, str(candidate), env
    # Search only for the requested native filename. PATHEXT could resolve an
    # unchecked batch file, and CreateProcess ignores PATH in the child env.
    for directory in env.get("PATH", "").split(os.pathsep):
        if directory:
            candidate = cwd / directory.strip('"') / name
            if candidate.is_file():
                return argv, str(candidate), env
    return argv, None, env
