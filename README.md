# Reveal.js Teams · v0.1.0 開發中

單機原型，僅供受信任團隊在本機使用。使用 Python 3.12、Git 和 curl。啟動前從祕密管理工具注入環境變數 `TEAMS_API_KEY`，不要將金鑰寫入專案。未設定時仍可手動編輯。

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
curl -fL https://registry.npmjs.org/reveal.js/-/reveal.js-5.2.1.tgz -o reveal.tgz
python install_reveal.py reveal.tgz
python -m uvicorn app:app --host 127.0.0.1 --port 8000
```

安裝程式核對壓縮檔 SHA-256 並取出靜態資源。可用 TEAMS_DATA 指定資料目錄，預設為 .local-data。請使用單一 worker。

1. 開啟 http://127.0.0.1:8000/ ，填寫名稱後按 Enter，建立簡報。
2. 在 /p/{slug}/edit 手動編輯封面後的 start 頁，或輸入指令交給 muse-glimmer。執行時會把工作區規則、該頁及指令送到 model-test.phate.dev。成功後直接儲存並提交 Git。
3. 從 /p/{slug}/ 播放，或下載 ZIP。解壓縮後用靜態 HTTP 伺服器開啟。

目前直接使用 Chat Completions 驗證模型。Pi Durable、持久化佇列、SSE、多頁定位、素材管理及完整隔離仍待實作，詳見 #1。無登入及權限管理，簡報可含主動內容，請勿對外開放或載入不受信任的內容。
