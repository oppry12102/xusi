# 内核 v2.10.21 修改建议（草稿）：把预算判断还给 LLM

> 2026-12-04 · 基于 v2.10.20 树 · 性质：建议（**处置：1/2 已落 v2.10.21；3 不改**）
> 原则：机器只守物理/协议边界、只递事实；哪些内容值得留在上下文、工具面多大、
> 何时压缩，归 LLM。

## 一、总判断

内核的大部分判断已经交给 LLM。仍有少量机器替它做选择的地方，集中在
「上下文/工具面预算」和「机器预消化」两类，不是任务决策本身。

本建议只收口三条最有把握、改动最小的：

1. 删除 `usage_context.near_wall`（机器判断「快到墙」）；
2. 超限工具结果不再硬截断丢尾部（真数据丢失）；
3. 技能注册不再用 10 条/500 字的产品上限，改成返回 schema 成本事实。

其余（BOOT/summary 截断、来信 8K、echo 阈值、seed 自动写 playbook、
rewrite 保留信号）保留或另议，理由见 §四。

---

## 二、建议一：删除 `near_wall`

### 现状

`xuseek/tools/meta.py:135`：

```python
"near_wall": bool(wall and total_i is not None and total_i >= wall * 0.8),
```

LLM 已经拿到 `context_tokens`、`wall`、`context_window`。80% 是机器拍的阈值，
不是物理事实；`near_wall` 是一个预消化判断。

### 改动

- 从 `usage_context()` 返回中删除 `near_wall`；
- 工具描述删掉「比例」以外的暗示（保留 `cached/uncached/cache_hit_ratio` 原始事实）；
- 不改 `wall_for_window`、不改上下文墙、不改 `usage.compose`。

### 影响

- 纯减法；LLM 仍能自己算 `context_tokens / wall`；
- 旧读取方若读 `near_wall` 会拿到 `None`——当前仅工具面返回，没有内核内消费者；
- 无数据迁移。

### 验证

- selftest：`usage_context` 返回不含 `near_wall`，仍含 `context_tokens/wall`；
- 全量 selftest/e2e。

---

## 三、建议二：大工具结果不硬截断

### 现状

`xuseek/agent.py` 有两条路径：

1. `>16K` 自动落盘 `.tool_results/`，回传 2K 预览 + 指针（`_spill_tool_result`）；
2. 若结果仍 `>1MB`，硬截断到 1MB，注释写明「截断尾部不落盘」
   （`_TOOL_MSG_MAX_BYTES`）。

第 1 条是上下文预算，全文保留、LLM 可读，可以接受。
第 2 条是真正的数据丢失：落盘失败、或 `read_file`/`http_get text` 这类豁免
路径上，LLM 永远拿不到尾部，而且拿到的是一个看起来像完整结果的东西。

### 改动

**不再以「截断」作为超限兜底；超限一律先全量落盘。**

具体：

- `_spill_tool_result(..., force=False)` 增加 `force`：
  - `force=True` 时，即使工具在 `_should_spill` 豁免名单里，也落盘；
  - 落盘成功：回传 2K 预览 + `.tool_results/` 指针；
  - 落盘失败：返回明确错误（`ok:false`、`bytes`、建议重跑/分页），
    **不返回截断后的假完整结果**。
- `agent` 工具循环：
  - `_force = len(content_str.encode()) > _TOOL_MSG_MAX_BYTES`；
  - `if _should_spill(fn, result) or _force: ... force=_force`；
  - 删除 `if len(_b) > _TOOL_MSG_MAX_BYTES: 截断` 分支。
- `read_file`/`http_get text` 仍优先走各自已有的分页/上限；只有真的
  `>1MB` 时才强制落盘。若落盘失败，错误文案指路分页，不制造指针链。

### 影响

- 极端大结果不再丢尾部；代价是极端情况下多一个 `.tool_results/` 文件；
- 1MB 以上结果会多一次 `read_file` 才能看全文，但这是 LLM 的选择；
- `function_call_output` 仍非空（预览或错误 JSON），协议不变。

### 验证

- selftest：构造 >1MB 的工具结果，断言 `.tool_results/` 全文完整、回传含指针；
- selftest：打桩落盘失败，断言回传是明确错误而非截断文本；
- 全量 selftest/e2e。

---

## 四、建议三：技能注册预算改成事实

### 现状

`xuseek/tools/skills.py`：

- `_MAX_SKILLS = 10`：满 10 条拒绝新注册；
- `_MAX_DESC_CHARS = 500`：描述超长拒绝注册。

这两条不是物理限制，是「每轮 schema 静态税」的产品预算。机器可以报成本，
但由它直接拒绝，等于替 LLM 决定工具面大小。

### 改动

- 删除 `_MAX_SKILLS` 的数量拒绝逻辑（保留 `live` 计算用于回显）；
- 删除 `_MAX_DESC_CHARS = 500` 的硬拒绝；
- `register_skill()` 回执增加：
  - `schema_bytes`：这份技能进每轮请求的 schema 近似字节数；
  - `live_skills`：当前活技能数；
  - 一句纯事实 note：`schema 会随每轮 tools 下发，字节数如上`。
- `list_skills()` 增加聚合：
  - `count`；
  - `schema_bytes`（全部活技能 schema 合计）。
- 保留注册面的名字/脚本/schema/签名校验——那是协议/可执行性边界，不是预算。

### 安全上限（需要你定）

完全不设上限的风险：LLM 误写一个超大 schema，所有请求在 provider 侧被拒，
LLM 连工具都调不了，只能从外部 CLI 自救。

两个选项：

- **A（更彻底）**：不设产品上限，只返回 `schema_bytes`；靠上下文墙/ provider
  回答。风险是上面的自锁。
- **B（推荐）**：只保留一个明显高于正常使用的物理护栏（例如单技能
  `schema_bytes` > 64K 或总技能 schema > 256K 时拒绝，错误里给实际字节），
  去掉 10 条/500 字这类策略数字。

我倾向上 B：上限只防「撑爆一次请求」，不替 LLM 决定该有几条技能。

### 验证

- selftest：注册第 11 条不再被 `_MAX_SKILLS` 拒绝；
- selftest：500 字以上描述可注册，回执带 `schema_bytes/description_chars`；
- selftest：`list_skills` 的 `count/schema_bytes` 与实际一致；
- 若采用 B：超大 schema 的拒绝文案带实际字节与阈值。

---

## 五、本次不纳入的项

| 项 | 为什么暂不动 |
|---|---|
| `NON_CORE_TOOLS` 默认工具面 | 它不阻塞：LLM 可 `load_tools` 拉取；当前是「默认静态税」优化。要彻底改需重做工具目录/加载协议，收益不如上面三条直接。 |
| `BOOT.md` 32K / `summary.md` 8K 截断 | 是记忆取舍，但两者都有完整文件和提示；直接去掉可能让单次请求被自己的记忆撑爆。需要先定「物理墙 + 指针」方案，另议。 |
| 来信 8K 截断 | 全文在账本、带行号；属于投递背压，不是判断。可改为分段送达，但优先级低。 |
| `echo_loop_watch` 5 轮阈值 | 只落事实、不干预；是观察启发式，不是行动决策。可后续改成原始文本轮事实。 |
| `seed_playbook` 首启写 13 篇 | 是 bootstrap，只写一次、永不覆盖、删了不复活；不是日常记忆管理。 |
| `rewrite_context` 保留已送达信号 | 是「送达不被压缩吃掉」的边界；信号是外部事实，保留有明确理由。 |
| 上下文墙、工具超时、路径/协议校验、故障转移、默认节律 | 物理/协议/可用性边界，不交给 LLM。 |

---

## 六、版本与发布

- 目标版本：**v2.10.21 候选**；
- 行为变化：`usage_context` 少一个字段；超限结果改为落盘/明确错误；技能注册
  不再有 10 条/500 字上限；
- 无数据迁移；旧实例可直接运行；
- 只入 `xusi/versions/`，**不推 share、不催五员升级、不重启管理面**；
- 闸门：selftest + e2e 全绿，更新 README/架构计数。

## 七、需要你定的两点

1. 技能上限选 **A（完全不设）** 还是 **B（只留 schema 字节硬护栏）**？
2. `BOOT/summary` 的硬截断这轮是否一起改成「软提示 + 指针」，还是留到下一轮？

> **2026-12-04 处置**：主人定「1、2 改，3 不改」——本文件 §二、§三 已落 v2.10.21；
> §四技能预算保留原样；§五 BOOT/summary 等继续不动。
