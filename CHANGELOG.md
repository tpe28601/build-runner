# Changelog

## [Unreleased]

- 讓工具在 Hub 裡用自己的瀏覽器執行緒（回應加 `Origin-Agent-Cluster: ?1`）：別的工具忙碌時，這個工具和 Hub 不會跟著停住。
- 建置結束但狀態檔存不進去時，歷史只會留一筆真正的結果。以前同一次建置會多出一筆「失敗」。
- 歷史檔暫時讀不到時，不再把「讀不到」當成「沒有紀錄」：Job 先結束、佇列照常往下跑，等讀得到再核對。歷史已有結果就用那一筆，沒有才補寫。以前成功的建置會多一筆「失敗」，狀態也停在失敗。
- 歷史檔裡有損壞的行時，仍找得到這次建置已寫入的結果。
- 歷史檔有編號格式不對的紀錄時，不再讓 Job 一直停在「執行中」、後面的排隊也不動。歷史頁會說明檔案有無效的紀錄。
- 歷史檔有損壞或格式不對的紀錄時，建置頁和工作區清單仍可使用，「上次結果」只看有效的紀錄。
- 較早結束的建置延後補寫歷史時，不再把較新的建置和它的 log 當成舊的刪掉。歷史一律照結束時間排列，保留筆數也照這個順序計算。
- 帶顏色的編譯錯誤和沒有顏色的一樣會被判成失敗，不再進入產出物打包。搜尋、Log 判讀和 AI 提示詞改用去掉控制碼的文字；畫面和下載的 log 仍保留顏色。
- log 裡的 `- Failed -` 後面不論還有多少輸出都會被記得，行號也是真正的那一行（以前只看最後 200 行）。每個步驟以自己最後一個標記為準：同一步驟重試成功算成功，後面步驟的 `- Done -` 不會蓋掉前面的失敗。
- 步驟輸出 CP950 中文時，不再認不出步驟分界，前面步驟的 `- Failed -` 會照樣判成失敗，不打包；重新開啟這種 log 時，Build Runner 自己寫的那幾行也不再是亂碼。
- 只有單獨一行的 `- Failed -`／`- Done -` 才算結果，`- Failed - 0 tests` 這類統計不再被當成失敗。
- 產出物規則新增「必須有這次建出的檔案」：只收這次建置寫入的檔案，舊檔會略過；一個都沒有、目的地寫不進去或 ZIP 檢查失敗時，Job 算失敗，也不留下半套檔案。訊息會說明建置步驟其實都完成了。內建的 BIOS ROM 打包規則預設打開；已儲存的規則維持原樣，要自己勾選。
- 沒有勾選的規則照舊收檔，但會標出哪些檔案不是這次建置寫入的。
- 每個套用產出物規則的 Job 會把收到的檔案和 `manifest.json`（完整 commit、分支、子模組、工作樹有沒有修改、每個檔案的大小與 SHA-256）存在自己的資料夾。用舊 Job 重新打包時只取這份，不再把目前工作區的檔案標成舊版本；沒有保存產出物的舊 Job 不能選。刪除歷史時會一起刪掉這份，另外交付出去的檔案不受影響。
- 判斷「這次寫入」時，改用產出物所在磁碟自己的時間，不再放寬 2 秒；不是必要的規則也會先記下舊檔，時間比較新的舊檔不會被當成這次建出的，之後也不能拿去套用必要規則。
- 檔案有重新寫入、但內容和建置前完全相同時照樣交付，並在 Job 上註明「無法確認是重新建出來的」（可能是重建結果相同，也可能只改了時間）。
- 建置途中來源 commit 改變，或子模組變成不是記錄的版本時，必要的產出物不交付、Job 算失敗；其他規則照常交付並註明。`manifest.json` 同時記錄開始和交付時的來源版本。
- 必要的產出物要先寫好 `manifest.json` 才交付；寫不進去時 Job 算失敗，不留下檔案。
- 預覽產出物之後檔案內容又改變時，不會複製，請重新預覽。
- 切換版本前先檢查只存在本機的檔案（未追蹤、被 `.gitignore` 忽略，或設成 assume-unchanged／skip-worktree 的修改）。目標版本會蓋掉它們時，Job 停在切換之前並列出檔名；一般切換、強制切換和 Workspace 頁的切換都一樣。以前強制切換會直接蓋掉。
- 這項檢查也包含：會一起更新的子模組（含巢狀，裡面被忽略的檔案也算）、原本是追蹤檔的位置改成資料夾或反過來的情況。要更新的子模組 commit 不在本機時，會先抓下來檢查再切換。
- 強制切換不再使用 `git switch -f`：先把同意丟棄的修改移到 Git 資料夾的 `build-runner-dropped`（保留 14 天，log 會寫位置）並逐檔核對，再用一般切換。檢查之後才存檔的修改會由 Git 擋下，切換失敗時移走的修改和暫存狀態會放回原處。
- 只暫存了子模組版本也算未提交的修改，強制切換前會列出來。
- `POST /api/jobs` 和 Workspace 的強制切換，有東西會被丟棄時一定要帶 `checkoutToken`，沒帶會回 409 並列出內容；沒有東西要丟時和以前一樣。
- Build 頁的檢查結果還沒回來時，不會再顯示「沒有衝突」，也不會送出。
- 沒收到送出的回應後重新整理網頁，再按一次也會找回原本那批 Job。
- 強制切換只丟掉開始 Build 時列出的修改。之後又改了檔案、暫存內容、目標分支，或本機分支多了沒推送的 commit，Job 會停下來要求重新確認。
- 重新建置強制切換的 Job 時，會依目前的檔案重新列出要丟棄的內容並再問一次；按取消時原本的 Job 不受影響。以前會沿用舊的同意，把後來的修改清掉。
- Job 會記錄建置時工作樹有沒有未提交的修改，顯示在 Job 卡片和 log；無法確認時會寫明，不會當成乾淨。
- 同一個 Git repo（含它的子模組）裡，要切換版本的 Job 和其他 Job 不再同時執行，不管誰先開始；以前先切換、後建置時會重疊，可能把兩個版本混在一起。兩個都不切換版本的 Job、不同 repo 的 Job 照舊並行。
- 排隊中的 Job 會依序擋住後面和它衝突的 Job，要切換版本的 Job 不會一直被後來的插隊。Build 頁會說明要等誰。
- 一次送出多個 Workspace 或目標時，全部建立成功才會開始；中途失敗（例如磁碟滿了）一個都不留。以前會留下前面幾個，再按一次就重複建置。
- 按「開始 Build」後沒收到回應，再按一次會拿到同一批 Job，不會多建一次；按鈕按下後確定成功，再按就是新的一次。CLI 的 `run --request-id` 和 MCP `start_build` 的 `requestId` 也能這樣重試。
- Git 一時沒回應、查不到 Job 屬於哪個 repo 時，會再查一次；還是不知道就和要切換版本的 Job 錯開執行，不再當成無關而同時跑。
- 送出已成立、但 Job 的檔案暫時被其他程式占用時，Job 仍會出現在清單，重送也拿得到完整的 Job；整批都就緒才開始，過期清理不會刪掉它們。
- 同一個 `requestId` 一次沒帶 preset、一次指定用參數表預設值時，會當成不同的送出並拒絕，不再回傳前一次的 Job。
- 狀態檔或設定檔剛好正在更新時去讀，會稍等再讀（最多 1 秒），`run --wait` 和網頁不再偶爾因為「Permission denied」中途報錯。
- Build Runner 啟動失敗時（例如 port 被占用），不再先執行排隊中的 Job，也不會動到佇列。
- 送出已成立、但 Job 沒能啟動或程式剛好關閉時，下次開啟 Build Runner 或畫面更新會接著執行排隊中的 Job。

## [0.7.1] - 2026-12-23

### 紀錄頁的 log 改用終端機元件（xterm.js）

- 輸出像在 cmd 視窗一樣連續往下跑，看 log 時 Hub 不再卡頓。底色與一般文字跟著主題，其他文字用 cmd 的顏色：error 紅、warning 黃、完成綠、Building 與步驟標題藍；太淺的顏色會自動加深到看得清楚。
- log 自己帶的顏色碼會照原樣顯示；進度列（同一行一直更新）也和 cmd 一樣顯示最新內容。
- 一開啟就載入最近 20,000 行（原本 2,000），畫面最多保留 50,000 列（原本 5,000 行）。更舊的行仍可用搜尋或「Log 判讀」跳過去。
- 往上捲就停住，捲回最底會繼續跟著跑；可用 PageUp／PageDown／Home／End 捲動，Ctrl+F 跳到搜尋框，選取後 Ctrl+C 複製。
- CSP 的 `style-src` 加上 `'unsafe-inline'`（xterm.js 需要），程式碼仍只允許自己的檔案。

### 修正

- 紀錄頁的「執行與排隊」不會再出現兩組：執行中和排隊中的 Job 集中在最上面，其他依結束日期分組，同一天只有一組。
- 紀錄頁標頭對齊：「停止／重新建置／.log」和標題同一列，指令框右邊和按鈕切齊，複製圖示對齊第一行指令。
- error／fail／warning 按鈕、執行中膠囊、參數標籤和幾處小圓角改成跟著主題（紙本是方角）。

## [0.7.0] - 2026-12-18

### 介面改版（ui-kit 4.0）

- **6 個分頁**：總覽／Build／紀錄／Workspace／流程／設定。歷史管理移到「紀錄」底下，工作排程移到「流程」底下。頁首改成 ui-kit 4.0 appbar，嵌在 Hub 時跟著 Hub 的風格。
- **Build 頁三段式**：1 選哪一包（記得上次選的資料夾，卡片顯示「上次 X」）→ 2 怎麼建（Recipe 卡片，自動帶入這一包上次用的）→ 3 這次的調整。底部固定列即時顯示實際要跑的指令、衝突檢查與「開始 Build」；有需要確認的警告時按鈕變成「仍要開始」。
- **這次的調整（一次性快速設定）**：Recipe 原本的參數與參數表帶出的參數都能按 × 這次不帶（刪除線，可加回）；可從參數表搜尋加參數，或直接打額外參數；產出物可關掉、換規則或填這次的目的地。「存回 Recipe」「另存成新 Recipe」可把參數增減與產出物規則固定下來。
- **Branch／Commit 切換預設關閉**：到 設定 › 執行與 Build 打開後，Build 頁才出現選目標與佇列。
- **看得到實際指令**：總覽的 Job 卡片、最近結果表格與紀錄頁都列出每一步實際執行的指令（含這次加減的參數），▶ 標示正在跑的步驟，可一鍵複製。
- **紀錄頁**：左邊 Job 清單（搜尋、執行中／失敗／成功），右邊 Job 標頭＋Log／AI 分析分頁。
- **Log 即時又有顏色**：執行中每 0.3 秒更新；error 紅、warning 黃、Building 藍、完成綠；每一步開頭有分隔列寫出該步指令。
- 原生 confirm／prompt 換成 ui-kit 對話框。

### 建置

- `POST /api/jobs`（與 `/jobs/check`）新增 `tweaks`（每個啟用步驟要拿掉的 argv 位置與要加的參數）與 `artifactDest`（這次的產出物目的地，套用到規則組每條規則，不改存檔）。Job 紀錄會保留 `tweaks`、`artifactDest`、`stepNames`。
- 每一步開始時在 build.log 寫入 `[Build Runner] ━━ 第 n／m 步 · 名稱 ━━ 指令`。
- 子程序預設 `PYTHONUNBUFFERED=1`，Python 建置腳本的輸出不再整塊延遲寫入 log。

### 修正

- **建置失敗卻顯示成功**：以前只看結束代碼，腳本失敗後仍回傳 0 就會顯示「成功」。現在也看 log：有編譯、連結、make 或 EDK II 工具格式的錯誤（例如 `GenFv: ERROR 3000`、`error 7000`），或結尾是 `- Failed -`，就算失敗，並寫出是 log 第幾行。這時不會複製產出物。腳本自己印的 `ERROR:` 或 Python traceback 只列在分析裡，不會改變結果。
- **「另存成新 Recipe」存了跟原本一樣**：參數表的改動以前不會存進去，畫面也沒有說明。現在「另存成新 Recipe」和「存回 Recipe」會把這些改動存成同名的 preset，並讓新 Recipe 直接使用；額外參數打了但還沒按 Enter 的也會一起存。
- **Build 頁又能選 preset**：改版時漏掉的選單加回「怎麼建」，可選 preset、照 Recipe 或不用 preset，也可以「另存目前參數為 preset」。
- 「執行中」的閃爍燈號改成一秒只重畫兩三次（ui-kit 4.0.1）。原本的平滑動畫會讓整頁以螢幕更新率不停重畫，一直吃 GPU。

## [0.6.1] - 2026-11-27

### Workspace 短路徑

- **建議短路徑由 Workspace 名稱產生**：例如名稱 `Sample_2026 PlatformA` 會建議 `WS-Sample_2026_PlatformA`。名稱中的空白與英文數字、`._-` 以外的字元轉為底線並截斷至 60 字元；消毒後為空的名稱（例如純中文）退回 `WS-<8 碼識別碼雜湊>`。與同一磁碟上其他 Workspace 的建議或已設定短路徑撞名時自動附加識別碼後綴區隔。改名後建議值會跟著更新，已設定的短路徑不受影響。

### 產出物規則

- 產出物編輯頁新增收合式「可用變數」提示，列出目的地、改名與 ZIP 檔名可用的變數、每檔限定項目與值消毒規則。

## [0.6.0] - 2026-11-26

### 建置流程與 Git

- **建置前 Checkout**：Build 頁可指定本機分支、遠端分支或 Commit SHA。選定目標後可設定 Submodule update、先 fetch origin 或強制切樹。留空則建置工作區目前的修訂。
- **分支與 Commit 佇列**：依 ref 資料夾瀏覽分支，或用名稱、作者、SHA、Commit 訊息搜尋。可勾選多個分支或 Commit，調整順序後依序建置。縮小選擇視窗與佇列的字級，修正長 Commit 標題把欄位撐開的問題。
- **同一資料夾依序建置**：同一 Workspace 資料夾的工作依排隊順序執行。指定 Checkout 目標時，也會與同一 Git repo 的其他 worktree 工作錯開。不同 repo 的工作可依併發上限平行執行。
- **選用強制切樹**：勾選時會要求確認。執行後會丟棄已追蹤檔案的未提交變更。選到遠端分支且本機已有同名分支時，會將該本機分支重設為對應的遠端追蹤分支。
- **Workspace 建置短路徑**：可填入自訂路徑，或一鍵使用依 Workspace 產生的建議位置。建置時會建立或重用 Windows 目錄 junction，縮短建置工具使用的工作路徑。
- **簡化 Workspace 卡片**：移除「重新整理 Git」、「Pull ff-only」與切換分支操作。卡片會顯示本機 Git 狀態，建置目標在 Build 頁設定。

### 產出物與 Recipe

- Build 頁可直接選擇或停用本次建置的產出物規則，也可以將選擇另存為新 Recipe。指令預覽下方會列出檔案比對樣式、目的地與 ZIP 設定。
- 產出物規則可複製檔案、複製檔案並建立 ZIP，或只建立 ZIP 並保留來源子目錄。
- 成功建置並取得產出物後，可從總覽或 Log 開啟產出目錄。若有多個位置，可以先選擇要開啟的目錄。
- 已儲存的 Recipe 與產出物規則組可複製後另存，方便沿用現有設定。

### 整合與修正

- Web 服務啟動時會在資料目錄寫入 `listener.json`，供其他本機工具查詢實際位址與連接埠。
- 建置、衝突檢查、Recipe、參數表與 Workspace 的錯誤訊息改為台灣正體中文。
- 修正由 Hub 啟動時自動檢查更新收到 403 的問題。

## [0.5.4] - 2026-11-15

- 獨立版更新儲存在啟動資料夾下的 `updates/`。搬移整個資料夾時會保留目前版本。
- 從 Hub 的工具資料夾直接啟動時，會使用同一份 Hub 更新目錄。

## [0.5.3] - 2026-11-15

- 修正：玻璃主題下，下拉選單展開後的選項看不清楚；選項改用不透明的頁面底色與一般文字顏色（同步 ui-kit）。

## [0.5.2] - 2026-11-15

- 嵌入時跟隨 Hub 共用主題，玻璃分頁列、主要面板、設定包對話框與通知使用一致外觀。
- 獨立開啟使用石墨深淺色，通知在沒有內容時會隱藏。

## [0.5.0] - 2026-11-13

### 新增

- **設定包匯出／匯入**（`.brpack.json`，`format: build-runner-pack`，`version: 1`）：Recipe、參數表、preset、產出物規則可逐項勾選匯出成單一 UTF-8 JSON，不含 Workspace 路徑；匯出時對絕對路徑與目前使用者名稱提出警告。
  - Web：**流程設定** 右上角新增「匯出設定包」與「匯入設定包」對話框。匯入會先驗證格式與版本，列出新增與名稱重複的項目，逐項選擇覆蓋／改名（自動加 `-2`）／略過後才寫入。
  - 覆蓋前把原檔備份到 `backups\pack-import-<時間>\`；改名的參數表或產出物規則會同步改寫設定包內 Recipe 與 preset 的引用。
  - preset 隨設定包獨立傳遞，可併入既有參數表；所屬參數表不存在時略過並提示。Recipe 引用的參數表、產出物規則或 preset 不存在時也會提示。
  - CLI：`export-pack --out <檔> [--recipe …] [--paramset …] [--preset 表/preset …] [--artifact-rule …] [--all]`、`import-pack <檔> [--on-conflict overwrite|rename|skip] [--dry-run]`；有名稱重複又未指定處理方式時不寫入並回傳 exit code 4（`CONFLICT_DECISION_REQUIRED`）。
  - API：`GET /api/packs/inventory`、`POST /api/packs/export`、`POST /api/packs/preview`、`POST /api/packs/import`（需 `confirm: true`）。
- 範例 `examples/sample.brpack.json`；測試 `tests/test_packs.py`（round-trip、三種衝突處理、逐項決定、壞檔、dry-run、CLI）。

### 變更

- **切換分支改用自製下拉清單**：原本的 input＋`<datalist>` 在 Chromium 會畫成深色泡泡、只列出符合目前值的一筆；改成與 select 選單同外觀的清單（深淺色皆可），分「本地」「遠端」兩組，預設帶入並標示目前分支，仍可輸入關鍵字過濾；方向鍵移動、Enter 選取並切換、Esc 關閉，右側箭頭可展開全部分支。
- **流程設定 → 參數表與 preset 可瀏覽完整參數清單**：選參數表後在摘要下方列出全部參數，依分組可展開／收合（預設展開第一組，另有「全部展開／收合」），每組標題附筆數；每列顯示旗標、類型（開關／帶值／選項及可選值）、說明與使用它的 preset 標籤。可搜尋旗標與說明（顯示「顯示 x / y 項」並自動展開命中的組），也可只看某個 preset 設定的參數與值。唯讀，不在此編輯。
- 文件與測試裡的平台專屬字樣改為中性寫法（「OEM 平台」、測試資料夾 `OemPkgs`）。
- `tool.json` 說明改為中文。
- 新增 `recipes.validate()`，供設定包匯入檢查 Recipe 結構。

## [0.4.8] - 2026-11-13

### 新增

- **Workspace 卡顯示進行中的 Git 操作**：`git_state()` 偵測各 worktree 的 gitdir 內 `rebase-merge|rebase-apply`／`REVERT_HEAD`／`CHERRY_PICK_HEAD`／`MERGE_HEAD`／`BISECT_LOG` 標記檔，新增 `gitOperation` 欄位，卡片顯示紅色標章（如「Revert 進行中」）。Git 在 revert／cherry-pick／rebase 未完成時**拒絕任何分支切換**，以前只能按了切換失敗才知道；偵測沿用既有 `rev-parse` 行程順帶取 `--absolute-git-dir`，零額外 Git 行程。
- **強制切換分支**：切換分支區新增「強制」核取方塊，送出 `force: true` 後端改走 `git checkout -f`（local）／`git checkout -f --track`（remote）。選 `checkout -f` 而非 `switch --discard-changes` 是因為後者對 sequencer 擋鎖一樣被拒（實測）；代價是**未提交的追蹤檔案變更永久丟棄**、進行中的 revert／cherry-pick／rebase 被取消（untracked 檔保留），confirm 文案對此明確警告；偵測到進行中操作而未勾強制時，確認框會先提示 Git 會拒絕並建議在終端機以 `--quit` 結束該操作以保留變更。

### 變更

- 分支切換的 Git 行程逾時從 10 秒放寬為 600 秒：大型 monorepo（整樹 checkout）切分支常超過 10 秒。

## [0.4.7] - 2026-11-13

### 新增

- **Workspace 卡「切換分支」改為可直接搜尋的輸入框**：分支動輒上百條且名稱很長，原本的原生 select 難找。現在是 input＋datalist：直接輸入關鍵字即由瀏覽器即時過濾（含子字串比對），Enter 或按「切換」送出。候選顯示去 `refs/heads|remotes` 前綴的短名，送出前解析回完整 ref（貼上完整 ref 亦可；local／remote 同名優先 local；不在清單時提示先「重新整理 Git」）。
- **切換分支後詢問是否更新 Submodule**：切換成功後跳出詢問（`git submodule update --init --recursive`，新 Git action `submodule`，30 分鐘上限、需 confirm）。只有 repo 查得「有 submodule」或查不到時才詢問，無子模組的 repo 不打擾；選擇即執行，不預設跑。409「已有 Git 工作正在執行」現在會附帶當前動作名（如 checkout／submodule）。

### 修復

- **Git 逾時的錯誤訊息不再誤報「找不到 Git」**：`workspaces.git()` 原本把 `TimeoutExpired` 與 `OSError` 混在同一個 `GIT_UNAVAILABLE`；現在逾時獨立為 `GIT_TIMEOUT`，並提示背景可能仍有 Git 行程（與殘留的 `index.lock`）。

## [0.4.6] - 2026-11-13

### 修復

- **產出物規則「Build 產出資料夾」的資料夾挑選器跟隨資料來源**：規則選「資料來源＝Repo 根」時，📁 挑選器原本仍鎖在 Workspace 根瀏覽（`/api/browse` relative 模式只認 Workspace），而 OEM 平台的 `Build\` 產出在 repo 根、Workspace 外面，根本走不到，只能手動打字。現在挑選器會以 `anchor: "repo"` 請求，後端把瀏覽範圍錨到 `git rev-parse --show-toplevel` 的工作樹頂層（Workspace 不是 checkout 時退回 Workspace 根），選取的資料夾依 repo 根轉成相對路徑寫回；選單與非 relative 瀏覽行為不變，超出範圍仍被擋下。

## [0.4.5] - 2026-11-13

### 新增

- **產出物規則可錨定到 repo 根**：每條規則新增 `root`（`workspace` 預設，或 `repo`＝`git rev-parse --show-toplevel` 的工作樹頂層）。OEM 平台的 Workspace 是平台資料夾（`builda.bat` 所在）但 `Build\` 產出在 repo 根，原本被鎖在 Workspace 內的 glob 因此挑不到檔；改用 `root: "repo"` 後可直接挑 `Build/DT/<平台>/RELEASE_CLANGPDB/ReleaseBIOS/*.rom`。 glob 仍不得含 `..`、盤符或絕對路徑（不得逃出錨點），相對 `dest` 落在錨點下、絕對路徑照舊。規則編輯器加「資料來源」選單，內建 BIOS ROM 打包規則改採 `root: "repo"`。

### 變更

- **Workspace 列表秒開**：`GET /api/workspaces` 不再跑 `git status`（幾十 GB 的 repo 會卡好幾秒），「有未提交變更／工作樹乾淨」改由新端點 `GET /api/workspaces/dirty`（最多 4 併發檢查各 Workspace）在背景補齊；同一時間只會有一輪掃描。
- **總覽 Job 卡移除「送 Enter」按鈕**：手動送 Enter 改由 Log 頁偵測到提示時的「按 Enter 繼續」橫幅與 MCP `send_enter` 承擔；API 與自動跳過不受影響。

## [0.4.4] - 2026-11-13

### 新增

- **Job 重新建置**：`POST /api/jobs/<id>/restart`（需 `confirm: true`）用原 Job 的執行計畫（含參數與產出物規則）建立新 Job，從第一步重新執行；執行中或排隊中的 Job 會先停止，原 Job 與 log 保留，並以 `restartedFrom`／`restartedAs` 互連。重複送出採冪等，回傳已建立的新 Job。總覽卡片與 Log 頁新增停止／重新建置按鈕。
- **AI 分析「錯誤附近」可選錯誤行**：可指定錯誤行與前後行數（各 0–1000），錯誤行選單從搜尋結果每頁 100 筆分頁載入；未選時仍以判讀出的根本錯誤為中心。
- **內建 Clean + Build + Package Recipe 與 BIOS ROM 產出物規則**：建置成功後依內建規則整理 ROM 並壓縮；兩者唯讀，可在流程設定頁複製或載入為可編輯的複本。產出物編輯器新增「Build 產出資料夾（相對 Workspace）」欄位，儲存時自動合成完整 glob。
- **工作排程獨立成頁**；設定頁保留通知、AI 與歷史保留。

### 變更

- 每個 build 步驟改在隱藏的新主控台執行，讓不經 cmd.exe 的步驟也有可注入 Enter 的真實主控台；停止工作與 git 查詢不再閃出視窗。
- Log 判讀摘要改為可摺疊；Log 查看區可拖曳右下角調整高度；Workspace 與 Build 的選取卡片整卡可點；功能說明改為單一對話框按鈕。
- 與內建同名的自訂 Recipe：依名稱查詢一律先解析到使用者檔案，內建只透過 `@builtin:` ID 或無同名檔案時命中，自訂流程不會被內建遮蔽。

## [0.4.3] - 2026-11-12

### 變更

- 頂部改用與 Git Ref Manager 一致的兩列配置，顯示實際 port 與連線狀態，並使用圖示按鈕切換主題。

## [0.4.2] - 2026-11-12

### 變更

- **AI 分析預設關閉**：新增設定頁「AI 分析設定」顶部的「啟用 AI 分析功能」開關（預設關）。關閉時 Log 頁的 AI 面板與歷史頁的「AI 分析」按鈕都隱藏，`POST /api/jobs/<id>/ai`（含預覽與複製提示詞）回傳 409 `AI_DISABLED`；讀取已儲存結果的 GET API 不受影響，重新開啟開關後仍可檢視與繼續分析。關閉開關不會中止已經在跑的分析，進行中的任務會照常完成並儲存。打開開關後所有功能與原本相同。

## [0.4.1] - 2026-11-12

### 新增

- 送 Enter 改為雙通道：除了寫入 stdin pipe（`\r\n`），runner 也會 `AttachConsole` 附加到 build 步驟行程樹的主控台，以 `WriteConsoleInput` 注入 VK_RETURN。`getpass` 類提示（如 `Enter Your Username:`）直接從主控台讀字元、題目也不進 log，過去只有 pipe 通道會漏掉這種提示；現在任一通道送達即算成功。自動模式、手動「送 Enter」按鈕與 MCP `send_enter` 都走同一雙通道。

### 修正

- 跑測試時偶爾彈出「啟動 `git -C ... log -1 ...` 時發生錯誤 0x800700E8」：機器 global git config 啟用 GPG 簽章（`commit.gpgsign=true`）時，測試裡的裸 `git commit` 會觸發 gpg→pinentry 密碼對話框，無人應答導致簽章失敗並在 OS 層彈訊。測試建倉庫的 commit 一律加 `-c commit.gpgsign=false`，不再依賴執行環境的 git 設定。
- `workspaces.git()` 容錯放寬：git 行程啟動階段的任何 OS 錯誤（不再只有找不到 git）都降級為「無 git 資訊」， Workspace 徽章缺資料但不會拖垮整個 Job。

## [0.4.0] - 2026-11-12

### 新增

- 互動提示送 Enter：Build 停在 `Enter Your Username:`、`Enter password for ...:`、`Enter passphrase for ... (enter to skip):` 時不再卡死。
  - 自動模式（預設開）：runner 偵測到 log 尾端停在上述提示且輸出停止 1.5 秒後自動送 Enter（寫入 `\r\n` 讓工具以空回答略過）；每 Job 上限 5 次、冷卻 2 秒（連續提示可在數秒內全數放行），超過放棄並在 log 記錄 `too many input prompts`。設定頁「互動提示」可關閉。
  - 手動模式：執行中 Job 的卡片新增「送 Enter」按鈕，log 頁偵測到提示時顯示橫幅與「按 Enter 繼續」按鈕；不受自動開關影響。
  - MCP 新增 `send_enter` 工具；API 為 `POST /api/jobs/<id>/enter`（非執行中回傳 409）。
- 設定 API 新增 `autoSkipPrompts`（布林，預設 true）；非布林值回傳 400 `INVALID_PROMPT_SETTING`。

### 變更

- Build 步驟的 stdin 由 `DEVNULL` 改為 `PIPE`：過去靠 EOF 自行略過的工具，現在改由自動偵測與手動按鈕處理提示。

## [0.3.0] - 2026-11-11

### 新增

- AI 分析可選 log 範圍：提示詞的 log context 支援「錯誤附近 ±40 行（預設）／尾端 200 行／完整 log（自動截尾）／自訂起訖行號（上限 20000 行）」；新增「預覽提示詞」按鈕，送出前可先檢查實際代入的內容與字元數。
- log 下載：log 頁新增「下載 .log」連結，`GET /api/jobs/<id>/log?download=1` 以 `Content-Disposition: attachment` 送出，檔名為 `<workspace>-<branch>-<job前8碼>.log`（非 ASCII 字元自動取代）。
- 第二個內建 Recipe「Clean + Build (-nou)」：Clean 為 `builda.bat -cleanall -nou`、Build 為 `builda.bat -r -nou`，與原內建一樣唯讀，可用「複製成自己的 Recipe」編輯。

### 變更

- 內建 Recipe「Clean + Build」的 Clean 步驟改為 `builda.bat -cleanall`（原 `builda.bat cleanall`，與 builda.bat 旗標一致）。

### 修正

- 歷史頁「根本錯誤」欄：建置成功的紀錄不再顯示 triage 誤判的雜訊文字（改顯示「—」）；長錯誤文字以 2 行截斷，完整內容移到 title 提示，表格行高不再被撐爆。

## [0.2.0] - 2026-11-11

### 變更

- 歷史刪除語意：刪除紀錄時連同該 Job 的 `jobs/<id>/` 資料夾（含 `build.log`、AI 回答）一併移除，log 頁下拉選單立即同步消失；移除「一併刪除 log」勾選框。執行中或進行 AI 分析的 Job 會被擋下（409）。
- 保留規則（retention）與孤兒掃描會連同脫群的 Job 目錄一起清理，避免 `jobs/` 目錄無限累積。

### 修正

- 開啟已完成或長篇 log 不再整份重播：首屏改用檔尾 `?tail=` 讀取，卡頓問題解除。
- `search`／`triage` 增加依檔案大小與修改時間失效的快取，重複掃描同一大 log 不再每次全文重讀。
- DOM 保留窗由 20000 行降為 5000 行，長 log 捲動更順。

### 新增

- 寬螢幕配置：移除 `.shell` 的 1200px 上限，內容隨視窗撐滿，左右 padding 改 clamp 響應式。

## [0.1.0] - 2026-11-11

### 新增

- Windows Web、CLI 與 MCP 入口，共用 Workspace、Recipe、建置佇列、log 和歷史。
- 內建 Clean + Build Recipe，依序執行 `builda.bat cleanall` 和 `builda.bat -r`。支援參數表匯入、preset、衝突檢查和指令預覽。
- 增量 log、搜尋及錯誤判讀；產出物預覽、命名、複製與 ZIP。
- 歷史篩選、匯出、保留規則、通知與 Windows 工作排程。
- AI 提示詞複製、OpenCode 和相容端點分析；可取消並保存回答。
- Hub 自動掃描與嵌入模式。各分頁提供功能說明，操作回饋以浮動通知顯示。
