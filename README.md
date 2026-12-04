# 项链复串工单（Necklace Re-threading Work Orders）

项链断线后，修理师要把仍串在残线上的珠段按原串接回。本服务用 **FastAPI + SQLite**
管理复串工单：录入从扣头起的原串珠色（最多 80 颗）和最多 8 个珠段（编号 + 从记号端
起的珠色），自动枚举所有“整段吻合、互不重叠”的可行摆法，**只推荐在所有可行摆法中
位置和朝向都一致的珠段**，并支持按推荐登记接回、更正/移除未接珠段；更正导致无解时
自动退回，保留原工单和建议；已接珠段按原位置和朝向固定保留。

## 一、领域规则

> 多珠回文段（正序等于逆序，如 `["R","G","G","R"]`）从两头看珠色顺序相同，正向和
> 调头都吻合、占用同一组珠位，但**记号端在左和在右是两种可区分的摆法**：两种朝向
> 都列入可行摆法，因此这类珠段不会被推荐、也不能登记接回。只有单珠段两端重合，
> 同一珠位的正向/调头才视为一种物理摆法。

| 概念 | 约定 |
| --- | --- |
| 原串 | 从扣头起录珠色，位置编号 `0..N-1`，最多 80 颗 |
| 珠段 | 从**记号端**起录珠色，每工单最多 8 个，编号唯一 |
| 调头 | 珠段可整体翻转：`forward`（记号端在左）/ `reversed`（记号端在右） |
| 整段吻合 | 珠段作为连续子串与原串完全同色（调头时按逆序比较） |
| 互不重叠 | 各珠段占用的原串位置不相交；已接珠段视为固定障碍位 |
| 推荐 | 仅当某珠段在**全部**可行摆法中起始位置与**记号端朝向**完全一致 |
| 登记 | 只能登记当前推荐珠段；登记后状态变为 `connected` 并固定 |
| 更正 | 仅未接珠段可更正珠色；更正后无可行摆法则**自动退回**，原工单与分析建议保留 |
| 移除 | 仅未接珠段可移除；已接珠段不可更正、不可移除 |
| 旧已接多珠回文段 | 保留原登记与占位，分析回显 `orientation_status=pending_review`（记号端朝向待核） |

## 二、实现说明

```
app/
├── solver.py     # 核心求解：子串匹配、回溯枚举、推荐判定、摆不下诊断
├── db.py         # SQLite 连接、建表、旧库补列迁移、行映射
├── schemas.py    # Pydantic 入参校验（80 颗 / 8 段 / 编号唯一 / 非空）
├── services.py   # 业务编排：分析、登记、更正/移除、无解回退、旧快照重算、审计
└── main.py       # FastAPI 路由（lifespan 建表/迁移）、统一业务错误处理
tests/            # 29 个 pytest 用例（含 60 组随机暴力等价校验、旧库迁移与重算）
scripts/
├── e2e_demo.py       # 对运行中服务的 34 项 HTTP 端到端检查
└── seed_legacy_db.py # 构造旧版 SQLite 库，演示打开旧工单按新规则显示建议
Dockerfile, docker-compose.yml
```

### 求解算法（`app/solver.py`）

1. **候选生成**：对每个珠段在原串上做精确子串匹配，正向匹配 `colors`，调头匹配
   `reversed(colors)`，剔除与已接障碍位重叠的放置，用位掩码记录占用位置。
   **多珠段两种朝向一律分别生成**（即使珠色是回文、占用同一组珠位，记号端在左/在右
   仍是两种摆法）；单珠段同位置只保留一个放置。
2. **完整摆法枚举**：回溯 + MRV（候选最少的段优先）+ 位掩码冲突判定，枚举让全部
   待接珠段同时放下的组合；上限 `MAX_ARRANGEMENTS = 10_000` 种、节点预算
   `SAT_NODE_BUDGET = 200_000`，防止组合爆炸。
3. **推荐判定**：一次枚举后按候选聚合——某段在所有摆法中只出现同一种
   `(start, orientation)` 才推荐；出现两种及以上放置（含同位置不同朝向）则
   `ambiguous`。枚举被截断/预算耗尽时按**保守策略**一律不推荐。
4. **摆不下诊断**：区分 `no_match`（零候选：珠色对不上/超长/只落在已接位）、
   `pair_conflict`（成对互斥）、`unsat`（有候选但无全局摆法）、
   `search_budget_exhausted`（预算耗尽）四类原因码并给出中文说明。

### 数据模型（SQLite）

- `work_orders`：原串珠色、工单状态（`open`/`completed`）。
- `segments`：编号、珠色、状态（`pending`/`connected`/`removed`），已接段固化
  `connected_start/end/orientation`；`(work_order_id, label)` 唯一。
  `orientation_verified` 标记记号端朝向是否已确认，旧版已接的多珠回文段为 `0`
  （待核），其余为 `1`。
- `analyses`：每次分析的完整 JSON 快照（摆法、推荐、原因码），带
  `analysis_version`；旧版快照无版本号，打开工单时按新规则重算（见下）。
- `corrections`：`correct`/`remove`/`rollback` 审计，含新旧珠色与说明。

**旧库兼容（`db._migrate` / `services.ensure_current_analysis`）**

- 启动时对已有库原地 `ALTER TABLE segments ADD COLUMN orientation_verified`，
  不重建表、不改写任何已接位置/朝向；旧版已接的多珠回文段标为待核（单珠与非回文
  段不受影响）。
- `GET /api/work-orders/{id}` 读取分析时，若最新快照不是版本 2（旧版无版本号），
  按新规则重算并持久化；因此旧工单里未接段的建议会按修正后的朝向判定显示，已接
  段仍按原占位作为障碍，朝向待核项列在 `orientation_pending_review`，`summary`
  也会注明。

更正回退在同一连接内先试写、再分析；无解即恢复旧珠色并补记 `rollback`，依赖事务
回滚保证不残留中间态。

## 三、启动方式

### Docker Compose（交付要求方式）

```bash
docker compose up --build
# 打开 http://localhost:8000/docs 交互演示
```

SQLite 数据文件位于容器内 `/data/necklace.db`，由命名卷 `necklace-data` 持久化。
带 healthcheck；改代码后 `docker compose up --build` 重建即可。

### 本地直接运行（无 Docker 时）

```bash
python3 -m venv --without-pip .venv        # 若系统自带 pip 可省略引导步骤
.venv/bin/python get-pip.py                # 引导 pip（按环境可选）
.venv/bin/pip install -r requirements.txt
NECKLACE_DB=/tmp/necklace.db .venv/bin/uvicorn app.main:app --reload
# http://localhost:8000/docs
```

## 四、接口一览（/docs 可直接试）

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/work-orders` | 录原串与珠段，创建工单并返回首次分析 |
| GET | `/api/work-orders` | 工单列表 |
| GET | `/api/work-orders/{id}` | 工单详情 + 珠段 + 最近一次分析 |
| GET | `/api/work-orders/{id}/analysis` | 重新计算并持久化分析 |
| POST | `/api/work-orders/{id}/register` | 按当前推荐登记接回（可指定推荐子集） |
| POST | `/api/work-orders/{id}/segments/{label}/correct` | 更正珠色（无解自动退回）或 `remove=true` 移除 |
| DELETE | `/api/work-orders/{id}/segments/{label}` | 移除未接珠段 |
| GET | `/api/work-orders/{id}/corrections` | 更正/移除/回退审计 |

### 典型请求

```bash
curl -X POST http://localhost:8000/api/work-orders \
  -H 'Content-Type: application/json' \
  -d '{
    "base_colors": ["R","G","B","R","R","Y"],
    "segments": [
      {"label": "S1", "colors": ["G","B"]},
      {"label": "S2", "colors": ["R"]},
      {"label": "S3", "colors": ["R"]}
    ]
  }'
```

返回中：`segments[].status` 为 `recommended/ambiguous/unplaceable`，
`arrangements` 是全部可行摆法（每种摆法含每段的 `start/end/orientation/positions`），
`reason_codes` 与 `summary` 说明摆不下的原因；`analysis_version=2` 表示按记号端
朝向修正后的规则计算。旧工单若含旧版已接多珠回文段，`connected[]` 与
`orientation_pending_review[]` 中该段的 `orientation_status` 为 `pending_review`。

## 五、实测结果

### 自动化测试

- `pytest`：**29 passed**（求解器 17 个 + API 12 个）。`test_brute_force_equivalence`
  用 60 组随机小例与独立暴力枚举逐段比对推荐结论；另有专门的等价校验：多珠回文段
  同位置两朝向计为两种摆法、单珠段同位置只计一种。
- 额外做了 4000 组随机差分核对（含大量回文/重复色构造），求解器的可解性、摆法
  数量、每段推荐结论与独立暴力枚举**全部一致，0 失败**（该脚本为一次性核对，未入库）。
- `scripts/e2e_demo.py` 对真实 uvicorn 进程的 **34 项 HTTP 检查全部 PASS**，覆盖：
  多解不推荐、强制段推荐、登记、拒绝登记非推荐、已接段保护、无解更正自动退回、
  有效更正、移除、工单完成、审计留痕、零候选/成对冲突诊断、调头、
  多珠回文段不推荐且拒绝登记、单珠段仍可推荐登记、422/404 校验。
- 旧库实测：用 `scripts/seed_legacy_db.py` 构造无 `orientation_verified` 列的旧版
  SQLite 库（含旧版按 `forward` 登记的 4 珠回文段、已接单珠段、待接单珠段），启动服务
  后打开工单：迁移成功补列，旧已接回文段位置 `0-3`/`forward` 保留且标
  `pending_review`，已接单珠段不受影响，待接段在剩余珠位 5 唯一推荐；再次打开复用
  已重算的版本 2 快照。

### 关键场景实测摘要

| 场景 | 结果 |
| --- | --- |
| 6 种摆法（S1 强制，S2/S3 可互换） | 仅 S1 推荐 `start=1, forward`；S2/S3 `ambiguous` |
| 多珠回文段 `["R","G","G","R"]` 在原串 `0-3` | 两种朝向都列候选、2 种摆法、`ambiguous`，登记 HTTP 409 |
| 单珠段 `["G"]` 在唯一珠位 | 同位置只算一种摆法，`recommended`，可登记完成 |
| 旧版已接多珠回文段打开旧工单 | 原位置/朝向保留，`orientation_status=pending_review`，`summary` 注明待核 |
| 登记非推荐珠段 | HTTP 409 拒绝 |
| 已接珠段更正/移除 | HTTP 409 拒绝，位置朝向原样保留 |
| 更正为原串不存在的颜色 | 自动回退，响应含 `rollback`，审计记 `rollback`，工单仍可解 |
| 调头珠段 `["B","G"]` 配原串 `["G","B"]` | 推荐 `start=1, reversed` |
| 两个等长同色段抢同一位置 | `pair_conflict` 原因码 + “摆不下”说明 |
| 81 颗原串 / 9 个珠段 / 重复编号 / 空珠色 | 均 HTTP 422 |

### 性能（80 颗原串、8 珠段上限内）

- 随机混合珠段常规工单：约 **1–2 ms**。
- 最坏构造（80 同色位置 + 8 个同色单珠，理论摆法 C(80,8) 量级）：枚举到 1 万种上限
  后截断，约 **160–220 ms**；截断后保守地不给出任何推荐，响应带 `arrangements_truncated=true`。

## 六、余项与边界

1. 本环境无 Docker 守护进程（`docker` 命令不存在，且无权限安装/启动守护进程），
   Compose 文件与 Dockerfile 仅做了静态校验（YAML 解析、服务/端口/卷/环境变量与
   Dockerfile 指令完整性），**未实际构建镜像**；在装有 Docker 的机器上
   `docker compose up --build` 即可。本地以相同 `NECKLACE_DB` 环境变量起 uvicorn，
   验证了 `/docs` 与全部接口。
2. 旧版已接多珠回文段的“待核”体现在详情珠段行、分析 `connected[]` 的
   `orientation_status=pending_review`，并汇总到 `orientation_pending_review[]`；
   本服务未提供人工确认/改写该朝向的接口，需线下核对后另行处理（按现有规则已接段
   不可更正/移除）。
3. 颜色为不超过 16 字符的非空字符串（兼容中文色名），未内置固定色板，按字符串精确比较。
4. 摆法枚举设了 1 万条/20 万节点的保护上限；触顶时服务可用但保守不推荐，并在
   `summary`/原因码中注明，不会静默给出可能错误的推荐。
5. 未做用户鉴权与多租户隔离，定位为单实例修理工单工具；SQLite 写入按请求短事务串行，
   满足工单级并发。
