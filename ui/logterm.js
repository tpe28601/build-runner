"use strict";

/* 紀錄頁的 log 終端機：把 xterm.js 包成唯讀的 log 視窗。
 * 底色與一般文字跟著主題；其他顏色用 Windows cmd（Campbell）色盤，底色太淺時由 xterm 自動加深。
 * log 自己帶的 ANSI 顏色照原樣顯示；沒帶顏色的行才依內容上色。行號一律從 1 算，和後端相同。 */
(() => {
  const SCROLLBACK = 50000;     // 保留的畫面列數；一行太長會折成好幾列
  const CHUNK = 500;            // 一次交給終端機的行數，也是行號標記的間隔
  const SMOOTH_MS = 110;        // 收到的內容分散在這段時間內輸出，看起來是連續往下跑
  const PARTIAL_MS = 300;       // 沒有換行的最後一行（例如輸入提示）等多久就先顯示
  const CMD = {
    black: "#0c0c0c", red: "#c50f1f", green: "#13a10e", yellow: "#c19c00",
    blue: "#0037da", magenta: "#881798", cyan: "#3a96dd", white: "#cccccc",
    brightBlack: "#767676", brightRed: "#e74856", brightGreen: "#16c60c", brightYellow: "#f9f1a5",
    brightBlue: "#3b78ff", brightMagenta: "#b4009e", brightCyan: "#61d6d6", brightWhite: "#f2f2f2",
  };
  const RULES = [
    [/^\[Build Runner\] ━━/, "step"],
    [/\berror\b|\bfatal\b|- Failed -|\bfailed\b/i, "err"],
    [/\bwarning\b/i, "warn"],
    [/^- Done -|Build total time|\bsucceeded\b/i, "ok"],
    [/^Building \.\.\.|^\[Build Runner\]|^Active Platform|^GenFv|^Processing meta-data/, "info"],
  ];
  const CODES = { err: 1, ok: 2, warn: 3, info: 4, step: 4 };
  const SGR = /\x1b\[[\d;:]*m/g;
  // OSC／DCS 字串、CSI、其他 ESC 序列；只留下 SGR（顏色與粗體）。
  const ESCAPES = /\x1b[\]P^_X][^\x07\x1b]*(?:\x07|\x1b\\)?|\x1b\[[0-?]*[ -/]*[@-~]?|\x1b[ -/]*[0-Z\\^-~]?/g;
  // 保留 \b、\t、\r：和 cmd 一樣用來更新同一行的進度。
  const CONTROLS = /[\x00-\x07\x0a-\x0c\x0e-\x1a\x1c-\x1f\x7f-\x9f]/g;

  const clean = (text) => text.replace(ESCAPES, (code) => (/^\x1b\[[\d;:]*m$/.test(code) ? code : "")).replace(CONTROLS, "");
  const plain = (text) => clean(text).replace(SGR, "");

  function kindOf(text) {
    for (const [pattern, name] of RULES) if (pattern.test(text)) return name;
    return "";
  }

  /* 把一行轉成要寫進終端機的文字。from 之前的字已經先顯示過了。
   * state.colored：log 自己的顏色還沒重設，後面的行沿用（和 cmd 相同）。 */
  function paint(text, state, from = 0) {
    const kind = kindOf(plain(text));
    const ours = text.startsWith("[Build Runner]");
    let shown = clean(text.slice(from));
    const codes = shown.match(SGR);
    if (!ours && (codes || state.colored)) {
      if (codes) state.colored = !/\[(?:[\d;:]*;)?0*m$/.test(codes[codes.length - 1]);
      return shown;
    }
    const reset = state.colored ? "\x1b[0m" : "";
    state.colored = false;
    // 步驟標題不顯示工具自己的前綴，比較好讀。
    if (kind === "step" && !from) shown = shown.replace(/^\[Build Runner\] /, "");
    if (!kind) return reset + shown;
    const color = (state.bright ? 90 : 30) + CODES[kind];
    return reset + "\x1b[" + (kind === "step" ? "1;" : "") + color + "m" + shown + "\x1b[0m";
  }

  // ---- 顏色：主題變數可能是 rgba 或 color-mix，先畫成實色再給 xterm ----
  let pixel;
  function solid(...layers) {
    pixel ||= Object.assign(document.createElement("canvas"), { width: 1, height: 1 }).getContext("2d", { willReadFrequently: true });
    pixel.fillStyle = "#ffffff";
    pixel.fillRect(0, 0, 1, 1);
    const probe = document.createElement("i");
    probe.hidden = true;
    document.body.append(probe);
    for (const layer of layers) {
      probe.style.color = "";
      probe.style.color = layer;
      pixel.fillStyle = getComputedStyle(probe).color;
      pixel.fillRect(0, 0, 1, 1);
    }
    probe.remove();
    return "#" + [...pixel.getImageData(0, 0, 1, 1).data].slice(0, 3).map((value) => value.toString(16).padStart(2, "0")).join("");
  }

  const isDark = (hex) => {
    const [r, g, b] = [1, 3, 5].map((at) => parseInt(hex.slice(at, at + 2), 16));
    return r * 0.299 + g * 0.587 + b * 0.114 < 128;
  };

  function palette() {
    const background = solid("var(--tb-bg)", "var(--tb-surface-2)");
    const dark = isDark(background);
    return {
      dark,
      match: solid(background, "var(--tb-accent-soft)"),
      word: dark ? "#7a5c00" : "#ffe066",
      target: dark ? "#4a3a10" : "#f7e3a8",
      theme: {
        ...CMD, background, foreground: solid(background, "var(--tb-text)"),
        selectionBackground: dark ? "#ffffff40" : "#00000030",
        scrollbarSliderBackground: dark ? "#ffffff40" : "#00000040",
        scrollbarSliderHoverBackground: dark ? "#ffffff66" : "#00000066",
        scrollbarSliderActiveBackground: dark ? "#ffffff80" : "#00000080",
      },
    };
  }

  function create(host, { onFollow, onFind } = {}) {
    const gutter = document.createElement("pre");
    gutter.className = "log-gutter";
    gutter.setAttribute("aria-hidden", "true");
    const screen = document.createElement("div");
    screen.className = "log-screen";
    host.append(gutter, screen);

    const root = getComputedStyle(document.documentElement);
    let colors = palette();
    const term = new Terminal({
      scrollback: SCROLLBACK, disableStdin: true, convertEol: true, allowProposedApi: true,
      cursorInactiveStyle: "none", drawBoldTextInBrightColors: false, minimumContrastRatio: 4.5,
      fontFamily: root.getPropertyValue("--tb-mono").trim(),
      fontSize: parseFloat(root.getPropertyValue("--tb-fs-sm")) || 12.5, lineHeight: 1.3, theme: colors.theme,
    });

    let epoch = 0;              // reset 後，舊的寫入回呼要失效
    let queue = [];             // 還沒交給終端機的完整行
    let first = 1;              // 第一個保留行的行號
    let parsed = 1;             // 下一個要寫完的行號
    let inflight = 0;           // 已交給終端機、還沒解析完的行數
    let marks = [];             // 每 CHUNK 行一個標記：[xterm marker, 行號]
    let partial = "";
    let partialAt = 0;
    let shown = 0;              // partial 已經顯示的字數
    let follow = true;
    let wasBottom = true;
    let decorations = [];
    let paintState = { colored: false, bright: colors.dark };

    const buffer = () => term.buffer.active;
    const isStart = (row) => buffer().getLine(row)?.isWrapped === false;

    function reset(line = 1) {
      epoch++;
      queue = [];
      partial = "";
      shown = inflight = 0;
      paintState = { colored: false, bright: colors.dark };
      clearHighlight();
      for (const [marker] of marks) marker.dispose();
      marks = [];
      first = parsed = line;
      wasBottom = true;
      // 清除指令要排在還沒解析完的舊內容後面，所以用寫入的，不用 term.reset()。
      const mine = epoch;
      term.write("\x1bc\x1b[?25l", () => {
        if (mine === epoch) addMark();
        refresh();
      });
    }

    // ---- 寫入 ----
    function append(text) {
      const lines = (partial + text).split("\n");
      const before = partial;
      partial = lines.pop();
      if (lines.length) {
        queue.push({ text: lines[0], from: shown });
        for (let i = 1; i < lines.length; i++) queue.push({ text: lines[i], from: 0 });
        shown = 0;
      }
      if (partial && (lines.length || !before)) partialAt = performance.now();
      // 頁面在背景時不會輸出；只留得下 SCROLLBACK 列，更舊的不必補。
      if (queue.length > SCROLLBACK) {
        const keep = queue.slice(-SCROLLBACK);
        const rest = partial;
        const line = parsed + inflight + queue.length - keep.length;
        keep[0] = { text: keep[0].text, from: 0 };
        reset(line);
        queue = keep;
        partial = rest;
      }
    }

    function put(items) {
      const mine = epoch;
      const count = items.length;
      inflight += count;
      term.write(items.map((item) => paint(item.text, paintState, item.from) + "\n").join(""), () => {
        if (mine !== epoch) return;
        inflight -= count;
        parsed += count;
        addMark();
      });
    }

    function putPartial() {
      let end = partial.length;
      const escape = partial.lastIndexOf("\x1b");
      if (escape >= shown && !/^\x1b\[[\d;:]*m/.test(partial.slice(escape))) end = escape;   // 半截的控制碼等下一批
      if (end <= shown) return;
      term.write(paint(partial.slice(0, end), paintState, shown), refresh);
      shown = end;
    }

    function step(elapsed) {
      if (!term.element) return;
      if (queue.length) {
        if (inflight > CHUNK * 8) return;
        const count = Math.max(1, Math.ceil(queue.length * Math.min(1, elapsed / SMOOTH_MS)));
        const ready = queue.splice(0, count);
        while (ready.length) put(ready.splice(0, CHUNK));
      } else if (partial.length > shown && (shown || performance.now() - partialAt >= PARTIAL_MS)) {
        putPartial();
      }
    }

    // 立刻寫完手上的內容（跳行前要先有那一行）。
    function settle() {
      while (queue.length) put(queue.splice(0, CHUNK));
      return new Promise((resolve) => term.write("", resolve));
    }

    // ---- 行號與畫面列的對應：從最近的標記數過去 ----
    function addMark() {
      if (marks.length && parsed - marks[marks.length - 1][1] < CHUNK) return;
      const marker = term.registerMarker(0);
      if (marker) marks.push([marker, parsed]);
      prune();
    }

    function prune() {          // 已被擠出保留範圍的標記
      let gone = 0;
      while (gone < marks.length && marks[gone][0].line < 0) gone++;
      if (gone) marks.splice(0, gone);
    }

    function markBefore(test) {
      prune();
      let low = 0;
      let high = marks.length - 1;
      let found = null;
      while (low <= high) {
        const middle = (low + high) >> 1;
        if (test(marks[middle])) {
          found = marks[middle];
          low = middle + 1;
        } else {
          high = middle - 1;
        }
      }
      return found;
    }

    function lineOfRow(row) {
      const near = markBefore(([marker]) => marker.line <= row) || marks[0];
      if (!near) return first;
      let [{ line: at }, line] = near;
      while (at < row) if (isStart(++at)) line++;
      while (at > row) if (isStart(at--)) line--;
      return line;
    }

    function rowOfLine(line) {
      if (line >= parsed + (shown ? 1 : 0)) return -1;
      const near = markBefore((mark) => mark[1] <= line) || marks[0];
      if (!near) return -1;
      let [{ line: row }, at] = near;
      while (at < line && row < buffer().length - 1) if (isStart(++row)) at++;
      while (at > line && row > 0) if (isStart(--row)) at--;
      return at === line && isStart(row) ? row : -1;
    }

    const oldest = () => lineOfRow(0) + (isStart(0) ? 0 : 1);

    // ---- 捲動：在最底部就跟著跑，往上捲就停住 ----
    function syncFollow() {
      const bottom = buffer().viewportY >= buffer().baseY;
      if (bottom !== wasBottom) {
        wasBottom = bottom;
        if (follow !== bottom) {
          follow = bottom;
          onFollow?.(follow);
        }
      } else if (bottom && !follow && buffer().baseY > 0) {
        term.scrollLines(-1);     // xterm 在最底部一定會跟；退一列才停得住
        wasBottom = false;
      }
    }

    function setFollow(on) {
      follow = on;
      if (on) {
        term.scrollToBottom();
        wasBottom = true;
      } else {
        syncFollow();
      }
    }

    let refreshing = false;
    function refresh() {
      if (refreshing) return;
      refreshing = true;
      requestAnimationFrame(() => {
        refreshing = false;
        syncFollow();
        const top = buffer().viewportY;
        const last = parsed + (shown ? 1 : 0);
        const numbers = [];
        let line = lineOfRow(top);
        for (let i = 0; i < term.rows; i++) {
          const start = isStart(top + i);
          if (i && start) line++;
          numbers.push(start && line < last ? line : "");
        }
        gutter.textContent = numbers.join("\n");
      });
    }
    term.onRender(refresh);
    term.onScroll(refresh);

    // ---- 大小與主題 ----
    function fit() {
      if (!screen.clientWidth || !screen.clientHeight) return;
      if (!term.element) term.open(screen);
      const grid = term.element.querySelector(".xterm-screen");
      const width = grid.offsetWidth / term.cols;
      const height = grid.offsetHeight / term.rows;
      if (!width || !height) return;
      const cols = Math.max(20, Math.floor((screen.clientWidth - 16) / width));
      const rows = Math.max(3, Math.floor(screen.clientHeight / height));
      if (cols !== term.cols || rows !== term.rows) term.resize(cols, rows);
      gutter.style.font = term.options.fontSize + "px/" + height + "px " + term.options.fontFamily;
      if (follow) term.scrollToBottom();
      refresh();
    }
    new ResizeObserver(fit).observe(screen);
    document.fonts?.ready.then(fit);

    function retheme() {
      const next = palette();
      if (JSON.stringify(next) === JSON.stringify(colors)) return false;
      colors = next;
      paintState.bright = colors.dark;
      term.options.theme = colors.theme;
      host.style.backgroundColor = colors.theme.background;
      return true;
    }
    host.style.backgroundColor = colors.theme.background;

    // ---- 標示：搜尋結果與跳到的那一行 ----
    function clearHighlight() {
      for (const item of decorations) item.dispose();
      decorations = [];
    }

    function decorate(row, x, width, backgroundColor) {
      const marker = term.registerMarker(row - buffer().baseY - buffer().cursorY);
      const item = marker && term.registerDecoration({ marker, x, width, backgroundColor });
      if (item) decorations.push(item, marker);
    }

    // 一行裡的每個字在哪一格；中文字佔兩格，長行會折成好幾列。
    function cells(row) {
      let text = "";
      const at = [];
      do {
        const line = buffer().getLine(row);
        for (let x = 0; x < term.cols; x++) {
          const cell = line.getCell(x);
          if (!cell.getWidth()) continue;
          const chars = cell.getChars() || " ";
          for (let i = 0; i < chars.length; i++) at.push([row, x, cell.getWidth()]);
          text += chars;
        }
        row++;
      } while (buffer().getLine(row)?.isWrapped);
      return { text, at, end: row };
    }

    function highlight(lines, query = "", target = 0) {
      clearHighlight();
      const word = query.toLowerCase();
      for (const line of new Set(target ? [...lines, target] : lines)) {
        const start = rowOfLine(line);
        if (start < 0) continue;
        const { text, at, end } = cells(start);
        for (let row = start; row < end; row++) decorate(row, 0, term.cols, line === target ? colors.target : colors.match);
        const lower = text.toLowerCase();
        const index = word && lower.length === text.length ? lower.indexOf(word) : -1;
        if (index < 0) continue;
        // 同一列的相鄰字合成一段
        let from = at[index];
        let to = from;
        for (const cell of [...at.slice(index + 1, index + word.length), null]) {
          if (cell && cell[0] === from[0]) {
            to = cell;
            continue;
          }
          decorate(from[0], from[1], to[1] + to[2] - from[1], colors.word);
          from = to = cell;
        }
      }
    }

    function reveal(line) {
      const row = rowOfLine(line);
      if (row < 0) return false;
      follow = false;
      term.scrollToLine(Math.max(0, row - Math.floor(term.rows / 3)));
      wasBottom = buffer().viewportY >= buffer().baseY;
      refresh();
      return true;
    }

    // ---- 鍵盤：只看不輸入，放行瀏覽器快速鍵，保留捲動 ----
    term.attachCustomKeyEventHandler((event) => {
      if (event.type !== "keydown" || event.altKey) return false;
      const key = event.key.toLowerCase();
      const ctrl = event.ctrlKey || event.metaKey;
      const scroll = ctrl ? { home: () => term.scrollToTop(), end: () => term.scrollToBottom() } : {
        arrowup: () => term.scrollLines(-1), arrowdown: () => term.scrollLines(1),
        pageup: () => term.scrollPages(-1), pagedown: () => term.scrollPages(1),
        home: () => term.scrollToTop(), end: () => term.scrollToBottom(),
      };
      const action = scroll[key] || (ctrl && key === "a" && (() => term.selectAll())) || (ctrl && key === "f" && onFind);
      if (action) {
        event.preventDefault();
        action();
      }
      return false;
    });

    let last = performance.now();
    function frame(now) {
      step(Math.max(0, now - last));
      last = now;
      requestAnimationFrame(frame);
    }
    requestAnimationFrame(frame);
    reset();

    return {
      term, reset, append, settle, setFollow, reveal, highlight, retheme, fit, lineOfRow, rowOfLine,
      range: () => ({ first: oldest(), count: parsed - oldest() + (shown ? 1 : 0) }),
    };
  }

  globalThis.LogTerm = { create, paint, plain, kindOf };
})();
