# 部署指南

Stock Opportunity Lab 可以部署到任意支持 Docker、HTTPS 和持久化环境变量的平台。公开仓库不保存实际域名、账户、流水线 ID 或生产凭证。

## Docker

生产部署先生成至少 32 位的随机服务端签名密钥，例如 `openssl rand -hex 32`，并通过部署平台 Secret 注入；不要把生成结果提交到仓库或下发给前端。

构建并运行：

```bash
docker build -t stock-opportunity-lab .
docker run --rm \
  -p 8000:8000 \
  -v stock-lab-data:/data \
  -e STOCK_LAB_ACCESS_KEY=replace-with-at-least-32-random-characters \
  stock-opportunity-lab
```

健康检查：

```bash
curl -fsS http://127.0.0.1:8000/api/health
```

期望返回：

```json
{"ok":true,"message":"ready"}
```

## 环境变量

| 变量 | 用途 |
| --- | --- |
| `PORT` | HTTP 端口，默认 `8000` |
| `STOCK_LAB_DATA_DIR` | 本地缓存与 SQLite 数据目录 |
| `STOCK_LAB_DATABASE_URL` | 可选 Postgres 连接串 |
| `STOCK_LAB_ACCESS_KEY` | `/api/client-auth` 短时 token 的服务端签名密钥，至少 32 位并由 Secret 管理 |
| `STOCK_LAB_FEISHU_APP_ID` | 可选通知应用 ID |
| `STOCK_LAB_FEISHU_APP_SECRET` | 可选通知应用密钥 |
| `STOCK_LAB_WATCHLIST_COMMENTARY_FEISHU_ENABLED` | 是否默认开启自选锐评群推送；开启后 15:00 的量化选股卡片也发送到同一群；`true`/`false` |
| `STOCK_LAB_WATCHLIST_COMMENTARY_FEISHU_CHAT_ID` | 默认订阅群；支持数字群 ID 或 `oc_` 开头的 open_chat_id |
| `STOCK_LAB_WATCHLIST_COMMENTARY_PLATFORM_URL` | 卡片内个股分析链接的网站根地址 |
| `STOCK_LAB_WATCHLIST_COMMENTARY_DEFAULT_WATCHLIST` | FaaS 首次启动时的默认自选 JSON 数组；Web 保存后优先使用服务端数据库中的名单 |
| `STOCK_LAB_WATCHLIST_COMMENTARY_TIMER_NAME` | FaaS Timer 触发器名称；创建触发器时须把 `{"timer_name":"同一名称"}` 配为“触发消息”，服务端兼容标准 Timer CloudEvent 与 HTTP Runtime 的直传消息，且仅接受名称完全匹配的请求 |

所有密钥必须由部署平台的 Secret 管理，不得写入镜像、前端 Bundle、日志或 Git 仓库。

自选锐评与选股解释已停用公网三方大模型直连，统一由内置确定性行情规则生成。

## 数据持久化

- 单机部署可以挂载 `STOCK_LAB_DATA_DIR` 并使用 SQLite。
- 多实例部署应配置外部 Postgres。
- 行情缓存和报告可以重建；学习记录、用户设置和参数实验应定期备份。

自选锐评名单和定时投递幂等记录也使用同一数据库。FaaS 多实例或需要跨发布保留用户编辑时，应配置外部 Postgres；仅使用实例 `/tmp` SQLite 时，应同时配置默认自选环境变量作为发布后的安全回退。

生产 PostgreSQL 工作空间及连接凭据均通过服务端环境变量 `STOCK_LAB_DATABASE_URL` 管理。排查连接故障时先核对工作空间状态；连接凭据只保存在服务端配置中。

交易日 15:00 的自动量化选股会同时写入 `data/reports` 兼容文件和数据库中的完整报告快照。Web 的报告列表与详情优先读取数据库快照，手动扫描也走同一保存链路；同一交易日、同一飞书群的收盘选股卡片使用幂等记录避免重复发送。FaaS 若只使用 `/tmp` SQLite，报告仍可能在实例回收或发布后丢失；需要跨实例和跨发布长期保留时必须配置外部 Postgres。

## Web 部署验收

部署完成后检查：

1. `/api/health` 返回 `ready`。
2. `/`、`/backtest`、`/alerts` 等前端路由正常回退到 `index.html`。
3. 未携带客户端 token 访问 `/api/screen-reports` 返回 `403`；同源 Web 或 Tauri 通过 `/api/client-auth` 自动获取 token 后返回 `200`。
4. `/api/client-auth` 返回短时签名 token 并设置 HttpOnly Cookie，不返回服务端签名密钥；`/api/config` 只暴露 `access_key_configured` 状态。
5. HTTPS、CORS、持久化存储和备份策略符合部署环境要求。

## 桌面构建

默认桌面客户端包含本地 FastAPI sidecar，行情与分析不依赖部署后的 Web API；账户设置、自选名单和锐评使用共享同步服务：

```bash
npm run desktop:build
```

GitHub Actions 使用以下仓库 Secrets：

- `TAURI_SIGNING_PRIVATE_KEY`：Tauri updater 私钥。
- `TAURI_SIGNING_PRIVATE_KEY_PASSWORD`：私钥密码；无密码密钥可不配置。

分叉部署可设置 `VITE_STOCK_LAB_SYNC_API_BASE_URL` 覆盖账户与自选同步地址；如需让全部桌面 API 都连接自建 HTTPS 服务，再设置 `VITE_STOCK_LAB_API_BASE_URL`。这些地址会写入安装包，不应包含密钥或其他敏感信息。

普通 PR 和 `main` 提交只生成 Actions Artifacts。只有与 `src-tauri/tauri.conf.json` 版本一致的 `desktop-vX.Y.Z` 标签才发布签名更新；全部平台成功后 Release 才会成为 Latest。

## 安全检查

在公开代码或发布新版本前：

```bash
git grep -nI -i -E 'password|secret|token|internal'
git grep -nI -E 'https?://'
```

还应使用专门的 Secret Scanner 检查完整 Git 历史。若敏感信息曾进入历史，仅删除当前文件并不够；应重写历史或从干净快照重新建立公开仓库，并轮换已经暴露的凭证。
