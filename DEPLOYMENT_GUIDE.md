# 晶圓廠跨廠物流排程戰情系統 — 系統佈署指南 (Deployment Guide)

本系統採用 **輕量零外部套件後端＋前後端分離架構**：
- **後端（`backend/`）**：Python 3.10+ 標準函式庫（`http.server`, `sqlite3`, `json`, `urllib`），支援 REST API 與 `ALLOWED_ORIGINS` CORS 白名單。
- **資料庫（`backend/data/logistics.db`）**：單一 SQLite 檔案，以 `year_month` 隔離多月份蜂巢資料。
- **前端（`frontend/`）**：純靜態戰情室 SPA（`index.html`、`demand.html`、`spec.html`、`src/js/`、`src/css/`）與離線快照（`public/snapshot/`）。

---

## 方案一：廠區 / 辦公室 Windows 單埠整合佈署（最推薦）

### 1. 快速啟動（單機／內網試跑）
* 雙擊根目錄 **`啟動網站.bat`**，自動以單埠整合模式開啟 `http://localhost:5000/`；或於 PowerShell 執行：
  ```powershell
  $env:SERVE_FRONTEND_DIR="..\frontend"
  python backend/server.py
  ```

### 2. 開放防火牆 Port 5000（以系統管理員執行）
```powershell
New-NetFirewallRule -DisplayName "Logistics Web System (5000)" -Direction Inbound -LocalPort 5000 -Protocol TCP -Action Allow
```

### 3. 設定 Windows 開機常駐服務（Task Scheduler 或 NSSM）
```cmd
nssm install LogisticsService python "C:\path\to\Logistics\backend\server.py"
nssm set LogisticsService AppDirectory "C:\path\to\Logistics"
nssm set LogisticsService AppEnvironmentExtra SERVE_FRONTEND_DIR=..\frontend PORT=5000
nssm start LogisticsService
```
同仁於同網段瀏覽器開啟 `http://<主機IP>:5000/` 即可使用。

---

## 方案二：Docker 雙容器標準佈署（`api` ＋ `nginx` Web）

專案根目錄已內建 [docker-compose.yml](file:///g:/我的雲端硬碟/AI/Logistics/docker-compose.yml)，分別建置 `./backend/Dockerfile`（`fab-logistics-api` 內部 Port 5000）與 `./frontend/Dockerfile`（`fab-logistics-web` 對外 Port 80）：

```bash
# 建置並背景啟動前後端雙容器（掛載 ./backend/data 與 ./backend/exports）
docker compose up -d --build

# 檢視與維運
docker compose ps
docker compose logs -f fab-logistics-api
docker compose down
```

若需綁定特定網域來源，請同步調整 [docker-compose.yml](file:///g:/我的雲端硬碟/AI/Logistics/docker-compose.yml) 中 `api` 服務之 `ALLOWED_ORIGINS` 環境變數。

---

## 方案三：Linux VM（systemd ＋ Nginx 反向代理）

1. **建立 `/etc/systemd/system/logistics-api.service`**：
   ```ini
   [Unit]
   Description=Logistics Schedule API Service
   After=network.target

   [Service]
   Type=simple
   User=ubuntu
   WorkingDirectory=/opt/logistics
   ExecStart=/usr/bin/python3 /opt/logistics/backend/server.py
   Restart=always
   RestartSec=5
   Environment=PORT=5000
   Environment=ALLOWED_ORIGINS=https://logistics.yourdomain.internal

   [Install]
   WantedBy=multi-user.target
   ```
   執行 `sudo systemctl daemon-reload && sudo systemctl enable --now logistics-api`。
2. **Nginx 靜態代管 `frontend/` 與反向代理 `/api/`**：將 `/opt/logistics/frontend` 設為網站根目錄，並將 `/api/` 轉發至 `http://127.0.0.1:5000`。

---

## 資料備份與快照同步規範

1. **資料庫備份**：定期備份 `backend/data/logistics.db`（及 `backend/exports/` 稽核報告）；回溯驗證基準可搭配 Git tag `baseline-20261209`。
2. **離線快照同步**：正式庫排程或基準異動並通過稽核後，務必執行：
   ```powershell
   python scripts/sync_snapshot.py
   ```
   以更新 `frontend/public/snapshot/db_export.json` 與 `db_data.js`。
3. **上線前健康檢查**：依序執行 `validator.py`（`2026-11` / `2026-12 --strict-loop`）、`backend/tests/test_m1_migration_and_engines.py`（14/14）與 `backend/tests/benchmark_regression.py`（11/11）。
