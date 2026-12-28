# 開發與驗證

uv 依 `.python-version` 使用 Python 3.12。用 `uv add` 管理執行依賴，開發工具用 `uv add --dev`，一併提交 `pyproject.toml` 和 `uv.lock`。Pi Durable 的 Node.js 依賴由 npm 管理。

## 專案結構

Python 套件位於 `src/revealjs_teams/`，請從儲存庫根目錄啟動服務。

- `app.py` 組裝 FastAPI，`api/` 分別處理專案、指令、參考資料與網頁路由。`schemas.py` 定義請求格式。
- `worker.py` 執行與復原佇列，`state.py` 保存狀態，`planning.py` 管理排程。
- `agent.py` 串接 Pi Durable 並驗證修改，`mentions.py` 解析頁面引用。
- `workspace.py` 管理簡報檔案與播放頁，`history.py` 處理 Git 版本。
- `templates/` 包含桌面介面與 Agent 規則。Node.js 執行程式位於儲存庫根目錄的 `durable/`。

## 多人瀏覽器驗證

在獨立測試服務上執行下列腳本。它會透過設定的模型端點產生請求，使用三個獨立瀏覽器身分確認空白開局、插頁期間的頁面引用、跨成員對話、版本差異與 ZIP 播放。成功後只刪除該次建立的測試簡報。

```sh
uv sync --locked
uv run --locked playwright install chromium
uv run --locked python tests/browser_smoke.py
```

可用 `TEAMS_TEST_URL` 指定服務，或用 `CHROMIUM_BIN` 指定已安裝的瀏覽器。
