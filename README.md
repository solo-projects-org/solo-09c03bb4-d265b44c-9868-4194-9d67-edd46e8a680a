# 公交排班结构准点率差核算服务

用 FastAPI 实现的精确核算接口：给定线路类别（行）、时段（列）的合计、少数已知格班次数，以及基期/本期各格的实测班次和准点班次，枚举/优化所有符合排班记录的非负整数排班表，求：

\[
\Delta_{\min}=\min_X \sum_{i,j}\frac{x_{ij}}{S}
\left(\frac{O^{(1)}_{ij}}{N^{(1)}_{ij}}-\frac{O^{(0)}_{ij}}{N^{(0)}_{ij}}\right)
\]

\[
\Delta_{\max}=\max_X \sum_{i,j}\frac{x_{ij}}{S}
\left(\frac{O^{(1)}_{ij}}{N^{(1)}_{ij}}-\frac{O^{(0)}_{ij}}{N^{(0)}_{ij}}\right)
\]

其中 \(S=\sum_i R_i=\sum_j C_j\) 为标准排班总数，范围 \(1\sim100000\)；行、列数均为 \(1\sim6\)。

所有分数均使用 Python `Fraction` 精确计算，不经过浮点优化。极值由精确分数费用流求出；运输网络具有整数性，因此返回的见证表一定是非负整数表。

## 启动

### Docker Compose

```bash
docker compose up --build
```

服务地址：<http://127.0.0.1:8000>

- 交互式文档：<http://127.0.0.1:8000/docs>
- 健康检查：<http://127.0.0.1:8000/health>
- 准点率差核算主接口：`POST http://127.0.0.1:8000/api/v1/assessments`
- 接续归并接口：`POST/PUT/GET http://127.0.0.1:8000/api/v1/transfer-batches`（见下文“接续归并 API”）

兼容别名：`/api/v1/evaluate`、`/api/evaluate`、`/evaluate`、`/assess`、`/calculate`。

也可以直接运行包含正常取界、100000 班边界、缺实测退回和冲突退回的脚本：

```bash
./examples/curl_examples.sh
# 或指定其他地址：BASE_URL=http://127.0.0.1:18080 ./examples/curl_examples.sh
```

### 本地 Uvicorn

```bash
python -m pip install -r requirements.txt
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

## 请求格式

完整示例见 [`examples/request.json`](examples/request.json)：

```bash
curl -sS -X POST http://127.0.0.1:8000/api/v1/assessments \
  -H 'Content-Type: application/json' \
  --data-binary @examples/request.json
```

主要字段：

| 字段 | 说明 |
| --- | --- |
| `row_totals` | 各行（线路类别）合计，非负整数，长度 ≤ 6 |
| `column_totals` | 各列（时段）合计，非负整数，长度 ≤ 6 |
| `row_labels` / `column_labels` | 可选标签，仅用于回显和问题定位 |
| `total_shifts` | 可选；若提供，必须等于行/列合计之和，且在 1～100000 |
| `fixed_cells` | 少数已知格：`{"row": 0, "column": 1, "shifts": 2}` |
| `baseline` / `current` | 基期/本期数据 |
| `*.measured_shifts` | 各格实测班次矩阵；`0` 表示该期该格无实测班次 |
| `*.on_time_shifts` | 各格准点班次矩阵，必须满足 `0 <= on_time <= measured` |

坐标约定：JSON 中的 `row`、`column`、`row_index`、`column_index` 默认是 **0 基下标**；`row_number`、`column_number` 为 **1 基编号**。如果调用方希望把普通 `row`/`column` 按 1 基解析，可在请求顶层加 `"index_base": 1` 或 `"one_based": true`；显式 `row_index` 仍保持 0 基。也支持 `row_label` / `route_category` / `time_period` 传标签。

如果排班记录是“矩阵中少数格有数字、其余格为未知”，可改用 `schedule_matrix`（或 `fixed_matrix`），未知格填 `null`。矩阵中的 `0` 表示该格被明确固定为 0。

服务还兼容 `row_sums`、`col_totals`、`known_cells`、`actual_shifts`、`punctual_shifts`、`base`、`previous`、`report` 等常见别名字段。

## 试算取界示例

[`examples/request.json`](examples/request.json) 的行合计 `[2,2,2]`、列合计 `[3,3]`，已知第 1 行第 2 列为 2 班。可行表只有两张：

```text
最小值见证表       最大值见证表
[[0,2],            [[0,2],
 [1,1],             [2,0],
 [2,0]]             [1,1]]
```

实际响应中的关键字段为：

```json
{
  "status": "ok",
  "total_scheduled_shifts": 6,
  "minimum": {
    "fraction": "1/12",
    "difference": {"numerator": 1, "denominator": 12, "fraction": "1/12"},
    "schedule": [[0, 2], [1, 1], [2, 0]]
  },
  "maximum": {
    "fraction": "1/4",
    "difference": {"numerator": 1, "denominator": 4, "fraction": "1/4"},
    "schedule": [[0, 2], [2, 0], [1, 1]]
  }
}
```

每个极值对象还附带该见证表对应的两期加权准点率：

- 最小值表：基期 `1/2`，本期 `7/12`，差 `1/12`
- 最大值表：基期 `1/2`，本期 `3/4`，差 `1/4`

### 100000 班边界

```bash
curl -sS -X POST http://127.0.0.1:8000/evaluate \
  -H 'Content-Type: application/json' \
  --data-binary @examples/request_boundary.json
```

该例只有一个格且固定为 `100000` 班，结果唯一：

```text
minimum = maximum = (6/7 - 1/3) = 11/21
schedule = [[100000]]
```

## 退回场景

### 可能排班为正但某期无实测班次

接口先对每个未知格做“强制至少 1 班”的可行性检查，因此列出的是 **所有可能在某张可行表中大于 0 的问题格**，而不只是某一张见证表里的正格。

```bash
curl -i -X POST http://127.0.0.1:8000/api/v1/assessments \
  -H 'Content-Type: application/json' \
  --data-binary @examples/request_blocked.json
```

返回 HTTP `422`：

```json
{
  "status": "missing_measurements",
  "message": "存在可能排有班次但某一期没有实测班次的格；为避免无依据加权，本次不出数。",
  "blocked_cells": [
    {
      "row": 0,
      "column": 0,
      "row_number": 1,
      "column_number": 1,
      "missing_in": ["current"],
      "baseline_measured_shifts": 4,
      "current_measured_shifts": 0
    },
    {
      "row": 0,
      "column": 1,
      "row_number": 1,
      "column_number": 2,
      "missing_in": ["baseline"],
      "baseline_measured_shifts": 0,
      "current_measured_shifts": 5
    }
  ],
  "result_available": false
}
```

被排班记录明确固定为 0、或由行列合计强制为 0 的格，即使实测缺失也不会拦截核算。

### 排班记录冲突

```bash
curl -i -X POST http://127.0.0.1:8000/api/v1/assessments \
  -H 'Content-Type: application/json' \
  --data-binary @examples/request_conflict.json
```

行/列合计不一致、已知格超过行列合计、同一格的重复记录数值不同，或扣除已知格后残量运输网络不可行，均返回 HTTP `409`：

```json
{
  "status": "schedule_conflict",
  "message": "排班记录不一致，无法构造任何符合条件的排班表。",
  "conflicts": [
    {"code": "residual_transportation_infeasible"}
  ],
  "feasible": false
}
```

字段类型、矩阵维度、负数、`on_time > measured` 等请求格式/数值语义错误返回 HTTP `422`，`status` 为 `invalid_request`。

如果调用方希望业务退回也使用 HTTP 200，可加查询参数 `?always_200=true`，响应体中仍保留 `status`、`conflicts` 或 `blocked_cells`。

## 正确性核对

核心测试包含：

- 120 组随机小尺寸实例，与穷举所有非负整数排班表得到的最小/最大值逐例比较；
- 比对“可能为正”的格集合与穷举结果；
- 校验返回的每张见证表满足行列合计、固定格和非负整数约束；
- 用见证表重新计算两期加权率和差值，确认与返回分数完全相等；
- 1×1、全固定表、6×6、100000 班性能边界；
- 缺实测退回、结构冲突、非法准点数和 API 别名。

接续归并测试（`tests/test_transfer_core.py`、`tests/test_transfer_api.py`）包含：

- 初版无接续时计划班按自身实到判定，自身缺报不计、备用段全部待核；
- 换报后以链尾实到在原计划格计一次，准点/晚点更正、链尾缺报不计、多跳链取最后一段；
- 未知段号、成环（含自环）、分叉、合流、计划班被接续五类退回，且退回后版号与关系不变；
- 所见版号过期退回；旧版在多次换报后仍可完整查询；
- SQLite 写入失败时事务回滚、沿用原关系；关闭重开后版本与结果仍在。

运行：

```bash
python -m unittest discover -s tests -v
```

API 测试需要 `fastapi`、`uvicorn`、`httpx`；可使用：

```bash
python -m pip install -r requirements-dev.txt
python -m unittest discover -s tests -v
```

## 接续归并 API

公交途中换车后，考核组要查清“用哪一段的末站实到给原班次计数”。本服务新增接续归并子系统，用 SQLite 持久化，所有历史版号不可变。

### 领域规则

- 建批时一次登记两期（基期/本期）的**计划班**和**备用段**，并固定共用的线路类别和计划时段顺序，二者各不超过 6 类。
- 每个段有唯一编号；末站实到时刻可缺报。计划班另外登记期别、线路类别、时段和准点截止时刻。
- 建批即生成 **version=1 的初版，初版无接续**。
- 调度带**所见版号整表换报**接续关系（不是增量补丁）。出现以下任一情况整表退回，不产生新版，沿用原关系和结果：
  - 引用未知段号；
  - 成环（含自环）；
  - 分叉（同一起点指向多个段）；
  - 合流（多个段指向同一终点）；
  - 把计划班接到别段之后（计划班只能是链首）。
- 每个计划班只凭**接续链链尾**的末站实到，在原计划格计一次：实到不晚于该计划班准点截止时刻算准点；链尾缺报则不计。
- 计划班接续链之外的备用段列为**待核（pending_review）**。
- 换报期间仍可查询完整旧版；所见版号过期（与当前版不一致）或写入失败时，沿用原关系和结果。
- 取数从同一版返回版号、各计划班采用的实到段号、待核名单，以及可直接用于原核算的两期矩阵（每格 `counted/on_time/missing_tail`）。

### 接口一览

| 方法与路径 | 说明 |
| --- | --- |
| `POST /api/v1/transfer-batches` | 建批，返回 version=1 快照（HTTP 201） |
| `PUT /api/v1/transfer-batches/{batch_id}/connections` | 带所见版号整表换报（POST 为兼容别名） |
| `GET /api/v1/transfer-batches/{batch_id}` | 取当前版快照；`?version=N` 取任意历史版 |
| `GET /api/v1/transfer-batches/{batch_id}/versions` | 列出全部历史版号 |

### 建批请求

完整示例见 [`examples/transfer_batch.json`](examples/transfer_batch.json)：

```json
{
  "batch_id": "DEMO-2026-11",
  "route_categories": ["干线", "支线"],
  "time_slots": ["早高峰", "晚高峰"],
  "planned_shifts": [
    {
      "segment_id": "P-BASE-1",
      "period": "baseline",
      "route_category": 0,
      "time_slot": 0,
      "on_time_deadline": "2026-11-26T09:00:00+08:00",
      "actual_arrival": "2026-11-26T09:10:00+08:00"
    }
  ],
  "backup_segments": [
    {"segment_id": "BK-1", "actual_arrival": "2026-11-26T08:50:00+08:00"},
    {"segment_id": "BK-3"}
  ]
}
```

字段说明：

| 字段 | 说明 |
| --- | --- |
| `batch_id` | 批编号，全局唯一；重复建批返回 409 |
| `route_categories` / `time_slots` | 共用的线路类别/计划时段标签，1～6 个且不重复 |
| `planned_shifts[].period` | `baseline`/`current`，也接受 `基期`/`本期`、`0`/`1` |
| `planned_shifts[].route_category` / `time_slot` | 0 基下标或已登记标签 |
| `planned_shifts[].on_time_deadline` | 必填，ISO 8601 时刻 |
| `actual_arrival` | 末站实到时刻，可省略或留空表示缺报 |
| `backup_segments` | 备用段数组，只含段号和可选实到 |

同批时刻的时区写法必须一致（带时区与不带时区不能混用），否则返回 422。

### 整表换报

[`examples/transfer_replace.json`](examples/transfer_replace.json)：

```json
{
  "expected_version": 1,
  "connections": [
    ["P-BASE-1", "BK-1"],
    ["P-BASE-2", "BK-2"],
    ["P-CUR-1", "BK-3"]
  ]
}
```

边也支持对象写法 `{"from_segment": "...", "to_segment": "..."}`。`connections` 是整表：空数组表示该版无任何接续。

成功返回新版快照（版号 +1）。结构退回返回 HTTP 409，`status=connection_rejected`，`rejections` 一次性列出全部问题及当前版号；过期提交返回 `status=version_conflict`；请求格式错误返回 HTTP 422，`status=invalid_request`；批或版号不存在返回 404。

### 取数快照

`GET /api/v1/transfer-batches/{batch_id}`（或 `?version=1`）返回同一版的：

- `version` / `current_version`：所取版号与当前版号；
- `connections`：该版完整接续边；
- `planned_shifts[]`：每个计划班的链 `chain`、链尾 `tail_segment`、链尾实到、是否计数、是否准点；
- `adopted_segments[]`：各计划班**采用的实到段号**及计数/准点结论；
- `pending_review[]`：链外备用段（待核）名单；
- `matrices.baseline` / `matrices.current`：两期矩阵，行列顺序与建批的线路类别/时段一致，每格为 `{"counted", "on_time", "missing_tail"}`，可直接喂给原准点率核算。

### 可调用示例

```bash
./examples/transfer_curl_examples.sh
# 或指定地址：BASE_URL=http://127.0.0.1:18080 ./examples/transfer_curl_examples.sh
```

脚本依次演示：建批、初版快照、未知段号退回、成环退回、成功换报（接续更正为准点）、旧版完整可查、版号清单、过期提交退回、最终状态确认。

### 持久化与部署

SQLite 数据文件路径由环境变量 `TRANSFER_DB_PATH` 控制，默认 `/data/transfer.db`。`docker-compose.yml` 已声明命名卷 `transfer-data` 挂到 `/data`，容器重建后数据保留；写操作使用 `BEGIN IMMEDIATE` 串行化，每版的边和结果在同一事务原子落库，旧版行不做覆盖。

## 实现说明 / 待补工作

- 可行性和“某格能否为正”使用 Dinic 最大流。
- 极值使用精确分数费用的最短增广路最小费用流；行列最多各 6、总班次最多 100000 时，本地随机压测单例约在十几毫秒内。
- 接续归并子系统位于 `app/transfer/`：`parsing.py` 负责建批/换报请求解析，`graph.py` 负责整表结构校验（未知段号/成环/分叉/合流/计划班被接续）与链尾归并核算，`store.py` 负责 SQLite 版本化持久化（WAL、`BEGIN IMMEDIATE`、事务原子换版、旧版行不可变），`routes.py` 挂载 FastAPI 路由。
- 接续归并的测试覆盖：链尾实到更正准点/晚点、链尾缺报不计、多跳链、待核名单、五类结构退回、版号过期、旧版完整可查、写失败回滚沿用原关系、跨连接持久化（共 35 个用例，含 9 个 API 用例）。
- 原准点率差核算接口仍是无状态计算；接续归并使用 SQLite 持久化。整个服务暂无鉴权，若上线到真实内网，可补鉴权、审计日志、请求大小限制和速率控制。
- 本仓库交付了 `docker compose.yml` 并校验了 YAML/代码与本地 Uvicorn 实调（接续示例脚本已对运行中的服务实跑通过）；当前开发沙箱没有 Docker/Podman 可执行程序和容器 socket，因此未能在该沙箱内实际执行 `docker compose up --build`。在装有 Docker Compose 的环境中可直接运行上文命令。
- 待补：历史版本目前只追加不清理，长期运行需要按批次制定版号保留/归档策略；段号容量上限设为 100000，如考核规模更大需要再评估。
