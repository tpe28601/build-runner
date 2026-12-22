# Build Runner

在 Windows 本機執行建置流程，管理專案資料夾、參數、排程、產出物和建置紀錄。

[文件](https://tpe28601.github.io/Dev-Toolbox/build-runner) · [下載最新版](https://github.com/tpe28601/build-runner/releases/latest) · [CHANGELOG](CHANGELOG.md)

![Build Runner 主畫面](https://tpe28601.github.io/Dev-Toolbox/shots/build-runner/overview-1.png)

## 功能

- 把建置步驟存成 Recipe，選資料夾就能開始，多個工作自動排隊。
- 即時 log，自動標出真正的錯誤；結束代碼是 0 但 log 有建置錯誤時也會判定失敗。
- 匯入參數表，用 preset 套用常用組合，也可以只調整這一次。
- 建置成功後依規則收集、改名或壓縮產出物。
- 每日或每週排程，Build Runner 關閉時也會執行。
- 設定包可以分享 Recipe 和規則；AI 可以透過 MCP 啟動建置和讀 log。

## 需求

- Windows 10 或 11。
- Python 3.10 以上，只用標準函式庫。完整版自帶 Python。
- 選配：Git for Windows，用於 Git 狀態、worktree 和切換分支。

## 安裝與更新

- **透過 [Dev-Toolbox Hub](https://github.com/tpe28601/Dev-Toolbox)**：在「管理工具」安裝，更新也由 Hub 管理。
- **單獨使用**：到 [Releases](https://github.com/tpe28601/build-runner/releases/latest) 下載 ZIP，解壓後執行 `Run-Web.bat`。完整版自帶 Python；檔名有 `-lite` 的輕量版使用電腦上的 Python。有新版時頁首會出現下載圖示。

## 快速開始

1. 執行 `Run-Web.bat`，瀏覽器會開啟網頁（預設 port 8740）。
2. 在「Workspace」新增專案資料夾。
3. 在「流程 › Recipe」複製一個內建範例，改成自己的建置指令。
4. 到「Build」選資料夾和 Recipe，確認底部的指令後按「開始 Build」。

命令列：

```powershell
.\Run-CLI.bat workspace-add --name PlatformA --path 'C:\src\sample'
.\Run-CLI.bat run --workspace PlatformA --recipe 'Clean + Build' --dry-run
```

## 文件

- [常用操作](https://tpe28601.github.io/Dev-Toolbox/build-runner#常用操作)、[設定包](https://tpe28601.github.io/Dev-Toolbox/build-runner#設定包)、[疑難排解](https://tpe28601.github.io/Dev-Toolbox/build-runner#疑難排解)
- [CLI](https://tpe28601.github.io/Dev-Toolbox/build-runner#cli)、[MCP](https://tpe28601.github.io/Dev-Toolbox/build-runner#mcp)
- 開發參考：[規格](docs/SPEC.md)、[範例](examples)

## 資料存放位置

`%LOCALAPPDATA%\DevToolbox\build-runner\`。可以用環境變數 `DEVTOOLBOX_DATA` 或 `--data-dir` 換位置。

## 開發與測試

```powershell
py -3 -m unittest discover -s tests
```

## 授權

[MIT](LICENSE)。介面圖示來自 [Lucide](https://lucide.dev)（ISC 授權）。紀錄頁的終端機使用 [xterm.js](https://github.com/xtermjs/xterm.js) 6.0.0（MIT 授權，全文見 [THIRD_PARTY.txt](ui/THIRD_PARTY.txt)）。
