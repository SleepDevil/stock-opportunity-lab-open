# Stock Opportunity Lab

一个 **Web 与桌面客户端并存** 的本地优先 A 股量化研究平台：基于公开行情与财务数据提供选股筛选、回测分析、板块资金监控、只读持仓账本与复盘可视化框架。

## 一、主要功能

| 模块 | 包含内容 |
| :--- | :--- |
| **研究与回测** | `frontend/`（React 19 + Vite + TypeScript）、`src-tauri/`（Tauri 2）、`backend/app/main.py`（FastAPI）、多源行情与财务数据层、基础量化筛选与回测框架 |
| **账本与可视化** | `live_portfolio.py`（只读持仓账本）、`agent_evolution_view.py`（复盘与演化观测台聚合接口，内置敏感信息脱敏）、`backend/scripts/sync_portfolio_*.py` |
| **可扩展策略钩子** | `backend/app/services/realtime_sell_signals.py`、`backend/app/services/resonance_graph.py`（提供标准扩展接口与默认轻量实现，可按需接入自定义信号与相关性模型） |

> **安全边界**：本系统**不**保存券商交易密码，**不**调用任何自动下单接口，所有功能仅限只读研究与学习。

## 二、环境要求

- **Node.js** `22+`
- **Python** `3.12`（后端单测与工具脚本兼容 `3.10+`）
- （可选）**Rust / Cargo**：仅在需要开发或构建 Tauri 2 桌面客户端时安装

## 三、快速开始

### 1. 克隆仓库并准备环境变量

```bash
git clone https://github.com/SleepDevil/stock-opportunity-lab-open.git
cd stock-opportunity-lab-open
cp .env.example .env
```

本地仅体验 Web 界面、基础行情与 SQLite 存储时，`.env` 可直接保持默认值，无需填任何密钥。

### 2. 安装依赖并一键启动

```bash
npm run setup
npm run dev:core
```

启动完成后即可访问：

| 入口 | 默认地址 | 说明 |
| :--- | :--- | :--- |
| Web 主界面 | `http://127.0.0.1:5173` | 量化筛选、个股分析、板块资金、回测与报告 |
| Agent 演化观测台 | `http://127.0.0.1:5173/evolution` | 记忆/归档/复盘可视化（需本地存在对应归档数据） |
| 后端 API 文档 | `http://127.0.0.1:8000/docs` | FastAPI Swagger 交互式接口文档 |

> 提示：`npm run dev` 会额外启动可选的公众号网关；日常使用主应用推荐 `npm run dev:core`。

### 3. 前后端分开启动（调试常用）

```bash
# 终端 1：启动后端 FastAPI（默认忽略远程数据库，使用本地 SQLite）
STOCK_LAB_DATABASE_URL= ./.venv/bin/python -m uvicorn app.main:app --app-dir backend --reload --loop asyncio --host 127.0.0.1 --port 8000

# 终端 2：启动前端 Vite 开发服务器
cd frontend && npm run dev -- --host 127.0.0.1
```

## 四、环境变量配置

所有敏感配置均通过环境变量或本地 `.env` 管理（**严禁提交 `.env`**），完整模板见 [`.env.example`](.env.example)：

| 变量名 | 是否必填 | 说明 |
| :--- | :---: | :--- |
| `STOCK_LAB_DATA_DIR` | 否 | 本地数据存储目录，默认 `./data` |
| `STOCK_LAB_DATABASE_URL` | 否 | 外部 PostgreSQL 连接串；留空默认使用本地 `data/stock_lab.sqlite3` |
| `STOCK_LAB_ACCESS_KEY` | 否 | 服务端签名密钥（建议 ≥ 32 位随机字符）；未设置时本地进程自动生成临时密钥 |
| `STOCK_LAB_PORTFOLIO_OWNER` | 否 | 实时持仓账本默认归属标识（如 `demo.trader`） |
| `STOCK_LAB_PORTFOLIO_WHITELIST` | 否 | 允许访问 `/api/portfolio*` 的账号标识/邮箱前缀，逗号分隔 |
| `STOCK_LAB_PORTFOLIO_WEBHOOK_TOKEN` | 否 | 持仓同步接口的 `X-Portfolio-Token` 鉴权密钥（未配置时默认拒绝访问） |
| `STOCK_LAB_PORTFOLIO_API_BASE_URL` | 否 | 远端同步服务地址（用于 `sync_portfolio_image.py` 或远端镜像拉取） |
| `STOCK_LAB_FEISHU_APP_ID` / `STOCK_LAB_FEISHU_APP_SECRET` | 否 | 可选的飞书机器人应用凭据 |
| `STOCK_LAB_SELL_ALERT_WHITELIST` / `STOCK_LAB_RADAR_FEISHU_USER` | 否 | 可选的提醒白名单与默认飞书接收人 |
| `STOCK_LAB_INTERNAL_DOMAINS` | 否 | 演化观测台脱敏接口需额外隐藏的自定义内网域名后缀，逗号分隔 |

打包后的桌面客户端还会自动读取其应用数据目录下的 `.env`；操作系统环境变量优先级高于文件内容。

## 五、后端辅助脚本说明

位于 [`backend/scripts/`](backend/scripts/README.md)：

| 脚本 | 用途 | 常用命令示例 |
| :--- | :--- | :--- |
| `sync_portfolio_qmt.py` | 只读解析本地 QMT 日志通道中的持仓与五档盘口快照 | `PYTHONPATH=backend python backend/scripts/sync_portfolio_qmt.py --watch` |
| `sync_portfolio_adb.py` | 通过 ADB 只读解析券商 Android App 持仓页 | `PYTHONPATH=backend python backend/scripts/sync_portfolio_adb.py --owner demo.trader` |
| `sync_portfolio_image.py` | 上传持仓截图至自建同步服务的 CLI（依赖 `STOCK_LAB_PORTFOLIO_API_BASE_URL` 与 Token） | `PYTHONPATH=backend python backend/scripts/sync_portfolio_image.py <image_path>` |
| `update_stock_search_directory.py` | 更新本地股票搜索索引目录 | `PYTHONPATH=backend python backend/scripts/update_stock_search_directory.py` |

## 六、测试

```bash
# 一键运行后端、前端与桌面端全部测试
npm test

# 仅运行核心后端单测（无 .env 也可通过）
PYTHONPATH=backend ./.venv/bin/pytest \
  backend/tests/test_live_portfolio.py \
  backend/tests/test_agent_evolution_view.py \
  backend/tests/test_qmt_readonly_sync.py \
  backend/tests/test_screener_v2.py -q

# 仅运行前端测试与构建
npm run test:web
```

## 七、桌面客户端（Tauri 2）

```bash
# 开发模式
npm run desktop:dev

# 构建当前平台安装包（先打包 FastAPI sidecar 再构建桌面端）
npm run desktop:build
```

若需要让桌面客户端连接自建后端，可在构建前设置：
- `VITE_STOCK_LAB_SYNC_API_BASE_URL=https://sync.example.com`（账户与自选同步端点）
- `VITE_STOCK_LAB_API_BASE_URL=https://api.example.com`（全部 API 端点）

## 八、Docker 部署

```bash
docker build -t stock-opportunity-lab-open .
docker run --rm -p 8000:8000 \
  -v stock-lab-data:/data \
  --env-file .env \
  stock-opportunity-lab-open
```

FastAPI 会同时托管 `/api/*` 接口与构建后的前端静态页面。更多部署细节参见 [`DEPLOYMENT.md`](DEPLOYMENT.md) 与 [`architecture.md`](architecture.md)。

## 九、免责声明

本项目仅供软件工程、量化研究与数据可视化学习交流使用，**不构成任何投资建议或交易承诺**。股市有风险，请独立判断并自行承担交易风险。

## License

在添加明确许可证前，保留所有权利。
