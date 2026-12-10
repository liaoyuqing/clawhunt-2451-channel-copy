# 验收对照（S5-OPS-024 渠道文案生成）

所有命令在仓库根目录执行。`pytest` 用 SQLite（aiosqlite）跑，`scripts/run_e2e.py` 起真实 uvicorn，
`scripts/pg16_verify.py` 需要 `OPS_DATABASE_URL` 指向可写 PostgreSQL 16。

## AC1 · 一次请求 4 个渠道：4 个子任务、4 份草稿，耗时明显小于串行

- 判据命令：`python -m pytest -q tests/test_concurrency.py -k "ac1 or serial_control"`（4 个用例，含串行对照组）
  以及 `python scripts/run_e2e.py`（真实 HTTP + BackgroundTasks）
- 期望：HTTP 202；`children` 长度为 4 且 `channel` 集合等于请求集合；`GET /api/ops/jobs/{id}` 中 4 个子任务
  都是 `drafted` 并各自带 `draft_id`；每份草稿 `review_status == "pending_review"`；
  网关桩固定延迟 D，网关侧总耗时 < 4×D，且任一时刻并发数 == 4（证明是并行而不是顺序跑）。
- 边界：`channels` 只有 1 项时（单渠道）同样 202、1 个子任务；4 项是上限，5 项 → 422。
- 实测：D=0.3s，网关侧 0.297–0.313s（< 1.2s），`max_in_flight=4`，启动偏移全为 0 `（evidence/ac1-concurrency.json、evidence/e2e-run.json）`。
- 失败长相：若退化成串行，网关侧耗时 ≈1.2s、`max_in_flight` 为 1，脚本断言 `gateway_elapsed_s < serial_sum_s` 直接抛断言失败。

## AC2 · 仅小红书渠道失败，其余 3 个照常成稿

- 判据命令：`python -m pytest -q tests/test_concurrency.py -k "ac2 or transient"`
- 期望：桩网关按渠道注入故障；`children` 里 `xiaohongshu.status == "failed"` 且带 `error_code`，
  其余 3 个 `drafted` 并各有草稿；接口本身仍是 202（不整批 500）；父任务终态 `done`。
- 边界：全部渠道失败时父任务终态 `failed`，但仍返回聚合结构；失败渠道不写草稿，`draft_id` 为 `null`。
- 实测：`{wechat_article: drafted, xiaohongshu: failed, community: drafted, notice: drafted}`，`drafted_count=3` `（evidence/ac2-failure-isolation.json）`。
- 失败长相：若异常逃逸，gather 会把整批标记失败或接口返回 500，`drafted_count` 变 0/1。

## AC3 · 含 notice 但缺 notice_type → 422

- 判据命令：`python -m pytest -q tests/test_api_validation.py -k ac3`（3 个用例）
- 期望：HTTP 422，且 `detail[0].msg` 含 `notice_type is required`；给了合法 `notice_type` 的同批请求 202。
- 边界：`channels=["notice"]` 单项也要校验；`notice_type` 取值不在枚举内同样 422；不含 notice 时传 `notice_type` 合法（忽略）。
- 实测：422 + `Value error, notice_type is required when channels contains notice` `（evidence/e2e-run.json → validation）`。

## AC4 · channels 重复 → 422

- 判据命令：`python -m pytest -q tests/test_api_validation.py -k ac4`（5 个用例，含 `notice` 重复与三连重复）
- 期望：`channels` 中同一渠道出现两次（含 `notice` 重复）都返回 422，`detail` 指向 `body.channels`。
- 边界：大小写/空格变体不走白名单，同样是 422（枚举校验先于去重）；4 项不重复合法。
- 实测：两个重复用例均 422，`loc=(body, channels)` `（evidence/e2e-run.json → validation）`。

## AC5 · 草稿只进复核队列，接口无任何发布/发送参数

- 判据命令：`python -m pytest -q tests/test_review_queue.py`（2 个用例：OpenAPI 无发布路由、OpenAPI 完整）
- 期望：草稿 `review_status == "pending_review"`；请求体 `extra=forbid`，附带 `publish=true` 或 `schedule_at` 的请求 422；
  OpenAPI 里 `POST /api/ops/channel-copy/generate` 的请求 schema 不含发布相关字段。
- 实测：`docs/openapi/openapi.json` 的 `GenerateRequest` 只有 `event_id/manual_inputs/channels/highlights/tone/notice_type/extra`。

## AC6 · 每日上限按渠道数计

- 判据命令：`python -m pytest -q tests/test_quota_and_clock.py`（4 个用例）
- 期望：上限 50、已用 49 时，2 渠道批次 429（整批拒绝，不留半批），1 渠道批次成功；并发 8 个 4 渠道请求最多成功 1 个；
  跨自然日（Asia/Shanghai，时钟注入）后额度重置。
- 边界：`used == limit` 必拒；`used + n == limit` 允许。

## AC7 · 费用文字由组装器生成

- 判据命令：`python -m pytest -q tests/test_assembler.py`（14 个用例）
- 期望：AI 文本中的 `¥`/`元`/`RMB` 金额被剥离并记 `ai_money_stripped`；费用句子取 `FeeItem.amount_fen: int`，
  按分格式化（`120000` → `¥1,200.00`）；非整数/负数直接 `TypeError`。

## AC8 · 数据库迁移与并发在真实 PostgreSQL 16 上成立

- 判据命令：`python scripts/pg16_verify.py`（默认 schema `clawhunt_2451_verify`，跑完 drop）
- 期望：`alembic upgrade head` 退出码 0；5 张表齐；`(parent_job_id, channel)` 唯一约束可命中；JSONB 可存快照；
  HTTP 并发与大额/校验断言全过；末行 `PG16_RESULT: PASS`。
- 实测：PostgreSQL 16.16，`alembic_revision=0001_channel_copy`，`unique_constraint_hit=true`，`PG16_RESULT: PASS` `（evidence/pg16-verify.json）`。