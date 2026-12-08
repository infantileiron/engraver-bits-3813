# 溪纹标牌坊·雕刻刀尖再研分线

溪纹标牌坊为两条室内导向牌雕刻线回收刀尖。刀具班用木质余料试刻和刀尖显微测量判定哪些刀尖值得再研，哪些复测夹持，哪些退库报废。

## 业务流程

1. 08:00 刀具班从 tip_offcut_nov.csv 导入历班试刻和当班 7 支待查刀尖。
2. 08:15 显微工位登记圆角、最大崩边及端跳，台架回传切槽力增幅。
3. 08:25 参考样本按班次整组留出，查看三类准确率和误判工位。
4. 08:30 检查 RG-P01 与 RG-P02 的 11 分钟再研名额，并接受超额刀尖顺延。
5. 08:40 RG-P03 回夹持台复测，RG-P04 进入磨耗超限报废复核，RG-P05 的材料需要补标样。
6. 09:00 班长复核分线清单，下游工位执行再研并把复刻样留档。

以来源班次整组留出训练 ExtraTrees 多类分类器。输入含材料类别、圆角、崩边、切槽力增幅、跳动和已再研次数。给未知材料、参考跨度外样本及置信度不足者单独派复验，模型候选在可分配再研分钟内排班。

## 启动

```sh
cp .env.example .env
docker compose up -d --build --wait
curl -fsS http://127.0.0.1:19544/healthz
```

示例配置启用模拟数据，适用于 localhost。API 文档位于
`http://127.0.0.1:19544/docs`。Python 必须为 **3.11.2**。
五个服务使用同一套 Compose，FastAPI 和计算 worker 共用 Python 镜像，
NGINX 提供本机 HTTP 入口，PostgreSQL 保存数据版本、计算和签审，Redis 提供 worker 唤醒与登录限流。

| 角色 | 演示账号 | 操作 |
|---|---|---|
| analyst | analyst@demo.local | 上传 CSV，提交异步计算，生成下一班清单 |
| reviewer | reviewer@demo.local | 查看审计，复核签发分线清单或下一班清单 |
| viewer | viewer@demo.local | 查看数据、结果及签发清单，导出 CSV |
| station | station@demo.local | 再研工位：凭 `regrind_id` 回传刀尖复测结果 |

密码均为 `Yangfan-demo-2026`。通过 `POST /api/auth/login` 取得 JWT，
其余业务请求设置 `Authorization: Bearer <token>`。
`docker compose exec -T backend python -m scripts.seed_demo` 可重复初始化演示账号和快照。
独立部署时更新 `JWT_SECRET`、`DB_PASSWORD`，并将 `SEED_DEMO` 设为 `false`。

## 接口

| 流程 | 请求 |
|---|---|
| 读取字段与业务说明 | `GET /api/profile` |
| 读取样本版本和记录 | `GET /api/datasets`、`GET /api/datasets/{dataset_id}/rows` |
| 导入版本 | `POST /api/datasets`，请求体 UTF-8 CSV，头 `Content-Type: text/csv` 与 `X-Dataset-Name` |
| 提交计算 | `POST /api/runs`，JSON 为 `{"dataset_id":"…","options":{}}` |
| 轮询实算和查阅交接清单 | `GET /api/runs/{run_id}`、`GET /api/plans/{run_id}` |
| 记录复核 | `POST /api/plans/{run_id}/review`，JSON 为 `{"decision":"approved","note":"已核对明细"}`，退回用 `returned` |
| 导出已签发的工作清单 | `GET /api/plans/{run_id}/export` |
| 查看再研事件台账 | `GET /api/regrinds[?case_id=…&shift_code=…]` |
| 工位回传复测 | `POST /api/retests`，JSON 为 `{"receipt_id":"…","samples":[…]}`，可用 `Idempotency-Key` 头替代回执号 |
| 查阅复测样本/批次 | `GET /api/retests/samples`、`GET /api/retests/batches`、`GET /api/retest-policy` |
| 开班前生成下一班清单 | `POST /api/shift-boards`，JSON 为 `{"run_id":"…","target_shift":"DEC-NEXT","cutoff_at":"2026-12-08T08:00:00Z","bench_minutes":11}` |
| 查阅/列表下一班清单 | `GET /api/shift-boards/{board_id}`、`GET /api/shift-boards` |
| 签发/退回下一班清单 | `POST /api/shift-boards/{board_id}/review` |
| 导出已签发的下一班清单 | `GET /api/shift-boards/{board_id}/export` |

数据导入按内容哈希去重。CSV 须包含下列字段和唯一的 `case_id`。
`cohort` 接受 `history`（参考或训练）和 `candidate`（待计算）。

| 字段 | 类型 |
|---|---|
| `shift_lot` | category |
| `material` | category |
| `radius_um` | number |
| `chip_um` | number |
| `force_rise_pct` | number |
| `runout_um` | number |
| `cycles` | number |
| `disposition` | optional_category |

## 再研复测回传与下一班清单

再研闭环按下列规则实现，全部有数据库唯一约束与审计事件支撑：

1. **只回传再研过的刀尖。** 分线清单被班长 `approved`（签发）时，其中每个
   `action=本班再研` 的条目生成一条不可变 `regrind_events` 事件（`regrind_id`
   为 32 位 hex），并写入导出 CSV 的 `regrind_id` 列。`POST /api/retests`
   的每条样本必须引用存在的 `regrind_id`，且 `case_id` 与事件一致；否则 422。
   未进入再研排班的刀尖（重夹持、报废复核、补标样、人工复判等）没有事件，
   工位无法为其登记复测。
2. **重试不重复计样。** 批次用 `receipt_id` 或 `Idempotency-Key` 做幂等键：
   同键同载荷重放返回首次响应（`replayed:true`）；同键不同载荷返回 409。
   样本表对 `regrind_id` 有唯一约束——同一次再研事件至多一条复测样本，
   不带回执的重复回传按 `duplicate` 计入逐行结果，不新增样本、不改变计数。
3. **再次再研不回填旧样本。** 同一 `case_id` 在后续班次清单中再次被排到
   本班再研时，签发会新增一条事件且 `regrind_seq` 递增；新复测绑定新
   `regrind_id` 落到新样本行，上一次事件的样本保持原样。
4. **小样本不等于全体准确率。** 复测只覆盖已再研刀尖，是选择性小样本。
   系统不据此计算材料/模型全体准确率；`GET /api/retests/samples` 与清单
   快照只给样本计数和覆盖结构，并携带固定声明
   “复测仅来自已签发再研刀尖的选择性小样本……不能当作材料或模型的全体准确率”。
5. **按测量段核对缺类。** 覆盖分析以崩边量 `chip_um` 分三段：
   低崩边段 `<20 μm`、中崩边段 `20–35 μm`、高崩边段 `≥35 μm`
   （边界见 `GET /api/retest-policy`）。按“材料 × 段”统计截至清单截止时间的
   复测样本；某材料的下一班候选落在某段而该段样本数为 0，即记为缺样类别。
   典型情形：复测集中在中段，而候选含 `chip_um≥35` 的高崩边刀尖。
6. **缺样材料转人工复判并写明缺什么。** 生成下一班清单时，缺样段上的候选
   （无论原模型动作是再研、夹持还是报废复核）统一改派 `刀具班人工复判`，
   `reason` 写明材料、已有样本集中在哪些段、缺少的具体段（如
   “缺少高崩边段（chip_um ≥ 35 μm）样本（该段现有 0 支，至少需 1 支）”），
   并附 `missing_sample_classes` 结构化字段。已有“补台架标样”强拦截的条目
   保留原动作，仅追加 `coverage_note`；票率不足的人工条目追加缺样说明。
   闸门之后，剩余可再研条目按请求的 `bench_minutes` 重新排班。
7. **晚到记录只进下一班。** `POST /api/shift-boards` 的 `cutoff_at` 默认
   为生成时刻；覆盖快照只纳入 `received_at <= cutoff_at` 的样本，晚到样本
   计入 `retest_samples_excluded_late`。清单一旦生成即为冻结快照（含覆盖
   快照与条目），之后到达的复测不会改写它；用更晚的截止时间新建的清单才会
   纳入这些记录。
8. **签发后导出给工位。** 下一班清单经 reviewer `approved` 后，其中新排的
   `本班再研` 条目同样生成 `regrind_events`；`GET /api/shift-boards/{id}/export`
   返回带 `regrind_id` 的 UTF-8 BOM CSV，工位据此发起下一轮回传。未签发导出
   返回 409；重复签发返回 409 并提示新建清单。

自检（需本机 Postgres/Redis，或直接用 Compose 栈）：

```sh
cd backend
python -m pytest tests/ -q
```

测试用独立 `workbench_test` 库（`conftest.py` 默认 `postgresql+psycopg://studio@127.0.0.1:18044/workbench_test`，
已存在的 `DATABASE_URL` 环境变量优先），覆盖上述全部条款的 HTTP 端到端流程。

## 模型参数

- `confidence_min` 允许自动分线的最小票率，默认 0.58，范围 0.34–0.95
- `bench_minutes` 本班可用于再研的分钟数，整数 0–180，默认 11

计算状态为 `queued`、`running`、`succeeded`、`failed`。
计算失败通过 run 的 `error` 返回，修正输入后可提交新 run。
种子由 `backend/src/business/demo.py` 生成，模型拟合与业务分流位于 `backend/src/business/`。
底层 API、存储和签审在 `backend/src/`，镜像启动与演示数据初始化位于 `backend/`。
本地开发可在 `backend/` 下安装 `requirements.txt`，设置 Compose 中的四个连接及认证变量并运行
`uvicorn src.main:app` 和 `python -m src.worker`。

停止栈用 `docker compose down`。项目采用 [MIT](LICENSE)。
