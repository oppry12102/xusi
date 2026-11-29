# fad0 一次完成路由优化建议

日期：2026-11-27（北京）
对象：fad0 网关（tx-bj-2:8761）
范围：路由候选、健康选择、客户端 deadline 三层；不改模型配置、不改内核。
原则：本质、简单、解耦、不过度设计、能让 LLM 做就让 LLM 做。

---

## 一、数据基线（近 3 小时，21:00–23:09 北京）

| 指标 | 数值 |
|---|---:|
| 上游尝试 | 786 |
| 请求（rid） | 764 |
| **first-shot 成功** | **737 / 764 = 96.5%** |
| failover 救回 | 15 |
| 最终失败 | 12 |
| **gate_fail / 用户可见 503** | **0** |

尝试级失败 44 条（5.6%），主要构成：

| 错误 | 次数 | 主要来源 | 性质 |
|---|---:|---|---|
| `client_disconnect` | 12 | 7e1c（5c49）为主 | 客户端 180s 墙先断；5c49 已改 600s 总 deadline |
| `1302: Rate limit reached` | 11 | zai-glm-4.5-flash | 上游限流；failover 救回 |
| `TimeoutError` | 6 | 7e1c / zai / qwen-local | 上游慢；failover 救回 |
| `1305: service overloaded` | 2 | zai | 上游过载；failover 救回 |
| `1261: Prompt exceeds max` | 1 | 13:04:51，热修前 | 窗口契约；15:04 热修后未再出现 |
| `ReadTimeout` | 1 | qwen-local-1-power | 上游慢 |
| `empty_content` | 1 | qwen-local-1 | 上游空内容 |

按 peer：7e1c（5c49）21 条；其余 d02c/8b65 各 3，8a43/4ae9/f4e2/4129/d6f1/5290 各 1。
按 provider：zai 20 败 / 80 成；qwen-local-1 7 败；monthly-glm 4 败；其余 ≤1。

### 已完成的修复

- 15:04:57Z 热修 `ctxwin-body-fad0`（pid 69998，code `9aa08010197468bc`，admin n=62594）：
  `_candidates_v2`、v1 `candidates`、`diagnose_empty`、`_direct_shape_check` 的窗口契约已改用
  `est_payload_tokens(body) + _req_mt_tokens(body)`；
- 热修后 12 次尝试 12 成功；1261 未再出现。

**结论：fad0 用户可见错误已为 0；剩余优化空间是 first-shot 96.5% → 更高，以及减少客户端先走。**

---

## 二、一次完成的定义

“每个调用一次完成”不可能是“上游永不 429/超时/空体”。可定义成：

1. **可行性一次判对**：context 窗口、tools、vision、provider 能力、冷却/配额在第一次尝试前排除；
2. **健康一次选对**：已知热的腿（429/1305/超时/满并发）不在第一跳撞；
3. **客户端 deadline 一次对齐**：知道客户端最多等多久，第一跳就选能在该时间内完成的腿。

目标：**first-shot 最大化 + 用户可见失败 0**；上游失败由 failover 吸收，不承诺零上游错误。

---

## 三、优化清单

### 1. 可行性一次判对

| # | 位置 | 现状 | 建议 | 优先级 |
|---|---|---|---|---|
| 1.1 | `_candidates_v2` / v1 `candidates` | 已用 `est_payload_tokens(chat_body)` 判窗 | native 上游实际发 raw body，可能比 chat 转换件大；用 `max(est_payload_tokens(chat_body), _OBS_EST_PAYLOAD.get())` 或直接用 `_OBS_EST_PAYLOAD` | P0 |
| 1.2 | `_bigctx_plan` | `big = est_tokens(messages) >= 9000`（旧尺） | 改用 payload；`BIGCTX_EST_TOKENS` 按新尺重标，不要直接套 9000 | P1 |
| 1.3 | `_req_mt_tokens` | `max_tokens` 未声明时返回 0 | 缺省给保守输出上界（或按 provider `max_output_tokens` 兜底）；`need` 必须含输入+输出 | P0 |
| 1.4 | `_candidates_v2` | 只有 `lat_skip`，没有 `inflight_cap` 候选排除 | 候选阶段排除 `_ENTRY_INFLIGHT >= inflight_cap` 的本地腿；用现有 `_ENTRY_INFLIGHT`/`inflight_cap` | P1 |
| 1.5 | `_prejudge_local` | 硬闸已用 payload 118K | 保持；清理旧 `est_tokens` 的决策残影即可 | — |
| 1.6 | `_ctx_watch` | 已用 payload + mt | 保持 | — |

### 2. 健康一次选对

当前 `_candidates_v2` 排序键：

```
(LEVEL_RANK, priority, lat_penalty(p), -(last_ok))
```

没有 `fails` / `429_n` / `last_fail`，所以 zai 冷却期过后仍可能第一跳，继续吃 1302/1305。

| # | 改动 | 说明 | 优先级 |
|---|---|---|---|
| 2.1 | 候选排序加通用健康罚分 | 用 `h_of(name)` 现有 `fails`/`429_n`/`last_fail` 生成 `fail_penalty(p)`，放在 `lat_penalty` 附近；成功一次 `fails` 清零自动恢复 | P0 |
| 2.2 | 本地腿忙/满预检 | 同 1.4；`inflight >= cap` 不进第一跳 | P1 |
| 2.3 | empty_content / shape-broken / TimeoutError 计入腿健康 | 让它们进 `fails`/冷却，而不是只记录；同类坏腿不连续第一跳 | P1 |
| 2.4 | 不按 provider 名字写死 | 不用“zai 永远最后”“qwen 永远第一”；用健康分排序，腿好了自然回去 | 纪律 |

### 3. 客户端 deadline 一次对齐

当前两个 handler 只用自己的 `TOTAL_DEADLINE_S`/`BIGCTX`，不知道客户端 180s 就会走；5c49 的
12 条 `client_disconnect` 正是这个错配。

| # | 改动 | 说明 | 优先级 |
|---|---|---|---|
| 3.1 | 接受客户端 deadline 头 | 例如 `X-Client-Deadline-Ms` / `X-Request-Deadline-Ms`；chat/responses 两个 handler 读一次，存 ContextVar | P0 |
| 3.2 | deadline = min(客户端, 网关总 deadline) | 不把 420/600 强加给 180s 客户端；剩余时间 <1s 时直接收口 | P0 |
| 3.3 | 候选按剩余 deadline 过滤 | 跳过单腿 `timeout_s`/p90 明显大于剩余 deadline 的腿；没有腿装得下就快败 | P1 |
| 3.4 | 保持三层时钟 | `timeout`=单脑 read；`CALL_DEADLINE`=单次调用总 deadline（含 failover）；轮/请求总预算另算 | 纪律 |
| 3.5 | 可选：短 deadline 客户端用流式 | SSE 逐块回，避免非流式整包等待被客户端误杀；不是首刀 | P2 |

---

## 四、简化与解耦

1. **一个尺子**：决策只认 `est_payload_tokens`；`est_tokens` 只留观测/对拍。
2. **一个 `_ctx_need(body)`**：`_candidates_v2`、v1、`diagnose_empty`、`_direct_shape_check` 共用；删除重复的 `est_tokens(msgs)+mt` 决策行。
3. **一个健康分**：用现有 `fails`/`429_n`/`last_fail`，不新增账本、不新增按腿特例。
4. **一个 deadline 源**：客户端头（如有）或网关默认；per-attempt 由 `_attempt_timeout` 从剩余 deadline 算。
5. **观测 vs 决策**：双列保留 `est_tokens`/`est_payload` 供对拍；序列连续性不参与路由。
6. **LLM 只做它该做的**：LLM/任务声明 `max_output_tokens`、chunk、task 类型；机器算“装不装得下、等多久”。不让 LLM 猜 token/秒数。

## 五、不做的（边界）

- 不改 zai 的 `context_window=131072`（真实 128K 模型边界）；
- 不把 0.92 安全线改成 0.8/0.7（实测 payload 尺 actual/est max 1.068 < 1/0.92，0.92 够）；
- 不给 zai/qwen/某个 peer 开特例；
- 不新增 estimator/账本/服务；用现有 `_OBS_EST_PAYLOAD`、`_ENTRY_INFLIGHT`、`h_of`、`_req_mt_tokens`；
- 不承诺“上游零错误”；目标 first-shot 最大 + 用户可见 0。

## 六、验收指标与回归

**指标（按小时/日统计）**

- first-shot 成功率（737/764 基线；目标逐步 >99%）；
- gate_fail / 用户可见 503（基线 0，保持 0）；
- 第一跳失败分布：zai 1302/1305、Timeout、client_disconnect、ctx_window、engine_busy；
- 每腿 429/1305/超时/空体率；按 peer 的 client_disconnect；
- 大上下文请求（est_payload > 120K）是否还有 1261/400。

**回归用例**

1. 06ad 大上下文 rid `r14755346a752`（est_tokens 68K / est_payload 128K / payload_chars 207K）：
   候选应排除 zai 131K 腿，直接走 monthly 1M；
2. 合成请求：messages 68K + tools 60K；断言 131K 腿不在候选；
3. 短 deadline 客户端（180s）请求：第一跳不选预计 >180s 的腿；无腿可装时快败；
4. zai 连续 429 后：下一请求第一跳不进 zai（健康分/冷却生效），或明确记录为何仍进。

## 七、一句话

**fad0 的可行性层已修好；下一步最值钱的是“健康分第一跳 + 客户端 deadline 透传”。**
`_bigctx_plan`/输出预算/native 载荷是同一“两把尺”病的收尾；`engine_busy` 预检是本地腿的一行优化。
