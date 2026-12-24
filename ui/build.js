"use strict";

// ---------- Build 頁：選哪一包 → 怎麼建 → 這次的調整，底部固定列顯示實際指令 ----------
// Everything in 「這次的調整」 applies to this Build only. The server receives
// it as tweaks (per enabled step: argv positions to drop, args to append),
// params (parameter-table overrides), artifactRule and artifactDest.
const BRANCH_KEY = "br.branchEnabled";
const LAST_RECIPE_KEY = "br.lastRecipe";       // { workspaceId: recipeId }
const LAST_WORKSPACES_KEY = "br.lastWorkspaces";
const TWEAK_OPEN_KEY = "br.tweakOpen";
const REQUEST_KEY = "br.pendingRequest";       // sessionStorage

const build = {
  recipeId: "",
  removed: new Set(),     // "stepIndex|argvPosition" of Recipe arguments left out this time
  paramOff: new Set(),    // parameter-table keys switched off this time
  paramOn: {},            // parameter-table key → value switched on this time
  preset: null,           // null = each step's own preset, "" = table defaults, otherwise a preset name
  added: {},              // stepIndex → extra arguments typed in
  artOn: true,
  artRule: "",
  artDest: "",
  check: null,            // the check of the current content, see newCheck()
  checkTimer: 0,
  request: null,          // { digest, id } of a submission whose answer has not arrived
};

function readJson(key, fallback) {
  try {
    return JSON.parse(localStorage.getItem(key)) ?? fallback;
  } catch {
    return fallback;
  }
}

try {
  build.request = JSON.parse(sessionStorage.getItem(REQUEST_KEY));
} catch {
  // Nothing readable was kept.
}

function writeJson(key, value) {
  try {
    localStorage.setItem(key, JSON.stringify(value));
  } catch {
    // Private mode: remembering is only a convenience.
  }
}

const branchEnabled = () => localStorage.getItem(BRANCH_KEY) === "1";

function buildRecipe() {
  return recordById(configuration.recipes, build.recipeId);
}

function enabledSteps(recipe = buildRecipe()) {
  return (recipe?.steps || []).filter((step) => step.enabled !== false);
}

function buildTable(recipe = buildRecipe()) {
  return enabledSteps(recipe).some((step) => step.useParams) ? recordById(configuration.tables, recipe.paramset) : null;
}

function paramOverrides() {
  const table = buildTable();
  if (!table) return {};
  const overrides = { ...build.paramOn };
  for (const key of build.paramOff) {
    const param = table.params.find((item) => item.key === key);
    if (param) overrides[key] = param.type === "switch" ? false : "";
  }
  return overrides;
}

const stepPreset = (step) => build.preset ?? (step.preset || "");

function paramValues(table, preset, overrides = {}) {
  const values = Object.create(null);
  for (const param of table.params) values[param.key] = param.default ?? (param.type === "switch" ? false : "");
  return Object.assign(values, preset ? table.presets?.[preset] : {}, overrides);
}

function paramArgs(table, values) {
  const args = [];
  for (const param of table.params) {
    if (!values[param.key]) continue;
    args.push(param.flag);
    if (param.type !== "switch") args.push(values[param.key]);
  }
  return args;
}

function splitArgs(text) {
  // Split like a command line: spaces separate, double quotes group.
  const args = [];
  const pattern = /"([^"]*)"|(\S+)/g;
  let match;
  while ((match = pattern.exec(text))) args.push(match[1] ?? match[2]);
  return args.filter(Boolean);
}

// Final argv per enabled step, mirroring recipes.prepare on the server.
function plannedSteps() {
  const recipe = buildRecipe();
  const table = buildTable(recipe);
  const overrides = paramOverrides();
  return enabledSteps(recipe).map((step, index) => {
    const literal = (step.argv || []).filter((_, position) => position === 0 || !build.removed.has(index + "|" + position));
    let params = [];
    if (step.useParams && table) params = paramArgs(table, paramValues(table, stepPreset(step), overrides));
    return { name: step.name || "步驟 " + (index + 1), argv: [...literal, ...params, ...(build.added[index] || [])] };
  });
}

function tweakCount() {
  const recipe = buildRecipe();
  // Count what the user sees: one per chip ("-label nightly" is one change).
  let count = build.paramOff.size + Object.keys(build.paramOn).length;
  enabledSteps(recipe).forEach((step, index) => {
    count += argGroups(step.argv || []).filter((positions) => positions.every((position) => build.removed.has(index + "|" + position))).length;
    count += argGroups(["", ...(build.added[index] || [])]).length;
  });
  if (build.preset !== null) count += 1;
  if (recipe && artifactChanged(recipe)) count += 1;
  if (build.artOn && build.artDest.trim()) count += 1;
  return count;
}

function artifactChanged(recipe) {
  const original = recipe.artifacts || "";
  return build.artOn ? build.artRule !== original : !!original;
}

function resetTweaks() {
  build.removed = new Set();
  build.paramOff = new Set();
  build.paramOn = {};
  build.preset = null;
  build.added = {};
  const recipe = buildRecipe();
  build.artRule = recipe?.artifacts || "";
  build.artOn = !!build.artRule;
  build.artDest = "";
  $("param-find").value = "";
  $("extra-args").value = "";
  $("param-sug").hidden = true;
}

function selectRecipe(id) {
  if (id === build.recipeId) return;
  build.recipeId = id;
  resetTweaks();
  renderBuildPage();
}

// ----- 1. 選哪一包 -----
function lastRecipeName(workspaceId) {
  const id = readJson(LAST_RECIPE_KEY, {})[workspaceId];
  return recordById(configuration.recipes, id)?.name || "";
}

function renderBuildChoices() {
  const grid = $("build-workspaces");
  if (!workspaces.length) {
    const note = empty("還沒有登錄資料夾。");
    note.append(" ", Object.assign(element("a", "", "到 Workspace 新增"), { href: "#workspaces" }));
    grid.replaceChildren(note);
    $("ws-count").textContent = "";
    return;
  }
  grid.replaceChildren(...workspaces.map((row) => {
    const label = element("label", "tb-choice");
    const box = element("input");
    box.type = "checkbox";
    box.value = row.id;
    box.checked = selected.has(row.id);
    box.addEventListener("change", () => {
      if (box.checked) selected.add(row.id);
      else selected.delete(row.id);
      if (box.checked) {
        // Bring back the Recipe this folder used last time.
        const last = readJson(LAST_RECIPE_KEY, {})[row.id];
        if (last && recordById(configuration.recipes, last)) selectRecipe(last);
      }
      renderBuildTargetOptions();
      renderBuildPage();
    });
    const body = element("span", "br-choice");
    const where = [row.path, row.gitCommonDir ? row.branch || "detached HEAD" : ""].filter(Boolean).join(" · ");
    const desc = element("span", "tb-choice__desc tb-mono", where);
    desc.title = where;
    const tags = element("span", "br-tags");
    const busy = jobs.find((job) => job.workspaceId === row.id && activeStates.has(job.state));
    if (busy) tags.append(element("span", "tb-badge tb-badge--running", busy.state === "running" ? "建置中" : "排隊中"));
    else if (row.dirty === true) tags.append(element("span", "tb-badge tb-badge--warn", "有未提交變更"));
    else if (row.dirty === false) tags.append(element("span", "tb-badge tb-badge--ok", "乾淨"));
    if (row.gitOperation) tags.append(element("span", "tb-badge tb-badge--danger", gitOperationLabels[row.gitOperation] || row.gitOperation));
    const last = lastRecipeName(row.id);
    if (last) tags.append(element("span", "tb-small tb-muted", "上次 " + last));
    body.append(element("span", "tb-choice__title", row.name), desc, tags);
    label.append(box, body);
    return label;
  }));
  $("ws-count").textContent = selected.size ? "已選 " + selected.size + " 個" : "還沒選";
}

window.buildWorkspacesChanged = () => renderBuildPage();
window.buildTargetsChanged = () => { if (page === "build") renderDock(); };

// ----- 2. 怎麼建 -----
function executableName(argv) {
  const first = argv?.[0] || "";
  return first.split(/[\\/]/).pop();
}

function renderRecipes() {
  const box = $("recipe-pick");
  if (!configuration.recipes.length) {
    box.replaceChildren(empty("還沒有 Recipe。到「流程」新增。"));
    return;
  }
  box.replaceChildren(...configuration.recipes.map((recipe) => {
    const steps = enabledSteps(recipe);
    const tools = [...new Set(steps.map((step) => executableName(step.argv)))].join("、");
    const card = element("button", "br-rcp");
    card.type = "button";
    card.setAttribute("aria-pressed", String(recipe.id === build.recipeId));
    card.append(element("b", "", recipe.name + (recipe.builtIn ? "（內建）" : "")),
                element("span", "", (tools || "—") + " · " + steps.length + " 步"));
    card.addEventListener("click", () => selectRecipe(recipe.id));
    return card;
  }));
}

function renderPreset() {
  const table = buildTable();
  $("preset-field").hidden = !table;
  if (!table) return;
  const own = [...new Set(enabledSteps().filter((step) => step.useParams).map((step) => step.preset || ""))];
  const ownText = own.length > 1 ? "各步驟不同" : own[0] || "參數預設值";
  const select = $("build-preset");
  select.replaceChildren(new Option("照 Recipe（" + ownText + "）", "recipe"),
    ...(own.some(Boolean) ? [new Option("不用 preset（參數預設值）", "none")] : []),
    ...Object.keys(table.presets || {}).map((name) => new Option(name, "preset:" + name)));
  select.value = build.preset === null ? "recipe" : build.preset ? "preset:" + build.preset : "none";
}

// ----- 3. 這次的調整 -----
function chip(text, { off = false, add = false, title = "", onClick }) {
  const node = element("button", "br-arg" + (off ? " is-off" : "") + (add ? " is-add" : ""));
  node.type = "button";
  node.title = title || (off ? "加回來" : "這次不帶");
  node.append(element("code", "", text));
  node.insertAdjacentHTML("beforeend", TbIcons.svg(off ? "plus" : "x", { size: 12 }));
  node.addEventListener("click", onClick);
  return node;
}

// A flag and the value right after it ("-label nightly") come and go together.
function argGroups(argv) {
  const groups = [];
  for (let position = 1; position < argv.length; position++) {
    const next = argv[position + 1];
    if (/^[-/]/.test(argv[position]) && next !== undefined && !/^[-/]/.test(next)) {
      groups.push([position, position + 1]);
      position++;
    } else {
      groups.push([position]);
    }
  }
  return groups;
}

function renderArgSteps() {
  const recipe = buildRecipe();
  const box = $("arg-steps");
  if (!recipe) {
    box.replaceChildren(element("p", "tb-small tb-muted", "先在上面選 Recipe。"));
    return;
  }
  const table = buildTable(recipe);
  const overrides = paramOverrides();
  box.replaceChildren(...enabledSteps(recipe).map((step, index) => {
    const row = element("div", "br-argstep");
    row.append(element("span", "br-argstep__n", (index + 1) + " " + (step.name || "步驟")),
               element("code", "br-argstep__exe", step.argv?.[0] || ""));
    let count = 0;
    for (const positions of argGroups(step.argv || [])) {
      const keys = positions.map((position) => index + "|" + position);
      const off = keys.every((key) => build.removed.has(key));
      row.append(chip(positions.map((position) => step.argv[position]).join(" "), { off, onClick: () => {
        for (const key of keys) {
          if (off) build.removed.delete(key);
          else build.removed.add(key);
        }
        renderBuildPage();
      } }));
      count++;
    }
    if (step.useParams && table) {
      const base = paramValues(table, stepPreset(step));
      const now = paramValues(table, stepPreset(step), overrides);
      for (const param of table.params) {
        const label = param.flag + (param.type === "switch" ? "" : " " + (now[param.key] || base[param.key]));
        if (base[param.key] && !Object.hasOwn(build.paramOn, param.key)) {
          const off = build.paramOff.has(param.key);
          row.append(chip(label, { off, title: (off ? "加回來" : "這次不帶") + (param.desc ? "：" + param.desc : ""), onClick: () => {
            if (off) build.paramOff.delete(param.key);
            else build.paramOff.add(param.key);
            renderBuildPage();
          } }));
          count++;
        } else if (now[param.key]) {
          row.append(chip(label, { add: true, title: "拿掉" + (param.desc ? "：" + param.desc : ""), onClick: () => {
            delete build.paramOn[param.key];
            renderBuildPage();
          } }));
          count++;
        }
      }
    }
    const extra = build.added[index] || [];
    for (const positions of argGroups(["", ...extra])) {
      row.append(chip(positions.map((position) => extra[position - 1]).join(" "), { add: true, title: "拿掉", onClick: () => {
        extra.splice(positions[0] - 1, positions.length);
        renderBuildPage();
      } }));
      count++;
    }
    if (!count) row.append(element("span", "tb-small tb-muted", "（沒有參數）"));
    return row;
  }));
}

function renderArgTarget() {
  const steps = enabledSteps();
  const select = $("arg-target");
  const previous = select.value;
  const preferred = Math.max(0, steps.map((step) => !!step.useParams).lastIndexOf(true), 0);
  select.replaceChildren(...steps.map((step, index) => new Option("加到第 " + (index + 1) + " 步 " + (step.name || ""), index)));
  select.value = [...select.options].some((option) => option.value === previous) ? previous : String(steps.length ? (steps.some((step) => step.useParams) ? preferred : steps.length - 1) : "");
  select.hidden = steps.length < 2;
  $("param-find").parentElement.hidden = !buildTable();
  $("param-find").closest(".br-addrow").classList.toggle("is-noparam", !buildTable());
}

function renderSuggestions() {
  const table = buildTable();
  const box = $("param-sug");
  const query = $("param-find").value.trim().toLowerCase();
  if (!table || !query) {
    box.hidden = true;
    return;
  }
  const overrides = paramOverrides();
  const steps = enabledSteps().filter((step) => step.useParams);
  const isOn = (key) => steps.some((step) => paramValues(table, stepPreset(step), overrides)[key]);
  const matches = table.params.filter((param) => !isOn(param.key) &&
    (param.flag + " " + (param.desc || "") + " " + (param.group || "")).toLowerCase().includes(query)).slice(0, 8);
  box.replaceChildren(...(matches.length ? matches.map((param) => {
    const item = element("button");
    item.type = "button";
    item.append(element("code", "", param.flag), element("span", "", param.desc || param.group || ""));
    item.addEventListener("mousedown", (event) => event.preventDefault());   // keep focus in the search box
    item.addEventListener("click", () => addParam(param));
    return item;
  }) : [element("div", "br-sug-empty tb-small tb-muted", "參數表裡沒有符合的項目，可以直接打在右邊「額外參數」。")]));
  box.hidden = false;
}

async function addParam(param) {
  if (build.paramOff.has(param.key)) {
    build.paramOff.delete(param.key);
  } else if (param.type === "switch") {
    build.paramOn[param.key] = true;
  } else {
    const hint = param.type === "choice" ? "（可用：" + param.choices.join("、") + "）" : "";
    const value = (await askText(param.flag + " 的值" + hint, param.default || param.choices?.[0] || ""))?.trim();
    if (!value) return;
    if (param.type === "choice" && !param.choices.includes(value)) throw new Error(param.flag + " 只能是：" + param.choices.join("、"));
    build.paramOn[param.key] = value;
  }
  $("param-find").value = "";
  $("param-sug").hidden = true;
  renderBuildPage();
}

function renderArtifacts() {
  const recipe = buildRecipe();
  const select = $("art-rule");
  select.replaceChildren(...configuration.artifacts.map((rule) =>
    new Option(rule.name + (rule.id === (recipe?.artifacts || "") ? "（Recipe 預設）" : ""), rule.id)));
  if (build.artRule && !recordById(configuration.artifacts, build.artRule)) select.append(new Option(build.artRule + "（找不到）", build.artRule));
  if (!select.options.length) select.append(new Option("還沒有產出物規則", ""));
  select.value = build.artRule || select.options[0].value;
  if (!build.artRule) build.artRule = select.value;
  $("art-on").checked = build.artOn && !!build.artRule;
  $("art-on").disabled = !configuration.artifacts.length;
  select.disabled = $("art-dest").disabled = !$("art-on").checked;
  const rule = recordById(configuration.artifacts, build.artRule);
  const dests = [...new Set((rule?.rules || []).map((item) => item.dest).filter(Boolean))];
  $("art-dest").placeholder = dests.length ? "留空＝照規則：" + dests.join("、") : "留空＝照規則的目的地";
  if ($("art-dest").value !== build.artDest) $("art-dest").value = build.artDest;
}

function renderTweak() {
  renderPreset();
  const recipe = buildRecipe();
  const count = tweakCount();
  $("tweak-badge").hidden = !count;
  $("tweak-badge").textContent = count + " 項改動";
  $("reset-tweak").disabled = !count;
  $("save-back").disabled = !recipe || recipe.builtIn || !count;
  $("save-back").title = recipe?.builtIn ? "內建 Recipe 不能改，請用「另存成新 Recipe」" : "把這次的改動寫回這份 Recipe";
  $("save-new").disabled = !recipe;
  renderArgSteps();
  renderArgTarget();
  renderArtifacts();
}

// ----- Branch／Commit（預設關閉，設定裡打開） -----
function renderBranch() {
  const on = branchEnabled();
  $("branch-off").hidden = on;
  $("branch-card").hidden = !on;
  if ($("branch-enabled")) $("branch-enabled").checked = on;
}

// ----- 底部固定列：實際指令＋衝突檢查＋開始 -----
function buildBody() {
  const recipe = buildRecipe();
  const body = { workspaceIds: [...selected], recipe: build.recipeId };
  if (buildTable(recipe)) {
    const overrides = paramOverrides();
    if (Object.keys(overrides).length) body.params = overrides;
    if (build.preset !== null) body.preset = build.preset;
  }
  const tweaks = [];
  enabledSteps(recipe).forEach((_, index) => {
    const remove = [...build.removed].filter((key) => key.startsWith(index + "|")).map((key) => Number(key.split("|")[1]));
    const add = build.added[index] || [];
    if (remove.length || add.length) tweaks.push({ step: index, ...(remove.length ? { remove } : {}), ...(add.length ? { add } : {}) });
  });
  if (tweaks.length) body.tweaks = tweaks;
  if (recipe) {
    if (!build.artOn) body.artifactRule = "";
    else if (build.artRule !== (recipe.artifacts || "")) body.artifactRule = build.artRule;
    if (build.artOn && build.artRule && build.artDest.trim()) body.artifactDest = build.artDest.trim();
  }
  if (branchEnabled()) {
    const opts = { submodule: $("build-submodule").checked, fetch: $("build-fetch").checked, force: $("build-force").checked };
    if (buildQueue.length) body.checkouts = buildQueue.map((item) => ({ target: item.target, ...opts }));
    else if ($("build-target").value.trim()) body.checkout = { target: $("build-target").value.trim(), ...opts };
  }
  return body;
}

function dockStatus(tone, text) {
  const status = $("dock-status");
  status.replaceChildren(...(text ? [element("span", "tb-dot tb-dot--" + tone), element("span", "", text)] : []));
}

const warningText = ({ code, message }) => code.startsWith("CHECKOUT_") ? message
  : code === "SHARED_GIT_DIR" ? "有 Workspace 共用同一個 Git repo"
  : code === "QUEUE_SAME_WORKSPACE" ? "同一資料夾已有 Job，會排在後面依序執行"
  : code === "QUEUE_REPO_UNKNOWN" ? "Git 沒有回應，無法確認是不是同一個 repo，會等要切換版本的 Job 結束再執行"
  : code === "QUEUE_SHARED_CHECKOUT" ? "同一個 Git repo 有 Job 要切換版本，會等它結束再執行" : "有 Job 使用相同的資料夾";

function renderDock() {
  const recipe = buildRecipe();
  const box = $("dock-cmd");
  const names = workspaces.filter((row) => selected.has(row.id)).map((row) => row.name);
  if (!names.length || !recipe) {
    box.replaceChildren(element("div", "br-dock__head tb-muted", !names.length ? "先選要建哪一包。" : "再選一個 Recipe。"));
    dockStatus("off", "");
    $("start-build").disabled = true;
    $("start-text").textContent = "開始 Build";
    return;
  }
  const steps = plannedSteps();
  const head = element("div", "br-dock__head");
  const targets = branchEnabled() && (buildQueue.length ? buildQueue.length + " 個目標依序" : $("build-target").value.trim());
  head.append(element("b", "", names.join("、")), " · " + recipe.name + "（" + steps.length + " 步）" + (targets ? " · " + targets : ""));
  const lines = element("div", "br-dock__lines");
  steps.forEach((step, index) => {
    const line = element("code", "", (index + 1) + "  " + commandLine(step.argv));
    line.title = step.name + "：" + commandLine(step.argv);
    lines.append(line);
  });
  box.replaceChildren(head, lines);
  scheduleCheck();
}

function scheduleCheck() {
  const body = buildBody();
  const key = JSON.stringify(body);
  if (build.check?.key !== key) build.check = newCheck(body, key);
  showCheck();
}

// One check per content. Only its own answer finishes it, however often the page is
// drawn meanwhile, and only that answer carries the token that a forced switch needs.
function newCheck(body, key) {
  clearTimeout(build.checkTimer);
  const check = { key, done: false, warnings: [], error: "", token: undefined, confirmed: false };
  const ask = async () => {
    try {
      const { warnings, checkoutToken } = await api("/jobs/check", "POST", body);
      check.warnings = warnings || [];
      check.token = checkoutToken;
    } catch (error) {
      check.error = error.message;
    }
    check.done = true;
    if (build.check === check) showCheck();
  };
  check.run = () => check.running ||= ask();
  build.checkTimer = setTimeout(check.run, 250);
  return check;
}

// Warnings other than "queues behind" need a second press, like before.
const blockingWarnings = (check) => check.warnings.filter((warning) => !warning.code.startsWith("QUEUE_"));

function showCheck() {
  const check = build.check;
  $("start-build").disabled = !!check.error;
  if (!check.done) {
    dockStatus("busy", "檢查中…");
    $("start-text").textContent = "開始 Build";
    return;
  }
  if (check.error) dockStatus("danger", check.error);
  else if (check.warnings.length) dockStatus("warn", [...new Set(check.warnings.map(warningText))].join("；"));
  else dockStatus("ok", "沒有衝突");
  $("start-text").textContent = blockingWarnings(check).length ? "仍要開始" : "開始 Build";
}

function renderBuildPage() {
  renderBuildChoices();
  renderRecipes();
  renderTweak();
  renderBranch();
  renderDock();
}

async function loadBuildPage() {
  await Promise.all([refreshWorkspaces(), loadConfiguration()]);
  void loadWorkspaceDirty();
  if (!selected.size) {
    const ids = new Set(workspaces.map((row) => row.id));
    for (const id of readJson(LAST_WORKSPACES_KEY, [])) if (ids.has(id)) selected.add(id);
  }
  if (!recordById(configuration.recipes, build.recipeId)) {
    const lastMap = readJson(LAST_RECIPE_KEY, {});
    const last = [...selected].map((id) => lastMap[id]).find((id) => recordById(configuration.recipes, id));
    build.recipeId = last || configuration.recipes[0]?.id || "";
    resetTweaks();
  }
  $("tweak").open = localStorage.getItem(TWEAK_OPEN_KEY) !== "0";
  renderBuildPage();
}

// One ID per submission. It is kept until the answer arrives, also across a reload, so
// pressing again after a lost answer finds the same Jobs instead of building twice.
// Only a digest of the content is stored: parameters can hold sensitive values.
async function pendingRequest(key) {
  const bytes = new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(key)));
  const digest = [...bytes].map((byte) => byte.toString(16).padStart(2, "0")).join("");
  if (build.request?.digest !== digest) build.request = { digest, id: crypto.randomUUID() };
  storeRequest();
  return build.request.id;
}

function storeRequest() {
  try {
    if (build.request) sessionStorage.setItem(REQUEST_KEY, JSON.stringify(build.request));
    else sessionStorage.removeItem(REQUEST_KEY);
  } catch {
    // Without storage the ID still lasts as long as this page.
  }
}

function settleRequest() {
  build.request = null;
  storeRequest();
}

async function submitBuild() {
  const body = buildBody();
  const key = JSON.stringify(body);
  if (build.check?.key !== key) build.check = newCheck(body, key);
  const check = build.check;
  const shown = check.done;
  clearTimeout(build.checkTimer);
  await check.run();
  if (check.error) throw new Error(check.error);
  if (build.check !== check || JSON.stringify(buildBody()) !== key) {
    announce("內容剛才改過，請看過底部的檢查結果再按一次。", true);
    return null;
  }
  if (blockingWarnings(check).length && !(shown && check.confirmed)) {
    check.confirmed = true;
    showCheck();
    announce("請確認底部的警告，再按一次「仍要開始」。", true);
    return null;
  }
  const requestId = await pendingRequest(key);
  try {
    const answer = await api("/jobs", "POST", { ...body, checkoutToken: check.token, requestId });
    settleRequest();
    return answer;
  } catch (error) {
    if (error.status >= 400 && error.status < 500) settleRequest();
    if (!error.status) throw new Error("沒有收到回應，不確定有沒有送出。直接再按一次就好，不會重複建置。");
    if (error.code === "CHECKOUT_CONFIRM_REQUIRED") {
      build.check = null;   // the files changed since the check: show them again and ask again
      scheduleCheck();
    }
    throw error;
  }
}

listen($("start-build"), "click", async () => {
  if (!selected.size) throw new Error("請先選要建哪一包。");
  if (!build.recipeId) throw new Error("請選 Recipe。");
  const answer = await submitBuild();
  if (!answer) return;
  const { result, warnings } = answer;
  const lastMap = readJson(LAST_RECIPE_KEY, {});
  for (const id of selected) lastMap[id] = build.recipeId;
  writeJson(LAST_RECIPE_KEY, lastMap);
  writeJson(LAST_WORKSPACES_KEY, [...selected]);
  resetTweaks();
  if (branchEnabled()) {
    $("build-target").value = "";
    $("build-fetch").checked = false;
    $("build-force").checked = false;
    buildQueue = [];
    renderQueues();
  }
  build.check = null;
  await syncJobs();
  openLog(result[0].id);
  const codes = new Set((warnings || []).map((warning) => warning.code));
  announce(codes.has("REQUEST_REPLAYED") ? "上一次其實已經送出，沒有重複建立 Job。要另外再建一次，請再按一次。"
    : "已建立 " + result.length + " 個 Job。" + (codes.has("DISPATCH_DELAYED") ? "暫時無法啟動，稍後會自動再試。" : ""));
});

$("tweak").addEventListener("toggle", () => localStorage.setItem(TWEAK_OPEN_KEY, $("tweak").open ? "1" : "0"));
$("param-find").addEventListener("input", renderSuggestions);
$("param-find").addEventListener("focus", renderSuggestions);
$("param-find").addEventListener("blur", () => setTimeout(() => { $("param-sug").hidden = true; }, 150));
$("param-find").addEventListener("keydown", (event) => {
  if (event.key === "Escape") $("param-sug").hidden = true;
  if (event.key === "Enter" && !event.isComposing) {
    event.preventDefault();
    $("param-sug").querySelector("button")?.click();
  }
});
$("extra-args").addEventListener("keydown", (event) => {
  if (event.key !== "Enter" || event.isComposing) return;
  event.preventDefault();
  const args = splitArgs($("extra-args").value);
  if (!args.length) return;
  const step = Number($("arg-target").value || 0);
  build.added[step] = [...(build.added[step] || []), ...args];
  $("extra-args").value = "";
  renderBuildPage();
});
$("extra-args").addEventListener("blur", () => {
  if ($("extra-args").value.trim()) announce("額外參數要按 Enter 才會加進去。");
});
$("art-on").addEventListener("change", () => {
  build.artOn = $("art-on").checked;
  renderBuildPage();
});
$("art-rule").addEventListener("change", () => {
  build.artRule = $("art-rule").value;
  renderBuildPage();
});
$("art-dest").addEventListener("input", () => {
  build.artDest = $("art-dest").value;
  renderTweak();
  renderDock();
});
listen($("reset-tweak"), "click", () => {
  resetTweaks();
  renderBuildPage();
});

$("build-preset").addEventListener("change", () => {
  const value = $("build-preset").value;
  build.preset = value === "recipe" ? null : value === "none" ? "" : value.slice("preset:".length);
  // A preset is a whole set of values, so earlier single changes do not carry over.
  build.paramOff = new Set();
  build.paramOn = {};
  renderBuildPage();
});

const paramsChanged = () => build.paramOff.size > 0 || Object.keys(build.paramOn).length > 0;
const presetValues = (table, preset) => ({ ...(preset ? table.presets?.[preset] : {}), ...paramOverrides() });

function freePreset(table, name) {
  let result = name;
  for (let index = 2; Object.hasOwn(table.presets || {}, result); index++) result = name + " " + index;
  return result;
}

listen($("save-preset"), "click", async () => {
  const table = buildTable();
  const step = enabledSteps().find((item) => item.useParams);
  if (!table || !step) return;
  const base = stepPreset(step);
  const name = (await askText("Preset 名稱", freePreset(table, base || buildRecipe().name)))?.trim();
  if (!name) return;
  const exists = Object.hasOwn(table.presets || {}, name);
  if (exists && !await ask("覆寫 preset「" + name + "」？使用它的 Recipe 都會跟著改。", false)) return;
  await api("/paramsets/presets", "POST", { name: table.id, preset: name, values: presetValues(table, base), confirm: exists });
  await loadConfiguration();
  build.preset = name;
  build.paramOff = new Set();
  build.paramOn = {};
  renderBuildPage();
  announce("已存成 preset「" + name + "」。");
});

// 存回 Recipe／另存成新 Recipe：參數刪減與額外參數寫進步驟 argv。參數表的改動
// 存成 preset，再讓步驟指向它，因為 Recipe 的步驟只記得 preset 名稱。
function takeExtraArgs() {
  const args = splitArgs($("extra-args").value);
  if (!args.length) return;
  const step = Number($("arg-target").value || 0);
  build.added[step] = [...(build.added[step] || []), ...args];
  $("extra-args").value = "";
}

function planPresets(recipe, recipeName) {
  const table = buildTable(recipe);
  const names = new Map();   // preset the steps use now → preset they use once saved
  const writes = [];
  if (!table) return { table, names, writes };
  const taken = { presets: { ...table.presets } };
  for (const step of enabledSteps(recipe)) {
    const base = stepPreset(step);
    if (!step.useParams || names.has(base)) continue;
    if (!paramsChanged()) {
      names.set(base, base);
      continue;
    }
    // Saving back may refresh the Recipe's own preset, never one that another Recipe uses.
    const own = recipe.id && base === recipeName && !writes.length && Object.hasOwn(taken.presets, base) &&
      !configuration.recipes.some((row) => row.id !== recipe.id && row.paramset === recipe.paramset &&
        row.steps.some((item) => item.preset === base));
    const name = own ? base : freePreset(taken, recipeName);
    taken.presets[name] = {};
    names.set(base, name);
    writes.push({ name, values: presetValues(table, base), overwrite: own });
  }
  return { table, names, writes };
}

function recipeWithTweaks(recipe, names) {
  const steps = [];
  let enabled = 0;
  for (const step of recipe.steps) {
    if (step.enabled === false) {
      steps.push(step);
      continue;
    }
    const index = enabled++;
    const argv = (step.argv || []).filter((_, position) => position === 0 || !build.removed.has(index + "|" + position));
    const next = { ...step, argv: [...argv, ...(build.added[index] || [])] };
    if (step.useParams && names.size) next.preset = names.get(stepPreset(step)) || undefined;
    steps.push(next);
  }
  const artifacts = build.artOn ? build.artRule : "";
  return { name: recipe.name, steps, paramset: recipe.paramset, artifacts, env: recipe.env || {}, timeoutMin: recipe.timeoutMin ?? 180 };
}

async function writeRecipe(plan, body) {
  const created = [];
  try {
    for (const row of plan.writes) {
      await api("/paramsets/presets", "POST", { name: plan.table.id, preset: row.name, values: row.values, confirm: row.overwrite });
      if (!row.overwrite) created.push(row.name);
    }
    await api("/recipes", "POST", body);
  } catch (error) {
    for (const preset of created) {
      await api("/paramsets/presets", "DELETE", { name: plan.table.id, preset, confirm: true }).catch(() => {});
    }
    throw error;
  }
}

function savingNotes(plan) {
  const notes = [];
  if (plan.writes.length) notes.push("參數表的改動會存成 preset「" + plan.writes.map((row) => row.name).join("」「") + "」。");
  if (build.artOn && build.artDest.trim()) notes.push("本次產出物目的地只用在這一次，不會寫進規則。");
  return notes;
}

listen($("save-back"), "click", async () => {
  const recipe = buildRecipe();
  if (!recipe || recipe.builtIn) return;
  takeExtraArgs();
  const plan = planPresets(recipe, recipe.name);
  const notes = savingNotes(plan);
  if (!await ask("把這次對參數與產出物規則的改動寫回 Recipe「" + recipe.name + "」？" + (notes.length ? "\n" + notes.join("\n") : ""), false)) {
    renderBuildPage();
    return;
  }
  await writeRecipe(plan, { id: recipe.id, ...recipeWithTweaks(recipe, plan.names), confirm: true });
  await loadConfiguration();
  resetTweaks();
  renderBuildPage();
  announce("已存回 Recipe「" + recipe.name + "」。");
});

listen($("save-new"), "click", async () => {
  const recipe = buildRecipe();
  if (!recipe) return;
  takeExtraArgs();
  renderBuildPage();
  const name = (await askText("新 Recipe 名稱", copyName(recipe, configuration.recipes)))?.trim();
  if (!name) return;
  if (configuration.recipes.some((row) => row.id.toLowerCase() === name.toLowerCase() || row.name.toLowerCase() === name.toLowerCase())) {
    throw new Error("已有同名 Recipe，請換一個名稱。");
  }
  const plan = planPresets({ ...recipe, id: "" }, name);
  const notes = savingNotes(plan);
  await writeRecipe(plan, { ...recipeWithTweaks(recipe, plan.names), name });
  await loadConfiguration();
  const created = configuration.recipes.find((row) => row.name === name);
  build.recipeId = created?.id || name;
  resetTweaks();
  renderBuildPage();
  announce("已另存為新 Recipe「" + name + "」。" + notes.join(""));
});

// ----- 設定：Build 前切換 Branch／Commit -----
$("branch-enabled").addEventListener("change", () => {
  localStorage.setItem(BRANCH_KEY, $("branch-enabled").checked ? "1" : "0");
  if (!$("branch-enabled").checked) {
    buildQueue = [];
    renderQueues();
  }
  renderBranch();
  announce($("branch-enabled").checked ? "已打開：Build 頁可以選 Branch／Commit。" : "已關閉 Branch／Commit 切換。");
});
renderBranch();

// Links that land on a specific spot of another page.
for (const link of document.querySelectorAll("[data-settings-go]")) {
  link.addEventListener("click", () => sessionStorage.setItem("br.settingsGo", link.dataset.settingsGo));
}
for (const link of document.querySelectorAll("[data-config-go]")) {
  link.addEventListener("click", () => sessionStorage.setItem("br.configTab", link.dataset.configGo));
}
