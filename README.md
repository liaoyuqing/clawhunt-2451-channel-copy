# 渠道文案生成接口（S5-OPS-024）

运营辅助模块的「一稿多渠道」生成接口：一次提交选出 1–4 个渠道，服务端创建 1 个父任务 + 每个渠道 1 个子任务，
子任务用 `asyncio.gather` 并行跑同一条生成管线，各产出一份 L2 草稿并进入复核队列。

依赖工单 **S5-GW（模型网关与 AI 复核队列）** 尚未交付，本仓库内置接口桩 `StubModelGateway`，并给出真实客户端
`HttpModelGateway`；把 `OPS_GATEWAY_BASE_URL` 指向网关即可切换，对接点见下文「与 S5-GW 的对接点」。

## 技术栈

- Python 3.11+ / FastAPI / SQLAlchemy 2（asyncio）/ Alembic / PostgreSQL 16 / Pydantic v2
- 本仓库不使用 Redis（本单无缓存需求），配置与密钥只从环境变量读取
- 测试用 SQLite（aiosqlite）跑单元与接口用例，另用脚本在真实 PostgreSQL 16 上验证迁移与 JSONB

## 目录

```
app/
  api/channel_copy.py      HTTP 路由：generate / jobs 聚合 / draft 读取 / 用量
  api/deps.py              认证边界桩（X-Org-Id 等请求头，缺省取自环境变量）
  core/config.py           OPS_* 环境变量
  db.py                    异步引擎与会话（PG 走连接池，SQLite 走 NullPool）
  models/                  ops_generation_job / ops_channel_job / ops_copy_draft / ops_daily_channel_usage
  schemas/channel_copy.py  请求体校验（全部 422 出处）与响应模型
  services/gateway.py      S5-GW 协议 + HTTP 客户端 + 接口桩
  services/pipeline.py     公共生成管线：网关调用 -> 组装器
  services/assembler.py    文案组装与费用文字（金额只在组装器里出现）
  services/orchestrator.py 父/子任务创建、配额、asyncio.gather 并行执行、状态聚合
alembic/versions/0001_channel_copy_tables.py
scripts/run_e2e.py         起真实 uvicorn 做端到端（真实 HTTP + BackgroundTasks）
scripts/pg16_verify.py     真实 PostgreSQL 16：alembic 迁移、JSONB、唯一约束、并发与故障隔离
docs/checks/acceptance.md  逐条验收对照（判据命令 + 期望 + 边界 + 失败长相）
evidence/                  上述脚本与测试的真实输出
```

## 安装与运行

```bash
python -m venv .venv && . .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
# 仅本地演示（不建表，生产用 alembic 迁移）
set OPS_GATEWAY_BASE_URL=stub://latency=0.2          # cmd；bash 用 export
set OPS_DATABASE_URL=postgresql+psycopg://<user>:<password>@<db-host>:5432/<db>
alembic upgrade head
uvicorn app.main:app --port 8000
```

预期输出：uvicorn 打印 `Application startup complete.`；`GET /docs` 可打开 OpenAPI 页面。

## 测试

```bash
python -m pytest -v              # 41 个用例，全绿（evidence/pytest-output.txt）
python scripts/run_e2e.py        # 真实 uvicorn 端到端，末行 E2E_RESULT: PASS
python scripts/pg16_verify.py    # 需 OPS_DATABASE_URL 指向 PG16，末行 PG16_RESULT: PASS
```

`pg16_verify.py` 会在 `OPS_PG_SCHEMA`（默认 `clawhunt_2451_verify`）里建对象，跑完 `drop schema ... cascade`，
不在库里留残留；口令只从环境变量读，脚本不打印连接串。

## 接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/ops/channel-copy/generate` | 建父任务+子任务，返回 202 `{parent_job_id, children[{channel, job_id}]}`；配额用尽返回 429 |
| GET | `/api/ops/jobs/{parent_job_id}` | 聚合父状态与各子任务 `status` / `draft_id` / `error_code` |
| GET | `/api/ops/drafts/{draft_id}` | 读取一份草稿（`review_status` 恒为 `pending_review`） |
| GET | `/api/ops/channel-copy/usage` | 当日按渠道计的用量与剩余额度 |

OpenAPI：`docs/openapi/openapi.json`（由 `create_app().openapi()` 导出，可用 `/docs` 复核）。

请求体规则（违反任一条都是 422）：

- `event_id` 与 `manual_inputs` 二选一，必须且只能给一个
- `channels` 1–4 项，取值 `wechat_article` / `xiaohongshu` / `community` / `notice`，不可重复
- `highlights` 正好 3 条、每条 ≤50 字（按字符计，含 50 字边界）
- `tone` 为 `formal` / `friendly`（正式 / 轻松）
- `channels` 含 `notice` 时 `notice_type` 必填，取值 `membership_open` / `event_reminder` / `policy_change` / `closing_notice`

## 关键设计

- **并行与隔离**：每个子任务在自己的会话里跑完整管线；异常在子任务内部收口成 `status=failed` + `error_code`，
  `gather(return_exceptions=True)` 再加一层兜底，所以一个渠道失败不会取消、也不会拉垮其他渠道。
  父任务在全部子任务结束后落终态：全部失败记 `failed`，否则 `done`（逐渠道结果看 `children[]`）。
- **每日上限按渠道数计**：发起时用一条 `UPDATE ... WHERE used + n <= limit` 原子占额，满额整批评拒绝（429），
  不会出现「部分渠道建出来、部分没建」。按 `Asia/Shanghai` 自然日切日，时钟可注入以便测试。
- **草稿只进复核队列**：`ops_copy_draft.review_status` 恒为 `pending_review`，请求体与路由都不接受任何
  发布/发送/定时参数（`extra=forbid`，多传 `publish` 直接 422）。
- **费用文字由组装器给出**：AI 文本里出现的金额会被组装器剥掉，费用句子只由 `FeeItem(amount_fen: int)`
  格式化（分 -> `¥1,200.00`），非整数或负数直接抛错。
- **测试数据虚构**：示例里的沙龙、产业园、会员企业均为虚构。

## 与 S5-GW 的对接点

| 位置 | 现状 | 对接方式 |
| --- | --- | --- |
| `app/services/gateway.py: ModelGateway` | 协议，管线只依赖它 | S5-GW 交付后实现同名方法即可 |
| `HttpModelGateway.generate` | `POST {OPS_GATEWAY_BASE_URL}/v1/generate`，`X-Api-Key` 取自 `OPS_GATEWAY_API_KEY` | 网关地址/鉴权头以 S5-GW 的实际契约为准 |
| `StubModelGateway` | 固定延迟、可注入故障（按渠道） | 测试与本地演示 |
| 草稿落库 | 直接写 `ops_copy_draft` | S5-GW 的复核队列接管后，改为向队列投递 `draft_id` |
| 事件来源 | `event_id` 走 mock（标题取事件号前缀） | 事件中心工单交付后替换 `_create_from_request` 里的取值 |
| 认证 | 请求头 `X-Org-Id` / `X-Site-Id` / `X-User-Id`，缺省取环境变量 | 接入统一网关后换成 JWT 解析 |

## 已知边界

- `BackgroundTasks` 在本进程内执行：进程重启会丢掉排队中的任务（终态不变，仍是 `queued`/`running`）。
  生产接入时把 `run_parent` 投到 Celery/RQ 等队列即可，编排器接口不变。
- 429 的响应体为 `{"detail": {"code": "daily_quota_exceeded"}}`；被拒绝的批次不产生子任务记录。
