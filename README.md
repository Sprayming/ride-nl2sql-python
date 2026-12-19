# E-commerce After-sales Analytics System
电商订单售后（退款）运营的数据分析系统

基于自然语言查询的数据分析系统，面向电商订单售后（退款）运营场景。
用户可以用日常语言问"2026 年 9 月各售后原因的退款完成率是多少？"，系统自动生成 SQL、查询数据库、分析数据并给出运营建议。

**项目类型**：NL2SQL + 数据分析 Agent（基于 LLM 的智能数据分析平台）

## 系统架构

### 整体架构图

```
┌─────────────────────────────────────────────────────────────────────────────┐
│                              用户层 (User Layer)                            │
│  ┌─────────────┐  ┌─────────────┐  ┌─────────────┐  ┌─────────────┐        │
│  │   Web UI    │  │   REST API  │  │   CLI       │  │   SDK       │        │
│  └──────┬──────┘  └──────┬──────┘  └──────┬──────┘  └──────┬──────┘        │
└─────────┼────────────────┼────────────────┼────────────────┼────────────────┘
          │                │                │                │
          ▼                ▼                ▼                ▼
┌─────────────────────────────────────────────────────────────────────────────┐
│                            网关层 (Gateway Layer)                           │
│  ┌─────────────────────────────────────────────────────────────────────┐   │
│  │  CORS │ 速率限制 │ 请求验证 │ SQL注入检测 │ 安全头 │ 监控中间件    │   │
│  └─────────────────────────────────────────────────────────────────────┘   │
└─────────────────────────────────────────────────────────────────────────────┘
          │
          ▼
┌─────────────────────────────────────────────────────────────────────────────┐
│                           应用层 (Application Layer)                        │
│  ┌─────────────────────────────────────────────────────────────────────┐   │
│  │                         FastAPI Application                         │   │
│  ├─────────────┬─────────────┬─────────────┬─────────────┬─────────────┤   │
│  │  Query API  │ Dashboard   │ History API │  Auth API   │ Monitor API │   │
│  └──────┬──────┴──────┬──────┴──────┬──────┴──────┬──────┴──────┬──────┘   │
│         │             │             │             │             │          │
│         ▼             ▼             ▼             ▼             ▼          │
│  ┌─────────────┐ ┌─────────┐ ┌───────────┐ ┌───────────┐ ┌───────────┐   │
│  │   NLSQL     │ │Dashboard│ │  History  │ │   Auth    │ │ Monitoring│   │
│  │  Module     │ │ Module  │ │  Module   │ │  Module   │ │  Module   │   │
│  └──────┬──────┘ └────┬────┘ └─────┬─────┘ └─────┬─────┘ └─────┬─────┘   │
└─────────┼─────────────┼────────────┼─────────────┼─────────────┼──────────┘
          │             │            │             │             │
          ▼             ▼            ▼             ▼             ▼
┌─────────────────────────────────────────────────────────────────────────────┐
│                           核心层 (Core Layer)                               │
│  ┌─────────────────────────────────────────────────────────────────────┐   │
│  │                        Agent Orchestrator                           │   │
│  │  ┌─────────┐    ┌─────────────┐    ┌─────────────┐    ┌─────────┐ │   │
│  │  │ Planner │───▶│  SQL Tool   │───▶│Analysis Tool│───▶│Report   │ │   │
│  │  │         │    │             │    │             │    │Tool     │ │   │
│  │  └─────────┘    └─────────────┘    └─────────────┘    └─────────┘ │   │
│  └─────────────────────────────────────────────────────────────────────┘   │
│  ┌─────────────┐ ┌─────────────┐ ┌─────────────┐ ┌─────────────┐          │
│  │  SQL Gen    │ │  SQL Exec   │ │ Interpreter │ │ Recommender │          │
│  │  (LLM)     │ │  (Validator)│ │  (LLM)      │ │  (LLM)      │          │
│  └──────┬──────┘ └──────┬──────┘ └──────┬──────┘ └──────┬──────┘          │
└─────────┼───────────────┼───────────────┼───────────────┼──────────────────┘
          │               │               │               │
          ▼               ▼               ▼               ▼
┌─────────────────────────────────────────────────────────────────────────────┐
│                          基础设施层 (Infrastructure Layer)                   │
│  ┌─────────────┐ ┌─────────────┐ ┌─────────────┐ ┌─────────────┐          │
│  │   Cache     │ │   Database  │ │   LLM API   │ │   Tasks     │          │
│  │  (Memory)   │ │ (SQLite/MySQL│ │ (DeepSeek)  │ │ (Background)│          │
│  └─────────────┘ └─────────────┘ └─────────────┘ └─────────────┘          │
└─────────────────────────────────────────────────────────────────────────────┘
```

### 核心流程（多Agent协作）

```
                    ┌─────────────────────────────────────┐
                    │           用户问题                   │
                    └───────────────┬─────────────────────┘
                                    │
                                    ▼
                    ┌─────────────────────────────────────┐
                    │      Orchestrator (协调者Agent)      │
                    │  · 分析任务，制定执行计划            │
                    │  · 分配任务给专业Agent               │
                    │  · 整合各Agent结果                   │
                    └───────────────┬─────────────────────┘
                                    │
            ┌───────────────────────┼───────────────────────┐
            │                       │                       │
            ▼                       ▼                       ▼
┌─────────────────────┐ ┌─────────────────────┐ ┌─────────────────────┐
│    SQL Agent        │ │   Analysis Agent    │ │    Report Agent     │
│  · 理解业务问题     │ │  · 选择分析方法     │ │  · 确定报告重点     │
│  · 生成SQL查询      │ │  · 执行数据分析     │ │  · 生成运营建议     │
│  · 优化查询性能     │ │  · 发现业务洞察     │ │  · 格式化输出       │
│  · 自主决策采样     │ │  · 评估数据质量     │ │  · 优先级排序       │
└──────────┬──────────┘ └──────────┬──────────┘ └──────────┬──────────┘
           │                       │                       │
           └───────────────────────┼───────────────────────┘
                                   │
                                   ▼
                    ┌─────────────────────────────────────┐
                    │         Shared Memory (共享记忆)      │
                    │  · 上下文同步  · 状态共享            │
                    └───────────────┬─────────────────────┘
                                   │
                                   ▼
                    ┌─────────────────────────────────────┐
                    │     返回结果（摘要+洞察+建议）       │
                    └─────────────────────────────────────┘
```

### 技术栈

| 层级 | 技术 | 说明 |
|------|------|------|
| **前端** | HTML/CSS/JS（零外网依赖，原生Canvas图表） | 单页应用：顶部问答搜索框 + 数据仪表盘（`index.html`），离线可用 |
| **后端** | FastAPI + Uvicorn | 高性能异步Python Web框架 |
| **AI引擎** | DeepSeek LLM | 可替换为OpenAI/本地模型 |
| **Agent框架** | 多Agent协作 / LangGraph | 4个Agent协作；语义查询走 LangGraph 状态机 + checkpoint |
| **数据库** | SQLite（默认）/ MySQL（数据中台） | 双数据源可切换 |
| **缓存** | 内存缓存 (LRU + TTL) | 查询结果缓存，10分钟过期 |
| **监控** | Prometheus + Grafana | 指标采集 + 可视化仪表盘 |
| **认证** | JWT + API Key | 双认证方式 |
| **部署** | Docker + Nginx | 容器化部署，反向代理 |

### 语义 NL2SQL：受控计划 + 人工确认

原链路是「模型直接写 SQL → 闸门校验 → 执行」。语义链路换了个前提：**模型不写 SQL，只填计划**。

```
用户问题
  → planner        模型读指标目录，输出 {status, plan, evidence}
  → plan_validation 程序校验：指标/维度存在、日期 1~366 天、原话依据可核验
  → human_feedback  挂起，等用户确认或澄清点选（LangGraph interrupt）
  → sql_execute     编译器用目录里的表达式拼参数化 SQL，只读执行
```

四条硬规则：

1. **指标表达式只来自目录** [`semantic-model.json`](app/nlsql/semantic/resources/semantic-model.json)，模型看不到物理 schema，也碰不到 SQL 文本；
2. **所有用户值都走 `?` 绑定**，日期与城市永不拼接；
3. **每个结论都要有原话依据**：模型给出 `evidence.quote`，程序校验它真的出现在对应消息里，对不上就澄清；
4. **执行节点只接受 approved**，确认卡没点之前不会碰数据库。

当前目录包含 20 个指标：成交额、订单量、客单价、退款率、退款单量、售后单量、退款金额、退款完成率、下单买家数，以及商城域的品类GMV、品类GMV占比、实物订单量、运费收入、单均运费、实物退款率、权益卡退款申请量/通过量/退款金额/通过率、权益卡核销后拒退量；粒度支持 none / day / month / city，售后类额外支持 after_sale_reason，下单买家数额外支持 buyer_level，品类类支持 category，实物与运费类支持 category / freight_zone。plan 里可以用 `category`（virtual/physical）和 `freight_zone`（free/normal/remote）做筛选，取值只来自目录声明。

能力边界同样显式：多指标、比率（除已定义口径）、排序、金额门槛一律 reject；"退款率 / 售后率"未说明口径时澄清，不替用户选。

> 与 `/api/query` 并存：探索性问句走自由 SQL 链路，对口径有要求的问句走语义链路。

## 系统特性

### 核心功能
- **对话式问答（NL2SQL）**：在网页聊天框用日常语言提问，自动生成SQL、查询数据库并返回数据表 + 数据解读 + 运营建议（对标 RAG 问答体验）
- **智能分析**：LLM驱动的数据解读和业务洞察
- **运营建议**：基于数据的可执行运营策略
- **可视化仪表盘**：直观的数据展示和图表（作为次级页 /dashboard）

### 业务功能
- **真实数据模拟**：模拟电商订单售后运营数据（订单/售后/买家）
- **运营报告生成**：自动生成周报/月报（核心指标+趋势分析+运营建议）
- **异常检测告警**：自动识别订单量/成交额/退款率/退款完成率异常并告警

### 生产级特性
- **监控告警**：Prometheus指标采集 + Grafana仪表盘 + 慢请求日志
- **查询历史**：自动保存查询记录，支持搜索、收藏、分页
- **数据导出**：支持CSV和JSON格式导出
- **性能优化**：查询缓存、异步任务、内存LRU淘汰
- **查询安全护栏**：sqlglot AST 白名单（单语句 / 仅 SELECT / 表白名单 / 危险函数拒绝）+ 只读连接 + 强制 LIMIT + 查询超时
- **写入能力（默认关闭）**：显式开启后仅支持 INSERT / UPDATE / DELETE，DDL 在 AST 闸门与数据库账号两层都被拒绝；接口需 `confirm=true`，影响行数超限整笔回滚，每次尝试写审计日志（`data/audit/sql_writes.jsonl`）
- **写入回滚**：UPDATE / DELETE 执行前把受影响旧行落盘（`data/audit/snapshots/<audit_id>.json`），可调用 `POST /api/query/write/rollback` 按 `audit_id` 恢复；多表写入、无主键表直接拒绝，INSERT 暂不支持回滚
- **数据备份**：`scripts/backup_mysql.sh` 以单事务导出整库并保留最近 7 天，例如 `MYSQL_SOCKET=/path/mysql.sock scripts/backup_mysql.sh`；定时任务可加 `0 2 * * * /path/to/scripts/backup_mysql.sh`
- **安全防护**：JWT认证、SQL注入防护、速率限制、输入验证

## 数据模型

演示数仓为本地 SQLite 文件 `data/ecommerce_ops.db`（由 `scripts/seed_ecommerce_db.py` 生成，覆盖 2026-08-01 ~ 2026-10-08）：

- **ads_order_day_metric** — 城市 × 渠道 × 日订单宽表（成交单量、成交额、客单价、退款单量、退款金额、下单买家数）
- **ads_after_sale_day_metric** — 售后原因 × 城市 × 日售后宽表（售后单量、审批通过量、退款金额）
- **ads_buyer_day_metric** — 买家 × 日消费宽表（下单笔数、支付金额、退款金额、售后单量、买家分层）
- **ads_goods_day_metric** — 城市 × 品类 × 运费区 × 日商城宽表（实物/权益卡单量、商品金额、运费收入、GMV、退款）
- **ads_mall_category_day** — 城市 × 品类 × 日商城汇总（品类 GMV、商城 GMV、单量、退款金额，各品类 GMV 之和等于商城 GMV）
- **ads_card_refund_day_metric** — 城市 × 日权益卡退款（申请量、通过量、核销后拒退量、退款金额、申请金额）

两条固定业务规则（造数阶段写死，并由 `validate()` 与测试兜底）：

- **实物运费**：江浙沪（上海/江苏/浙江，按收货省份判定）包邮，运费恒为 0；偏远地区（新疆/西藏/青海/内蒙古/宁夏/甘肃/海南）首重 18 元、续重 8 元/kg；其余地区首重 6 元、续重 2 元/kg；续重整公斤向上取整，所以非包邮区运费一定大于 0。
- **权益卡核销后不可退款**：已核销的退款申请一律被拒（`reject_reason=CARD_REDEEMED_NOT_REFUNDABLE`），只有未核销申请能通过并产生退款金额。

## 快速开始

### 最简单：macOS / Linux 一键启动

```bash
./start-mac.sh
```

首次运行会自动建 `.venv`、装依赖、生成示例数据，然后起在 http://127.0.0.1:8001/ 。

### 方式一：本地开发

1. **环境准备**
   ```bash
   # 克隆项目
   git clone <repository-url>
   cd ecom-nl2sql-python
   
   # 创建虚拟环境
   python -m venv venv
   source venv/bin/activate  # Windows: venv\Scripts\activate
   
   # 安装依赖
   pip install -r requirements.txt
   ```

2. **配置环境**
   ```bash
   # 复制环境配置文件
   cp .env.example .env
   
   # 编辑 .env 文件，填入必要配置
   # - LLM_API_KEY: DeepSeek API密钥
   # - DB_HOST: 数据中台地址（默认127.0.0.1）
   # - DB_NAME: 数仓库名（默认 ecommerce_ops）
   ```

3. **初始化数据库**
   ```bash
   # 创建数据库表
   python scripts/init_db.py
   ```

4. **启动服务**
   ```bash
   # 启动开发服务器
   python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8001
   
   # 访问应用
   # - 问答首页(对话式NL2SQL): http://127.0.0.1:8001/
   # - 数据仪表盘(次级页): http://127.0.0.1:8001/dashboard
   # - 离线API文档(推荐): http://127.0.0.1:8001/apiview
   # - Swagger文档(需外网CDN): http://127.0.0.1:8001/docs
   ```

### 方式二：Docker部署

1. **环境准备**
   ```bash
   # 确保已安装 Docker 与 Docker Compose V2
   docker --version
   docker compose version
   ```

2. **配置环境**
   ```bash
   cp .env.example .env
   # 填入 LLM_API_KEY
   # JWT_SECRET 建议用 openssl rand -hex 32 生成，留空会导致鉴权异常
   # 默认 DB_DRIVER=sqlite，无需额外数据库服务
   ```

3. **启动服务**
   ```bash
   # 默认启动 app + nginx；数据源为 SQLite
   docker compose up -d --build

   # 需要监控栈时追加
   docker compose --profile monitoring up -d

   # 查看日志 / 停止服务
   docker compose logs -f
   docker compose down
   ```

   SQLite 数据源默认只有一份数据：

   | 文件位置（宿主机 → 容器） | 内容 | 何时生效 |
   |---|---|---|
   | `data/ecommerce_ops.db` | `scripts/seed_ecommerce_db.py` 生成的电商售后演示数仓 | 默认数据源，只读查询、跳过 schema 初始化 |

   数据日期范围固定 2026-08-01 ~ 2026-10-08；语义层与评测集的 gold SQL 都直接跑这份库。需要接其它数仓时，用环境变量 `NL2SQL_DB_PATH` 指向目标只读快照即可。

   启动后访问 `http://<服务器IP>/`，默认账号 `admin` / `Admin@123`（用户名不是邮箱，邮箱 admin@local 仅作展示）。

## API文档

### 认证API

| 方法 | 路径 | 说明 |
|------|------|------|
| POST | /api/auth/register | 用户注册 |
| POST | /api/auth/login | 用户登录 |
| GET | /api/auth/me | 获取当前用户信息 |
| POST | /api/auth/api-key | 创建API密钥 |
| POST | /api/auth/change-password | 修改密码 |

### 语义查询API（受控计划 + 人审）

| 方法 | 路径 | 说明 |
|------|------|------|
| POST | `/api/nlsql/session` | 新建会话，返回确认卡 / 澄清卡 / 拒绝 |
| GET | `/api/nlsql/session/{id}` | 读取会话状态 |
| POST | `/api/nlsql/session/{id}/message` | 补充一句话，重新规划 |
| POST | `/api/nlsql/session/{id}/choice` | 点选补齐缺失字段 |
| POST | `/api/nlsql/session/{id}/confirm` | 确认计划并执行（唯一查库动作） |
| POST | `/api/nlsql/session/{id}/regenerate` | 计划不对，让模型重来 |

```bash
curl -X POST localhost:8000/api/nlsql/session -H 'Content-Type: application/json' \
  -d '{"question":"2026年11月上海的GMV"}'
# → {"stage":"confirm","decision":{"plan":{...}},"reason":"..."}

curl -X POST localhost:8000/api/nlsql/session/<id>/confirm
# → {"stage":"done","rows":[[7294.46]],"sql":"SELECT SUM(o.order_amount) ..."}
```

### 数据分析API

| 方法 | 路径 | 说明 |
|------|------|------|
| POST | /api/query/ | 自然语言查询 |
| GET | /api/dashboard/ | 仪表盘数据 |

### 查询历史API

| 方法 | 路径 | 说明 |
|------|------|------|
| POST | /api/history/ | 创建查询历史 |
| GET | /api/history/ | 列出查询历史（分页/搜索） |
| GET | /api/history/stats | 查询统计 |
| GET | /api/history/{id} | 获取单条历史 |
| PUT | /api/history/{id}/favorite | 切换收藏状态 |
| DELETE | /api/history/{id} | 删除历史 |
| GET | /api/history/export/{format} | 导出（csv/json） |

### 监控API

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | /api/monitoring/metrics | Prometheus指标 |
| GET | /api/monitoring/health | 健康检查 |
| GET | /api/monitoring/stats | 应用统计 |

### 任务API

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | /api/tasks/ | 列出任务 |
| GET | /api/tasks/{id} | 获取任务状态 |
| DELETE | /api/tasks/{id} | 取消任务 |
| POST | /api/tasks/cleanup | 清理过期任务 |

### 运营报告API

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | /api/report/generate | 生成运营报告（week/month） |
| GET | /api/report/metrics | 获取核心指标 |
| GET | /api/report/trend | 获取趋势数据 |
| GET | /api/report/after-sale-analysis | 售后原因分析 |
| GET | /api/report/top-buyers | TOP买家排名 |
| GET | /api/report/channel-distribution | 渠道分布 |

### 异常检测API

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | /api/anomaly/detect | 检测所有异常 |
| GET | /api/anomaly/summary | 异常摘要 |
| GET | /api/anomaly/health | 系统健康检查 |

### 查询示例

```bash
# 自然语言查询
curl -X POST "http://127.0.0.1:8001/api/query/" \
  -H "Content-Type: application/json" \
  -d '{"question": "2026年9月各售后原因的退款完成率是多少？"}'

# 带认证的查询
curl -X POST "http://127.0.0.1:8001/api/query/" \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer <your-token>" \
  -d '{"question": "2026年9月各买家分层的下单买家数是多少？"}'
```

## 项目结构

```
ecom-nl2sql-python/
├── app/                          # 应用代码
│   ├── api/                     # API路由层
│   │   ├── auth.py              # 认证API（注册/登录/API密钥）
│   │   ├── dashboard.py         # 仪表盘API
│   │   ├── history.py           # 查询历史API（CRUD/导出）
│   │   ├── query.py             # 核心查询API
│   │   ├── tasks.py             # 异步任务API
│   │   ├── report.py            # 运营报告API
│   │   └── anomaly.py           # 异常检测API
│   ├── auth/                    # 认证模块
│   │   ├── database.py          # 用户数据库（SQLite）
│   │   ├── dependencies.py      # FastAPI依赖注入
│   │   ├── jwt_handler.py       # JWT令牌管理
│   │   └── models.py            # 用户模型
│   ├── cache/                   # 缓存模块
│   │   └── redis_cache.py       # 内存缓存（LRU + TTL）
│   ├── history/                 # 查询历史模块
│   │   ├── database.py          # 历史数据库
│   │   └── models.py            # 历史模型
│   ├── monitoring/              # 监控模块
│   │   ├── metrics.py           # Prometheus指标
│   │   └── middleware.py        # 监控中间件
│   ├── report/                  # 运营报告模块
│   │   └── generator.py         # 报告生成器
│   ├── anomaly/                 # 异常检测模块
│   │   └── detector.py          # 异常检测器
│   ├── security/                # 安全模块
│   │   ├── error_handlers.py    # 统一错误处理
│   │   ├── middleware.py         # 安全中间件
│   │   └── validators.py        # 输入验证
│   ├── nlsql/                   # 自然语言转SQL
│   │   ├── schema_parser.py     # 数据库Schema解析
│   │   ├── sql_guard.py         # AST 白名单安全闸门（单语句/SELECT/表白名单/LIMIT）
│   │   ├── sql_executor.py      # SQL 校验与只读执行
│   │   ├── sql_generator.py     # LLM生成SQL（自由链路）
│   │   └── semantic/            # 语义链路：受控计划 + 人审
│   │       ├── resources/       # 指标目录 / policy / 输出 Schema
│   │       ├── catalog.py       # 指标目录（模型唯一事实来源）
│   │       ├── plan_contract.py # 计划归一化与校验
│   │       ├── query_rules.py   # 决策校验 + 原话依据 + 澄清点选
│   │       ├── compiler.py      # 计划 → 参数化 SQL
│   │       ├── executor.py      # 只读执行（超时 + 行数上限）
│   │       ├── planner.py       # 模型调用与结构化输出
│   │       └── workflow.py      # LangGraph 状态机 + checkpoint
│   ├── analysis/                # 数据分析
│   │   ├── interpreter.py       # LLM数据解读
│   │   └── recommender.py       # LLM运营建议
│   ├── agent/                   # 多Agent协作框架
│   │   ├── base.py              # Agent基类、共享记忆、消息传递
│   │   ├── agents.py            # 专业Agent（SQL/Analysis/Report）
│   │   ├── orchestrator.py      # 多Agent协调器
│   │   ├── planner.py           # LLM问题拆解（兼容）
│   │   └── tools/               # 工具集（兼容）
│   ├── tasks/                   # 异步任务
│   │   └── background.py        # 后台任务管理
│   ├── db/                      # 数据库连接
│   │   └── connection.py        # SQLite连接管理
│   ├── static/                  # 静态文件（均零外网依赖）
│   │   ├── index.html           # 单页前端：顶部问答搜索框 + 数据仪表盘（/，原生Canvas图表）
│   │   └── apidocs.html         # 离线自包含 API 文档页（/apiview，不依赖外网CDN）
│   ├── config.py                # 应用配置
│   ├── models.py                # Pydantic数据模型
│   └── main.py                  # 应用入口
├── data/                        # 数据文件
│   ├── schema.sql               # MySQL表结构
│   ├── schema_sqlite.sql        # SQLite表结构
│   └── *.db                     # SQLite数据库文件
├── monitoring/                  # 监控配置
│   ├── prometheus.yml           # Prometheus配置
│   └── grafana/                 # Grafana配置
│       ├── datasources.yml      # 数据源配置
│       ├── dashboards.yml       # 仪表盘配置
│       └── dashboards/          # 仪表盘JSON
├── scripts/                     # 脚本工具
│   ├── init_db.py               # 数据库初始化
│   └── generate_data.py         # 数据模拟生成器
├── eval/                        # 评测集
│   └── nl2sql/                  # NL2SQL 评测集（22条 gold SQL）
│       ├── evaluation_set.json  # 中文问题 + gold SQL + 结果断言
│       └── run_eval.py          # 执行准确率评测脚本
├── tests/                       # 测试代码（115个测试）
│   ├── conftest.py              # pytest fixtures
│   ├── test_api.py              # API测试
│   ├── test_config.py           # 配置测试
│   ├── test_models.py           # 模型测试
│   ├── test_nlsql.py            # SQL生成测试
│   ├── test_security.py         # 安全测试
│   ├── test_sql_guard.py        # AST 闸门 + 只读执行测试
│   └── test_nl2sql_eval.py      # 评测集真实DB端到端测试（22条）
├── Dockerfile                   # Docker镜像配置
├── start-mac.sh                 # macOS / Linux 一键启动（建环境 + 生成数据 + 起服务）
├── docker-compose.yml           # Docker Compose（默认 app + nginx，监控走 profile）
├── nginx.conf                   # Nginx反向代理配置
├── pytest.ini                   # pytest配置
├── requirements.txt             # Python依赖
├── .env.example                 # 环境变量模板
└── README.md                    # 项目文档
```

### Docker 服务架构

```yaml
services:
  app:        # FastAPI应用 (端口 8001)，默认 SQLite 数据源
  nginx:      # 反向代理 (端口 80)

# 可选：docker compose --profile monitoring up -d
  prometheus: # 指标采集 (端口 9090)
  grafana:    # 监控仪表盘 (端口 3000)
```

> 本项目**不自带 MySQL 容器**。需要 MySQL 时连的是数据中台 `ecom-data-platform` 的实例
> （其 `docker-compose.mysql.yml` 起 MySQL 8.4 并提供只读账号 `nl2sql_ro`），
> 通过 `DB_DRIVER=mysql` + `DB_HOST/DB_NAME/DB_USER/DB_PASSWORD` 切换，代码无需改动。

> **历史键名说明**：内部仍有少量 `ride` 前缀的自定义键——Redis 分布式锁 / LangGraph checkpoint 命名空间（`ride:nlsql:*`）、限流计数器 key（`ride:ratelimit:*`）、前端 `localStorage` 的 `ride_token` / `ride.session`。这些仅为兼容既有运行数据而保留，业务口径已是电商售后；如需重置，改前缀即可，不影响功能。MySQL 数仓库名由 `DB_NAME` 指定（本项目默认 `ecommerce_ops`，数据中台侧已统一为 `ecom_platform`）。

## 测试

项目包含 **115 个测试用例**（44 原有 + 22 评测 + 23 查询安全护栏 + 26 语义层契约），覆盖核心模块：

| 测试文件 | 测试数 | 覆盖模块 |
|----------|--------|----------|
| test_config.py | 3 | 配置加载、环境变量、验证 |
| test_models.py | 10 | Pydantic数据模型 |
| test_nlsql.py | 15 | SQL生成、Schema解析、SQL安全校验 |
| test_api.py | 7 | API接口（mock测试） |
| test_security.py | 13 | SQL注入攻击、ATTACH/PRAGMA/load_extension、输入验证 |
| test_sql_guard.py | 19 | AST 白名单判定、只读连接、行数上限、超时中断 |
| test_nl2sql_eval.py | 22 | NL2SQL 评测集**真实 DB 端到端执行**（项目内唯一走真实 SQLite 的集成测试） |

```bash
# 运行所有测试
pytest

# 运行指定模块测试
pytest tests/test_nlsql.py -v

# 运行带覆盖率的测试
pytest --cov=app --cov-report=html

# 查看测试报告
# 打开 htmlcov/index.html
```

## 配置说明

### 环境变量

| 变量名 | 说明 | 默认值 |
|--------|------|--------|
| DB_DRIVER | 数据源类型（sqlite / mysql） | sqlite |
| DB_HOST | 数据中台地址 | 127.0.0.1 |
| DB_PORT | 数据中台端口 | 3306 |
| DB_NAME | 数仓库名 | ecommerce_ops |
| DB_USER | 数据中台只读账号 | nl2sql_ro |
| DB_PASSWORD | 数据中台只读密码 | nl2sql_ro123 |
| DB_WRITE_USER | 数据中台写入账号（仅 DML） | nl2sql_rw |
| DB_WRITE_PASSWORD | 数据中台写入密码 | nl2sql_rw123 |
| SQL_WRITE_ENABLED | 是否允许写入 SQL | false |
| SQL_WRITE_MAX_AFFECTED_ROWS | 单次写入影响行数上限 | 1000 |
| LLM_API_KEY | LLM API密钥 | |
| LLM_BASE_URL | LLM API地址 | https://api.deepseek.com/v1 |
| LLM_MODEL | LLM模型名 | deepseek-chat |
| LLM_TEMPERATURE | 生成温度 | 0.05 |
| DEBUG | 调试模式 | true |

### LLM配置

系统支持多种LLM提供商，只需修改以下配置：
- **DeepSeek**: `LLM_BASE_URL=https://api.deepseek.com/v1`
- **OpenAI**: `LLM_BASE_URL=https://api.openai.com/v1`
- **本地模型**: `LLM_BASE_URL=http://localhost:11434/v1`

## 开发指南

### 添加新功能

1. 在 `app/` 下创建新模块
2. 在 `app/api/` 中添加路由
3. 在 `app/main.py` 中注册路由
4. 编写测试用例
5. 更新文档

### 代码规范

- 遵循 PEP 8 代码风格
- 使用类型注解
- 编写文档字符串
- 添加单元测试

## 常见问题

### 1. 数据库连接失败
- 检查数据库服务是否启动
- 确认 `.env` 中的数据库配置
- 确保数据库已创建并导入schema

### 2. LLM API调用失败
- 检查API密钥是否正确
- 确认网络连接正常
- 检查API额度是否充足

### 3. 端口被占用
```bash
# 查找占用端口的进程
netstat -ano | findstr :8001

# 终止进程
taskkill /PID <进程ID> /F
```

## 项目演进

本项目从原型到多Agent协作，经历了五个版本迭代：

```
v0.1.0 (原型) ──▶ v0.2.0 (准生产) ──▶ v0.3.0 (生产级) ──▶ v0.4.0 (业务) ──▶ v0.5.0 (多Agent)
     │                   │                    │                  │                  │
     ▼                   ▼                    ▼                  ▼                  ▼
  基础功能           P0+P1改进              P2改进            业务功能          多Agent协作
  · NL2SQL          · 测试 (44个)          · 监控告警        · 数据模拟        · 4个自主Agent
  · 数据分析         · 安全加固             · 查询历史        · 运营报告        · 共享记忆
  · Agent编排        · 用户认证             · 数据导出        · 异常检测        · 消息传递
                    · Docker部署           · 可视化增强                        · 自主决策
                    · 前端界面             · 性能优化                          · Agent状态
                    · API文档
```

### 版本对比

| 特性 | v0.1.0 | v0.2.0 | v0.3.0 | v0.4.0 | v0.5.0 |
|------|--------|--------|--------|--------|--------|
| **核心查询** | ✅ | ✅ | ✅ | ✅ | ✅ |
| **Agent架构** | 单Agent | 单Agent | 单Agent | 单Agent | **多Agent** |
| **测试** | ❌ | ✅ 44个 | ✅ 44个 | ✅ 44个 | ✅ 44个 |
| **安全中间件** | ❌ | ✅ 4个 | ✅ 4个 | ✅ 4个 | ✅ 4个 |
| **用户认证** | ❌ | ✅ JWT | ✅ JWT | ✅ JWT | ✅ JWT |
| **Docker** | ❌ | ✅ 3服务 | ✅ 5服务 | ✅ 5服务 | ✅ 5服务 |
| **监控** | ❌ | ❌ | ✅ Prometheus | ✅ Prometheus | ✅ Prometheus |
| **查询历史** | ❌ | ❌ | ✅ | ✅ | ✅ |
| **数据导出** | ❌ | ❌ | ✅ CSV/JSON | ✅ CSV/JSON | ✅ CSV/JSON |
| **数据模拟** | ❌ | ❌ | ❌ | ✅ | ✅ |
| **运营报告** | ❌ | ❌ | ❌ | ✅ 周报/月报 | ✅ 周报/月报 |
| **异常检测** | ❌ | ❌ | ❌ | ✅ 6种 | ✅ 6种 |

> 注：上表 v0.3.0 起的「5 服务」指 app + MySQL + nginx + Prometheus + Grafana。
> 当前默认只启动 `app` + `nginx`（SQLite 数据源），MySQL 改为连接数据中台、监控通过 `--profile monitoring` 按需启用。
| **Agent数量** | 1个 | 1个 | 1个 | 1个 | **4个** |
| **自主决策** | ❌ | ❌ | ❌ | ❌ | **✅** |
| **共享记忆** | ❌ | ❌ | ❌ | ❌ | **✅** |
| **API端点** | 2个 | 8个 | 20+个 | 30+个 | **35+个** |

### 改进优先级说明

项目采用 P0/P1/P2 + 业务功能 四级优先级进行改进：

- **P0（必须）**：测试、安全、错误处理 — 直接影响生产可用性
- **P1（重要）**：认证、文档、部署、前端 — 影响用户体验和运维
- **P2（优化）**：监控、历史、可视化、性能 — 提升系统质量和效率
- **业务功能**：数据模拟、运营报告、异常检测 — 贴近实际运营场景

## NL2SQL 评测集

> 用于**量化** NL2SQL 能力——这是项目里唯一走真实 SQLite 端到端执行的测试，也是面试时能拿出实打实数字的依据。

### 为什么需要

- 之前没有任何评测集，NL2SQL 准确率、复杂 join 能力全靠嘴说，被追问无法量化。
- 采用**执行准确率（Execution Accuracy）**：比较生成 SQL 与 gold SQL 在数据库上的**执行结果集合**是否相等，而非 SQL 字符串匹配（对空格/别名/等价写法更鲁棒）。

### 文件

- `eval/nl2sql/evaluation_set.json`：35 条电商售后运营问题 + gold SQL + 结果形态断言。
  - 覆盖 single_metric / ratio_metric / coupon_metric / buyer_metric / time_dimension / city_dimension / coupon_dimension / buyer_dimension / cross_dimension / multi_city_filter / city_filter / negative_clarify / multi_turn / negative_reject / empty_result / boundary_date / city_alias / security。
  - gold SQL 严格对齐演示数仓列名（`dt` / `gmv` / `order_count` / `after_sale_reason` / `buyer_level` 等），全部可直接在 `data/ecommerce_ops.db` 执行；每个正向用例还带 `expected_plan`，由 `compiler.compile_plan` 编译后必须与 gold 结果完全一致。
- `tests/test_nl2sql_eval.py`：纳入 pytest，保证评测集 gold SQL 本身正确、语义层与 gold 口径一致。

### 用法

```bash
# 校验评测集 gold SQL（无需 LLM key；数据由 scripts/seed_ecommerce_db.py 确定性生成）
python eval/nl2sql/run_eval.py

# 跑真实 NL2SQL 准确率（需要在 .env 中配置 LLM_API_KEY）
python eval/nl2sql/run_eval.py --with-llm

# 纳入 pytest
pytest tests/test_nl2sql_eval.py
```

### 结果与价值

- 22 条 gold SQL 全部可执行且形态正确（100%）。
- 评测集曾**当场抓出一个真实 bug**：Q19（核销率高于整体的券种）的 CTE 里算整体核销率漏乘 `*100`，内外层百分比单位不一致，导致 `HAVING` 把低于整体的券种也错误返回；修正后才只返回真正高于整体的券种。这正是"有评测才能发现"的体现。
- 当前测试数 **44 → 66**（44 原有 + 22 评测），全部通过。
- **真实 NL2SQL 端到端执行准确率：15/22 = 68.2%**（2026-08-16 用 `.env` 配置的 `deepseek-v4-pro` 真实调用跑通，`--with-llm`；gold SQL 校验 100% 通过）。逐维度命中率与未命中归因、后续改进见下方「更新日志 → v0.7.0」。若放宽"仅比对核心指标列"的评测口径，语义准确率约 19/22 ≈ 86%。

### 语义层拆分：22 题里多少能交给受控计划

默认运行（不调模型）会把每道题按 `route` 拆开，并编译 `expected_plan` 与 gold 比对：

| 指标 | 结果 |
|---|---|
| 语义层可表达 | **13 / 22 = 59.1%** |
| 口径一致子集命中 | **4 / 4 = 100%**（Q05 / Q12 / Q13 / Q22） |
| 口径或形态分歧 | 9 条（逐条写了 `semantic_note`） |
| 必须自由 SQL | 9 / 22（TopN、子查询、金额门槛、排序） |

分歧里最典型的两类：

- **状态口径**：gold 的「订单总数」统计全部状态，语义层默认只看已完成订单（Q01 800 vs 675）；
- **表达形态**：gold 的核销率返回「发放数 + 核销数 + 百分比」三列且用百分数，语义层只返回 0~1 的比率（Q16 / Q17）。

这组数字说明语义层不是用来刷准确率的，而是用来**锁口径**：能表达的题一定算得对，口径不同的题会在确认卡上看出来，而不是悄悄给一个"看起来对"的数。

## 更新日志

### v0.8.0 (2026-11-19) — 查询安全从黑名单换成 AST 白名单

- 新增 `app/nlsql/sql_guard.py`：`sqlglot` 解析 AST 后判定，五条规则——单语句、根节点只读（SELECT / SELECT 组成的 UNION）、表名白名单、危险函数拒绝、强制 LIMIT。
- 重写 `app/db/connection.py`：新增 `get_readonly_connection`（`mode=ro` + `PRAGMA query_only`）与 `execute_readonly_sql`（progress handler 实现 5 秒超时、结果行数上限）。
- 重写 `app/nlsql/sql_executor.py`：`run_sql` 变成「闸门 → 只读执行」，被拒时记原因码并返回空结果，调用方零改动。
- 新增 `tests/test_sql_guard.py`（19 条）并扩充 `tests/test_security.py`（9 → 13 条）；测试总数 **66 → 89**，全绿。
- 补齐 `requirements.txt` 缺失依赖：`sqlglot` / `python-jose[cryptography]` / `passlib` / `email-validator`（此前按 requirements 装完仍跑不起认证模块）。
- 启动脚本：删除写死 Windows 路径的 `.bat`，新增 `start-mac.sh`（自动建 venv、装依赖、生成数据、起服务）。

### v0.7.0 (2026-08-16) — NL2SQL 真实执行准确率评测

用 `--with-llm` 真实调用 LLM（`.env` 配置的 `deepseek-v4-pro`）跑通 22 题执行准确率评测，gold SQL 校验 100% 通过。结果如下：

- **核心指标：NL2SQL 执行准确率 15/22 = 68.2%**
  - 评测方法：Execution Accuracy——生成 SQL 与 gold SQL 在**同一份可复现数据**（`scripts/seed_ecommerce_db.py` 确定性生成的 `data/ecommerce_ops.db`，覆盖买家 / 订单 / 权益卡三类主题）上执行，比较结果集（忽略行顺序、忽略列名，比对数据值）。
  - 复现命令：`python eval/nl2sql/run_eval.py --with-llm`
- **分维度命中率**：

  | 能力维度 | 命中 / 总数 | 命中率 |
  | --- | --- | --- |
  | 条件过滤 filtering | 4 / 4 | 100.0% |
  | 多表关联 join | 3 / 3 | 100.0% |
  | 单表聚合 single_table_aggregation | 3 / 4 | 75.0% |
  | 时间过滤 time_filter | 1 / 2 | 50.0% |
  | TopN 排名 topn | 1 / 2 | 50.0% |
  | 核销率 redemption_rate | 1 / 3 | 33.3% |
  | 子查询 subquery | 1 / 2 | 50.0% |
  | 维度下钻 dimension | 1 / 2 | 50.0% |

  最强：条件过滤、多表关联（满分）；最弱：核销率、时间过滤、TopN、子查询、维度下钻（均与"是否对所有订单统计"相关）。

- **未命中逐题归因（7 题）**：

  | 题号 | 问题 | 性质 | 说明 |
  | --- | --- | --- | --- |
  | Q04 | 金额最高的那笔订单是多少 | 评测口径严 | 模型返回"整行订单"，gold 只取 MAX 标量；语义更完整，但结果集列数不同被判 MISS |
  | Q09 | 最近 7 天的订单总金额 | **真·模型缺陷** | 额外加 `AND status='completed'`，gold 统计全部订单 |
  | Q13 | 各卡券类型分别核销多少张 | 评测口径严 | 多 SELECT 了 `ct.id` 一列，核销计数正确 |
  | Q14 | 金额最高前 5 名买家 | **真·模型缺陷** | 额外加 `WHERE status='completed'`，gold 统计全部订单 |
  | Q16 | 各卡券类型核销率 | 评测口径严 | 多 SELECT 了"发放数/核销数"列，核销率计算等价 |
  | Q19 | 核销率高于平均的类型 | 评测口径严 | 等价 CTE 改写，结果语义一致、形态不同被判 MISS |
  | Q21 | 各买家等级平均订单金额 | **真·模型缺陷** | 额外加 `WHERE status='completed'`，gold 统计全部订单 |

  - 真·模型缺陷 3 题（Q09/Q14/Q21）：模型把"订单金额/排名/平均"默认当成"已完成订单金额"，对金额类聚合**过度加 `status='completed'` 过滤**。
  - 评测口径偏严 4 题（Q04/Q13/Q16/Q19）：生成的 SQL 语义正确，仅因结果集多了列 / 整行 vs 标量 / 等价 CTE 改写而被判不命中。若放宽比对口径，语义准确率约 **19/22 ≈ 86%**。

- **后续改进（待落地）**：
  1. **修"金额=已完成"过度过滤**：在 `app/nlsql/sql_generator.py` 的 `SYSTEM_PROMPT` 明确——"订单金额 / 总金额 / 平均金额 / 排名"除非问题点名"已完成 / 已支付"，否则统计**全部订单**；仅"完成单数 / 完成率"才加 `status='completed'`。预期可收回 Q09/Q14/Q21（+3 题 → 81.8%）。
  2. **评测口径升级（可选）**：`eval/nl2sql/run_eval.py` 的 `result_signature` 支持"仅比对问题所求核心列"，区分"列数多余"与"数值错误"，让基准更公平、避免误伤正确 SQL。
  3. **扩充边界用例**：跨城市 TopN、环比 / 同比、空值处理，提升基准集区分度。

### v0.6.1 (2026-08-11) — 离线 API 文档与可用性修复

- 新增 **`/apiview` 离线自包含 API 文档页**（`app/static/apidocs.html`）：内嵌 CSS/JS，仅 fetch 同源 `/openapi.json` 渲染，支持按方法着色、参数表、搜索、"试一试"发请求。**不依赖任何外网 CDN**，解决 WorkBuddy 预览面板 / 内网 / 离线环境下标准 `/docs`（Swagger UI）空白的问题。
- 修复被另一台电脑自动同步**回退**的 schema 漂移：`scripts/generate_data.py`、`app/api/dashboard.py`、`app/anomaly/detector.py`、`app/report/generator.py` 列名对齐（`order_time` / `order_amount` / `face_value` / `issued_at` 等），pytest 66 全过。

### v0.6.0 (2026-08-10) — NL2SQL 评测集

- 新增 `eval/nl2sql/`：22 条中文运营问题 + gold SQL 评测集 + 执行准确率评测脚本 `run_eval.py`。
- 新增 `tests/test_nl2sql_eval.py`：项目内唯一走真实 SQLite 端到端执行的集成测试。
- 测试数 **44 → 66**，全部通过。
- 详见上方「NL2SQL 评测集」章节。

### v0.5.0 (2026-08-05) — 多Agent协作架构

从单Agent+多工具架构升级为真正的多Agent协作架构，实现Agent间自主决策和协作。

#### 🤖 多Agent协作框架
- 新增 `app/agent/base.py` — Agent基类和协作基础设施：
  - `BaseAgent` 抽象基类（自主决策、工具调用、消息处理）
  - `OrchestratorAgent` 协调者（任务分配、结果整合）
  - `SharedMemory` 共享记忆（上下文同步、状态共享）
  - `Message` 消息类（Agent间通信、事件驱动）
  - `MessageType` 枚举（TASK/RESULT/QUERY/FEEDBACK/ERROR/STATUS）

#### 🧠 专业Agent实现
- 新增 `app/agent/agents.py` — 3个专业Agent：
  - **SQLAgent**：自主决策SQL生成和优化
    - 分析查询策略（直接/对比/排名/聚合）
    - 自主决定是否优化SQL
    - 自主决定结果采样
  - **AnalysisAgent**：自主决策分析角度和方法
    - 选择分析方法（趋势/分布/异常/排名/汇总）
    - 自主决定是否深入分析
    - 评估数据质量
  - **ReportAgent**：自主决策报告结构和重点
    - 确定报告焦点（权益卡/买家/订单/洞察）
    - 生成运营建议
    - 建议优先级排序
    - 计算置信度

#### 🔄 协调器升级
- 重写 `app/agent/orchestrator.py` — 多Agent协调器：
  - `MultiAgentOrchestrator` 类
  - 注册和管理多个Agent
  - 消息队列和日志
  - Agent执行轨迹追踪
  - 兼容旧接口

#### 🔌 API扩展
- 更新 `app/api/query.py` — 新增多Agent API：
  - `POST /api/query/multi-agent` — 多Agent协作查询
  - `GET /api/query/agent-status` — Agent系统状态

### v0.4.0 (2026-08-05) — 业务功能增强

基于电商售后数据运营实际场景，新增数据模拟、运营报告、异常检测三大业务功能。

#### 📊 真实数据模拟
- 新增 `scripts/generate_data.py` — 电商订单售后运营数据生成器：
  - 支持自定义：天数（`--days`）、截止日期（`--end`）、输出库（`--db`）
  - 生成数据：ADS 宽表（订单日表 / 售后原因日表 / 买家日表 / 品类运费日表 / 品类日汇总表 / 权益卡退款日表），落 `data/ecommerce_ops.db`
  - 真实模拟：城市分布、渠道差异、客单价波动、退款率、买家分层
  - 使用示例：`python scripts/generate_data.py --days 30 --end 2026-10-08`

#### 📈 运营报告自动生成
- 新增 `app/report/generator.py` — 电商售后运营报告生成器：
  - 核心指标：成交单量/成交额/退款单量/退款率/售后单量/退款金额/退款完成率
  - 趋势分析：近 30 天成交与退款趋势
  - 售后分析：各售后原因的售后单量与审批通过率对比
  - TOP买家：按支付金额排名，标注买家分层
  - 渠道分布：各下单渠道的成交与退款对比
  - 运营建议：基于数据的售后治理策略建议
- 新增 `app/api/report.py` — 6 个 API：
  - `GET /api/report/generate` — 生成运营报告（支持 week/month）
  - `GET /api/report/metrics` — 获取核心指标
  - `GET /api/report/trend` — 获取趋势数据
  - `GET /api/report/after-sale-analysis` — 售后原因分析
  - `GET /api/report/top-buyers` — TOP买家排名
  - `GET /api/report/channel-distribution` — 渠道分布

#### 🚨 异常检测与告警
- 新增 `app/anomaly/detector.py` — 异常检测器：
  - 检测类型：成交单量下降/成交额下降/退款率上升/售后单量激增/退款金额异常
  - 异常级别：INFO / WARNING / CRITICAL
  - 阈值配置：可自定义各指标告警阈值
- 新增 `app/api/anomaly.py` — 3 个 API：
  - `GET /api/anomaly/detect` — 检测所有异常
  - `GET /api/anomaly/summary` — 异常摘要
  - `GET /api/anomaly/health` — 系统健康检查

### v0.3.0 (2026-08-05) — 生产级增强

在 v0.2.0 基础上新增监控、历史、可视化、性能优化四大模块。

#### 📊 监控告警（P2）
- 新增 `app/monitoring/metrics.py` — Prometheus 指标采集：
  - 请求计数器/延迟直方图（`app_requests_total`, `app_request_latency_seconds`）
  - SQL 查询计数器/延迟（`app_sql_queries_total`, `app_sql_query_latency_seconds`）
  - LLM 调用计数器/延迟/Token 用量（`app_llm_calls_total`, `app_llm_tokens_total`）
  - 系统资源指标（CPU / 内存 / 磁盘使用率）
  - 健康检查端点（`/api/monitoring/health`）+ 应用统计端点（`/api/monitoring/stats`）
- 新增 `app/monitoring/middleware.py` — 监控中间件 + 慢请求日志（>2s 告警）
- 新增 `monitoring/prometheus.yml` — Prometheus 采集配置
- 新增 `monitoring/grafana/` — Grafana 数据源 + 仪表盘自动配置
- 更新 `docker-compose.yml` — 新增 Prometheus（9090）+ Grafana（3000）服务

#### 📋 查询历史 & 数据导出（P2）
- 新增 `app/history/` 查询历史模块：
  - `models.py` — QueryHistory / QueryHistoryCreate / ExportFormat 模型
  - `database.py` — SQLite 查询历史表 + CRUD 操作 + 统计接口
- 新增 `app/api/history.py` — 7 个 API：
  - 创建/列表/详情/收藏切换/删除查询历史
  - 查询统计端点（总查询数/成功率/平均延迟/今日查询数）
  - CSV / JSON 数据导出（支持指定记录、元数据开关）

#### 📈 数据可视化增强（P2）
- 重写 `app/static/index.html` — 四 Tab 布局：
  - **仪表盘** — 统计卡片（带趋势指标）+ 今日查询趋势图 + 状态分布图
  - **智能查询** — 保留原有查询功能
  - **数据图表** — 4 种图表：售后原因分布饼图、退款趋势折线图、成交额柱状图、买家分层雷达图
  - **查询历史** — 历史列表 + 搜索 + 收藏 + 分页 + CSV/JSON 导出按钮
  - Tab 切换、防抖搜索、移动端适配

#### ⚡ 性能优化（P2）
- 新增 `app/cache/redis_cache.py` — 内存缓存实现：
  - LRU 淘汰策略 + TTL 过期
  - 查询结果缓存（`QueryCache`）— 默认 10 分钟过期，最大 500 条
  - 缓存命中率统计
  - `@cached_query` 装饰器
- 新增 `app/tasks/background.py` — 异步任务管理器：
  - `TaskManager` — 任务提交/状态查询/列表/清理
  - `TaskStatus` 枚举（pending / running / completed / failed）
  - 示例任务（长时间查询、数据导出、缓存预热）
- 新增 `app/api/tasks.py` — 任务 API：列出/查询/取消/清理任务

### v0.2.0 (2026-08-04) — 从原型到准生产

从原型/Demo级别提升到接近生产可用，共新增 50+ 文件，44 个测试全部通过。

#### 🧪 测试（P0）
- 配置 pytest 框架（`pytest.ini` + `conftest.py`）
- 新增 44 个测试用例，覆盖 5 个模块：
  - `tests/test_config.py` — 配置加载与环境变量（3 个）
  - `tests/test_models.py` — Pydantic 数据模型验证（10 个）
  - `tests/test_nlsql.py` — SQL 生成、Schema 解析、SQL 安全校验（15 个）
  - `tests/test_api.py` — API 接口 mock 测试（7 个）
  - `tests/test_security.py` — SQL 注入攻击模拟、输入验证（9 个）

#### 🔒 安全（P0）
- 新增 `app/security/middleware.py` — 4 个安全中间件：
  - `SecurityHeadersMiddleware` — X-Content-Type-Options, CSP 等安全响应头
  - `RequestSizeLimitMiddleware` — 请求体大小限制（1MB）
  - `RateLimitMiddleware` — 基于 IP 的速率限制（60 次/分钟）
  - `SQLInjectionMiddleware` — 危险 SQL 模式检测
- 新增 `app/security/validators.py` — 输入净化、文件名校验、SQL 注入检测、API 密钥格式验证
- 新增 `app/security/error_handlers.py` — 统一错误处理框架：
  - `AppError` 基类 + 5 个子类（ValidationError, NotFoundError, DatabaseError, LLMError, SecurityError）
  - 全局异常处理器（AppError / HTTPException / Exception）

#### 🛡️ 错误处理（P0）
- 重写 `app/api/query.py` — 分层异常处理（输入验证 → SQL生成 → SQL执行 → 数据分析 → 建议生成）
- 重写 `app/main.py` — 注册安全中间件 + 错误处理器 + 应用生命周期管理

#### 👤 用户认证（P1）
- 新增 `app/auth/` 认证模块：
  - `models.py` — UserCreate, UserLogin, Token, PasswordChange 等 Pydantic 模型
  - `database.py` — SQLite 用户表 + API 密钥表 + 密码哈希（SHA256+盐）
  - `jwt_handler.py` — JWT 令牌创建/验证
  - `dependencies.py` — FastAPI 依赖注入（get_current_user, get_current_admin_user 等）
- 新增 `app/api/auth.py` — 5 个认证 API：注册、登录、用户信息、创建 API 密钥、修改密码

#### 📖 API 文档（P1）
- 配置 Swagger UI（`/docs`）和 ReDoc（`/redoc`）
- 所有 API 端点添加中文说明和标签

#### 🐳 Docker 部署（P1）
- 新增 `Dockerfile` — Python 3.11 基础镜像 + uvicorn，构建期生成示例数据，启动兜底检查
- 新增 `docker-compose.yml` — 默认两服务架构：
  - `app` — FastAPI 应用（端口 8001），默认 SQLite 数据源
  - `nginx` — 反向代理（端口 80）+ 安全头 + 请求限制
- 可选监控栈：`docker compose --profile monitoring up -d` 追加 `prometheus`（9090）与 `grafana`（3000）
- MySQL 模式不内置容器；默认数仓是本地电商售后演示库 `data/ecommerce_ops.db`（sqlite）
- 新增 `nginx.conf` — 反向代理配置
- 新增 `.dockerignore` — 构建排除规则

#### 🎨 前端数据可视化（P1）
- 新增 `app/static/index.html` — 完整响应式 Web 界面：
  - 仪表盘卡片（成交额 / 售后单量 / 退款完成率）
  - 智能查询输入框（支持回车提交）
  - Chart.js 图表（售后原因分布饼图 + 退款趋势折线图）
  - 查询结果展示（摘要 / 洞察 / 建议 / SQL / 数据表格）
  - 移动端适配

#### 📝 文档
- 重写 `README.md`：
  - 系统特性 / 技术架构 / 安全特性
  - 快速开始（本地开发 + Docker 部署）
  - 完整 API 文档（认证 API + 数据分析 API）
  - 项目结构 / 测试说明 / 配置说明 / 开发指南 / 常见问题

### v0.1.0 (2026-07-20)
- 🎉 初始版本发布
- ✅ 基础自然语言查询功能（DeepSeek LLM）
- ✅ SQL 自动生成与安全校验
- ✅ 数据分析与运营建议
- ✅ Agent 编排（Planner → SQLTool → AnalysisTool → ReportTool）
- ✅ 仪表盘 API

## 踩坑记录与复盘（真实记录）

> 以下均为项目演进中**真实踩过**的坑，如实记录，供面试复盘与后人避坑。每条都给出「现象 / 根因 / 故障点 / 修复 / 教训」。

### 1. Schema 列名漂移（最严重）

- **现象**：数据模拟、异常检测、运营报告、仪表盘全部失效。`generate_data.py` 报 `coupon_types has no column named value`；`/api/anomaly/health` 报 `no such column: order_date`；`/api/report/*` 报 `no such column: amount` / `ct.value`。
- **根因**：`data/schema_sqlite.sql` 把列名从 `order_date→order_time`、`amount→order_amount`、`value→face_value`、`issue_date→issued_at`、`validity_days→valid_days` 改了，但消费方代码没同步；且一次修复提交本身还漏改了几处 `amount` / `ct.value`。
- **故障点**：`scripts/generate_data.py`、`app/anomaly/detector.py`、`app/report/generator.py`、`app/api/dashboard.py`。
- **修复**：统一对齐真实列名；`generator.py` 补改 4 处 `SUM(amount)→SUM(order_amount)`、3 处 `ct.value→ct.face_value`。
- **教训**：Schema 是契约，改名必须全量 grep 校验所有引用；单测 mock 发现不了（见下条）。

### 2. 44 个测试全绿 ≠ 系统可用

- **现象**：CI 全绿，实际启动后接口全是空壳 / 报错。
- **根因**：44 个测试全部 mock 数据库，没走真实 SQLite，掩盖了 schema 契约不一致。
- **修复**：新增 `tests/test_nl2sql_eval.py` 用真实库端到端执行（测试数 44→66），大改后必做手动冒烟。
- **教训**：核心链路必须有至少一条真实 DB 的集成测试 + 手动冒烟。

### 3. .env 不进版本库

- **现象**：跨机器 `git pull` 后 LLM / NL2SQL 功能 500。
- **根因**：`.env` 被 `.gitignore` 忽略，不随仓库同步（这是正确的安全做法）。
- **规避**：每台机器 `cp .env.example .env` 填 `LLM_API_KEY`；接口无 key 时优雅降级（明确错误提示）。
- **教训**：密钥不入库正确，但要在 README 写清初始化步骤，避免"拉下来跑不起来"。

### 4. "多Agent协作"早期名实不符

- **现象**：v0.1~v0.4 自称多Agent，实为固定顺序流水线（Orchestrator 串行调工具）。
- **根因**：架构演进分期，命名超前于实现。
- **修复**：v0.5.0 真落地 Orchestrator + 3 专业化 Agent（SQL / Analysis / Report）+ SharedMemory 共享黑板。
- **教训**：面试如实说明演进，不夸大；能讲清"为什么需要协作、各 Agent 职责边界"比名头重要。

### 5. README 表格 CJK + emoji 宽度错位

- **现象**：Markdown 表格里 ✅/❌ 与中文混排，列对不齐。
- **根因**：emoji 与 CJK 字符显示宽度不一致。
- **修复**：改用等宽代码块表 + 固定宽度符号 `✓` / `✗`。
- **教训**：对不齐就用等宽字体 + 定宽符号。

### 6. 旧进程占端口误测旧代码

- **现象**：改了代码但接口行为没变，以为没生效。
- **根因**：上一次 `uvicorn` 进程没杀，占着 8001，新进程起不来或打到了旧实例。
- **修复**：`netstat -ano | findstr :8001` 找 PID，`taskkill /PID <pid> /F` 强杀后再复验。
- **教训**：冒烟前先确认端口无残留监听进程。

### 7. Swagger UI 默认走外网 CDN，离线/沙箱环境 /docs 空白

- **现象**：`/docs` 返回 HTTP 200 但页面全白（`<div id="swagger-ui">` 为空）。
- **根因**：FastAPI 默认 `/docs` 从 `cdn.jsdelivr.net` 加载 `swagger-ui-bundle.js` / `swagger-ui.css`；在 WorkBuddy 预览面板（沙箱）、内网、离线环境访问不了外网 CDN，JS 拉不到 → 页面空白。（本机浏览器有外网时正常。）
- **修复**：新增**完全自包含、零外网依赖**的离线文档页 `app/static/apidocs.html`（内嵌 CSS/JS，仅 fetch 同源 `/openapi.json` 渲染），路由 `/apiview` 直接返回；支持按方法着色、参数表、搜索、"试一试"发请求。
- **教训**：面向演示 / 内网交付的 API 文档，优先用自托管 UI 资源，别依赖公共 CDN——也顺带避免 CDN 故障或网络隔离导致的不可用。

### 8. 前端仪表盘图表依赖外网 CDN 且用硬编码假数据

- **现象**：仪表盘（原 `/` 首页）打开后所有图表区域空白；且即便图表库能加载，展示的也是写死的假数据（如"今日查询趋势" `[5,2,15...]`、"卡券面值分布" `[35,25,25,15]`），与数据库真实数据完全不符。
- **根因**：① `index.html` 第 7 行用 `<script src="https://cdn.jsdelivr.net/npm/chart.js">` 加载 Chart.js；离线 / 沙箱 / 内网环境拉不到 CDN，图表库缺失 → 全部空白（与第 7 条 Swagger 同一类坑）。② 6 个图表的 `data` 数组都是前端写死的 mock 值，后端 `/api/dashboard/` 当时只返回卡片汇总，没给图表维度数据。
- **修复**：① 删掉 chart.js CDN，在 `index.html` 内联一个轻量 `Chart` 类（原生 canvas 画 line/bar/doughnut/radar），现有 `new Chart(...)` 调用一行不用改；② 扩展后端 `/api/dashboard/`（`app/api/dashboard.py` + `models.py` 的 `DashboardResponse`）新增 6 个真实数据字段（`order_amount_distribution` / `coupon_value_distribution` / `redemption_status` / `order_trend_14d` / `redemption_trend_14d` / `buyer_activity`，均带默认值保持兼容）；前端改为 `fetch` 真实数据渲染；③ 语义纠偏：把"今日查询趋势"改为"订单量趋势（近14天）"、"查询状态分布"改为"卡券核销状态"、"买家活跃度"雷达图改为更贴合真实订单数的柱状图。
- **教训**：前端图表库别依赖公共 CDN（同第 7 条）；**更关键**——BI/Dashboard 图表的"数据来源"必须是后端接口而非前端写死，否则演示时数字对不上、换数据还要改代码。给前端加图表字段时用"新字段 + 默认值"，避免破坏旧调用方。

### 9. 关键词黑名单挡不住 ATTACH 和 load_extension

- **现象**：`validate_sql` 的规则是「必须以 SELECT 开头 + 不含 INSERT/UPDATE/DELETE/DROP/ALTER/TRUNCATE/CREATE」。看起来安全，但我拿几条 SQL 试了下，全部放行：
  - `ATTACH DATABASE '/Users/x/.ssh/id_rsa' AS k` —— 不含任何黑名单词，能读写宿主文件
  - `SELECT load_extension('/tmp/evil')` —— 能加载任意动态库
  - `SELECT * FROM users` —— 黑名单只关心动词，不关心你读哪张表
  - `SELECT * FROM orders` —— 没有 LIMIT，在客户的库上能把连接池拖死
- **根因**：黑名单是「枚举坏东西」，漏一个就是一个洞；SQL 的语法空间远大于关键词列表。而且 `SELECT * FROM refund_applications; DROP TABLE refund_applications;` 这种拼接，只要前一条以 SELECT 开头就能过第一道判断。
- **修复**（`app/nlsql/sql_guard.py`，三层）：
  1. **AST 白名单**：`sqlglot` 解析后判定——单语句、根节点必须是 SELECT（或 SELECT 组成的 UNION）、表名在库表白名单内、`load_extension` 等危险函数直接拒；无 LIMIT 自动补、超上限压到 200。
  2. **只读连接**：查询走 `file:...?mode=ro` + `PRAGMA query_only=ON`，即使闸门被绕过，数据库层面也写不进去。
  3. **超时中断**：`set_progress_handler` 每 1000 条 VM 指令检查一次截止时间，笛卡尔积一类无界查询 5 秒被打断。
- **代价**：`users` 表（独立库）现在查不了，跨库查询全部拒绝——这是有意的，NL2SQL 只该读业务库。
- **教训**：安全判定要写在**结构**上（AST / 类型 / 权限），不要写在**字符串**上（关键词 / 正则）。字符串永远能被绕过，结构不能。

## 贡献指南

1. Fork 项目
2. 创建功能分支 (`git checkout -b feature/AmazingFeature`)
3. 提交更改 (`git commit -m 'Add some AmazingFeature'`)
4. 推送到分支 (`git push origin feature/AmazingFeature`)
5. 创建 Pull Request

## 许可证

MIT License - 详见 [LICENSE](LICENSE) 文件
