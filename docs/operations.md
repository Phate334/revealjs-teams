# Docker Compose 維運

請在含有 `compose.yaml` 的目錄執行指令。

| 操作 | 指令 |
| --- | --- |
| 檢查服務狀態 | `docker compose ps` |
| 追蹤啟動與執行紀錄 | `docker compose logs -f app` |
| 套用調整後的 .env | `docker compose up -d` |
| 更新程式後重新建置 | `docker compose up -d --build` |
| 暫停與恢復 | `docker compose stop`、`docker compose start` |

## 連線與模型設定

- 首頁無法開啟時，先確認容器狀態及主機連接埠。若 8000 已被占用，可在 `.env` 設定 `TEAMS_PORT=8080`，重新套用設定後開啟 <http://127.0.0.1:8080/>。
- 預設只有部署主機能直接連線。跨機器協作時，請在受信任的網路內透過具身分驗證的反向代理提供服務，並確認代理可轉送 SSE 串流。
- 首頁正常但 Agent 無法回覆時，請檢查容器能否連到 `TEAMS_API_BASE_URL`、金鑰是否有效，以及 `TEAMS_MODEL` 是否支援串流與工具呼叫。單次要求的逾時時間由 `TEAMS_AGENT_TIMEOUT` 設定，預設為 300 秒。

## 資料與備份

Compose 將 `teams-data` 掛載到容器的 `/app/data`，並在容器內固定使用這個路徑。備份前請等處理中的要求完成，停止服務，再備份整個磁碟區。完成後重新啟動服務。**執行 `docker compose down -v` 會刪除磁碟區和其中的簡報、版本及對話。**

- 在容器的 `/app/data` 下，每份簡報有一個 `workspaces/{slug}/` Git 工作區、一份 `state/{slug}.json` 佇列與一個 `state/pi-sessions/{slug}/team.sqlite`。每次喚起 Pi Durable 都會開啟同一個根對話。服務將本輪最新頁面和 ID 對應提供給模型，依工具結果檢查修改範圍，在隔離的副本上套用，實際有變更才提交。
- 服務重啟時以 Git 命令 ID 辨識已提交的工作。尚未完成的 Agent 要求需原提交者確認重試。此版本未提供舊工作區、舊 Session 或舊佇列的自動移轉。
