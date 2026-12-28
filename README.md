# Reveal.js Teams

一份簡報、一條持久化 Session、一個團隊共享 Agent。成員在同一個工作區提出方向，Pi Durable 負責從零建立投影片、改寫、增刪及調整順序。服務負責確認頁面、發佈變更並記錄 Git 版本。

## 執行

請在受信任的環境使用。顯示名稱與匿名 ID 用於協作辨識，沒有登入或成員權限隔離。團隊對話、簡報內容和專案規則會送到設定的模型服務。簡報可能包含可執行的 HTML，請勿公開部署或載入不可信的內容。

複製 `.env.example` 為 `.env` 並設定 `TEAMS_API_KEY`。預設模型為 `muse-glimmer`，端點必須支援 OpenAI Chat Completions 串流與工具呼叫。請勿提交金鑰。

使用 Docker 可執行 `docker compose up --build`，資料保存在 `teams-data`。本機執行需 uv、Node.js 24、npm、Git 與 curl。

```sh
uv sync --locked --no-dev
npm ci --prefix durable --ignore-scripts
curl -fL https://registry.npmjs.org/reveal.js/-/reveal.js-5.2.1.tgz -o reveal.tgz
uv run --locked --no-dev python -m revealjs_teams.install_reveal reveal.tgz
uv run --locked --no-dev uvicorn revealjs_teams.app:app --host 127.0.0.1 --port 8000
```

uv 依 `.python-version` 使用 Python 3.12。用 `uv add` 管理執行依賴，開發工具用 `uv add --dev`，一併提交 `pyproject.toml` 和 `uv.lock`。Pi Durable 的 Node.js 依賴由 npm 管理。

每個資料目錄只執行一個服務實例及一個 Uvicorn worker。同一份簡報由一個寫入佇列處理，不同簡報可同時進行。

## 專案結構

Python 套件位於 `src/revealjs_teams/`，請從儲存庫根目錄啟動服務。

- `app.py` 組裝 FastAPI，`api/` 分別處理專案、指令、參考資料與網頁路由。`schemas.py` 定義請求格式。
- `worker.py` 執行與復原佇列，`state.py` 保存狀態，`planning.py` 管理排程。
- `agent.py` 串接 Pi Durable 並驗證修改，`mentions.py` 解析頁面引用。
- `workspace.py` 管理簡報檔案與播放頁，`history.py` 處理 Git 版本。
- `templates/` 包含桌面介面與 Agent 規則。Node.js 執行程式位於儲存庫根目錄的 `durable/`。

## 桌面協作

1. 開啟[簡報首頁](http://127.0.0.1:8000/)，輸入顯示名稱。建立簡報後將工作區網址 `/p/{slug}/edit` 分享給團隊。
2. 在「團隊對話」描述主題、聽眾與重點，按 Ctrl 或 ⌘ 加 Enter 送出。工作區起初沒有投影片，第一版由 Agent 建立。處理中仍可送出下一個要求。
3. 預設將最新簡報交給 Agent。預覽目前停留的頁面不會限制修改範圍。要指定頁面可輸入 `#` 搜尋頁碼或標題，用方向鍵及 Enter 選取。可組合 `#3 #7`、`#3-8` 或 `#all`。純文字井字號請寫成 `\#`。
4. 「唯讀討論」會接續相同對話，只開放讀取工具。點對話中的提交編號或「版本」的「查看差異」可檢查修改。`@` 保留給未來的檔案引用，目前視為一般文字。
5. 「檔案與規則」可存放參考檔案與設定團隊規則。目前不會將上傳的檔案內容自動送給模型。播放網址為 `/p/{slug}/`，下載的 ZIP 僅包含簡報，可用靜態 HTTP 伺服器播放。

## 排隊與資料保存

- 桌面版在第一次輸入頁面引用時固定版本。伺服器用該版的頁面清單解析穩定 ID，執行前再核對最新版。原第 2 頁移到第 3 頁時，畫面會顯示 `#2 → #3`。已刪除的頁面需重新指定。
- 同頁修改由 Git 三方合併。重疊修改與刪除已變更頁面會暫停整筆要求，提交者可取消或依最新版重試。其餘要求繼續處理。Agent 可建議調整接續最多八筆、指定頁面互不重疊的編輯順序。
- 在 `TEAMS_DATA` 下，每份簡報有一個 `workspaces/{slug}/` Git 工作區、一份 `state/{slug}.json` 佇列與一個 `state/pi-sessions/{slug}/team.sqlite`。每次喚起 Pi Durable 都會開啟同一個根對話。服務將本輪最新頁面和 ID 對應提供給模型，依工具結果檢查修改範圍，在隔離的副本上套用，實際有變更才提交。
- 服務重啟時以 Git 命令 ID 辨識已提交的工作。尚未完成的 Agent 要求需原提交者確認重試。請停機後備份整個資料目錄。此版本未提供舊工作區、舊 Session 或舊佇列的自動移轉。

## 多人瀏覽器驗證

在獨立測試服務上執行下列腳本。它會透過設定的模型端點產生請求，使用三個獨立瀏覽器身分確認空白開局、插頁期間的頁面引用、跨成員對話、版本差異與 ZIP 播放。成功後只刪除該次建立的測試簡報。

```sh
uv sync --locked
uv run --locked playwright install chromium
uv run --locked python tests/browser_smoke.py
```

可用 `TEAMS_TEST_URL` 指定服務，或用 `CHROMIUM_BIN` 指定已安裝的瀏覽器。
