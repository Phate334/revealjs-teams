# Reveal.js Teams

為受信任團隊設計的單機簡報編輯器，開發進度見 [issue #1](https://github.com/Phate334/revealjs-teams/issues/1)。每份簡報都有自己的 Git 儲存庫、命令佇列和對話。編輯器、播放連結與 ZIP 共用同一份 `presentation/`。

## 在本機啟動

使用 Python 3.12、Git 和 curl。預設只需要一個 Uvicorn worker，請勿啟用多個 worker 或共用資料目錄給多個服務實例。

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
curl -fL https://registry.npmjs.org/reveal.js/-/reveal.js-5.2.1.tgz -o reveal.tgz
python install_reveal.py reveal.tgz
TEAMS_AGENT_BACKEND=local python -m uvicorn app:app --host 127.0.0.1 --port 8000
```

安裝程式會核對 Reveal.js 封裝的 SHA-256。也可以執行 `docker compose up --build`，預設綁定本機的 8000 埠，資料保存在 `teams-data` volume。Docker 映像未包含 Pi。

可複製 `.env.example` 為 `.env`，環境變數優先。請勿提交實際金鑰。設定 `TEAMS_AGENT_BACKEND` 時可選以下模式。

| 模式 | 行為 |
| --- | --- |
| local | 離線模擬。將文字附加到選取頁面，未指定頁面時可列出參考資料或新增頁面。 |
| pi | 需另外提供支援範例參數的 Pi CLI。使用專案專屬 session 目錄和 ID，每次都帶入最新規則。 |
| http | 將指定頁面與指令送到 `TEAMS_API_BASE_URL`，使用 `TEAMS_API_KEY` 和 `TEAMS_MODEL`。未指定頁面時產生新頁面。 |
| auto | 預設依序檢查 Pi、HTTP 金鑰，否則使用本機模擬。 |

**僅供受信任環境使用。** 顯示名稱和匿名 ID 供協作辨識，沒有登入或權限隔離。簡報可執行主動內容。請先確認模型端點和資料傳輸範圍。服務只從暫存目錄發佈通過檢查的檔案，無法限制外部 Pi 行程的所有作業系統存取。請在有適當隔離的環境執行，勿對外公開或載入不受信任的內容。

## 操作

1. 開啟 [簡報首頁](http://127.0.0.1:8000/)，首次輸入顯示名稱。建立簡報時分別填寫標題與網址代稱。代稱限小寫英數，可用單一連字號分段。點標題進入編輯器，更多選單可複製播放連結、下載 ZIP、改名或刪除。改名會保留原網址和已自訂的封面。
2. 用頁面清單或預覽切換頁面。進入 Markdown 編輯後按 Ctrl / ⌘ + S 儲存。各頁草稿保留在當前分頁的記憶體中，離開前請儲存。
3. 在「對話」直接提交指令（Ctrl / ⌘ + Enter），預設處理目前頁面，也能選取多頁或不指定頁面。佇列、回報和衝突確認集中顯示。手動儲存發生衝突時可比對內容，已刪除的目標無法直接重試。
4. 「檔案與規則」可上傳參考資料、編輯規則自訂區。「版本」顯示最近 50 筆實際 Git 提交、時間和作者，完整歷史保留在工作區。
5. `/p/{slug}/` 可直接播放，編輯期間不自動重整。下載的 ZIP 只含簡報，解壓後使用靜態 HTTP 伺服器播放，支援子路徑。

## 資料與版本

- 預設資料根目錄是 `.local-data`，可用 `TEAMS_DATA` 指定。備份時先停止服務並保留完整根目錄，包含 `workspaces/`、`state/` 和 `reveal/`。啟動時會將符合原版單頁格式且 Git 乾淨的工作區升級為多頁格式，保留原始歷史、內文與自訂規則。先前原型的內容雜湊無法用來定位 Git 版本，請重新確認舊的待處理命令。
- 同一份簡報的寫入依序處理。命令保留原始基準提交，頁碼依該提交的 `slides.json` 解析。移動使用從 0 起算的絕對位置。執行前比對目標頁，衝突時由原提交者確認。重送相同 ID 和相同內容會取回原命令。
- 服務從 HEAD 建立暫存副本與獨立 Git index。完成後僅提交允許範圍內的實際變更，再以 fast-forward 更新工作區。若工作區已有未提交內容，先保留檔案並停止該筆操作。請由管理者檢查後處理。
- 任務狀態與 SSE 事件存放在工作區外。重啟後依 Git 訊息中的完整命令 ID 辨識已提交的任務。未完成的本機寫入會重新排隊，中斷的 Agent 任務需確認後重試。
- 編輯器依 `presentation/` 的 Git tree 判斷是否重載，並保留 Slide ID 與 fragment。只上傳參考檔案、修改規則或查詢資料不影響播放。

## 測試

```sh
python -m pip install -r requirements-dev.txt
python -m pytest -q
```

瀏覽器整合測試需在另一個終端機啟動使用 local 後端的測試服務。測試會建立一份隨機命名的測試簡報，驗證兩人協作、草稿、衝突、獨立播放、參考資料與 ZIP 子路徑部署，成功後移除該份簡報。

```sh
python -m pip install playwright
python -m playwright install chromium
python tests/browser_smoke.py
```

可用 `TEAMS_TEST_URL` 指定測試服務，或用 `CHROMIUM_BIN` 指定現有瀏覽器。上述測試不會呼叫真實模型。Pi Durable 的實際跨行程續接、工具進度串流和完整系統沙箱仍需另行整合驗證。版本比較、還原、遠端 Git 與固定版本播放未納入本版。
