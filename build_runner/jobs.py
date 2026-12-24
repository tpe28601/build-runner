"""Shared job registry, concurrency control, and Windows process lifecycle."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import ctypes
from ctypes import wintypes
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
from uuid import uuid4

from . import artifacts, checkout_guard, history, paramsets, recipes, submissions, workspaces
from .paths import ROOT, ToolError, file_lock, read_json, replace, write_json

ACTIVE = {"queued", "running"}
RESTARTABLE = ACTIVE | {"stopped", "failed"}
HISTORY_WAIT_SEC = 1   # antivirus or a sync tool can hold history.jsonl for a moment


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def lock(data):
    return file_lock(data / "jobs" / ".lock")


def git_lock_path(data):
    return data / "jobs" / ".git-write.lock"


def job_dir(data, job_id):
    if not re.fullmatch(r"[a-f0-9]{32}", job_id):
        raise ToolError("INVALID_JOB_ID", f"Job ID 格式錯誤：{job_id}")
    return data / "jobs" / job_id


def get_job(data, job_id):
    path = job_dir(data, job_id) / "status.json"
    row = read_json(path) or submissions.publishing(data).get(job_id) or read_json(path)   # published meanwhile
    if row is None:
        raise ToolError("JOB_NOT_FOUND", f"找不到 Job：{job_id}")
    return row


def refuse_unpublished(row):
    if row.get("publishing"):
        raise ToolError("JOB_BUSY", "這個 Job 剛送出，還在完成建立，請稍後再試。", 1)


def remove_job_dir(data, job_id):
    """Delete a finished job's whole folder. Caller holds the job lock."""
    folder = job_dir(data, job_id)
    if not folder.exists():
        return False
    if folder.is_symlink() or not folder.is_dir() or folder.resolve().parent != (data / "jobs").resolve():
        raise ToolError("INVALID_JOB_PATH", f"Refusing to remove unexpected folder for job {job_id}.")
    shutil.rmtree(folder)
    return True


def sweep_orphans(data, *, max_age_sec=24 * 3600):
    """Delete job folders with no history row that sat untouched for max_age_sec.

    Covers rows whose history append failed and leftovers from older deletion
    behaviour. Caller holds the job lock (or runs before the server starts).
    """
    known = {row.get("id") for row in history.list_history(data)}
    accepted = bool(submissions.unfinished(data))
    cutoff = time.time() - max_age_sec
    removed = []
    jobs_root = data / "jobs"
    for folder in sorted(jobs_root.iterdir()) if jobs_root.is_dir() else []:
        if not re.fullmatch(r"[a-f0-9]{32}", folder.name) or folder.is_symlink() or not folder.is_dir():
            continue
        try:
            row = read_json(folder / "status.json")
        except (ToolError, OSError, ValueError):
            row = None   # corrupt status file: still sweep the folder once it is old enough
        if isinstance(row, dict) and (row.get("state") in ACTIVE or row.get("historyPending")):
            continue
        if folder.name in known or accepted and (folder / "status.pending.json").exists():
            continue   # recorded, or part of an accepted submission that is still being completed
        try:
            newest = max((item.stat().st_mtime for item in folder.rglob("*") if item.is_file()), default=0)
            if newest > cutoff:
                continue
        except OSError:
            continue
        try:
            shutil.rmtree(folder)
            removed.append(folder.name)
        except OSError:
            pass
    return removed


def save(data, row):
    write_json(job_dir(data, row["id"]) / "status.json", row)


def list_jobs(data):
    rows = [read_json(path) for path in (data / "jobs").glob("*/status.json")]
    return sorted((row for row in rows if row is not None), key=lambda row: (row["queuedAt"], row["id"]))


def with_publishing(data, rows):
    """The jobs plus those of an accepted submission that could not be published yet."""
    here = {row["id"] for row in rows}
    more = [row for job_id, row in submissions.publishing(data).items() if row and job_id not in here]
    return sorted([*rows, *more], key=lambda row: (row["queuedAt"], row["id"]))


@contextmanager
def process_token(pid, wait_ms=0):
    """Keep the Windows process handle open while using its creation timestamp."""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    filetime = ctypes.POINTER(wintypes.FILETIME)
    kernel.GetProcessTimes.argtypes = (wintypes.HANDLE, filetime, filetime, filetime, filetime)
    kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    handle = kernel.OpenProcess(0x101000, False, pid)  # SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        if ctypes.get_last_error() != 87:  # ERROR_INVALID_PARAMETER: PID no longer exists
            raise ctypes.WinError(ctypes.get_last_error())
        yield None
        return
    try:
        created, exited, kernel_time, user_time = (wintypes.FILETIME() for _ in range(4))
        if not kernel.GetProcessTimes(handle, created, exited, kernel_time, user_time):
            raise ctypes.WinError(ctypes.get_last_error())
        waited = kernel.WaitForSingleObject(handle, wait_ms)
        if waited not in (0, 258):  # WAIT_OBJECT_0 or WAIT_TIMEOUT
            raise ctypes.WinError(ctypes.get_last_error())
        yield (created.dwHighDateTime << 32) | created.dwLowDateTime if waited == 258 else None
    finally:
        kernel.CloseHandle(handle)


def runner_matches(row, token):
    return token is not None and token == row.get("pidToken")


def recover_dead(data, rows):
    settle_results(data, rows)
    for row in rows:
        if row["state"] == "running":
            with process_token(row["pid"]) as token:
                if not runner_matches(row, token):
                    finish(data, row, "failed", 1, message="Runner exited before recording a result.")


def reconcile(data):
    rows = list_jobs(data)
    if any(row.get("historyPending") for row in rows):
        with lock(data):
            rows = list_jobs(data)
            settle_results(data, rows)
    for row in rows:
        if row["state"] == "running":
            with process_token(row["pid"]) as token:
                alive = runner_matches(row, token)
            if not alive:
                with lock(data):
                    dispatch(data)
                return list_jobs(data)
    waiting = any(row["state"] == "queued" for row in rows) and not any(row["state"] == "running" for row in rows)
    if waiting or submissions.unfinished(data):
        # Nobody is left to start these: the last dispatch failed or was interrupted.
        try:
            with lock(data):
                dispatch(data)
        except (OSError, ToolError):
            return rows   # busy or still failing: the next refresh tries again
        return list_jobs(data)
    return rows


def resume(data):
    """Continue the queue an earlier process left behind."""
    with lock(data):
        dispatch(data)


def settings(data):
    result = read_json(data / "settings.json", {})
    if not isinstance(result, dict):
        raise ToolError("INVALID_SETTINGS", "settings.json must contain an object.")
    return result


def limit(data):
    value = settings(data).get("maxConcurrentJobs", 2)
    if type(value) is not int or value < 0:
        raise ToolError("INVALID_CONCURRENCY", "maxConcurrentJobs must be a nonnegative integer.")
    return value


def set_limit(data, value):
    if type(value) is not int or value < 0:
        raise ToolError("INVALID_CONCURRENCY", "Concurrency must be a nonnegative integer.")
    with lock(data):
        values = settings(data)
        values["maxConcurrentJobs"] = value
        write_json(data / "settings.json", values)
        dispatch(data)
    return value


def auto_skip_prompts(data):
    """Whether runners should press Enter on known input prompts by themselves."""
    try:
        return bool(settings(data).get("autoSkipPrompts", True))
    except ToolError:
        return True


def request_enter(data, job_id):
    """Ask a running job's runner to send one Enter key to the build step."""
    (job_dir(data, job_id) / "enter.request").write_text(now(), encoding="utf-8")


def same_repo(first, second):
    """Whether two jobs use one Git repository. A submodule's Git folder lies inside its parent's."""
    folders = [row.get("gitCommonDir") for row in (first, second)]
    if not all(folders):
        return False
    one, two = (Path(workspaces.path_key(folder)) for folder in folders)
    return one == two or one in two.parents or two in one.parents


def repo_unknown(row):
    """Git did not answer which repository this is. Rows of earlier versions cannot tell that from "none"."""
    return not row.get("gitCommonDir") and row.get("gitUnknown", True)


def may_share_repo(first, second):
    known_none = any(not row.get("gitCommonDir") and not repo_unknown(row) for row in (first, second))
    return not known_none and (repo_unknown(first) or repo_unknown(second))


def waits_for(row, other):
    """Why these two jobs may not run at the same time, or None. The order does not matter."""
    if workspaces.path_key(row["workspacePath"]) == workspaces.path_key(other["workspacePath"]):
        return "QUEUE_SAME_WORKSPACE"
    # Switching rewrites the files a build in the same repository is reading.
    if row.get("checkoutTarget") or other.get("checkoutTarget"):
        if same_repo(row, other):
            return "QUEUE_SHARED_CHECKOUT"
        if may_share_repo(row, other):
            return "QUEUE_REPO_UNKNOWN"
    return None


CONFLICT_MESSAGES = {
    "QUEUE_SAME_WORKSPACE": "Same workspace; runs after the current jobs.",
    "QUEUE_SHARED_CHECKOUT": "One of the jobs switches the version of the shared Git repository; runs after the current jobs.",
    "QUEUE_REPO_UNKNOWN": "Git did not answer whether these jobs share a repository, and one switches versions; "
                          "runs after the current jobs.",
    "SHARED_GIT_DIR": "Workspaces share a Git repository.",
}


def check_conflicts(data, job, *, rows=None):
    """Warnings about active jobs the given job (a status row or preview) waits for or shares a repository with."""
    warnings = []
    for row in list_jobs(data) if rows is None else rows:
        if row["state"] not in ACTIVE:
            continue
        code = waits_for(job, row) or ("SHARED_GIT_DIR" if same_repo(job, row) else None)
        if code:
            warnings.append({"code": code, "message": CONFLICT_MESSAGES[code], "jobId": row["id"]})
    return warnings


def job_plan(workspace, recipe, recipe_name, preset, table, overrides, artifact_rules, checkout=None, state=None,
             tweaks=None):
    plan = recipes.prepare(workspace, recipe, preset, table=table, overrides=overrides, tweaks=tweaks)
    plan["artifactRules"] = artifact_rules
    if checkout:
        # The runner checks this target out (and refreshes submodules) right
        # before the first step, so queued jobs each build their own revision.
        plan["checkout"] = checkout
    path = str(plan["workspacePath"])
    git = state or workspaces.git_state(path, include_dirty=False, patient=True)
    preview = {
        "workspace": workspace["name"],
        "workspaceId": workspace["id"],
        "workspacePath": path,
        "recipe": recipe.get("name") or recipe_name,
        "artifactRule": artifact_rules["name"] if artifact_rules else None,
        "argvPreview": [step["argv"] for step in plan["steps"]],
        "stepNames": [step["name"] for step in plan["steps"]],
        "branch": git["branch"],
        "commit": git["commit"],
        "gitCommonDir": git["gitCommonDir"],
        "gitUnknown": repo_unknown(git),
        "checkoutTarget": (checkout or {}).get("target"),
        "params": plan["params"],
    }
    if workspace.get("shortPath"):
        plan["shortPath"] = preview["shortPath"] = workspace["shortPath"]
    return preview, plan


def checkout_risks(plans, *, preview):
    """Bind forced switches to what they would drop now. Returns (token, warnings, what would be dropped or None).

    The runner checks again right before switching, so this is the permission, not the protection.
    """
    warnings, changes = [], {}

    def look(item):
        row, plan = item
        path, spec = str(plan["workspacePath"]), plan.get("checkout")
        if not spec:
            return None, []
        found = checkout_guard.approval(path, spec, changes[path]) if spec.get("force") else None
        blocked = []
        if preview:
            resolved = workspaces.resolve_checkout(path, spec["target"])
            try:
                blocked = checkout_guard.files_in_the_way(path, resolved[1], spec) if resolved else []
            except ToolError:
                if spec.get("force"):
                    raise
        return found, blocked

    for _, plan in plans:
        path = str(plan["workspacePath"])
        if (plan.get("checkout") or {}).get("force") and path not in changes:
            changes[path] = checkout_guard.tracked_changes(path)
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(look, plans))
    told = set()
    for (row, plan), (found, blocked) in zip(plans, results):
        if found:
            plan["checkout"] = {**plan["checkout"], "approved": found}
            key = (row["workspaceId"], bool(found["changes"]) and "changes", str(found["resets"]))
            if (found["changes"] or found["resets"]) and key not in told:
                told.add(key)
                warnings.append({"code": "CHECKOUT_DISCARDS", "workspace": row["workspace"],
                                 "message": f"強制切換會丟掉 {checkout_guard.describe(found)}。",
                                 "files": sorted(found["changes"])[:50], "count": len(found["changes"]),
                                 "resets": found["resets"]})
        if blocked:
            warnings.append({"code": "CHECKOUT_UNTRACKED", "workspace": row["workspace"], "target": plan["checkout"]["target"],
                             "message": f"切換到「{plan['checkout']['target']}」會蓋掉只存在本機的檔案，這個 Job 會停在切換之前："
                                        f"{checkout_guard.names(blocked)}。",
                             "files": blocked[:50], "count": len(blocked)})
    drops = [found for found, _ in results if found and (found["changes"] or found["resets"])]
    dropped = {"changes": {name: mark for found in drops for name, mark in found["changes"].items()},
               "resets": next((found["resets"] for found in drops if found["resets"]), None)} if drops else None
    return checkout_guard.token([found for found, _ in results]), warnings, dropped


def confirm_required(found, token):
    return ToolError("CHECKOUT_CONFIRM_REQUIRED", f"強制切換會丟掉 {checkout_guard.describe(found)}。請確認後再繼續。", 4,
                     token=token, changes=sorted(found["changes"])[:50], count=len(found["changes"]), resets=found["resets"])


def start(data, workspace, recipe_name, preset=None, *, dry_run=False, request_id=None):
    rows, warnings = start_many(data, [workspace], recipe_name, preset, dry_run=dry_run, request_id=request_id)
    rows[0].pop("checkoutToken", None)
    return rows[0], warnings


def create_queued_job(data, preview, plan, *, pending=False, queued_at=None):
    row = {
        **preview,
        "id": uuid4().hex, "state": "queued", "step": None,
        "queuedAt": queued_at or now(), "startedAt": None, "endedAt": None, "exitCode": None,
        "pid": None, "argv": [],
    }
    folder = job_dir(data, row["id"])
    try:
        write_json(folder / "plan.json", plan)
        (folder / "build.log").touch()
        write_json(folder / ("status.pending.json" if pending else "status.json"), row)
    except Exception:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    return row


def start_many(data, workspace_rows, recipe_name, preset=None, *, dry_run=False, overrides=None,
               restrict_values=False, checkouts=None, artifact_rule=None, tweaks=None, artifact_dest=None,
               checkout_token=None, request_id=None):
    """Submit one job per workspace and target: all of them or none.

    Repeating a *request_id* returns the jobs it made the first time.
    """
    content = submissions.digest([[row["id"] for row in workspace_rows], recipe_name, preset, overrides or None,
                                  checkouts or None, artifact_rule, tweaks or None, artifact_dest])
    if request_id is not None:
        submissions.check_id(request_id)

    def replay():
        """The answer to a request that already took effect. Its inputs may have changed since."""
        found = submissions.find(data, request_id, content) if request_id is not None and not dry_run else None
        if not found:
            return None
        submissions.settle(data)
        staged = submissions.publishing(data)
        rows = [row for row in (read_json(job_dir(data, job_id) / "status.json") or staged.get(job_id) for job_id in found) if row]
        if not rows:
            raise ToolError("REQUEST_ID_CONFLICT", "這次送出的 Job 已經建立過，後來被刪除了。要再建置請重新送出。")
        warnings = [{"code": "REQUEST_REPLAYED", "message": "這次送出先前已經成立，沒有另外建立 Job。"}]
        if any(row.get("publishing") for row in rows):
            warnings.append({"code": "DISPATCH_DELAYED", "message": "Job 已建立，但暫時無法啟動，稍後會自動再試。"})
        return rows, warnings

    if request_id is not None and not dry_run:
        with lock(data):
            answer = replay()
        if answer:
            return answer
    recipe = recipes.get_recipe(data, recipe_name)
    uses_params = any(isinstance(step, dict) and step.get("enabled") is not False and step.get("useParams")
                      for step in recipe["steps"])
    table = paramsets.load(data, recipe["paramset"]) if uses_params and recipe.get("paramset") else None
    rule_name = recipe.get("artifacts") if artifact_rule is None else artifact_rule
    artifact_rules = artifacts.load(data, rule_name) if rule_name else None
    if artifact_dest is not None:
        # A one-off destination for this Build: every rule of the set writes there.
        if not isinstance(artifact_dest, str) or not artifact_dest.strip() or "\0" in artifact_dest:
            raise ToolError("INVALID_ARTIFACT_DEST", "產出物目的地必須是非空的路徑。")
        if artifact_rules:
            artifact_rules = {**artifact_rules,
                              "rules": [{**rule, "dest": artifact_dest.strip()} for rule in artifact_rules["rules"]]}
    if overrides is not None and not isinstance(overrides, dict):
        raise ToolError("INVALID_PARAMS", "參數（params）必須是物件。")
    if restrict_values and table and overrides:
        for param in table["params"]:
            value = overrides.get(param["key"])
            if (param["type"] == "value" and isinstance(value, str)
                    and (re.search(r'[&|<>^%!()"\r\n\x00]', value) or value.lstrip().startswith(("-", "/", "@")))):
                raise ToolError("INVALID_PARAM_VALUE", f"{param['flag']} 的自訂值包含不安全的字元。")
    # An ordered list of checkout targets (multi-target Build queue): one plan
    # per checkout × workspace, target order outer so each workspace receives
    # its jobs in the order the user picked them. git_state is identical for
    # every plan of one workspace, so query it once per workspace (a 30-target
    # batch would otherwise spawn ~90 git processes just for branch/commit).
    states = {row["id"]: workspaces.git_state(row["path"], include_dirty=False, patient=True) for row in workspace_rows}
    plans = [job_plan(row, recipe, recipe_name, preset, table, overrides, artifact_rules, checkout,
                      state=states[row["id"]], tweaks=tweaks)
             for checkout in (checkouts or [None]) for row in workspace_rows]
    for preview, _ in plans:
        # Keep this Build's one-off adjustments with the Job so the UI can say
        # what differed from the saved Recipe.
        if tweaks:
            preview["tweaks"] = tweaks
        if artifact_dest is not None and artifact_rules:
            preview["artifactDest"] = artifact_dest.strip()
    token, risks, dropped = checkout_risks(plans, preview=dry_run)
    if dropped and not dry_run and checkout_token != token:
        raise confirm_required(dropped, token)
    if not dry_run and os.name != "nt":
        raise ToolError("WINDOWS_REQUIRED", "只能在 Windows 上執行 Job。", 5)

    def validate(rows):
        if git_lock_path(data).exists():
            raise ToolError("JOB_BUSY", "Git 操作進行中，請等它完成後再試。", 1)
        warnings = []
        for preview, plan in plans:
            for warning in check_conflicts(data, preview, rows=rows):
                # A 30-target batch pairs every plan with every earlier job, so
                # the same (code, jobId) would repeat 30 times: report each pair
                # once to keep the preview readable.
                key = (warning["code"], warning.get("jobId"))
                if any((w["code"], w.get("jobId")) == key for w in warnings):
                    continue
                warnings.append(warning)
            rows.append({**preview, "state": "queued", "id": None})
        return warnings

    if dry_run:
        return [{**preview, "checkoutToken": token} for preview, _ in plans], [*risks, *validate(list_jobs(data))]

    with lock(data):
        answer = replay()   # the same request may have arrived twice at once
        if answer:
            return answer
        limit(data)
        submissions.settle(data)
        submissions.purge(data)
        active = list_jobs(data)
        recover_dead(data, active)
        warnings = validate(active)
        # list_jobs dispatches by (queuedAt, id); within one batch the ms clock
        # can tie and then the random id wins. Nudge each queuedAt up so the
        # multi-target queue keeps the exact order the user arranged.
        stamp = datetime.now(timezone.utc)
        rows, batch = [], request_id or uuid4().hex
        try:
            for preview, plan in plans:
                queued_at = stamp.isoformat(timespec="milliseconds")
                rows.append(create_queued_job(data, {**preview, "batchId": batch}, plan, pending=True, queued_at=queued_at))
                stamp = max(stamp + timedelta(milliseconds=1), datetime.now(timezone.utc))
            record = submissions.commit(data, batch, content, [row["id"] for row in rows])
        except Exception:
            for row in rows:
                shutil.rmtree(job_dir(data, row["id"]), ignore_errors=True)
            raise
        # The jobs exist from here on, so a problem below must not look like a failed submission.
        try:
            submissions.promote(data, record, patient=True)
            dispatch(data)
        except (OSError, ToolError) as exc:
            warnings.append({"code": "DISPATCH_DELAYED", "message": f"Job 已建立，但暫時無法啟動，稍後會自動再試：{exc}"})
        return [read_json(job_dir(data, row["id"]) / "status.json", row) for row in rows], warnings


def dispatch(data, *, breakaway=False):
    """Start queued jobs in order. Caller holds the job lock."""
    maximum = limit(data)
    submissions.settle(data)
    rows = list_jobs(data)
    recover_dead(data, rows)
    flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
    if breakaway:
        flags |= subprocess.CREATE_BREAKAWAY_FROM_JOB
    running = sum(row["state"] == "running" for row in rows)
    ahead = [row for row in rows if row["state"] == "running"]
    incomplete = submissions.publishing(data)   # a batch starts only when all its jobs are there
    for row in rows:
        if maximum and running >= maximum:
            break
        if row["state"] != "queued" or row["id"] in incomplete:
            continue
        if any(waits_for(row, other) for other in ahead):
            # A waiting job also holds back the later ones it conflicts with,
            # so a steady stream of builds cannot keep a switch waiting for ever.
            ahead.append(row)
            continue
        try:
            child = subprocess.Popen(
                [sys.executable, "-m", "build_runner.runner", row["id"], "--data-dir", str(data)],
                cwd=ROOT, shell=False, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=flags,
            )
        except OSError as exc:
            finish(data, row, "failed", 1, message=f"Runner launch failed: {exc}")
            continue
        try:
            with process_token(child.pid) as token:
                if token is None:
                    finish(data, row, "failed", 1, message="Runner exited during startup.")
                    continue
                row.update(state="running", pid=child.pid, pidToken=token, startedAt=now())
            save(data, row)
        except BaseException:
            child.kill()
            child.wait()
            raise
        running += 1
        ahead.append(row)


def recorded_result(data, job_id):
    """The history row of a job that already finished, or None. Raises OSError when history stays unreadable."""
    deadline = time.monotonic() + HISTORY_WAIT_SEC
    while True:
        try:
            return history.find(data, {job_id}).get(job_id)
        except OSError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.05)


def adopt_result(row, recorded):
    """Take over the result that history already holds."""
    restarted = row.get("restartedAs")
    row.clear()
    row.update({key: value for key, value in recorded.items()
                if key not in ("durationSec", "rootError", "logPath")})
    if restarted:
        row["restartedAs"] = restarted


def record_result(data, row, details):
    """Append the finished job to history, or keep the details for settle_results."""
    try:
        history.append(data, {**row, **details, "artifacts": row.get("artifacts", [])})
    except OSError as exc:
        row.update(historyError=str(exc), historyPending=details)
        return
    try:
        for pruned_id in history.prune(data, settings(data).get("historyRetention", {})):
            if pruned_id != row["id"]:
                try:
                    remove_job_dir(data, pruned_id)
                except (OSError, ToolError):
                    pass
    except (OSError, ToolError) as exc:
        row["historyError"] = str(exc)


def settle_results(data, rows):
    """Check jobs that finished while history was unavailable. Caller holds the job lock.

    History wins when it already has the job; otherwise the job is added now.
    """
    waiting = [row for row in rows if row.get("historyPending")]
    if not waiting:
        return
    try:
        recorded = history.find(data, {row["id"] for row in waiting})
    except OSError:
        return   # still unavailable: the queue goes on and the next pass tries again
    for row in waiting:
        if row["id"] in recorded:
            adopt_result(row, recorded[row["id"]])
        else:
            details = row.pop("historyPending")
            row.pop("historyError", None)
            record_result(data, row, details)
        save(data, row)


def finish(data, row, state, exit_code, *, message=None, report=None):
    """Finalize a job while holding the job lock."""
    unreadable = None
    try:
        recorded = recorded_result(data, row["id"])
    except OSError as exc:
        recorded, unreadable = None, str(exc)
    if recorded:
        # The result reached history but saving the status failed: finish that save.
        adopt_result(row, recorded)
        save(data, row)
        return row
    ended = now()
    start = row["startedAt"]
    elapsed = (datetime.fromisoformat(ended) - datetime.fromisoformat(start)).total_seconds() if start else 0
    row.update(state=state, endedAt=ended, exitCode=exit_code)
    if message:
        row["message"] = message
    details = {"durationSec": elapsed, "rootError": report["rootError"] if report else None,
               "logPath": str(job_dir(data, row["id"]) / "build.log")}
    if unreadable:
        # History may already hold this job, so do not add a second row yet.
        row.update(historyError=unreadable, historyPending=details)
    else:
        record_result(data, row, details)
    save(data, row)
    return row


def kill_tree(pid):
    run = subprocess.run(
        ["taskkill.exe", "/PID", str(pid), "/T", "/F"], shell=False,
        stdin=subprocess.DEVNULL, capture_output=True, timeout=10,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    with process_token(pid, wait_ms=3000) as token:
        if token is not None:
            raise ToolError("STOP_FAILED", f"行程 {pid} 在 taskkill 後仍未結束。", 1,
                            taskkillExitCode=run.returncode)


def stop_active_job(data, row):
    """Stop and finalize an active job. Caller holds the job lock."""
    if row["state"] == "running":
        with process_token(row["pid"]) as token:
            if not runner_matches(row, token):
                return finish(data, row, "failed", 1, message="Runner exited before recording a result.")
            kill_tree(row["pid"])
    return finish(data, row, "stopped", 4)


def stop(data, job_id):
    with lock(data):
        row = get_job(data, job_id)
        if row["state"] not in ACTIVE:
            return row
        refuse_unpublished(row)
        result = stop_active_job(data, row)
        dispatch(data)
        return result


def restart_checkout(data, row, checkout_token):
    """The checkout of a repeated job, with a new approval: the old one covered the files of that time."""
    spec = (read_json(job_dir(data, row["id"]) / "plan.json", {}) or {}).get("checkout")
    if not spec or row.get("restartedAs"):
        return spec
    path = row["workspacePath"]
    resolved = workspaces.resolve_checkout(path, spec["target"])
    if resolved:
        checkout_guard.protect(path, resolved[1], spec)
    if not spec.get("force"):
        return spec
    found = checkout_guard.approval(path, spec)
    token = checkout_guard.token([found])
    if (found["changes"] or found["resets"]) and checkout_token != token:
        raise confirm_required(found, token)
    return {**spec, "approved": found}


def restart(data, job_id, *, checkout_token=None):
    """Re-run the saved plan as a new job; returns (replacement row, warnings).

    Raises CHECKOUT_CONFIRM_REQUIRED, with the original job untouched, when a forced
    switch would drop local work that *checkout_token* does not cover.
    """
    snapshot = get_job(data, job_id)
    refuse_unpublished(snapshot)
    # Read the checkout without blocking other jobs while Git answers.
    git = (workspaces.git_state(snapshot["workspacePath"], include_dirty=False, patient=True)
           if snapshot["state"] in RESTARTABLE else None)
    checkout = restart_checkout(data, snapshot, checkout_token)
    with lock(data):
        original = get_job(data, job_id)
        replacement_id = original.get("restartedAs")
        if replacement_id:
            folder = job_dir(data, replacement_id)
            if (folder / "status.json").is_file():
                return get_job(data, replacement_id), []
            if not (folder / "status.pending.json").is_file():
                replacement_id = None
        if not replacement_id and original["state"] not in RESTARTABLE:
            raise ToolError("JOB_NOT_ACTIVE", "只能重新建置執行中、排隊中、已停止或失敗的 Job。")

        if git_lock_path(data).exists():
            raise ToolError("JOB_BUSY", "Git 操作進行中，請等它完成後再試。", 1)
        limit(data)
        peers = [row for row in list_jobs(data) if row["id"] != job_id]
        recover_dead(data, peers)
        if not replacement_id and git is None:
            # Rare race: the state turned restartable while the lock was held.
            # Re-reading git inside the lock is the trade for keeping the
            # common path lock-free.
            git = workspaces.git_state(original["workspacePath"], include_dirty=False)
        repo = {key: source.get(key) for source in [git or original] for key in ("gitCommonDir", "gitUnknown") if key in source}
        # A restart re-runs the saved plan, checkout target included; the
        # dispatch serialiser must see the replacement as a checkout job.
        plan = read_json(job_dir(data, replacement_id or job_id) / "plan.json")
        warnings = check_conflicts(data, {**original, **repo}, rows=peers)

        if not replacement_id:
            if not isinstance(plan, dict) or not plan.get("steps"):
                raise ToolError("JOB_PLAN_NOT_FOUND", "找不到原 Job 的執行計畫。")
            if any(not Path(step["cwd"]).is_dir() for step in plan["steps"]):
                raise ToolError("INVALID_WORKSPACE", "原 Job 的工作資料夾已不存在。")
            preview = {key: original.get(key) for key in (
                "workspace", "workspaceId", "workspacePath", "recipe", "argvPreview",
                "stepNames", "params", "checkoutTarget", "tweaks", "artifactDest",
            )}
            if plan.get("shortPath"):
                preview["shortPath"] = plan["shortPath"]
            preview.update(branch=git["branch"], commit=git["commit"], **repo,
                           restartedFrom=job_id)
            if checkout:
                plan["checkout"] = checkout
            replacement = create_queued_job(data, preview, plan, pending=True)
            replacement_id = replacement["id"]
            original["restartedAs"] = replacement_id
            save(data, original)

        # Keep the replacement out of the dispatcher until the original is stopped.
        # Retain the staged job ID so a failed publication can be retried.
        pending = job_dir(data, replacement_id) / "status.pending.json"
        if not pending.is_file():
            raise ToolError("JOB_NOT_FOUND", "找不到重來後的 Job。")
        if original["state"] in ACTIVE:
            stop_active_job(data, original)
        replace(pending, pending.with_name("status.json"))
        dispatch(data)
        return get_job(data, replacement_id), warnings


def wait(data, job_id):
    next_dispatch = time.monotonic()
    while True:
        row = get_job(data, job_id)
        if row["state"] not in ACTIVE:
            return row
        if row["state"] == "queued":
            alive = False
        else:
            with process_token(row["pid"]) as token:
                alive = runner_matches(row, token)
        if not alive and time.monotonic() >= next_dispatch:
            with lock(data):
                dispatch(data)
            next_dispatch = time.monotonic() + 1
        time.sleep(0.2)
