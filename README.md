# 基础文档库：嵌套数组元素的二级索引

一个零依赖（仅 Python 标准库）的教学型文档库，演示如何为对象数组 / 叶子数组
字段建立二级索引，并在多属性查询时区分谓词来自 **同一数组元素** 还是
**不同数组元素**。附带网页，把 **候选记录、过滤原因、最后结果** 三栏并排显示。

## 快速开始

```bash
# 启动 Web 演示（默认 http://127.0.0.1:8000）
python3 -m docstore.web

# 运行测试（21 个，含 300 轮随机化交叉验证）
python3 -m unittest tests.test_docstore -v

# 反例集合：跨元素误匹配 + 重排后过时索引项
python3 scripts/demo_counterexamples.py

# 写入开销基准：位置索引 vs 候选索引
python3 scripts/benchmark_writes.py
```

## 核心问题：同一元素 vs 不同元素

```json
{
  "models": [
    {"color": "black", "brand": "Nimbus"},
    {"color": "white", "brand": "Aurora"}
  ]
}
```

查询 `models.color = black AND models.brand = Aurora`：

| 语义 | 含义 | 该文档是否命中 |
| --- | --- | --- |
| `same_element` | 必须有**同一个**数组元素同时满足两个谓词 | ✗ 不命中（black 在元素 0，Aurora 在元素 1） |
| `any_element` | 每个谓词在数组的**任意**元素上存在即可 | ✓ 命中（两个值都存在） |

朴素地对两个索引 posting 做文档级求交会错误命中上表文档（**跨元素误匹配**）。

## 两条索引路线

每个逻辑索引内部同时维护两套物理索引，处理完全相同的写入序列并各自累计写计数：

| | 位置索引 `PositionalIndex` | 候选索引 `CandidateIndex` |
| --- | --- | --- |
| posting 成员 | `(文档id, 元素位置)` | 仅 `文档id` |
| 同元素判定 | 索引层按位置求交直接完成 | 结构上不可能，必须回读文档校验 |
| 插入开销 | 字段数 × 元素数，每元素一个成员 | 同文档同值去重，成员数 ≤ 文档数 |
| 纯数组重排 | 删除旧位置成员 + 写新位置成员 | **零写入**（顺序与文档级事实无关） |
| 典型基准（20 文档 × 4 元素） | 160 索引项；单文档重排 +4/−4 | 60 索引项；单文档重排 +0/−0 |

两条路线的查询结果都始终与全表扫描真值（ground truth）核对，
`verified: true` 才会在页面显示绿色徽章。

### 两条路线如何各自防止跨元素误匹配（反例驱动）

* **位置索引**：`black → {(p2, (0,))}`、`Aurora → {(p2, (1,))}`，
  按 `(文档, 位置)` 求交为空 → p2 在 "同元素位置校验" 阶段被过滤；
  若丢掉位置只做文档级求交，p2 就会被错误保留（见 `demo_counterexamples.py` 反例 1）。
* **候选索引**：两个 posting 的文档交集包含 p2，但交集**只是候选**；
  回读文档做同元素评估后在 "回读文档校验" 阶段剔除 p2。
  直接把交集当结果即产生误匹配。

## 更新数组顺序不留下过时索引项

所有写入（创建、整体替换、重排、删除）统一走 **成员集合差量更新**
`apply_diff(old_members, new_members)`：只 `discard` 消失的成员、`add`
新增的成员，空 posting 桶立即删除。反例 2 先构造一个 "只追加不删除" 的
朴素索引，展示重排后同一 posting 混入新旧两套位置（假阳性 + 规模虚增），
再对照正确实现：重排后全索引成员集合恰好等于当前文档的真实位置，无孤儿成员。

## 索引项规模限制（cap）

`DocumentStore(array_cap=N)` 限制 **每个文档 × 每个索引字段** 最多索引
N 个数组元素。超限写入在任何索引变更之前被整体拒绝（HTTP 422），
保证索引不会被单条大文档撑爆，且拒绝不会污染现有索引。cap 可在运行时
调整，下调时若存量文档超限同样被拒绝。

## 复合索引的同锚点约束

复合索引中穿过数组的字段必须共享同一个数组锚点
（如 `models.color` 与 `models.brand` 共享 `models`）；
`tags` 与 `models.*` 来自不同数组，"同一元素" 语义无定义，写入时
报 `DocumentValidationError`，需要拆成两个索引。单条索引路径上出现
数组嵌套数组报 `NestedArrayError`。

## 目录结构

```
docstore/
  values.py      # JSON 值类型标签、点路径多键展开、位置元组
  indices.py     # PositionalIndex / CandidateIndex（差量更新 + 写计数）
  store.py       # 文档库、cap 校验、查询解释（候选/过滤/结果/真值核对）
  seed.py        # 种子数据（含跨元素反例 p2 与超限样本 p4）
  web.py         # 标准库 http.server：REST API + 静态文件
web_static/      # 零构建前端：三栏并排解释视图
scripts/
  demo_counterexamples.py   # 两类反例的可运行证明
  benchmark_writes.py       # 两路线写入开销对比
tests/test_docstore.py      # 21 个测试，含随机化交叉验证
```

## REST API 摘要

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/state` | 文档、索引统计、cap 拦截记录、样例查询 |
| POST | `/api/docs` | 新建文档（id 可自动生成） |
| PUT | `/api/docs/{id}` | 整体替换（重排也走这里，触发差量索引更新） |
| DELETE | `/api/docs/{id}` | 删除文档及其全部索引成员 |
| POST | `/api/query` | 查询，body 含 `predicates`、`strategy`、`route` |
| PUT | `/api/cap` | 调整单文档数组元素上限 |
| POST | `/api/stats/reset` | 清零累计写入计数（不动索引内容） |
| POST | `/api/reset` | 恢复种子数据 |

仅支持等值（`eq`）查询；其它操作符返回 400。
