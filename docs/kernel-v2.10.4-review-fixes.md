# 内核 v2.10.4 修改建议（来自评审）：坏 body 的精确读口 + 教学同文

> 2026-12-03 · 墟司（xusi）评审内核 v2.10.3/v2.10.4（`843b771` / `a88950c`）后给出的修改建议。
> 这是 `kernel-v2.10.2-review-recommendation.md` 的跟进：上一份 **#2–#9 已全部落地**，
> #1 的 xusi 阻断已由 xusi `92fe1ca` 修掉——舰队里新建的 v2.10.2/2.10.3 容器没有
> `docker-entrypoint.sh` 也在正常跑（实测 `/data/xuseek/pyproject.toml` 已是 2.10.3）。
> 本轮只剩一个代码缺口、一处教学同文和几个文档/注释；K-01、K-3、400 分类撤销、
> usage 精确读本身看过无阻塞。
> 补丁：`/home/htao/work/xusi/workspace/review-v2.10.4-20261203/v2.10.4-review-fixes.patch`
> （8 文件 +32/−16，`git apply -p1` 干净）。导出副本 selftest 768/768、e2e 全过（见 §三）。
> 性质：建议；内核仓没动，补丁在 `git archive` 导出的 v2.10.4 副本上套用验证。

## 〇、总表

| # | 位置 | 问题 | 一句话 |
|---|---|---|---|
| 1 | `xuseek/facts.py:191-203` | `last_of_type(where=…)` 遇坏 body 抛 `malformed JSON` | 坏 body 是账本边界；`CASE WHEN json_valid` 一行修掉，`usage_context` 不再跟着报错 |
| 2 | `xuseek/tools/meta.py:161` | `usage_context` 描述仍说「最近一轮模型调用」 | v2.10.4 只读 `pool=main`（子调用不算）——教学与行为同文 |
| 3 | 文档/注释 5 处 | 新模块/旧注释/旧头注 | 见 §一.3，随补丁收齐 |

## 一、逐条

### 1. `last_of_type(where=…)` 遇坏 body 抛 `malformed JSON`

**现状（v2.10.4）。** v2.10.4 新增的精确读口（`xuseek/facts.py:191-203`）：

```python
for k, v in (where or {}).items():
    q += " AND json_extract(body, ?) = ?"
```

账本既有契约是「坏 body 单点兜底、读路径不炸」（`facts._row` 对坏 body 返回 raw
事实；`docs/architecture.md` 的账本一节也这么写）。`json_extract` 遇到坏 JSON 会抛
`sqlite3.OperationalError: malformed JSON`，这条新读口没有接住。实测：

```
# 先写一条正常主循环行，再写一条坏 body 的 llm_subcall（最新）
facts.append("llm_subcall", pool="main", usage={"input_tokens": 123}, context_window=100000)
INSERT ... body='{oops'
usage_context() → OperationalError: malformed JSON   # 正常那条还在，也照样炸
```

**为什么要紧。** `usage_context` 是大脑的自省工具；坏行在最新处时它会直接报错，
而不是按账本边界「跳过坏行、读上一条好的」。坏 body 的来源不需要很邪门（磁盘损坏、
大脑自己用 sqlite3 改账）；下一次主调用写入新行后查询会自动恢复，所以影响窗口窄，
但契约是写进架构文档的，不该由一条新查询破掉。

**改法。** 一行：先判 `json_valid`，坏行按「不匹配」跳过（与 `_row` 的 raw 兜底同口径）：

```diff
--- a/xuseek/facts.py
+++ b/xuseek/facts.py
@@
     for k, v in (where or {}).items():
-        q += " AND json_extract(body, ?) = ?"
+        # 坏 body 是账本边界（facts 读路径一律不炸）：json_extract 遇坏 JSON 会抛
+        # OperationalError；CASE 先判 json_valid，坏行按「不匹配」跳过（同 _row 的
+        # raw 兜底口径）。
+        q += " AND CASE WHEN json_valid(body) THEN json_extract(body, ?) END = ?"
         args.extend([f"$.{k}", v])
```

SQLite 上验证过：`json_valid('not json')` = 0，`CASE` 只求值命中的分支，不会触发
`json_extract` 的解析错误。

**配套。** selftest 1 项：写一条好行（`{"pool":"main"}`）+ 一条更新的坏行，断言
`last_of_type(where={"pool":"main"})` 返回好行而不是抛错。负对照：基线会抛
`OperationalError`，该项红（已套 try/except，不让异常炸掉整个 selftest）。

### 2. `usage_context` 的工具描述与行为同文

**现状（v2.10.4）。** 工具描述（`xuseek/tools/meta.py:161`）仍写：

> 看本机最近一轮模型调用的用量：context_tokens/wall/cached/uncached/比例

v2.10.4 的 `usage_context` 实际只读 `pool=main`（`facts.last_of_type("llm_subcall",
where={"pool":"main"})`），子调用（`llm_call`）的行不冒充主循环——这是 K-2 的正确
修法。但描述还停留在 v2.10.2 的口径：大脑刚用过 `llm_call` 再自省时，会以为拿到的是
子调用的用量，实际是主循环那条。

**为什么要紧。** 工具描述是大脑唯一可见的契约（「机器的话=事实」）；行为改了、描述
没改，就是用旧说明书教新行为。返回值里虽有 `pool` 字段，但大脑未必去对。

**改法。**

```diff
--- a/xuseek/tools/meta.py
+++ b/xuseek/tools/meta.py
@@
-    description="看本机最近一轮模型调用的用量：context_tokens/wall/cached/uncached/比例（纯读账，不估算）。",
+    description="看本机最近一轮主循环调用的用量（子调用不算）：context_tokens/wall/cached/uncached/比例（纯读账，不估算）。",
```

**配套。** selftest 1 项：工具描述含「主循环」（负对照红）。

### 3. 文档 / 注释 5 处

| 位置 | 现状 | 改成 |
|---|---|---|
| `docs/architecture.md:113` 模块表 | 没有 `usage.py`（v2.10.3 新模块） | 在 `llm.py` 后补一行：`usage.py # 用量派生（墙面/账单面；纯机械算术，provider 没报 = None）` |
| `docs/architecture.md:120` | `meta.py` 注释只列 `now / end_session / rewrite_context / send_mail` | 补 `load_tools / usage_context / clear_tool_result` |
| `Dockerfile:35-36` | 「UV_COMPILE_BYTECODE=1：构建期预热字节码缓存」 | 镜像构建已不调用 uv（只 `pip install .`）；ENV 只影响大脑运行期的 uv 装包 |
| `tests/run_e2e.py:35`、`:831-836` | S8 头注与「重启 ①」整段注释仍写「重启即起手先看账」——对应检查已随 autostart 删除 | 删掉尾巴/整段，只留「重启：…stop 决策必须被恢复」 |
| `docs/design-v2.10.3.md:30` | 「当前 xusi 已按 v2.10.1 配套修过（见 §6）」——§6 是 K-3 | 改成「（xusi `92fe1ca`）」 |

`docs/architecture.md` 的模块表与 `meta.py` 注释是内核现状文档；Dockerfile/头注是给
部署者的说明。都不改行为。

## 二、看过、没动的

- **`delivery.retain` 全量读账 + 把省略项也逐条渲染**（`xuseek/delivery.py:166-195`）。
  设计是「保留最近 30 条/24K，更早留行号指针」，但实现先把 `(pos0, pos_acked]` 内所有
  信号取出并 `_item` 渲染，再丢掉绝大部分。实测（1KB/条的铃）：1,000 条 32ms；
  10,000 条 275ms；50,000 条 1.43s（其中取数 477ms、渲染 763ms，约 50MB 瞬时）。
  这条区间由**本口送达的信号数**封顶，正常会话几百条无感；只有信号风暴时才会在
  rewrite（上下文已经很大）那一刻付费。**没有进补丁**——改法要么在预算耗尽后不再渲染
  省略项（会放弃「跳过大项、保留更旧小项」的回填），要么给 `facts.since_any` 加尾查询
  + count（新 API）。这是取舍，不是缺陷；真遇到风暴再收口不迟。
- **落盘文件名只哈希「调用号 + 前 200 字符」**（`_spill_tool_result` 与
  `_clear_tool_output`）。v2.10.2 那份 §二 已提过（哈希全文），v2.10.3/4 没动；
  同号同开头、尾巴不同的两份仍会互相覆盖。属既有项，不在本补丁重复。
- **K-01**：`pos0` 是开工前位置、`pos_acked` 含开工与中途已送达且模型回过话的信号；
  工具调用必来自模型回复，所以 rewrite 时刻 `pos_acked == pos`，不存在「已送未确认」
  被漏；多次 rewrite 从账本重建，不重复、不膨胀；`delivered_n` 不回收。看过无问题。
- **K-3**：`freeze_builtins` 在全部内置模块 import 后、技能加载前执行；`register_skill`
  与 `load_persisted_skills` 都接住拒绝并响亮；技能仍可用新名字。看过无问题。
- **400 分类撤销**：与 1208 的现地反例一致；本地容量闸 `pool.fits` 保留；上游 400
  原文照录（`error_class`/`error`/`http_status`）。看过无问题。
- **`breath-watchdog.sh` 没有行为测试**：设计稿把它定为可选部署件（可加语法/干跑），
  实现只检查「文件在、文档提到、不是内核默认件」。脚本短且是从已验证的 v2.10.2 建议
  照搬；要补的话是三条（无 breath 不动作 / 超阈执行命令 / 超阈无命令退 1）。不急。

## 三、验证记录

全部在内核 v2.10.4（`a88950c`）用 `git archive` 导出的副本上做，内核仓没动。

| 项 | 结果 |
|---|---|
| 基线 | selftest 766/766；e2e 全过 399s（含 S16d 3 项） |
| 补丁能不能套上 | `git apply -p1` 干净。8 文件，+32 / −16 |
| selftest（补丁后） | 768 项、失败 0（+2 项新检查；README/架构计数同步 768） |
| e2e（补丁后） | 全过，399 秒（S16d 3 项全绿） |
| 负对照（只套测试） | 768 项中 3 项红：`last_of_type(where)` 坏 body、`usage_context` 描述、文档计数（766≠768） |
| 坏 body 复现 | 基线 `usage_context()` 抛 `OperationalError: malformed JSON`；补丁后返回上一条好主循环行 |
| retain 规模 | 1k/10k/50k 条（1KB/条）→ 32ms / 275ms / 1.43s（取数 477ms + 渲染 763ms @50k） |
| 上一份建议 | #2–#9 全部落地；#1 xusi 已修（舰队 v2.10.3 容器无 shim 在跑） |

## 四、墟司侧

- **本轮无 xusi 改动。** 上一份 #1 的 shim 前置已由 xusi `92fe1ca` 修掉；舰队新建的
  v2.10.2/2.10.3 容器没有 `docker-entrypoint.sh` 也在正常跑，实测确认。
- 舰队其余存量仍在 v2.9.128（按最新口径不属于本轮评审范围）。

---

## 附：相关文件

补丁与夹具在 `workspace/review-v2.10.4-20261203/`：

- `v2.10.4-review-fixes.patch`——8 文件 +32/−16，`git apply -p1`。
- `apply_edits.py`——在导出副本上逐条套用的脚本（原文各断言恰好一次）。
- `selftest-only.patch`——负对照用（只套测试，不套生产）。
- `last_where_probe.py`、`usage_bad_probe.py`——坏 body 复现。
- `retain_perf.py`、`retain_split.py`——`delivery.retain` 规模测量。

```bash
K=<内核导出目录>            # git -C <内核仓> archive a88950c | tar -x -C <导出目录>
git -C <导出目录> init -q && git -C <导出目录> add -A && \
  git -C <导出目录> -c user.email=x@y -c user.name=x commit -qm base
git -C <导出目录> apply -p1 v2.10.4-review-fixes.patch
<venv>/bin/python -m xuseek selftest        # 在导出目录里跑：768/768
<venv>/bin/python tests/run_e2e.py          # 约 6–7 分钟
```
