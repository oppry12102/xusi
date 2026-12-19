# 内核 v2.10.47 llm ↔ daemon 继续简化建议：成本单源、结束校验单点、等待自归因

> 2026-12-20 · 评审对象：`99053cf`（v2.10.47），范围限定在 `llm → agent → daemon` 这条调用链上
> 还能继续简化的地方。不重复前两份已交付建议的内容（`kernel-v2.10.47-review-recommendation.md`
> 的 10 条缺陷修复、`kernel-v2.10.47-startup-architecture.md` 的一律 boot + 直接消费 `runner()` 返回值），
> 叠加关系见 §七。
> 结论：`llm → agent → daemon` 已是单向三层、无循环依赖，不需要引入任何新框架或新抽象；
> 但链路上还有 **4 处重复实现 / 死代码 / 隐晦耦合** 可以继续做减法——合计机器代码 `xuseek/*.py`
> 4 文件 **+38/−75（净减 37 行）**，外部调度契约不变（唯一可见变化：`[meter]` 不再代算成本，
> 成本全层统一由 LLM 按 `llm_subcall.usage` × `catalog().price_*` 自算）。
> 补丁：`/home/htao/work/xusi/workspace/review-99053cf-20261219/llm-daemon/v2.10.47-llm-daemon-simplify.patch`
> （10 文件 +158/−86，`git apply -p1` 干净）。
> 导出副本 selftest 669/669（基线 666，净 +3 检查）、负对照（只套测试）5 红 0 绿、e2e 105 项全过（385s，与基线相同）、三份建议叠加后 selftest 687/687 + 兼容矩阵 14/14。
> 性质：建议；内核仓未改动，补丁在 `git archive` 导出的 `99053cf` 副本上套用验证。
> 判断依据：本质、简单、解耦、能让 LLM 做就让 LLM 做。

## 〇、总表

| # | 位置 | 问题 | 一句话改法 | 机器代码增减 |
|---|---|---|---|---|
| 1 | `agent.py` | 主循环仍替 LLM 算成本（约 20 行查单价/累加/`[meter]` 报 `cost`），与 `call_brain` 及 `docs/llm-layer.md`「成本 LLM 自算」口径不一 | 删掉主循环成本计算，`[meter]` 只报轮次/上下文/token/耗时；`result` 去掉 `total_cost_cny` | +8/−32 的大头 |
| 2 | `agent.py` | `_deliver(pos, when)` 包装里的 `pos is None` 分支不可达（`delivery.position()` 与 `take()` 恒返回 `int`） | 删 `_deliver`（5 行），两处直调 `delivery.take(pos, when=…)` | −5 行 |
| 3 | `tools.py`、`continuation.py` | `end_session` 手抄一遍 `continuation.normalize` 已做的校验（bool/NaN/inf/负数/数组），两处规则易漂 | 校验收进 `continuation._to_wake_at` / `make` 单点；`end_session` 瘦成 9 行薄壳 | 净 −9 行 |
| 4 | `daemon.py` | `_wait_continuation` 返回三元组让 `_loop` 记遥测；用 `base_pos is not None` 当「默认 continuation」暗号；默认续睡用 `from_iso` 解析 `session_end.at` | 等待函数内部自闭合 `early_wake`；`gap = round(remain)`；默认从当下起算 600s，删 `from_iso`/`_now_ts` | 净 −9 行 |

## 一、主循环成本计算与 `call_brain` 重复（`agent.py`）

**现状。** `docs/llm-layer.md` §4 与 `llm.call_brain` 已明确「不再内置 cost 字段（LLM 自算）」，
但 `agent.py` 主循环仍保留一整套成本逻辑：`_meter_line` 的 `total_cost/cost_known`、每轮查
`get_config().brains.get(brain_name)` 的 `price_prompt/price_completion`、累加 `total_cost`，
并往 `result` 写 `total_cost_cny`（`agent.py:67-83,156-159,237-245,316`）。

**按原则看（简单 / 单源）。** 同一内核两套成本口径：`call_brain`（含子 agent）让 LLM 按
`usage` × `catalog().price_*` 自算，主循环却代算一份——而且主循环这份用的是**当前**配置单价
（热重载改价后口径漂移），也不含子调用开销。删掉这约 24 行（含 `_deliver`），成本归因统一走
账本 `llm_subcall.usage` × `catalog()` 单价。

**改法。** `_meter_line` 去掉 `total_cost, cost_known` 两个参数与 `cost` 段，格式改为：
```text
[meter] turn N | context <实测或 ?>/<墙> tokens | total in <累计> (cached <累计>) out <累计> | <秒>s elapsed
```
`result` 删除 `total_cost_cny`；同步 `tests/sections/agent_loop.py:720`、`docs/llm-layer.md:99`、
`docs/architecture.md:158`、`xuseek/seeds/工具与环境.md:19`。

**代价。** `[meter]` 少一个 `cost ¥…` 字段；种子《工具与环境》已写明成本用 `llm_subcall` × `catalog()` 自算。

## 二、`_deliver` 死守卫包装（`agent.py`）

**现状。** `agent.py:67-71` 定义 `_deliver(pos, when)`，首行 `if pos is None: return "", pos`。
但全仓仅两处调用（开工与中途），传入的 `pos` 来自 `delivery.position()`（恒返回 `int`，空账为 `0`）
与 `delivery.take()`（恒返回 `int`），`None` 分支不可达。

**改法。** 删 `_deliver`，两处直调 `delivery.take(pos, when="start")` / `delivery.take(pos, when="mid")`（−5 行）。

## 三、`end_session` 与 `continuation` 校验单点化（`tools.py`、`continuation.py`）

**现状。** `tools.end_session`（`tools.py:251-274`）手写了 15 行校验：拒 bool、`float()` 转换、
`math.isfinite`、`>= 0`、`wake_on` 必须是 dict 数组——随后调 `continuation.make()` → `normalize()`，
**把同一套规则又做了一遍**。两处各写一份，改规则时容易只改一边。

**改法（校验收进 `continuation` 单点，`end_session` 只剩 9 行薄壳）。**
1. `continuation._to_wake_at` 在**加 `base` 之前**校验相对秒数：`None` 放行（= 不定时）；
   bool / 非 `int|float` / `NaN` / `inf` / 负数 / 超大整数溢出 → 返回 `None`。
2. `continuation.make`：`wake_at = _to_wake_at(...)`；若 **`wake_after_s is not None and wake_at is None`**，
   直接返回 `None`；否则交给 `normalize`，且 `wake_on=None` 归一为 **`[{}]`**（任意信号，显式 `[]` 仍=只靠定时）。
3. `tools.end_session`：只查 `action`，然后 `cont = continuation.make(...)`，`cont is None` 即回
   `{"error": "wake_after_s 须为有限非负数或 null，wake_on 须为条件对象数组"}`。

**原型验证中抓到的三个边界（都已钉进测试）。**
- **相对秒数必须先校验再加 `now_ts`**：若先算 `now + (-5)` 得到正时间戳，`normalize` 会把它当合法绝对时间放行；
- **「没给（None=不定时）」≠「给了坏值」**：若 `_to_wake_at` 对坏值返回 `None` 就直接传给 `normalize`，
  坏值会被当成合法的 `wake_after_s=null`（不定时驻留）放行——必须靠 `wake_after_s is not None and wake_at is None` 区分；
- **`wake_on=None` 的缺省是 `[{}]` 不是 `[]`**：旧 `end_session` 显式把 `None` 转成 `[{}]`，而 `make` 原来转成 `[]`；
  收进单点时必须保持 `[{}]`（任意信号唤醒），否则来信叫不醒定时睡眠。

**实测（套用后）。** 10 种坏值（`-1`、`"abc"`、`"60"`、`[]`、`True`、`NaN`、`inf`、`10**10000`、
`wake_on=[1]`、`wake_on="bad"`）全部退回 `error` dict 不抛异常；`0`、`60`、缺省 `run`、`exit` 正常放行。

## 四、`daemon` 等待与遥测解耦、去掉 `base_pos` 暗号（`daemon.py`）

**现状（`daemon.py:123-135,163-172,185-196`）。** 三处别扭缠在一起：
1. `_wait_continuation` 返回 `(reason, wake_wall, gap)`，`_loop` 再调 `note_early_wake`——等待与遥测漏了两层；
2. `gap = round(float(DEFAULT_WAKE_AFTER_S)) if base_pos is not None else round(remain)`——
   **用 `base_pos is not None` 当「这是默认 continuation」的隐晦暗号**（因为默认 continuation 用
   `_row["at"]` 起算，怕收尾耗时把 `scheduled_s` 变成 598）；
3. 为了这个起算点，`_loop` 还要 `from_iso(_row["at"])` 解析时间戳、处理异常。

**改法。**
- 默认 continuation 直接从**当下**起算 `continuation.make("run", wake_after_s=DEFAULT_WAKE_AFTER_S, wake_on=[{}])`
  （与收尾落盘只差几毫秒，无需解析 `_row["at"]`），删掉 `from_iso` 与 `_now_ts`；
- `_wait_continuation` 里统一 `gap = round(remain)`（不再看 `base_pos` 是不是 `None`），
  并在内部直接调 `self._state.note_early_wake(reason, wake_wall, gap, since_n=pos)`（`since_n` 用实际等待的 `pos`，比原实现更准）；
- `_loop` 等待段缩成 4 行：

```python
                if cont is not None:
                    self._wait_continuation(cont, base_pos=cont_base)
                    cont = None
                    cont_base = None
                    if self._stop.is_set():
                        break
```

**实测（套用后）。** `freeze_gap` / `early_wake`（含 `by="bell"`、`scheduled_s=600`）照常落账；
旧信不催、新铃立即醒；`tests/sections/regressions.py:594` 的单调时钟源码断言同步保持通过。

## 五、看过、不建议改的

1. **`Daemon.__init__` 的 `runner` / `sources` / `state` / `signals` / `supervisor` 注入参数**：生产只用默认值，
   但它们让测试无需真 HTTP/真 LLM 即可在进程内驱动真 `_loop`（本份与架构补丁的行为测试都依赖它），保留。
2. **`agent.last_context_tokens` 与 `brain.last_input_tokens` 双字段**：前者是 `[meter]` 本轮展示口径
   （provider 未报则 `None` 显示 `?`），后者是 `FailoverBrain` 的容量闸记忆（未报时保留上轮实测更安全），
   语义不同，不合并。
3. **`run_session` 与 `_run_session_impl` 两层**：外层专接 `_persist_session` 失败/逃逸 `BaseException`，分工清楚，不合并。
4. **不引入事件总线 / 消息队列 / 调度框架 / 返回 DTO**：`daemon` 调 `run_session` 的接口已经足够窄。

## 六、验证记录

全部在 `git archive 99053cf` 的独立导出副本上进行（内核工作区未改动；e2e 在单独副本上跑）。

| 项目 | `99053cf` 基线 | 套用本简化补丁后 |
|---|---|---|
| `git apply --check -p1` | — | 干净；套用树与验证树逐字节一致；无行尾空格 |
| 机器代码 `xuseek/*.py` | — | 4 文件 **+38/−75（净减 37 行）** |
| `python -m xuseek selftest` | 666/666 | **669/669**（2 条既有检查更新 + 新增 `sec_llm_daemon_simplify` 3 条） |
| 负对照（原样代码只套 `tests/`） | — | **5 红 0 绿**（2 条更新检查 + 3 条新增检查全部变红） |
| 主循环 `[meter]` / `result` | 含 `cost ?` / `total_cost_cny` | 无 `cost`、无 `total_cost_cny`；token 与耗时照报 |
| `end_session` 参数校验 | `tools` 与 `continuation` 两处各写一遍 | 单点在 `continuation`；10 种坏值全退 `error` 不抛，好值与缺省 `[{}]` 不变 |
| `daemon._wait_continuation` | 返回三元组 + `base_pos` 暗号 + `from_iso` | 内部自闭合归因；无暗号；无 `from_iso`/`_now_ts` |
| `tests/compat_matrix.py`（Linux） | 第 16 项 `run_python` 崩（既有） | 同左（由 `v2.10.47-review-recommendation.patch` 修复） |
| `tests/run_e2e.py` | 105 项全过（385s） | **105 项全过（385s，与基线相同）** |
| 三份建议全部叠加 | — | selftest **687/687**、兼容矩阵 **14/14**（见 §七） |

## 七、与前两份建议的叠加关系 & 墟司侧影响

**叠加关系。** 三份补丁各自基于 `99053cf` 独立成立、独立验证。若三份全部采纳（按
`review-recommendation` → `startup-architecture` → `llm-daemon-simplify` 顺序 `git apply --3way`）：
- **自动干净合并**：`agent.py`、`continuation.py`、`docs/architecture.md`、`docs/llm-layer.md`、
  `seeds/工具与环境.md`、`tests/sections/agent_loop.py`。
- **4 处相邻行冲突**（`xuseek/tools.py`、`xuseek/daemon.py`、`tests/selftest.py`、`tests/sections/regressions.py`）：
  - `tools.py`：取本份的 9 行 `end_session` 薄壳，同时保留第一份的 `action in ("run", "restart")`；
  - `daemon.py`：取启动架构份的 `cont = res.get("continuation")` 与 `cont_base = self._signals.max_n()`（`_now_ts` 两份都已删）；
  - `tests/selftest.py` / `regressions.py`：三个新 section 全部保留并注册（`sec_v21047_review`、`sec_boot_arch`、`sec_llm_daemon_simplify`）。
- **一处断言适配**：`sec_llm_daemon_simplify` 里测 `exit` 放行的断言改为 `restart`（因第一份已删 `exit`）。
  改后联合树 selftest **687/687**、兼容矩阵 **14/14**。

**墟司（xusi）侧影响。**
- 无接口破坏：`run_session` 返回的 `total_cost_cny` 仅存在于会话存档 `result` 与进程内返回值，
  `session_end` 索引行本来就不带它；xusi 与观察台均不读该字段。
- 若管理面或自定义看板解析了对话里的 `[meter] ... | cost ¥…` 文本，需知悉该段已删（成本改读 `llm_subcall.usage` × `catalog().price_*`）。

## 附：留档位置（htao 侧）

`/home/htao/work/xusi/workspace/review-99053cf-20261219/llm-daemon/`：
- `v2.10.47-llm-daemon-simplify.patch`（本份补丁，sha256 `2102eb6cc2f22cd5c551b5d88bd93e19ce567101458423d26fe477ff95ac5943`）
- `apply_llm_daemon_simplify.py`（锚点套用脚本，每处断言原文恰好出现一次）
- `selftest.log`、`neg_control.log`、`compat_matrix.log`、`combined3_selftest.log`、`e2e.log`
