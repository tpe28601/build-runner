"use strict";

const $ = (id) => document.getElementById(id);
const nav = [...document.querySelectorAll(".nav a")];
const filters = [...document.querySelectorAll("[data-kind]")];
// 6 visible tabs; 歷史管理 lives under 紀錄 and 排程 under 流程 (own hash, parent tab lit).
const pages = ["overview", "build", "log", "history", "workspaces", "recipes", "schedules", "settings"];
const navParent = { history: "log", schedules: "recipes" };
const LOG_POLL_MS = 100;    // live log refresh while a running Job is on screen
const activeStates = new Set(["queued", "running"]);
const TAIL_LINES = 20000;   // lines loaded when a log is opened
const states = { queued: "排隊中", running: "執行中", success: "成功", failed: "失敗", stopped: "已停止", unknown: "未判定" };
const tones = { queued: "warn", running: "accent", success: "ok", failed: "danger", stopped: "dry" };
// 與後端 build_runner/prompts.py 相同的提示偵測（账号/密码/passphrase 等待輸入）
const PROMPT_PATTERN = /\benter (?:your username|password for|passphrase for)\b/i;
const selected = new Set();
const buildBranchRefs = new Map();
const pendingJobActions = new Set();
let page;
let navigation = 0;
let workspaces = [];
let jobs = [];
let jobsKey = "";
let worktreeRepo = "";
let log = newLog("");

function newLog(id) {
  return { id, offset: 0, index: -1, total: 0, kind: "", matches: [], word: "",
    target: 0, searchVersion: 0, jumpVersion: 0, lastScan: 0, dirty: true, final: false,
    reading: false, scanning: false, searching: 0, booting: true, promptSeen: false, tail: "", triageKey: "" };
}

// ui-kit 4.0 dialogs (tb-kit.js) instead of the browser's native confirm/prompt.
function ask(message, danger = /刪除|移除|丟棄|強制|停止|清理|覆寫|覆蓋/.test(message)) {
  return window.tbConfirm ? tbConfirm({ message, danger }) : Promise.resolve(window.confirm(message));
}

function askText(label, value = "") {
  return window.tbPrompt ? tbPrompt({ title: label, label, value }) : Promise.resolve(window.prompt(label, value));
}

function element(tag, classes, text) {
  const node = document.createElement(tag);
  if (classes) node.className = classes;
  if (text !== undefined) node.textContent = text;
  return node;
}

function icon(name) {
  const node = element("i");
  node.dataset.tbIcon = name;
  return node;
}

function button(text, action, classes = "tb-btn") {
  const node = element("button", classes, text);
  node.type = "button";
  listen(node, "click", action);
  return node;
}

function listen(node, event, action) {
  let pending = false;
  node.addEventListener(event, async (e) => {
    if (event === "submit") e.preventDefault();
    if (pending) return;
    pending = true;
    try {
      await action(e);
    } catch (error) {
      announce(error.message, true);
    } finally {
      pending = false;
    }
  });
}

// ---------- 資料夾挑選（ui-kit tb-dirpicker 共用元件） ----------
// relative：結果寫回相對路徑，瀏覽範圍由後端錨定。anchor＝"repo" 時錨到 Git
// 工作樹頂層（產出物規則「資料來源＝Repo 根」），否則錨 Workspace 根。
function openFolderPicker(input, relative = false, anchor = null) {
  let wsId = null, wsRoot = null;
  const wsRoots = {};   // 正規化 Workspace 根路径 -> {id, root}
  async function fetchDir(path, opts) {
    const body = { path: path || "" };
    if (relative) {
      body.relative = true;
      if (anchor === "repo") body.anchor = "repo";
      const key = (path || "").replace(/[\\/]+$/, "").toLowerCase();
      if (!wsId && wsRoots[key]) { wsId = wsRoots[key].id; wsRoot = wsRoots[key]; }
      if (wsId) body.workspaceId = wsId;
    }
    if (opts && opts.scan) { body.scan = true; body.depth = opts.depth || 2; body.limit = opts.limit || 50; }
    const { result } = await api("/browse", "POST", body);
    if (relative && !wsId && result.items) {
      // Workspace 清單：轉成可瀏覽的絕對路徑項目，並記住各自所屬 Workspace
      result.items = result.items.map((item) => {
        if (!item.workspaceId || !item.rootPath) return item;
        const key = item.rootPath.replace(/[\\/]+$/, "").toLowerCase();
        wsRoots[key] = { id: item.workspaceId, root: item.rootPath };
        return { name: item.name, path: item.rootPath, hasGit: false };
      });
    }
    // 後端回報實際瀏覽根（anchor=repo 時為 repo 根）：選取後轉相對路徑要以它為準
    if (relative && wsRoot && result.rootPath) wsRoot.root = result.rootPath;
    return result;
  }
  const raw = input.value.trim().split("{", 1)[0];
  const absolute = /^(?:[a-z]:[\\/]|\/)/i.test(raw);
  return TbDirPicker.open({
    title: relative ? (anchor === "repo" ? "選擇 Repo 根資料夾（Build 產出所在）" : "選擇 Workspace 資料夾") : "選擇資料夾",
    start: !relative && absolute ? raw : "",
    fetchDir,
  }).then((picked) => {
    if (!picked) return;
    // 前綴比對要含路徑分隔邊界：錨點 E:\repo 不可讓 E:\repo2\... 也算境內（repo 錨點下
    // 同字首兄弟資料夾常見）；選到錨點本身則寫回 "."。
    const rootNorm = wsRoot ? wsRoot.root.replace(/[\\/]+$/, "") : "";
    const pickedLc = picked.toLowerCase();
    const rootLc = rootNorm.toLowerCase();
    if (relative && wsRoot && (pickedLc === rootLc || pickedLc.startsWith(rootLc + "\\") || pickedLc.startsWith(rootLc + "/"))) {
      const rel = picked.slice(rootNorm.length).replace(/^[\\/]+/, "");
      input.value = rel ? rel.split(/[\\/]+/).join("/") : ".";
    } else {
      input.value = picked;
    }
    input.dispatchEvent(new Event("input", { bubbles: true }));
    input.focus();
  });
}

for (const trigger of document.querySelectorAll("[data-folder-target]")) {
  listen(trigger, "click", () => openFolderPicker($(trigger.dataset.folderTarget)));
}

async function api(path, method = "GET", body = {}) {
  const options = method === "GET" ? {} : {
    method, headers: { "Content-Type": "application/json", "X-Toolbox-Request": "1" }, body: JSON.stringify(body),
  };
  const response = await fetch("/api" + path, options);
  const data = await response.json();
  if (!response.ok) {
    const error = new Error(data.error?.message || "請求失敗");
    error.status = response.status;
    error.code = data.error?.code;
    error.detail = data.error?.detail;
    throw error;
  }
  return data;
}

let toastTimer;

function announce(text, error = false, pending = false) {
  const toast = $("toast");
  clearTimeout(toastTimer);
  toast.classList.toggle("tb-toast--ok", !error && !pending);
  toast.classList.toggle("tb-toast--danger", error);
  toast.textContent = text;
  toast.hidden = !text;
  if (text && !pending) {
    toastTimer = setTimeout(() => {
      toast.hidden = true;
      toast.textContent = "";
    }, error ? 6000 : 3200);
  }
}

function promptAtTail(text) {
  // 與後端 prompts.py 相同的規則：向後跳過空行與本工具自加的 [Build Runner]
  // 記號行（記號可能蓋在最新提示之上），比對步骤真正的最後一行。
  const lines = (text || "").slice(-4096).split("\n");
  for (let i = lines.length - 1; i >= 0; --i) {
    const line = lines[i].trim();
    if (!line || line.startsWith("[Build Runner]")) continue;
    return PROMPT_PATTERN.test(line);
  }
  return false;
}

function badge(state) {
  return element("span", "tb-badge" + (tones[state] ? " tb-badge--" + tones[state] : ""), states[state] || "尚無紀錄");
}

function empty(text) {
  return element("div", "tb-empty", text);
}

function timeLabel(value) {
  return value ? new Date(value).toLocaleString("zh-TW", { hour12: false }) : "—";
}

function artifactSummary(row) {
  const files = row.artifacts || [];
  const errors = row.artifactErrors || [];
  const notes = row.artifactWarnings || [];
  if (!files.length && !errors.length && !notes.length) return null;
  const detail = element("details", "artifact-summary");
  detail.append(element("summary", "", "產出物 " + files.length + " 個" + (errors.length ? " · 失敗 " + errors.length + " 筆" : "") +
    (notes.length ? " · 請看說明" : "")));
  const list = element("ul", "artifact-results");
  for (const file of files) list.append(element("li", "tb-mono", file));
  for (const error of errors) list.append(element("li", "preview-warning", error.message));
  for (const note of notes) list.append(element("li", "tb-muted", note));
  detail.append(list);
  return detail;
}

function artifactLocation(row) {
  if (row?.state !== "success") return null;
  const folders = new Map();
  for (const [index, file] of (row.artifacts || []).entries()) {
    const end = Math.max(file.lastIndexOf("/"), file.lastIndexOf("\\"));
    if (end < 0) continue;
    const folder = file.slice(0, end + 1);
    const key = folder.replaceAll("\\", "/").toLowerCase();
    if (!folders.has(key)) folders.set(key, { folder, index });
  }
  if (!folders.size) return null;
  const select = element("select", "tb-select");
  select.setAttribute("aria-label", "產出物資料夾");
  for (const { folder, index } of folders.values()) select.add(new Option(folder, index));
  const control = element("div", "row artifact-location");
  if (folders.size > 1) control.append(select);
  control.append(button("開啟產出物位置", () =>
    api("/jobs/" + row.id + "/open", "POST", { index: Number(select.value) })));
  return control;
}

function duration(seconds) {
  const elapsed = Math.max(0, Math.floor(seconds));
  return elapsed >= 60 ? Math.floor(elapsed / 60) + " 分 " + elapsed % 60 + " 秒" : elapsed + " 秒";
}

function updateElapsed() {
  document.querySelectorAll("[data-start]").forEach((node) => {
    node.textContent = duration((Date.now() - Date.parse(node.dataset.start)) / 1000);
  });
}

function openLog(id) {
  chooseLog(id);
  if (page !== "log") location.hash = "log";
  else pollLog().catch((error) => announce(error.message, true));
}

function canRestartJob(row) {
  if (!row) return false;
  return activeStates.has(row.state) ||
    ((row.state === "stopped" || row.state === "failed") && !jobs.some((job) => job.id === row.restartedAs));
}

function updateLogJobControls() {
  const job = jobs.find((row) => row.id === log.id);
  const active = job && activeStates.has(job.state);
  const pending = job && pendingJobActions.has(job.id);
  const stop = $("log-stop-job");
  const stopLabel = job?.state === "queued" ? "取消排隊" : "停止建置";
  stop.title = stopLabel;
  stop.setAttribute("aria-label", stopLabel);
  stop.hidden = !active;
  $("log-restart-job").hidden = !canRestartJob(job);
  stop.disabled = $("log-restart-job").disabled = !!pending;
  const location = $("log-artifact-location");
  const jobId = job?.state === "success" ? job.id : "";
  if (location.dataset.jobId !== jobId) {
    const control = artifactLocation(job);
    location.replaceChildren();
    if (control) location.append(control);
    location.hidden = !control;
    location.dataset.jobId = jobId;
  }
}

// A forced switch drops local edits, so repeating such a Job asks again with the
// files as they are now. The original Job keeps running until that is agreed.
async function sendJobAction(row, action) {
  let checkoutToken;
  for (;;) {
    try {
      return await api("/jobs/" + row.id + "/" + action, "POST", { confirm: true, checkoutToken });
    } catch (error) {
      if (error.code !== "CHECKOUT_CONFIRM_REQUIRED" || !error.detail?.token) throw error;
      const { changes, count, resets, token } = error.detail;
      const more = count > changes.length ? "\n…等 " + count + " 個" : "";
      if (!await ask("這個 Job 會強制切換版本，以下內容會被丟棄：\n" +
          (count ? "\n未提交的修改：\n" + changes.join("\n") + more + "\n" : "") +
          (resets ? "\n本機分支「" + resets.branch + "」還沒推送的 commit\n" : "") +
          "\n要丟棄並重新建置嗎？", true)) return null;
      checkoutToken = token;
    }
  }
}

function dirtyNote(row) {
  return row.dirty === true ? "含未提交的修改" : row.dirty === null && row.commit ? "無法確認有沒有未提交的修改" : "";
}

async function controlJob(row, action) {
  const restarting = action === "restart";
  if (!row || pendingJobActions.has(row.id)) return;
  const active = activeStates.has(row.state);
  if (restarting ? !canRestartJob(row) : !active) return;
  const label = row.state === "queued" ? "取消排隊" : "停止建置";
  const prompt = restarting
    ? (active ? "結束目前的 Job，並從第一步重新建置「" : "從第一步重新建置「") + row.workspace + "」？"
    : label + "「" + row.workspace + "」？";
  if (!await ask(prompt)) return;
  pendingJobActions.add(row.id);
  updateLogJobControls();
  try {
    const response = await sendJobAction(row, action);
    if (!response) return;
    const { result, warnings } = response;
    await syncJobs();
    if (restarting) {
      openLog(result.id);
      const codes = new Set((warnings || []).map((warning) => warning.code));
      const note = codes.has("SHARED_GIT_DIR") ? "（警告：有 Workspaces 共用同一 Git repo。）"
        : codes.has("QUEUE_SAME_WORKSPACE") ? "（同一資料夾已有 Job，新的會排在後面依序執行。）"
        : codes.has("QUEUE_REPO_UNKNOWN") ? "（Git 沒有回應，無法確認是不是同一個 repo，會等要切換版本的 Job 結束再執行。）"
        : codes.has("QUEUE_SHARED_CHECKOUT") ? "（同一個 Git repo 有 Job 要切換版本，會等它結束再執行。）" : "";
      announce("已建立重新建置的 Job。" + note);
    } else {
      announce(result.state === "stopped" ? "已停止 Job。" : "Job 已結束。");
    }
  } finally {
    pendingJobActions.delete(row.id);
    updateLogJobControls();
  }
}

function jobActionButton(row, action, label, iconName, danger = false) {
  const classes = danger ? "tb-btn tb-btn--icon tb-btn--danger" : "tb-btn tb-btn--icon";
  const control = button("", () => controlJob(row, action), classes);
  control.title = label;
  control.setAttribute("aria-label", label);
  control.innerHTML = TbIcons.svg(iconName);
  return control;
}

// ---------- 實際指令（總覽、紀錄共用） ----------
// Job rows carry argvPreview (every planned step, after this Build's tweaks)
// and argv (the steps that have started); the current step is the last started.
function quoteArg(arg) {
  return /^[^\s"]+$/.test(arg) ? arg : '"' + String(arg).replaceAll('"', '\\"') + '"';
}

function commandLine(argv) {
  return (argv || []).map(quoteArg).join(" ");
}

function jobCommands(row) {
  const planned = row.argvPreview?.length ? row.argvPreview : row.argv || [];
  return planned.map((argv, index) => ({ name: row.stepNames?.[index] || "步驟 " + (index + 1), line: commandLine(argv) }));
}

function currentStepIndex(row) {
  return row.state === "running" && row.argv?.length ? row.argv.length - 1 : -1;
}

function commandBlock(row, { copy = true } = {}) {
  const steps = jobCommands(row);
  const box = element("div", "br-cmds");
  if (!steps.length) {
    box.append(element("span", "tb-small tb-muted", "還沒有指令紀錄。"));
    return box;
  }
  const current = currentStepIndex(row);
  steps.forEach((step, index) => {
    const line = element("div", "br-cmds__row" + (index === current ? " is-cur" : ""));
    line.title = step.name;
    line.append(element("span", "br-cmds__n", index + 1), element("code", "", step.line));
    box.append(line);
  });
  if (copy) {
    const copyButton = button("", async () => {
      await navigator.clipboard.writeText(steps.map((step) => step.line).join("\n"));
      announce("已複製指令。");
    }, "tb-btn tb-btn--ghost tb-btn--icon tb-btn--sm br-cmds__copy");
    copyButton.title = "複製指令";
    copyButton.setAttribute("aria-label", "複製指令");
    copyButton.innerHTML = TbIcons.svg("copy", { size: 14 });
    box.append(copyButton);
  }
  return box;
}

function tweakSummary(row) {
  const parts = [];
  const removed = (row.tweaks || []).reduce((sum, item) => sum + (item.remove?.length || 0), 0);
  const added = (row.tweaks || []).reduce((sum, item) => sum + (item.add?.length || 0), 0);
  if (removed) parts.push("拿掉 " + removed + " 個參數");
  if (added) parts.push("加了 " + added + " 個參數");
  if (row.artifactDest) parts.push("產出物到 " + row.artifactDest);
  return parts.length ? "這次調整：" + parts.join("、") : "";
}

function jobCard(row) {
  const card = element("article", "tb-card tb-card--hover stack br-jobcard");
  const head = element("div", "row");
  head.append(badge(row.state), element("h2", "job-title", row.workspace));
  const details = element("p", "tb-muted tb-small",
    [row.recipe, row.checkoutTarget && ("目標 " + row.checkoutTarget), row.branch, row.commit, dirtyNote(row)].filter(Boolean).join(" · "));
  const step = element("p", "tb-small", row.step ? "步驟 · " + row.step : "等待排程");
  const foot = element("div", "row");
  const elapsed = element("span", "tb-muted tb-small");
  if (row.state === "running" && row.startedAt) elapsed.dataset.start = row.startedAt;
  else if (row.endedAt) {
    const seconds = row.durationSec ?? (row.startedAt ? (Date.parse(row.endedAt) - Date.parse(row.startedAt)) / 1000 : 0);
    elapsed.textContent = timeLabel(row.endedAt) + " · " + duration(seconds);
  }
  foot.append(button("查看 Log", () => openLog(row.id)));
  if (activeStates.has(row.state)) {
    const label = row.state === "queued" ? "取消排隊" : "停止建置";
    foot.append(jobActionButton(row, "stop", label, "square", true));
  }
  if (canRestartJob(row)) foot.append(jobActionButton(row, "restart", "重新建置", "refresh-cw"));
  foot.append(elapsed);
  card.append(head, details, commandBlock(row));
  const tweak = tweakSummary(row);
  if (tweak) card.append(element("p", "tb-small br-tweaknote", tweak));
  if (row.step || activeStates.has(row.state)) card.append(step);
  if (row.message) card.append(element("p", "tb-small tb-muted", row.message));
  if (row.historyError) card.append(element("p", "preview-warning", "歷史紀錄寫入失敗。"));
  const outputs = artifactSummary(row);
  if (outputs) card.append(outputs);
  const location = artifactLocation(row);
  if (location) card.append(location);
  card.append(foot);
  return card;
}

function isToday(value) {
  return value && new Date(value).toDateString() === new Date().toDateString();
}

function jobSeconds(row) {
  return row.durationSec ?? (row.startedAt && row.endedAt ? (Date.parse(row.endedAt) - Date.parse(row.startedAt)) / 1000 : 0);
}

function renderRunPill() {
  const running = jobs.filter((row) => row.state === "running").length;
  const queued = jobs.filter((row) => row.state === "queued").length;
  $("run-pill").hidden = !running && !queued;
  $("run-pill-text").textContent = running + " 個執行中" + (queued ? " · " + queued + " 排隊" : "");
}

function recentTable(rows) {
  const wrap = element("div", "tb-card br-pad0");
  const scroll = element("div", "tb-table-wrap");
  const table = element("table", "tb-table br-recent");
  const header = table.createTHead().insertRow();
  for (const title of ["Workspace", "實際指令", "結果", "耗時", "結束", ""]) {
    const cell = element("th", "", title);
    cell.scope = "col";
    header.append(cell);
  }
  const body = table.createTBody();
  for (const row of rows) {
    const record = body.insertRow();
    record.tabIndex = 0;
    record.title = "查看 Log";
    record.addEventListener("click", (event) => { if (!event.target.closest("button, a")) openLog(row.id); });
    record.addEventListener("keydown", (event) => { if (event.key === "Enter") openLog(row.id); });
    record.insertCell().append(element("b", "", row.workspace));
    const command = record.insertCell();
    command.className = "br-cmdcell";
    command.append(element("span", "tb-small tb-muted", row.recipe + (tweakSummary(row) ? " · 有調整" : "")),
                   element("code", "", jobCommands(row).map((step) => step.line).join("  →  ") || "—"));
    command.lastChild.title = jobCommands(row).map((step) => step.line).join("\n");
    record.insertCell().append(badge(row.state));
    record.insertCell().textContent = duration(jobSeconds(row));
    record.insertCell().textContent = timeLabel(row.endedAt);
    const note = record.insertCell();
    const files = row.artifacts?.length || 0;
    if (row.state === "success" && files) note.append(element("span", "br-art", files + " 個產出物"));
    else if (row.rootError?.text) note.append(element("span", "br-err", row.rootError.text));
    else if (row.message) note.append(element("span", "tb-small tb-muted", row.message));
  }
  scroll.append(table);
  wrap.append(scroll);
  return wrap;
}

function renderOverview() {
  const active = jobs.filter((row) => activeStates.has(row.state));
  const running = active.filter((row) => row.state === "running");
  const queued = active.filter((row) => row.state === "queued");
  $("running-count").textContent = running.length;
  $("queued-count").textContent = queued.length;
  $("running-sub").textContent = running.map((row) => row.workspace).join("、");
  $("queued-sub").textContent = queued.map((row) => row.workspace + " · " + row.recipe).join("、");
  const today = jobs.filter((row) => isToday(row.endedAt));
  const ok = today.filter((row) => row.state === "success");
  const failed = today.filter((row) => row.state === "failed");
  $("today-ok").textContent = ok.length;
  $("today-ok-sub").textContent = ok.length ? "平均 " + duration(ok.reduce((sum, row) => sum + jobSeconds(row), 0) / ok.length) : "";
  $("today-fail").textContent = failed.length;
  $("today-fail-card").classList.toggle("tb-metric--warn", failed.length > 0);
  $("today-fail-sub").textContent = failed[0] ? failed[0].workspace + (failed[0].rootError?.text ? " · " + failed[0].rootError.text : "") : "";
  $("overview-sub").textContent = active.length
    ? running.length + " 個 Job 執行中" + (queued.length ? "，" + queued.length + " 個排隊。" : "。")
    : "目前沒有執行中的 Job。";
  $("active-jobs").replaceChildren(...(active.length ? active.map((row) => jobCard(row)) : [empty("目前沒有執行中或排隊的 Job。")]));
  const recent = jobs.filter((row) => !activeStates.has(row.state)).slice(0, 8);
  $("recent-jobs").replaceChildren(recent.length ? recentTable(recent) : empty("尚未有建置結果。"));
  updateElapsed();
}

function syncLogPicker() {
  if (log.id && !jobs.some((row) => row.id === log.id)) chooseLog("");   // deleted job
  const options = [new Option("選擇 Job", "")];
  for (const row of jobs) options.push(new Option(row.workspace + " · " + row.recipe + " · " + states[row.state], row.id));
  $("log-job").replaceChildren(...options);
  $("log-job").value = log.id;
  if (!log.id && jobs.length) {
    // Open the newest running Job, else the newest one, so 紀錄 is never blank.
    const pick = jobs.find((row) => row.state === "running") || jobs[0];   // /api/jobs is newest first
    chooseLog(pick.id);
  }
  updateLogJobControls();
  renderJobList();
  renderJobHead();
}

// ---------- 紀錄：左側 Job 清單 ----------
let jobChip = "";

function jobMatches(row) {
  if (jobChip === "active" && !activeStates.has(row.state)) return false;
  if (jobChip && jobChip !== "active" && row.state !== jobChip) return false;
  const query = $("job-search").value.trim().toLowerCase();
  if (!query) return true;
  const text = [row.workspace, row.recipe, row.branch, row.commit, ...jobCommands(row).map((step) => step.line)].join(" ");
  return text.toLowerCase().includes(query);
}

function dayLabel(value) {
  if (!value) return "排隊中";
  const day = new Date(value);
  const today = new Date();
  const yesterday = new Date(today.getFullYear(), today.getMonth(), today.getDate() - 1);
  if (day.toDateString() === today.toDateString()) return "今天";
  if (day.toDateString() === yesterday.toDateString()) return "昨天";
  return day.toLocaleDateString("zh-TW");
}

// Groups for the 紀錄 list: [label, rows]. Rows come in queue order, where a finished Job can sit between
// two active ones; put the active Jobs first and sort the rest by end time so no group shows up twice.
function groupJobs(rows) {
  const ended = (row) => Date.parse(row.endedAt || row.queuedAt);
  const sorted = [
    ...rows.filter((row) => activeStates.has(row.state)),
    ...rows.filter((row) => !activeStates.has(row.state)).sort((a, b) => ended(b) - ended(a)),
  ];
  const groups = [];
  for (const row of sorted) {
    const label = activeStates.has(row.state) ? "執行與排隊" : dayLabel(row.endedAt || row.queuedAt);
    if (label !== groups.at(-1)?.[0]) groups.push([label, []]);
    groups.at(-1)[1].push(row);
  }
  return groups;
}

function renderJobList() {
  $("chip-active").textContent = jobs.filter((row) => activeStates.has(row.state)).length;
  $("chip-failed").textContent = jobs.filter((row) => row.state === "failed").length;
  const rows = jobs.filter(jobMatches);
  const list = $("job-list");
  const nodes = [];
  for (const [label, items] of groupJobs(rows)) {
    nodes.push(element("div", "br-jgroup", label));
    for (const row of items) {
      const item = element("button", "br-jitem" + (row.id === log.id ? " is-active" : ""));
      item.type = "button";
      item.dataset.job = row.id;
      const dot = element("span", "tb-dot tb-dot--" + ({ running: "busy", queued: "warn", success: "ok", failed: "danger" }[row.state] || "off"));
      const right = element("span", "br-jitem__r");
      if (row.state === "running" && row.startedAt) right.dataset.start = row.startedAt;
      else right.textContent = row.endedAt ? new Date(row.endedAt).toLocaleTimeString("zh-TW", { hour12: false, hour: "2-digit", minute: "2-digit" }) : states[row.state];
      const lines = jobCommands(row);
      const current = currentStepIndex(row);
      const sub = element("span", "br-jitem__s", (lines[current >= 0 ? current : lines.length - 1]?.line) || row.recipe);
      item.append(dot, element("span", "br-jitem__t", row.workspace + " · " + row.recipe), right, sub);
      item.addEventListener("click", () => { chooseLog(row.id); renderJobList(); pollLog().catch((error) => announce(error.message, true)); });
      nodes.push(item);
    }
  }
  list.replaceChildren(...(nodes.length ? nodes : [empty(jobs.length ? "沒有符合的 Job。" : "還沒有 Job。到 Build 頁開始第一個建置。")]));
  updateElapsed();
}

function renderJobHead() {
  const job = jobs.find((row) => row.id === log.id);
  $("jd-title").textContent = job ? job.workspace + " · " + job.recipe : "選一個 Job";
  $("jd-sub").textContent = job ? [
    job.branch && job.branch + (job.commit ? " · " + job.commit : ""),
    dirtyNote(job),
    job.startedAt && "開始 " + timeLabel(job.startedAt),
    job.endedAt && "耗時 " + duration(jobSeconds(job)),
    tweakSummary(job),
  ].filter(Boolean).join(" ・ ") : "";
  const key = job ? JSON.stringify([job.id, job.state, job.argv?.length, job.argvPreview]) : "";
  if ($("jd-cmds").dataset.key !== key) {
    $("jd-cmds").dataset.key = key;
    $("jd-cmds").replaceChildren(...(job ? [commandBlock(job)] : []));
  }
}

listen($("job-search"), "input", renderJobList);
for (const chip of document.querySelectorAll("[data-chip]")) {
  chip.addEventListener("click", () => {
    jobChip = chip.dataset.chip;
    for (const other of document.querySelectorAll("[data-chip]")) other.setAttribute("aria-pressed", String(other === chip));
    renderJobList();
  });
}

// Log / AI 分析 sub-tabs on the right side of 紀錄.
function showJobPane(name) {
  for (const tab of document.querySelectorAll("[data-pane]")) {
    const on = tab.dataset.pane === name;
    tab.classList.toggle("is-active", on);
    tab.setAttribute("aria-selected", String(on));
    $(tab.dataset.pane).hidden = !on;
  }
}
for (const tab of document.querySelectorAll("[data-pane]")) tab.addEventListener("click", () => showJobPane(tab.dataset.pane));

async function syncJobs(force = false) {
  const { result } = await api("/jobs");
  trackNotifications(result);
  const key = JSON.stringify(result);
  if (key !== jobsKey || force) {
    jobs = result;
    jobsKey = key;
    renderRunPill();
    if (page === "overview") renderOverview();
    if (page === "log") syncLogPicker();
  }
}

function workspaceChoice(row, prefix, classes = "check") {
  const label = element("label", classes);
  const box = element("input");
  box.type = "checkbox";
  box.value = row.id;
  box.checked = selected.has(row.id);
  box.id = prefix + "-" + row.id;
  box.addEventListener("change", () => {
    if (box.checked) selected.add(row.id);
    else selected.delete(row.id);
    if (page === "build") {
      renderBuildTargetOptions();
      window.buildWorkspacesChanged?.();
    }
    if (page === "workspaces") $("workspace-build").disabled = !selected.size;
  });
  label.append(box, element("span", "", row.name));
  return label;
}

async function refreshWorkspaces() {
  const { result } = await api("/workspaces");
  workspaces = result;
  const ids = new Set(result.map((row) => row.id));
  for (const id of selected) if (!ids.has(id)) selected.delete(id);
  if (page === "workspaces") {
    renderWorkspaces();
    void loadWorkspaceDirty();   // badges fill in afterwards; the list stays instant
  }
  if (page === "build") renderBuildChoices();
}

let dirtyBusy = false;

async function loadWorkspaceDirty() {
  if (dirtyBusy) return;   // a running scan merges into the refreshed rows anyway
  dirtyBusy = true;
  try {
    const { result } = await api("/workspaces/dirty");
    let changed = false;
    for (const row of workspaces) {
      if (row.id in result && row.dirty !== result[row.id]) {
        row.dirty = result[row.id];
        changed = true;
      }
    }
    if (changed && page === "workspaces") renderWorkspaces();
    if (changed && page === "build") renderBuildChoices();
  } catch {
    // The badges simply stay blank until the next refresh.
  } finally {
    dirtyBusy = false;
  }
}

function renderWorkspaces() {
  $("workspace-build").disabled = !selected.size;
  $("workspace-list").replaceChildren(...(workspaces.length ? workspaces.map(workspaceCard) : [
    empty("尚未登錄 Workspace。請新增資料夾或從 Git repo 匯入。"),
  ]));
}

const gitOperationLabels = {revert: "Revert 進行中", "cherry-pick": "Cherry-pick 進行中", merge: "Merge 進行中",
                            rebase: "Rebase 進行中", bisect: "Bisect 進行中"};

function editWorkspaceShortPath(row) {
  $("workspace-short-path-form").dataset.workspaceId = row.id;
  $("workspace-short-path").value = row.shortPath || "";
  $("workspace-suggested-short-path").textContent = row.suggestedShortPath || "";
  $("workspace-short-path-suggestion").hidden = !row.suggestedShortPath;
  $("workspace-short-path-error").hidden = true;
  $("workspace-short-path-dialog").showModal();
  $("workspace-short-path").select();
}

function workspaceCard(row) {
  const card = element("article", "tb-card tb-card--hover stack workspace-card");
  const head = element("div", "row");
  const choice = workspaceChoice(row, "workspace", "check ws-choice");
  const checkbox = choice.querySelector("input");
  head.append(choice, badge(row.lastResult));
  if (row.gitOperation) {
    head.append(element("span", "tb-badge tb-badge--danger", gitOperationLabels[row.gitOperation] || row.gitOperation));
  }
  card.addEventListener("click", (event) => {
    if (event.target.closest("label, input, button, select, a")) return;
    checkbox.click();
  });
  card.append(head, element("p", "tb-mono workspace-path", row.path));
  if (row.shortPath) card.append(element("p", "tb-small tb-muted workspace-path", "建置短路徑 · " + row.shortPath));
  const dirtyLabel = row.dirty === null || row.dirty === undefined ? "" : row.dirty ? "有未提交變更" : "工作樹乾淨";
  const metadata = row.gitCommonDir ?
    [row.branch || "detached HEAD", row.commit, row.subject, dirtyLabel].filter(Boolean).join(" · ") :
    "非 Git 資料夾";
  card.append(element("p", "git-meta tb-muted", metadata));
  const actions = element("div", "row");
  const shortPath = button("短路徑設定", () => editWorkspaceShortPath(row));
  shortPath.setAttribute("aria-haspopup", "dialog");
  shortPath.setAttribute("aria-controls", "workspace-short-path-dialog");
  actions.append(
    shortPath,
    button("改名", async () => {
      const name = (await askText("Workspace 名稱", row.name))?.trim();
      if (!name || name === row.name) return;
      await api("/workspaces", "POST", { id: row.id, name });
      await refreshWorkspaces();
    }),
    button("移除", async () => {
      if (!await ask("從 Build Runner 移除「" + row.name + "」的登錄？")) return;
      await api("/workspaces", "DELETE", { id: row.id, confirm: true });
      await refreshWorkspaces();
    }),
  );
  card.append(actions);
  return card;
}

listen($("workspace-add"), "submit", async (e) => {
  const form = e.currentTarget;
  await api("/workspaces", "POST", Object.fromEntries(new FormData(form)));
  form.reset();
  await refreshWorkspaces();
  announce("已新增 Workspace。");
});

$("use-suggested-short-path").addEventListener("click", () => {
  const input = $("workspace-short-path");
  input.value = $("workspace-suggested-short-path").textContent;
  $("workspace-short-path-error").hidden = true;
  input.focus();
});
$("cancel-workspace-short-path").addEventListener("click", () => $("workspace-short-path-dialog").close());
listen($("workspace-short-path-form"), "submit", async (e) => {
  const shortPath = $("workspace-short-path").value.trim();
  const notice = $("workspace-short-path-error");
  try {
    await api("/workspaces", "POST", { id: e.currentTarget.dataset.workspaceId, shortPath });
  } catch (error) {
    notice.textContent = error.message;
    notice.hidden = false;
    return;
  }
  $("workspace-short-path-dialog").close();
  await refreshWorkspaces();
  announce(shortPath ? "已儲存建置短路徑。" : "已停用建置短路徑。");
});

listen($("worktree-import"), "submit", async (e) => {
  const input = new FormData(e.currentTarget).get("path");
  const { result } = await api("/workspaces/import-worktrees", "POST", { path: input });
  worktreeRepo = input;
  const options = result.map((path) => {
    const label = element("label", "check");
    const box = element("input");
    box.type = "checkbox";
    box.value = path;
    label.append(box, element("span", "tb-mono", path));
    return label;
  });
  $("worktree-choices").replaceChildren(...(options.length ? options : [empty("找不到 worktree。")]));
  $("import-selected").hidden = !options.length;
});

listen($("import-selected"), "click", async () => {
  const paths = [...$("worktree-choices").querySelectorAll("input:checked")].map((box) => box.value);
  if (!paths.length) throw new Error("請先選取要匯入的 worktree。");
  const { result, warnings } = await api("/workspaces/import-worktrees", "POST", { path: worktreeRepo, paths });
  $("worktree-choices").replaceChildren();
  $("import-selected").hidden = true;
  await refreshWorkspaces();
  announce("已匯入 " + result.length + " 個 worktree" + (warnings.length ? "，略過 " + warnings.length + " 個。" : "。"));
});

listen($("workspace-build"), "click", () => { location.hash = "build"; });

function renderBuildTargetOptions() {
  const list = $("build-target-list");
  const seen = new Set();
  list.replaceChildren();
  for (const id of selected) {
    for (const ref of buildBranchRefs.get(id) || []) {
      const display = ref.replace(/^refs\/(?:heads|remotes)\//, "");
      if (!seen.has(display)) {
        seen.add(display);
        list.append(new Option(display, display));
      }
    }
  }
}

// ----- Build 佇列：勾選多個 branch／commit，可調順序後依序建置 -----
let buildQueue = [];          // [{ target, label }] 使用者排列順序＝建置順序
let pickWorkspaceId = null;   // 對話框查詢用的 Workspace（多選 Workspace 時取第一個）

const queueEntry = (target) => buildQueue.find((item) => item.target === target);

function toggleQueue(target, label) {
  const index = buildQueue.findIndex((item) => item.target === target);
  if (index >= 0) buildQueue.splice(index, 1);
  else if (buildQueue.length >= 30) { announce("Build 佇列最多 30 個目標。", true); return; }
  else buildQueue.push({ target, label });
  renderQueues();
}

function moveInQueue(from, to) {
  if (to < 0 || to >= buildQueue.length) return;
  const [item] = buildQueue.splice(from, 1);
  buildQueue.splice(to, 0, item);
  renderQueues();
}

function renderQueueList(list) {
  list.replaceChildren();
  list.hidden = !buildQueue.length;
  buildQueue.forEach((item, index) => {
    const line = element("li", "commit-queue-row");
    const label = element("span", "commit-queue-label", (index + 1) + ". " + item.label);
    label.title = item.label;
    line.append(label,
                button("↑", () => moveInQueue(index, index - 1), "tb-btn commit-queue-move"),
                button("↓", () => moveInQueue(index, index + 1), "tb-btn commit-queue-move"),
                button("移除", () => { buildQueue.splice(index, 1); renderQueues(); }, "tb-btn commit-queue-move"));
    list.append(line);
  });
}

function renderCheckoutOptions() {
  const hasTarget = buildQueue.length > 0 || $("build-target").value.trim() !== "";
  $("build-checkout-options").hidden = !hasTarget;
  if (!hasTarget) $("build-force").checked = false;
  window.buildTargetsChanged?.();
}

function renderQueues() {
  renderCheckoutOptions();
  renderQueueList($("commit-pick-queue"));
  renderQueueList($("build-queue"));
  $("commit-pick-clear").hidden = !buildQueue.length;
  $("build-picked").textContent = buildQueue.length ? "已排入 " + buildQueue.length + " 個目標，將依序建置。" : "";
  for (const box of document.querySelectorAll("#branch-table input, #commit-pick-list input")) {
    box.checked = Boolean(queueEntry(box.dataset.target));
  }
}

// ----- Branch 表格（仿 TortoiseGit 選 log 對話框）：左樹右表，可勾選入佇列 -----
let pickBranches = [];
let pickGroup = "refs";
let pickRef = "";
let pickSeq = 0;
let openNodes = new Set();     // 展開中的樹節點 path
let targetOld = "";            // 編輯 Build 目標前的值（取消時回退）

const pickFail = (error) => announce(error.message, true);

function makeRefTree(branches) {
  const root = { label: "refs", path: "refs", children: new Map() };
  const childFor = (node, label) => {
    if (!node.children.has(label)) {
      node.children.set(label, { label, path: node.path + "/" + label, children: new Map() });
    }
    return node.children.get(label);
  };
  childFor(root, "heads");
  childFor(root, "remotes");
  for (const branch of branches) {
    let folder = root;
    for (const part of branch.ref.split("/").slice(1, -1)) folder = childFor(folder, part);
  }
  return root;
}

function inGroup(branch) {
  return branch.ref.startsWith(pickGroup + "/");
}

function filteredBranches() {
  const keyword = $("commit-filter").value.trim().toLowerCase();
  if (!keyword) return pickBranches;
  return pickBranches.filter((branch) => (branch.name + " " + branch.subject + " " + branch.author + " " + branch.sha)
      .toLowerCase().includes(keyword));
}

async function loadPick(ref) {
  const seq = ++pickSeq;
  const params = new URLSearchParams({ limit: "100" });
  if (ref) params.set("ref", ref);
  const { result } = await api("/workspaces/" + pickWorkspaceId + "/commits?" + params);
  if (seq !== pickSeq) return;    // 使用者已點別的分支，丟棄遲到的舊回應
  pickRef = result.resolved;
  $("commit-ref-hint").textContent = result.resolved + " 的 commits（最新 " + result.commits.length +
    " 筆）：勾選 Commit 加入 Build 佇列";
  const list = $("commit-pick-list");
  list.replaceChildren();
  for (const commit of result.commits) {
    const line = element("label", "commit-row");
    const box = element("input");
    box.type = "checkbox";
    box.dataset.target = commit.sha;
    box.checked = Boolean(queueEntry(commit.sha));
    listen(box, "change", () => toggleQueue(commit.sha, commit.short + " · " + commit.subject));
    line.append(box, element("code", "commit-sha", commit.short), element("span", "commit-date", commit.date),
                element("span", "commit-author", commit.author), element("span", "commit-subject", commit.subject));
    list.append(line);
  }
  renderBranchTable();
}

async function loadBranches() {
  const workspaceId = pickWorkspaceId;
  const { result } = await api("/workspaces/" + workspaceId + "/branches");
  if (result.error) announce("無法讀取分支清單：" + result.error, true);
  pickBranches = result.branches;
  buildBranchRefs.set(workspaceId, pickBranches.map((branch) => branch.ref));
  renderBuildTargetOptions();
  openNodes = new Set(["refs", "refs/heads", "refs/remotes"]);
  renderTree();
  renderBranchTable();
}

function renderTree(focusPath, focusToggle = false) {
  const tree = $("ref-tree");
  const list = element("ul", "ref-nodes");
  let nextFocus;
  const renderNode = (node, target) => {
    const item = element("li");
    const active = pickGroup === node.path;
    const row = element("div", "ref-node-row" + (active ? " is-active" : ""));
    const open = openNodes.has(node.path);
    let arrow = element("span", "ref-arrow");
    if (node.children.size) {
      arrow = button(open ? "▾" : "▸", () => {
        if (open) {
          openNodes.delete(node.path);
          if (pickGroup.startsWith(node.path + "/")) {
            pickGroup = node.path;
            renderBranchTable();
          }
        } else {
          openNodes.add(node.path);
        }
        renderTree(node.path, true);
      }, "ref-arrow");
      arrow.setAttribute("aria-label", (open ? "收合 " : "展開 ") + node.path);
      arrow.setAttribute("aria-expanded", String(open));
    }
    const select = button(node.label, () => {
      pickGroup = node.path;
      if (node.children.size) openNodes.add(node.path);
      renderTree(node.path);
      renderBranchTable();
    }, "ref-node");
    select.title = node.path;
    select.setAttribute("aria-pressed", String(active));
    if (node.path === focusPath) nextFocus = focusToggle ? arrow : select;
    row.append(arrow, select);
    item.append(row);
    target.append(item);
    if (open && node.children.size) {
      const subfolders = element("ul", "ref-nodes ref-node-children");
      for (const child of [...node.children.values()].sort((a, b) => a.label.localeCompare(b.label))) {
        renderNode(child, subfolders);
      }
      item.append(subfolders);
    }
  };
  renderNode(makeRefTree(pickBranches), list);
  tree.replaceChildren(list);
  nextFocus?.focus({ preventScroll: true });
}

function renderBranchTable() {
  const table = $("branch-table");
  table.replaceChildren();
  const head = element("div", "branch-row branch-head");
  for (const title of ["", "Branch Name", "Date Last Commit", "Last Author Date", "Last Commit"]) {
    head.append(element("span", "", title));
  }
  table.append(head);
  const matched = filteredBranches().filter(inGroup);
  if (!matched.length) table.append(element("p", "tb-small tb-muted", "沒有符合的分支。"));
  for (const branch of matched.slice(0, 300)) {
    const row = element("div", "branch-row" + (branch.ref === pickRef ? " is-current" : ""));
    row.title = branch.ref;
    const box = element("input");
    box.type = "checkbox";
    box.dataset.target = branch.ref;      // 完整 ref：local 字面名 origin/x 時才不會與遠端撞 key
    box.checked = Boolean(queueEntry(branch.ref));
    listen(box, "change", () => toggleQueue(branch.ref, "Branch " + branch.name));
    row.append(box, element("span", "branch-name", branch.name), element("span", "", branch.date),
               element("span", "", branch.authorDate),
               element("span", "", branch.subject + " (" + branch.sha + ")"));
    // 點列＝下方 commit 清單切到該分支；勾 checkbox 才是加入 Build 佇列。
    listen(row, "click", (event) => {
      if (event.target === box) return;
      loadPick(branch.ref).catch(pickFail);
    });
    table.append(row);
  }
  if (matched.length > 300) {
    table.append(element("p", "tb-small tb-muted", "…另有 " + (matched.length - 300) +
                         " 個分支未顯示，請用 Filter 或選左側群組縮小範圍。"));
  }
}

listen($("build-pick"), "click", async () => {
  const row = workspaces.find((item) => item.id === [...selected][0]);
  if (!row) throw new Error("請先選擇 Workspace。");
  pickWorkspaceId = row.id;
  pickGroup = "refs";
  $("commit-filter").value = "";
  $("commit-pick-hint").textContent = "來源：" + row.name + "；勾選 Branch 或 Commit 加入 Build 佇列，可調整順序" +
    (selected.size > 1 ? "；多選 Workspace 時僅依第一個 Workspace 查詢" : "");
  $("commit-pick").showModal();
  try {
    await loadBranches();
  } catch (error) {
    pickFail(error);
  }
  try {
    await loadPick($("build-target").value.trim() || row.branch || "");
  } catch {
    try {
      await loadPick("");
    } catch (error) {
      pickFail(error);
    }
  }
  renderQueues();
});
listen($("commit-filter"), "input", renderBranchTable);
listen($("commit-pick-clear"), "click", () => { buildQueue = []; renderQueues(); });
listen($("commit-pick-close"), "click", () => $("commit-pick").close());
// 勾「強制切樹」前必須確認：會丟棄未提交的追蹤檔案變更。
listen($("build-force"), "change", async () => {
  if ($("build-force").checked && !await ask(
      "強制切樹會丟棄工作區中「未提交的追蹤檔案變更」"
    + "。Build 頁底部會列出是哪些檔案；開始後又有新的修改，Job 會停下來，不會丟掉它們。\n"
    + "只存在本機、會被目標版本蓋掉的檔案一律不動：Job 會停在切換之前，並列出檔名。\n"
    + "若選的是遠端分支且本機已有同名分支，本機分支會被重置到遠端最新（多出的本機 commit 可經 reflog 找回）。\n\n"
    + "確定允許 Runner 在建置前強制切換？")) {
    $("build-force").checked = false;
  }
});
// 手動修改 Build 目標代表改走單筆模式；確認後才清佇列，避免誤觸輸入就把排好的目標全丟。
listen($("build-target"), "beforeinput", () => { targetOld = $("build-target").value; });
listen($("build-target"), "input", async () => {
  if (!buildQueue.length) {
    renderCheckoutOptions();
    return;
  }
  if (!await ask("手動編輯 Build 目標會清空已排的 " + buildQueue.length + " 個佇列目標，繼續？")) {
    $("build-target").value = targetOld;
    return;
  }
  buildQueue = [];
  renderQueues();
});
listen($("limit-form"), "submit", async () => {
  const { result } = await api("/settings", "POST", { maxConcurrentJobs: Number($("limit").value) });
  $("limit").value = result.maxConcurrentJobs;
  await syncJobs(true);
  announce("已更新同時執行上限。");
});

async function loadOverview() {
  const { result } = await api("/settings");
  $("limit").value = result.maxConcurrentJobs;
  await syncJobs(true);
}

async function loadHistory() {
  const result = await loadHistoryRows();
  const container = $("history-list");
  if (!result.length) {
    container.replaceChildren(empty("尚未有歷史紀錄。"));
    return;
  }
  const wrap = element("div", "tb-table-wrap history-table");
  wrap.tabIndex = 0;
  wrap.setAttribute("role", "region");
  wrap.setAttribute("aria-label", "建置歷史表格");
  const table = element("table", "tb-table");
  const header = table.createTHead().insertRow();
  for (const title of ["選取", "Workspace / Recipe", "分支 / Commit", "結果", "結束時間 / 耗時", "根本錯誤", "Log"]) {
    const cell = element("th", "", title);
    cell.scope = "col";
    header.append(cell);
  }
  const body = table.createTBody();
  for (const row of result) {
    const record = body.insertRow();
    record.insertCell().append(historyCheckbox(row));
    record.insertCell().append(element("strong", "", row.workspace), element("div", "tb-small tb-muted", row.recipe));
    record.insertCell().textContent = [row.branch, row.commit].filter(Boolean).join(" · ") || "—";
    const result = record.insertCell();
    result.append(badge(row.state));
    const outputs = artifactSummary(row);
    if (outputs) result.append(outputs);
    record.insertCell().append(element("div", "", timeLabel(row.endedAt)), element("div", "tb-small tb-muted", duration(row.durationSec)));
    const rootText = row.state === "success" ? "—" : row.rootError?.text || "—";
    const root = element("span", "history-root", rootText);
    if (rootText !== "—") root.title = rootText;
    record.insertCell().append(root);
    const actions = element("div", "row");
    const aiButton = button("AI 分析", () => openSavedAnalysis(row.id));
    aiButton.hidden = operationSettings.ai?.enabled !== true;   // hidden while the feature switch is off
    actions.append(button("查看 Log", () => openLog(row.id)), aiButton);
    record.insertCell().append(actions);
  }
  wrap.append(table);
  container.replaceChildren(wrap);
}


function chooseLog(id) {
  if (id === log.id) return;
  clearTimeout(searchTimer);
  log = newLog(id);
  $("log-query").value = "";
  $("follow").checked = true;
  liveLog.reset();
  $("triage").replaceChildren();
  $("triage").hidden = true;
  $("log-state").replaceWith(Object.assign(badge(), { id: "log-state", textContent: "尚未選擇 Job" }));
  $("log-job").value = id;
  updateLogJobControls();
  const download = $("log-download");
  download.href = id ? "/api/jobs/" + encodeURIComponent(id) + "/log?download=1" : "#";
  download.hidden = !id;
  $("log-footer").textContent = id ? "等待輸出…" : "選擇 Job 即可查看輸出。";
  renderSearch(log, { total: 0, counts: {}, matches: [] });
  showLive();
  chooseAnalysisJob(id);
  renderJobHead();
}

// Terminal views: the live output, and the lines around a jump target that is
// older than what the live view still keeps (created on first use).
const terminalOptions = {
  onFollow: (on) => { $("follow").checked = on; },
  onFind: () => { $("log-query").focus(); $("log-query").select(); },
};
const liveLog = LogTerm.create($("live-lines"), terminalOptions);
let archiveLog;

function showLive() {
  $("archive-lines").hidden = true;
  $("live-lines").hidden = false;
  $("back-live").hidden = true;
  if ($("follow").checked) liveLog.setFollow(true);
}

function logOnScreen() {
  // Inside the Hub a hidden tool is a display:none iframe: nothing has a box.
  return !document.hidden && $("log-output").getClientRects().length > 0;
}

function appendLog(view, text) {
  // Keep the log's last lines across chunks: an input prompt can end exactly on
  // a read boundary, so only a cumulative tail can be matched (updateEnterBanner).
  view.tail = (view.tail + text).slice(-4096);
  liveLog.append(text);
}

function updateLogFooter() {
  if (!log.id || log.booting || !logOnScreen()) return;
  const { first, count } = liveLog.range();
  $("log-footer").textContent = count
    ? "可往回看到第 " + first.toLocaleString("zh-TW") + " 行，共 " + count.toLocaleString("zh-TW") + " 行。往上捲會停住，捲回最底繼續跟著跑。"
    : "等待輸出…";
}

function highlightLog(view) {
  const shown = $("archive-lines").hidden ? liveLog : archiveLog;
  shown.highlight(view.matches, view.word, view.target);
}

async function jumpTo(number) {
  const view = log;
  const version = ++view.jumpVersion;
  const current = () => view === log && version === view.jumpVersion;
  $("follow").checked = false;
  await liveLog.settle();
  if (!current()) return;
  if (liveLog.rowOfLine(number) >= 0) {
    showLive();
    liveLog.fit();
    liveLog.reveal(number);
  } else {
    const { result } = await api("/jobs/" + view.id + "/log?line=" + number);
    if (!current()) return;
    liveLog.setFollow(false);
    $("live-lines").hidden = true;
    $("archive-lines").hidden = false;
    $("back-live").hidden = false;
    archiveLog ||= LogTerm.create($("archive-lines"), { onFind: terminalOptions.onFind });
    archiveLog.fit();
    archiveLog.reset(result.firstLine);
    archiveLog.append(result.lines.map((line) => line + "\n").join(""));
    await archiveLog.settle();
    if (!current()) return;
    archiveLog.reveal(number);
  }
  view.target = number;
  highlightLog(view);
}

// ---------- 輸入提示（等待按 Enter 的帳密／passphrase 提示）----------
function updateEnterBanner(job) {
  const banner = $("enter-banner");
  if (banner) banner.hidden = !(job && job.state === "running" && log.promptSeen);
}

listen($("log-stop-job"), "click", () => controlJob(jobs.find((row) => row.id === log.id), "stop"));
listen($("log-restart-job"), "click", () => controlJob(jobs.find((row) => row.id === log.id), "restart"));
listen($("enter-send"), "click", async () => {
  if (!log.id) return;
  const send = $("enter-send");
  await api("/jobs/" + log.id + "/enter", "POST");
  announce("已送出 Enter，等待輸入的步驟會繼續。");
  send.disabled = true;
  setTimeout(() => { send.disabled = false; }, 3000);
});

function renderTriage(view, report) {
  if (view !== log) return;
  const root = report.rootError;
  const key = JSON.stringify([!!report.lineCount, report.result, report.cascadeCount, root?.line, root?.text]);
  if (key === view.triageKey) return;
  view.triageKey = key;
  const box = $("triage");
  box.hidden = !report.lineCount;
  const heading = element("span", "triage-summary");
  heading.append(element("strong", "", "Log 判讀"), badge(report.result));
  if (report.cascadeCount) heading.append(element("span", "tb-small tb-muted", "連鎖錯誤 " + report.cascadeCount + " 筆"));
  if (!root) {
    heading.append(element("span", "tb-small tb-muted", "目前未辨識到根本錯誤。"));
    box.replaceChildren(heading);
    return;
  }
  heading.append(element("span", "tb-small tb-muted", "根本錯誤 · 第 " + root.line + " 行"));
  const summary = element("summary");
  summary.append(heading);
  const details = element("details");
  details.open = box.querySelector("details")?.open === true;
  details.append(summary, button("跳到第 " + root.line + " 行 · " + root.text, () => jumpTo(root.line)));
  box.replaceChildren(details);
}

function renderSearch(view, result) {
  view.total = result.total;
  const query = $("log-query").value.trim();
  const enabled = !!(query || view.kind);
  for (const filter of filters) {
    filter.setAttribute("aria-pressed", String(view.kind === filter.dataset.kind));
    filter.lastElementChild.textContent = result.counts[filter.dataset.kind] || 0;
  }
  $("previous").disabled = $("next").disabled = !enabled || !result.total;
  const position = view.index >= 0 && view.index < result.total ? view.index + 1 + " / " : "";
  $("match-count").textContent = enabled ? position + result.total + " 筆" : "輸入關鍵字或選擇分類";
  view.matches = enabled ? result.matches.map((match) => match.line) : [];
  view.word = query;
  highlightLog(view);
}

async function scan(view, jump = false) {
  if (!view.id) return;
  view.searching++;
  const version = ++view.searchVersion;
  const selected = Math.max(0, view.index);
  const base = Math.floor(selected / 100) * 100;
  const query = new URLSearchParams({ q: $("log-query").value.trim(), kind: view.kind, index: base });
  if (!query.get("q") && !view.kind) query.set("limit", 0);
  try {
    const { result } = await api("/jobs/" + view.id + "/search?" + query);
    if (view !== log || version !== view.searchVersion) return;
    const match = result.matches[selected - base];
    if (jump && match) await jumpTo(match.line);
    if (view === log && version === view.searchVersion) renderSearch(view, result);
  } finally {
    view.searching--;
  }
}

async function scanTriage(view) {
  const { result } = await api("/jobs/" + view.id + "/triage");
  renderTriage(view, result);
}

async function pollLog() {
  const view = log;
  if (!view.id || view.reading) return;
  view.reading = true;
  try {
    const job = jobs.find((item) => item.id === view.id);
    if (job) $("log-state").replaceWith(Object.assign(badge(job.state), { id: "log-state" }));
    updateAnalysisActions();
    if (!view.final) {
      if (view.booting) {
        // First screen reads the file tail; replaying the whole log would stall
        // the tab while the DOM window keeps only the most recent lines anyway.
        const { result } = await api("/jobs/" + view.id + "/log?tail=" + TAIL_LINES);
        if (view !== log) return;
        view.booting = false;   // only after success: a failed tail must not degrade to ?from=0
        view.offset = result.nextOffset;
        liveLog.reset(result.startLine);
        if (result.text) appendLog(view, result.text);
        view.promptSeen = promptAtTail(view.tail);
        if (job && !activeStates.has(job.state)) view.final = true;
        view.dirty = true;
      } else {
        const { result } = await api("/jobs/" + view.id + "/log?from=" + view.offset);
        if (view !== log) return;
        view.offset = result.nextOffset;
        if (result.text) {
          appendLog(view, result.text);
          view.promptSeen = promptAtTail(view.tail);
          view.dirty = true;
        } else if (job && !activeStates.has(job.state)) {
          // A status poll can observe completion before the last offset read.
          view.final = true;
          view.dirty = true;
        }
      }
    }
    updateEnterBanner(job);
    if (view.dirty && !view.scanning && !view.searching && (view.final || Date.now() - view.lastScan >= 2500)) {
      view.dirty = false;
      view.scanning = true;
      view.lastScan = Date.now();
      Promise.all([scan(view), scanTriage(view)]).catch((error) => {
        if (view === log) announce(error.message, true);
      }).finally(() => { view.scanning = false; });
    }
  } finally {
    view.reading = false;
  }
}

listen($("log-job"), "change", () => {
  chooseLog($("log-job").value);
  return pollLog();
});
listen($("back-live"), "click", () => { $("follow").checked = true; showLive(); });
listen($("follow"), "change", () => {
  if ($("follow").checked) showLive();
  else liveLog.setFollow(false);
});

let searchTimer;
$("log-query").addEventListener("input", () => {
  log.index = -1;
  log.searchVersion++;
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => scan(log).catch((error) => announce(error.message, true)), 180);
});

for (const filter of filters) listen(filter, "click", () => {
  log.kind = log.kind === filter.dataset.kind ? "" : filter.dataset.kind;
  log.index = -1;
  return scan(log);
});

for (const [id, direction] of [["previous", -1], ["next", 1]]) listen($(id), "click", () => {
  if (!log.total) return;
  const start = log.index === -1 && direction === -1 ? 0 : log.index;
  log.index = (start + direction + log.total) % log.total;
  return scan(log, true);
});

async function navigate() {
  window.applyAiVisibility?.();   // keep the analysis panel in step with the feature switch
  const hash = location.hash.slice(1);
  page = pages.includes(hash) ? hash : "overview";
  const current = ++navigation;
  for (const name of pages) $(name).hidden = name !== page;
  const lit = navParent[page] || page;
  for (const link of nav) {
    const on = link.hash === "#" + lit;
    link.classList.toggle("is-active", on);
    if (on) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  // Page ids double as hashes, so the browser's anchor jump would scroll the
  // whole frame (and the app bar) away; keep the frame still, reset the page.
  document.scrollingElement.scrollTop = 0;
  document.querySelector(".br-main").scrollTop = 0;
  const settle = () => {
    document.scrollingElement.scrollTop = 0;
    if (current === navigation) document.querySelector(".br-main").scrollTop = 0;
  };
  requestAnimationFrame(settle);
  setTimeout(settle, 60);
  try {
    if (page === "overview") await loadOverview();
    if (page === "workspaces") await refreshWorkspaces();
    if (page === "build") await loadBuildPage();
    if (page === "recipes") {
      await loadConfigurationEditor();
      const tab = sessionStorage.getItem("br.configTab");
      sessionStorage.removeItem("br.configTab");
      if (tab) document.querySelector('[data-config="' + tab + '"]')?.click();
    }
    if (page === "history") await loadHistory();
    if (page === "settings") {
      await loadSettingsPage();
      const target = sessionStorage.getItem("br.settingsGo");
      sessionStorage.removeItem("br.settingsGo");
      if (target) setTimeout(() => $(target)?.scrollIntoView({ block: "start", behavior: "smooth" }), 120);
    }
    if (page === "schedules") await loadSchedulesPage();
    if (page === "log") {
      await syncJobs(true);
      if (current === navigation) {
        await pollLog();
        focusAnalysis();
      }
    }
  } catch (error) {
    if (current === navigation) announce(error.message, true);
  }
}

async function fastLog() {
  try {
    const job = page === "log" && jobs.find((row) => row.id === log.id);
    if (job && job.state === "running" && logOnScreen()) await pollLog();
  } catch {
    // tick() reports errors; this loop only speeds up the live view.
  } finally {
    setTimeout(fastLog, LOG_POLL_MS);
  }
}

async function tick() {
  try {
    if (page === "overview" || page === "log" || notificationsEnabled()) await syncJobs();
    if (page === "overview" || page === "log") updateElapsed();
    if (page === "log") await pollLog();
  } catch (error) {
    announce(error.message, true);
  } finally {
    setTimeout(tick, 1000);
  }
}

const themeButton = $("theme-toggle");
const themeLabels = { light: "淺色", dark: "深色", system: "跟隨系統" };
const themeIcons = { light: "sun", dark: "moon", system: "monitor" };
function renderThemeButton() {
  const { mode } = TbTheme.get();
  themeButton.innerHTML = TbIcons.svg(themeIcons[mode], { anim: "wiggle" });
  themeButton.title = "主題：" + themeLabels[mode] + "（點一下切換）";
  themeButton.setAttribute("aria-label", themeButton.title);
}
document.addEventListener("tb-theme-change", renderThemeButton);
// The Hub's stylesheet arrives after the theme attributes, so also check when a stylesheet loads.
function rethemeLogs() {
  for (const view of [liveLog, archiveLog]) if (view?.retheme()) highlightLog(log);
}
new MutationObserver(rethemeLogs).observe(document.documentElement, { attributes: true });
document.addEventListener("load", (event) => { if (event.target.tagName === "LINK") rethemeLogs(); }, true);
setInterval(updateLogFooter, 500);
themeButton.addEventListener("click", () => {
  const { modes } = TbTheme;
  TbTheme.set(modes[(modes.indexOf(TbTheme.get().mode) + 1) % modes.length]);
});
renderThemeButton();

async function pollServerState() {
  let label = "伺服器未回應";
  let tone = "danger";
  try {
    const health = await api("/health");
    if (health.ok) {
      $("server-port").textContent = "本機服務 port " + health.port;
      $("server-svc").title = "背景服務 127.0.0.1:" + health.port;
      if (health.version) $("app-ver").textContent = health.version;
      label = "服務正常";
      tone = "ok";
    }
  } catch (_) { /* 下次輪詢重新連線 */ }
  if ($("server-state").textContent !== label) $("server-state").textContent = label;
  $("server-dot").className = "tb-dot tb-dot--" + tone;
  setTimeout(pollServerState, 3000);
}

window.addEventListener("hashchange", navigate);
document.addEventListener("DOMContentLoaded", () => {
  initializeOperations();
  navigate();
  pollServerState();
  setTimeout(tick, 1000);
  setTimeout(fastLog, LOG_POLL_MS);
});
