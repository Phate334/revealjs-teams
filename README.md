# Reveal.js Teams

## 使用 Docker Compose 啟動

安裝 Docker 與 Docker Compose，在專案根目錄建立設定檔。若已有 `.env`，請直接編輯現有檔案。

```sh
cp .env.example .env
```

在 `.env` 填入 `TEAMS_API_KEY`，並確認 `TEAMS_API_BASE_URL` 與 `TEAMS_MODEL`（預設 `muse-glimmer`）相符。模型服務須支援 OpenAI Chat Completions 串流與工具呼叫。請勿提交金鑰。

```sh
docker compose up -d --build
docker compose ps
```

服務顯示 `healthy` 後，在部署主機開啟 <http://127.0.0.1:8000/>。要變更主機連接埠，可在啟動前設定 `TEAMS_PORT`。

## 部署注意事項

- **僅限受信任環境。** 服務沒有登入或成員權限隔離，簡報可包含可執行的 HTML。團隊對話、簡報內容和專案規則會送到設定的模型服務。
- **每個資料磁碟區只執行一個服務實例。** 簡報、版本和對話保存在 `teams-data`。請勿使用 `docker compose down -v`，以免刪除資料。

[團隊操作指南](docs/usage.md) · [維運與備份](docs/operations.md) · [開發與驗證](docs/development.md)
