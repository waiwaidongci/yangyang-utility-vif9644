# 蒸汽计量通道裁剪

竹浦蒸汽热网计量服务站的纯后端工作流。结算前汇总直读流量、换算流量、管压、供回水温和补水率。重复换算通道放大回归方差，常数通道影响矩阵秩，人工删列也难以追溯。向差损核对模型发布保留通道、各通道首轮方差膨胀因子与裁剪顺序。

## 本机启动

```bash
cp .env.example .env
docker compose up -d --build --wait
curl --fail http://127.0.0.1:18254/healthz
curl --fail http://127.0.0.1:18254/api/workflow
```

直接访问 API 使用端口 19254，通过网关使用 18254，PostgreSQL 映射至 17754。所有对外端口绑定到回环地址。`/openapi.json` 提供请求与响应结构。Redis、PostgreSQL、API、后台作业和 Nginx 网关各自带健康检查。

首次启动会按 `SEED_DEMO=true` 准备 `steam-meter-zone6.csv` 的合成观测及三种角色。可在容器里执行 `docker compose exec -T backend python -m scripts.seed_demo` 重跑装载。密码 `Local-utility-2026!` 仅供本地演示。非演示部署应设置独立的 `JWT_SECRET` 和 `POSTGRES_PASSWORD`，禁用 `SEED_DEMO`，并按部署环境配置 TLS。手工清理使用 `docker compose down`。只有明确要清除本地数据时才加 `-v`。

| 用户 | 角色权限 |
|---|---|
| analyst | 导入观测、提交计算、浏览并下载已发布产物 |
| reviewer | 审核门槛、记录最终结论、读取审计、下载已发布产物 |
| reader | 查看观测、运行摘要和已发布产物 |

## 按班次交接

1. 分析员在 08:30 从 `POST /api/auth/login` 获得令牌。
2. 值班员通过 `GET /api/steam-meter-slices` 定位 `steam-meter-zone6.csv`。自有批次通过 `POST /api/steam-meter-slices` 以名称和 JSON 行导入。CSV 文件通过 `POST /api/steam-meter-slices/csv?name=<文件名>` 上传，请求类型为 `text/csv`。
3. 通过 `POST /api/runs` 提交 `dataset_id` 及可选 `parameters`。重复请求复用 `Idempotency-Key`。
4. 运行从 `queued` 进入 `running`，最终保存 `succeeded` 或 `failed`。使用 `GET /api/runs/{id}` 获取结果。通过 `GET /api/runs/{id}/triage` 分页取得待复核项。
5. 审核员检查 方差膨胀因子筛选 指标 `max_final_vif`。门槛为 ≤ 5，低质量输出只能拒绝。
6. 审核员向 `PUT /api/runs/{id}/review` 写入 `approve` 或 `reject` 及说明。
7. 下游从 `GET /api/runs/{id}/release` 取带输入 SHA-256 的发布清单，并从同前缀的 `release.csv` 获取观测级或特征级交付。

登录请求样例

```bash
curl --fail http://127.0.0.1:18254/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"analyst","password":"Local-utility-2026!"}'
```

后续请求需提供 `Authorization: Bearer <access_token>`。读接口使用 `limit`、`offset` 分页。数据名称在同一工程内唯一，重复上传相同内容返回同一批次 ID。

## 各站汇总与差损联算

结算前各站不再上交集观测，只按批次交充分统计量：样本数 `count`、各列和 `sums`、交叉积 `cross`（6×6，列序同 `direct_tph`…`makeup_pct`）。差损组把各站**同批最高版本**相加后照原方差膨胀规则联算，结果与逐行计算一致。

| 动作 | 接口 | 规则 |
|---|---|---|
| 建批次 | `POST /api/aggregate-batches` | 指定 `name`、可选 `vif_limit`（2–15，缺省 5） |
| 站交汇总 | `POST /api/aggregate-batches/{id}/submissions` | `station`、`version`，可带 `Idempotency-Key` |
| 查台账 | `GET /api/aggregate-batches/{id}/submissions` | 分页返回各站各版本与 `effective` |
| 签发诊断 | `POST /api/aggregate-batches/{id}/diagnostics` | 合并有效版本、冻结结果 |
| 回读诊断 | `GET /api/aggregate-batches/{id}/diagnostics/{version}` | 原样回读，含 `stations`/`pooled`/`result` |
| 审核诊断 | `PUT /api/diagnostics/{id}/review` | 审核员写 `approve`/`reject`；批准需过 `max_final_vif` 门槛 |
| 建差损模型 | `POST /api/loss-models` | 绑定一个批次 |
| 核定列组合 | `POST /api/loss-models/{id}/combinations` | 审核员在已批准诊断下核定在用列 |
| 取数 | `POST /api/loss-models/{id}/fetch` | 返回在用列及各自 `retained_vif`，回执冻结版本 |

- **最高版本生效**：同一站同批只认版本号最高的一条为 `effective`；迟到的低版本入库留痕但不并入合并，也不重复计数。
- **重试不重复入算**：同一 `Idempotency-Key` 回读原记录；同版本无键重交返回 `409 version_exists`。
- **已发诊断原样回读**：诊断一经签发即冻结合并统计量、各站版本与算法结果，之后更正不影响历史回读。
- **列全保留则照常取**：更正后当前有效汇总仍保留模型在用列时，取数照常进行；**少任一列即停取**，组合转为 `suspended`。
- **重算获批再接**：停取后须由后续诊断重算、经审核 `approve` 且保留该组合全部列，下一次取数才重新接上。
- **并发判定**：取数与更正在批次行锁上串行，回执按取数确认前生效的批次版本与各站版本冻结。

```bash
# 站交汇总（示例数据切两站）
curl --fail -X POST http://127.0.0.1:18254/api/aggregate-batches/$BATCH/submissions \
  -H "Authorization: Bearer $TOKEN" -H 'Idempotency-Key: station-a-1' \
  -H 'Content-Type: application/json' \
  -d '{"station":"station-a","version":1,"count":90,"sums":[...],"cross":[[...],...]}'
```

角色：分析员建批次、交汇总、签发诊断、建模型与取数；审核员审核诊断、核定列组合；任何已登录用户可回读。

## 下游接口

批准后可从 `GET /api/runs/{id}/release/feature-vector` 获取可选列特征投影。下游可按 `mode=all|routine|review` 筛选，并以 `limit` 和 `offset` 分页。每次分页都返回发布批次 SHA-256。

## 观测与算法

每行均需提供批次内唯一的 `id`。范围、参数默认值和错误由 `/api/workflow` 与 API 共同约束。

| 字段 | 输入范围 |
|---|---|
| `direct_tph` | 0–90 |
| `corrected_tph` | 0–100 |
| `header_bar` | 0–45 |
| `feed_c` | 0–180 |
| `return_c` | 0–150 |
| `makeup_pct` | 0–100 |

调优字段为 `vif_limit`。可查阅 `backend/src/domain/algorithm.py` 中的拟合、指标和导出字段。`fixture.py` 固定模拟数据随机种子，作业保存输入哈希及算法参数。演示数据用于验证代码和交接流程，门槛为该模拟团队的验收设置。

## 源码

- `backend/src/domain/` 定义观测、算法、复核门槛和样本；`aggregate.py` 负责充分统计量的校验、合并与联算。
- `backend/src/routes/`、`schemas/`、`services/`、`models/` 分别处理 HTTP、数据结构、业务和查询；汇总批次、诊断与差损取数位于 `aggregates` 同名模块。
- `backend/src/worker.py` 执行后台任务。PostgreSQL 保存队列和领取租约，Redis 加速唤醒并执行请求配额。
- `backend/migrations/` 保存数据库约束。角色、作业状态、审核及列组合状态枚举同时见 `backend/src/enums.py`。`003_aggregates.sql` 定义汇总批次、站交汇总、诊断、差损模型、列组合与取数回执。
- `backend/tests/` 提供真实 PostgreSQL 上的端到端用例，说明见 `backend/tests/TESTING.md`。

本地开发可在宿主机运行 Python 3.11。安装 `backend/requirements.txt` 并设置 `DATABASE_URL`、`REDIS_URL`、`JWT_SECRET` 后，在 `backend/` 执行 `uvicorn src.app:app` 及 `python -m src.worker`。也可以直接通过 Compose 验证完整工作流。测试依赖另见 `backend/requirements-dev.txt`。

License: MIT
