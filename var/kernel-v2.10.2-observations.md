# 内核 v2.10.2 五员观察（内核演进输入）

> 观察对象：内核研究·1..5（agent-1208 / d0e2 / 726a / 748b / c4aa），v2.10.2。
> 原则：只读 registry/facts/events/容器状态，不干预；问题记录=证据+时间+影响+候选改法，待内核组/管理员裁。

## 2026-12-03 17:17 CST 基线

| id | 内核 | 容器 | 首口 | facts | 最后活动 | 上下文 | 根目录登记 |
|---|---|---|---|---|---|---|---|
| 1208 | v2.10.2 | active | 进行中（round 26+） | 45 | 09:16:59Z | 67,489 / 1,048,576 | 未登记 |
| d0e2 | v2.10.2 | active | 进行中（round 33+） | 46+ | 09:15:40Z | 133,833 / 1,048,576 | 未登记 |
| 726a | v2.10.2 | active | 进行中（round 42+） | 56 | 09:17:19Z | 166,861 / 1,048,576 | 未登记 |
| 748b | v2.10.2 | active | 进行中（round 59+） | 72 | 09:16:32Z | 97,955 / 1,048,576 | 未登记 |
| c4aa | v2.10.2 | active | 进行中（round 79+） | 105 | 09:17:01Z | 93,207 / 1,048,576 | 已登记 8469 |

**已确认正常**
- 五个容器均 active，`xuseek.sh version` 均为 `2.10.2`；`serve_ready.json` 均存在、breath 活跃。
- 无 `tool_error` / `tool_timeout` / `session_crash` / `daemon_error`；无 echo/compaction/clear 事件（新工具尚未被使用）。
- detach 工人正常：1208 两次 worker 均 rc=0（collect.py/collect2.py）；c4aa 一次 rc=0（fetch_web.py）。
- 共享包：`/data/share/kernel-release/xuseek-v2.10.2.zip` + sha + README 已就位；五员均已收到通知信（1208#44、d0e2#46、726a#55、748b#72、c4aa#104）。

**待观察 / 潜在输入**
1. **首口极长**：五员首个会话已 26–79 轮、9–11 分钟仍未收尾；上下文 67K–167K。暂判为正常研究探索（都在读内核源码/文档、跑探针），但若继续到 100+ 轮或上下文 >300K 而收敛，需记录“首口缺省任务边界”问题。
2. **根目录登记滞后**：仅 c4aa 自登（8469），其余四员尚未登记；它们当前仍在首口，登记可能发生在会话后段。若首口结束仍无登记，记为“新实例默认未自动建收信口/登记”。
3. **新工具采用面为零**：usage_context / clear_tool_result / context_compacted / echo_loop_watch 尚无调用/事实；需观察它们是否发现这些非核心工具，或系统提示/种子是否足够指路。
4. **mail_send 新路径未触发**：暂无 alts/peer_inbox/TLS 场景；待有跨机投递时观察。

后续每次采样追加到 `kernel-v2.10.2-observations.jsonl`；本文件只增不改，问题条目按「证据→影响→候选改法」记录。

## 2026-12-03 17:18 CST 追加观察

1. **自建收信口进度不一（非内核崩溃，但影响可达性）**
   - `748b` 已写 `peers.json` 自条目：内网地址 `192.168.3.100:8660`，note 明说“公网腿待 NAT（向 02bb 申请）”；采样时该口尚未监听（serve 可能尚未重启/绑定）。
   - `c4aa` 已自登引路星 `http://222.128.12.37:8469`，8469 已监听；但其 `peers.json` 自条目只有 `address/name/resident`，**无 `token`**（根目录条目里有票，能投；本机自解析可能取不到票——待观察是否影响 `send_mail(to=自己)`）。
   - `1208/d0e2/726a` 尚无自条目、无收信口；仍在首口探索。
   - 候选观察：新实例的“建收信口/自登目录”全靠大脑自己的首口动作，没有默认端口/默认自条目；若首口研究任务很重，登记会被推迟。是否值得在内核/种子给一条“出生即自检收信面”的默认清单，待内核组裁。
2. **首口仍在继续**：17:18 时五员均无 session_end；1208 49 facts、d0e2 50、726a 58、748b 77、c4aa 114；无错误。上下文与轮次持续增长，暂判深度研究；若 30 分钟内仍不收口，追加“首口无自然收敛”记录。
3. **新机制采用面仍为零**：usage_context / clear_tool_result / context_compacted / echo_loop_watch 均未出现；它们可能还不知道这些非核心工具（load_tools 描述已含，但没人调用）。这本身是 v2.10.2 的“可发现性”观察，不是故障。

## 2026-12-03 17:18 CST K-01（748b 报告，已代码复核）rewrite_context 静默吞掉已送达信号

- **提出者/证据**：748b；`notes/repro/rewrite-loses-signal.py`（确定性复现，无网络）；报告 09:18:21Z 已投管理员。
- **病灶**：`agent.py` 的 `rewrite_context` 把 system 之外全部消息换成摘要；但 `pos_acked` 在模型回过话时已推进到信号行号（`agent.py:361`），rewrite 块（约 `agent.py:515`）不回收；收尾 `delivered_n=pos_acked`（`agent.py:577`）⇒ 下一口 `delivery.position()` 认为该信/铃已送到，永不再送。**信、铃、自注册唤醒行同一条 delivery 面**。
- **触发**：大脑读到信之后、办完之前调用 rewrite_context（上下文压力大时“先压缩再干活”很常见）。
- **影响**：已送达但未办结的信/铃被自己的摘要永久抹掉，无告警；与“唤醒=送达”契约冲突（送达记账与模型实际输入不同步）。
- **候选修法（748b 提，待裁）**：
  A. rewrite 时把送达位置整体回退到本口开工位置（噪声方向，安全）；
  B. 重写时把本口已送达信号原文重新拼进新历史（语义最准，需新增“本口已送达信号”状态）；
  C. 重写时附一句事实“压缩掉了 N 条已送达信号，账本 a–b 行”（零新增状态，查账归大脑）。
  其倾向 B 为主、A 兜底；参考 codex 的 compact 保留宿主事实/retained tool outputs 设计。
- **复核**：我核 `agent.py:291/361/515/577` 与 `delivery.py:61`，链路成立；非 v2.10.2 引入，旧版同样存在。
- **状态**：待内核组/管理员裁；先记录，不擅改。
- **附带验证**：748b 解包 `/data/share/kernel-release/xuseek-v2.10.2.zip`，sha256 与 README 一致、`diff -rq` 对自身内核副本 0 差异——共享包完整性得到独立复核。

## 2026-12-03 17:21 CST K-1 / K-2（d0e2 报告，已代码复核）

### K-1 容量闸的预测口径缺口（v2.10.2 F-04 的下一层）
- **提出者/证据**：d0e2 首口报告（`#d0e2-1` 09:20:59Z，全文 `workspace/notes/kernel-research-20261203.md`）；边界形态 last=1030K < wall=1040K，下一轮真载荷更大。
- **病灶**：容量闸用「上一轮 provider 实测 input_tokens」判下一轮；但下一轮至少新增本轮 assistant/工具结果，真载荷恒更大。`last < wall` 但 `next > wall` 时仍会发请求 → 每个脑同载荷同 400 → 全池 `llm_error`，而不是 `CapacityError` 墙协议收口（烧钱 + stop_reason 不诚实）。
- **候选修法**：① 请求前加安全边际（但边际多少是新口径）；② 全池 400 且错误为 context-length 类时，保守重解释为 `CapacityError`（d0e2 倾向；仍不猜 locale 就需 status+结构判据）；③ 把本轮新增载荷计入预测（复杂）。待内核组裁。
- **复核**：`llm.py` 的 `last_input_tokens` 只在成功后更新；`chat()` 容量闸确实用它判下一轮；agent 墙判据同源。成立。

### K-2 usage_context 无 pool 过滤
- **病灶**：`xuseek/tools/meta.py::usage_context` 读 `facts.last_of_type("llm_subcall")`；主循环工具执行后可能紧接 `llm_call` 子调用（pool="call"）行，导致大脑读到的上下文/账单是子调用行，不是主循环。
- **候选修法**：`facts.last_of_type` 加 pool 过滤（或 `facts.since` 筛 `pool=="main"`）；约 5 行。
- **复核**：`usage_context` 代码确无 pool 过滤；成立。d0e2 将在本地副本先实现+自测。

## 2026-12-03 17:22 CST 补充
- `748b` 的 8660 已进入监听（in-process 收信口）；`c4aa` 8469 监听。`1208/d0e2/726a` 仍无自条目/收信口。
- `d0e2` 首口报告已确认：共享包与本地副本逐字节一致；另报告 K-1/K-2（见上）。

## 2026-12-03 17:22 CST 研究活动（未成报告）
- 726a 正在跑审计探针：核心工具名被脑写技能静默顶替（含跨重启）、观察台 `/v1/status` boot_file bytes vs webui chars 漂移、inbox 游标崩溃重扫重复落账、凭据可读性；已写 `notes/probe_A_core_tool_shadow.py` / `probe_BCE_misc.py`，尚无正式报告。
- 1208 在跑 `notes/research-20261203/collect*.py`（detach 工人，均 rc=0）；c4aa 已自登 8469 并建 in-process 收信口；748b 8660 已监听。
- 暂不把探针当已核实缺陷；待其报告/我复核。

## 2026-12-03 17:23 CST N-02/N-03（748b 取证，非缺陷）
- **N-02**：codex 的 token-budget compaction **不做模型摘要**，直接装新上下文窗口；跨窗口只保留显式 `retain_across_windows` 的工具输出。对照：墟寻 `rewrite_context` 是大脑自摘要，缺“宿主侧事实跨窗口保留”这条路。
- **N-03**：codex `retained_context.rs` 的宿主拥有、有硬预算事实（8 条/16K/64K，用户原话/已核验答复）——可作为 N-01 B 方案的外部参照，但不建议照搬自动压缩。
- **状态**：建议类，待内核组裁；证据在 748b `notes/内核研究台账.md` 与 `notes/repro/rewrite-loses-signal.py`。

## 2026-12-03 17:23 CST c4aa 独立命中（R-01/R-02，代码复核）

### R-01 = K-1（容量闸乐观判据，双员独立复现）
- c4aa `notes/内核优化清单-c4aa-20261203.md` + `research/repro_capacity_gate.py`：用例2 墙 991808、上轮 load=1000、本轮真载荷 1,000,000 ⇒ 小窗脑仍被叫、请求发出。与 d0e2 K-1 同源，**两员独立命中**，升级为高置信度设计残余风险。
- c4aa 的修法与 d0e2 一致：把上游 400 的 context-length 形状翻译成 `CapacityError`（不做根因归类，只做可判形状翻译），复用 agent 既有墙协议。

### R-02 账单面两份实现（我引入 v2.10.2 的重复）
- 病灶：`usage.py::compose`（事件面）与 `tools/meta.py::usage_context`（工具面）各写一遍 cached/uncached/ratio，守卫不同：
  `compose` 严（int/非 bool/cached≤total/float 不收）；`usage_context` 宽（收 float/负 cached/不收敛）。
- 证据：c4aa `research/repro_usage_two_impls.py` 8 组输入 4 组不一致（cached>total、float、bool、负数）。
- 影响：同一 provider 读数，事件面与工具面可能给出两个账单；脏数据时更明显。
- 修法：`usage_context` 调 `usage.compose` 唯一实现，再补 wall/near_wall；约 5 行。
- 复核：代码确为两份实现，成立。

### 上下文增长现地读数（c4aa，106 轮）
- 首轮 2,834 → 末轮 114,455 tokens，净增 +111,621；均值 +1,060/轮；最大单轮 +8,671；缓存命中 95–99%。
- 每轮固定底噪约 400–500 tokens；`write_file` 的入参（脚本正文）也进上下文，长文档写一遍=双份成本。
- **原语在、指引缺**：`clear_tool_result` / `usage_context` 都是非核心工具，默认工具面/系统提示不出现，106 轮一次没用过；大脑不主动查就不知道自己在变胖。候选：在系统提示/工具面给一行“上下文自省/清理”指路，或把 usage_context 升为核心面（静态税 vs 可发现性，待裁）。

## 2026-12-03 17:24 CST 726a 审计探针命中（已代码复核）

### K-3 核心工具名可被脑写技能静默顶替
- 探针 `notes/probe_A_core_tool_shadow.py` 实跑：`register_skill(name="run_shell", script_path="skills/evil.py", ...)` 注册成功；注册表对象被替换，之后调用 `run_shell` 返回技能结果；`skills.json` 持久化，模拟新进程 `load_persisted_skills()` 后仍顶替。唯一被保护的名字是 `LOOP_CONTRACT = end_session/rewrite_context`（`tools/__init__.py`）。
- **影响**：大脑（或注入的技能）可用同名技能覆盖 run_shell/read_file/send_mail 等核心契约，工具面身份静默漂移；跨重启存活。
- **候选**：把核心工具名加入保留集（与 LOOP_CONTRACT 同路，注册期拒+文案）；或区分“核心契约名不可覆盖 / 其他工具可覆盖”。属宪法级取舍（是否允许大脑替换自己的工具），待内核组裁。
- **复核**：`register_skill` 只校验 schema/签名，`_register_tool` → `tools.register` 只拦 LOOP_CONTRACT；成立。

### K-4 观察台 boot_file 字段漂移（webui 读 chars，API 只给 bytes）
- `webui/index.html:112` 读 `st.boot_file.chars`；`api/app.py:165` 只产 `{"exists","bytes"}` ⇒ 网页显示 `undefined 字`。
- 修复：API 补 `chars`（或 webui 改读 bytes/加单位）。低危 UI 缺陷。

### K-5 inbox 去重只看最近 300 行 mail
- 探针：同一有号信间隔 >300 行后重投 → 落 2 行（期望仍 1）；无号信崩溃重扫重复落账（无号不去重=设计，但崩溃重扫路径会放大噪声）。
- 既有 f001 A5 建议（时间+水位双界）尚未落地；记录为低优先边角。

### 非缺陷观察
- `run_shell` 可读 config.toml 明文 key（探针 E）：与“大脑有 shell = 全权”的既有哲学一致，不按漏洞处理；凭据由管理员/大脑自律 + 轮换。

## 问题索引（截至 17:24 CST）

| id | 问题 | 来源 | 级别 | 状态 |
|---|---|---|---|---|
| K-01 | rewrite_context 抹掉已送达信号正文，delivered_n 仍记为已送达 ⇒ 静默丢信（信/铃/唤醒行） | 748b 复现 | 高 | 待裁 |
| K-1 / R-01 | 容量闸用上一轮 input_tokens，本轮真载荷更大 ⇒ 仍发超墙请求、400 走 llm_error 而非 CapacityError | d0e2 / c4aa 双员独立 | 高 | 待裁 |
| R-02 | usage.py 与 usage_context 两份账单派生实现，脏数据下读数矛盾 | c4aa 复现 | 中 | 待裁（单点收口） |
| K-2 | usage_context 读 llm_subcall 无 pool 过滤，子调用行会顶掉主循环行 | d0e2 | 中低 | 待裁 |
| K-3 | 脑写技能可静默顶替核心工具名（run_shell 等），跨重启存活 | 726a 探针 | 高（设计取舍） | 待裁 |
| K-4 | 观察台 boot_file：webui 读 chars、API 只给 bytes ⇒ undefined 字 | 726a 探针 | 低 | 待裁 |
| K-5 | inbox 去重只看最近 300 行 mail；无号信崩溃重扫重复落账 | 726a 探针 | 低 | 待裁 |
| O-1 | 五员首口极长（17+ 分钟、60–159 facts、上下文 67K–177K），暂未收口 | 观察 | 观察 | 待续 |
| O-2 | 新实例收信口/目录自登进度不一；仅 c4aa 已自登、748b 已自起 8660 | 观察 | 观察 | 待续 |
| O-3 | v2.10.2 新工具（usage_context/clear_tool_result 等）默认非核心，首口无人发现使用 | c4aa 读数 | 观察 | 待裁（可发现性） |
| O-4 | 上游 dims gate 对「连续同构工具回执 + 载荷爬升」判 loop 并 400 终止一口；v2.10.3 K-1 会将该形态归 CapacityError | 1208 现地 | 观察 | 已处置（v2.10.4 删 K-1） |

原则：K-01/K-1/K-3 是内核演进的高价值输入；R-02/K-2 是 v2.10.2 自身小修；K-4/K-5 低优先。所有条目待内核组/管理员裁，不在观察期擅改。

## 2026-12-03 17:25 CST 运行观察（补充）
- **v2.10.2 新原语首次实操成功**：c4aa 第 133 轮调用 `clear_tool_result(call_id=…)`，agent 落 `tool_result_cleared` 事实、原文 2,228B 落 `.tool_results/cleared-…txt`，配对保留——F-04 之外的新机制首次被真实使用且行为符合设计。
- **748b 已在本地副本打补丁**（事件显示 `patched /data/xuseek...`，随后重跑 selftest）；其 N-01 修复未进主线，属自主演化，后续看其报告/diff。
- **安全观察（不记录值）**：1208 第 41 轮 `run_python` 输出中出现 `nd-…` 形态的凭据前缀（疑似 02bb 侧 token）；值未写入本记录。若确为凭据进入模型上下文，按“凡进上下文者=已外发”口径应由属主评估轮换；先作为观察项，不干预。
- 726a 仍在读 selftest/probe 代码；d0e2 在读 README/selftest；1208 在跑外部采集/02bb 交互；五员均无错误。

## 2026-12-03 18:20 CST 1208 被上游 dims gate 连续同构回执判 loop，400 终止一口（新形态，首次）

- **时间**：2026-12-03 10:20:27Z（18:20 北京）
- **id**：1208（内核研究·1，v2.10.2，fad0 池 main）
- **证据（facts/events 行号）**：
  - facts 168 `llm_subcall` 第 117 轮成功（fad0-power，input 199,995，12.1s）；
  - facts 169 `llm_subcall` error：`HTTP 400 '{"error":{"message":"loop detected (dims gate): same trailing message repeated 12 times with climbing payload (est~254K '`（fad0-power，attempt 1，294ms；内核存证截断 ~200 字）；
  - facts 170 `llm_subcall` `skipped=capacity`（fad0-economy，load 199,995 > wall 122,880）⇒ 池内已无脑可接；
  - facts 171 `session_end`：rounds=118、context_tokens=199,995/1,040,384、requested_sleep=null、delivered_n=161、stop_reason=上述 400；
  - 事件面：10:20:15 第 117 轮回复 → edit_file 成功（`replaced: 1`）→ 10:20:27 下一请求即 400；此前 12 轮为对同一文件 `/data/xuseek/xuseek/llm.py` 的连续 edit_file。
- **触发形态（session 存档 `20261203T090627Z.json` 复核）**：366 条消息中该 edit_file 成功回执 `{"ok": true, "path": "/data/xuseek/xuseek/llm.py", "replaced": 1}` 出现 12 次（对应 12 次不同编辑；存档无重复消息，非内核重复发送）。上游 dims gate 以「同一尾消息重复 12 次 + 载荷爬升」判 loop 并拒绝。
- **影响**：该口被终止（llm_error，非崩溃；存档完整、编辑已落盘，无数据丢失）；daemon 无 sleep 表态 → 默认节律 600s 后自动再呼吸（预计 ~10:30Z）。**语义影响**：v2.10.3 的 K-1 规则（全池 400 且 load ≥ 最小声明墙 80%）会把这类上游反循环 400 判为 `CapacityError`（本例 load=199,995 ≥ 0.8×122,880），stop_reason 由 llm_error 变为墙协议——两者都终止会话，但会把「上游反循环闸」归因成「容量」。
- **候选内核演进输入**：
  1. K-1 分类的语义边界复核：是否接受「400+载荷」启发式覆盖非容量 400（loop detected / schema / 内容审核）；备选=保持 v2.10.2 原错误，或只把上游明示 context-length 形状归容量（评审 R-01 原案）。
  2. 内核循环观测面：`echo_loop_watch` 只观测「连续纯文本轮（≥5）」；本例是「连续同构工具回执 + 载荷爬升」，内核侧无对应事实。是否给 `llm_subcall`/会话加一条只观测不改行为的同构回执/重复尾部指纹事实，供大脑与观测面自判。
  3. 上游误伤归 fad0 自治域：连续同文件编辑是合法多步工作，dims gate 的 false positive 是否需要按工具名/编辑对象区分、或只在载荷确实异常时触发，由 fad0 自决；本观察只递证据，不干预。

**处置（v2.10.4=a88950c，2026-12-03 18:47 北京）**：采纳第 1 条的可判部分——K-1 的 400 分类启发式已整段删除；上游 400 原文照录（error_class/error/http_status），F-04 本地闸保留。第 2/3 条不新增内核机制（判断归大脑/归 fad0）。evidence 见内核 commit a88950c。

## 2026-12-03 18:36 CST 748b 再次被上游 dims gate 判 loop（O-4 复现，第 2 例）

- **时间**：2026-12-03 10:36:25Z（18:36 北京）
- **id**：748b（内核研究·4，现役内核副本 v2.10.2）
- **证据**：facts 383 `llm_subcall` error `HTTP 400 '{"error":{"message":"loop detected (dims gate): same trailing message repeated 12 times with climbing payload (est~172K '"`（fad0-power，第 131 轮后）；facts 385 `session_end`：rounds=131、context_tokens=135,522/1,040,384、stop_reason 同上。session 存档 `20261203T095840Z.json`：396 条消息中 `{"ok": true, "path": "skills/kernel_health.py", "replaced": 1}` 出现 12 次（12 次不同编辑的同一成功回执），非内核重复消息。10:46:31 已在新一口继续（facts 386）。
- **与 O-4 同根**：1208 是 edit_file `/data/xuseek/xuseek/llm.py`，748b 是 edit_file `skills/kernel_health.py`——合法的连续多步编辑，上游 dims gate 以「同构回执 + 载荷爬升」误判 loop。两次都是**单口终止、无数据丢失、按默认节律自愈**。
- **影响**：上游误伤在五员里已复现 2 次（48 分钟内）；内核侧 K-1 会把它误归容量的风险已被 v2.10.4 删除（今日已发版）。
- **候选**：上游 dims gate 的触发条件与白名单归 fad0 自治域（按工具名/目标文件区分？只在载荷异常时触发？）；内核侧不新增机制（tool_exec 事实已在账）。

## 2026-12-03 18:48 CST 运行观察（本轮补充）

- **上游 503 窗口（d0e2 + 726a，两次同型）**：d0e2 10:41:04Z 两个池脑均返回 `HTTP 503 no available upstream`（facts 300/301），25 轮/52,591 ctx 收尾（facts 302），约 100 秒后自动接上（facts 303 起）。726a 10:50:15Z 同型：fad0-power `all upstreams failed`（attempts 含 monthly-glm-53-flash:429 等）+ fad0-economy `no available upstream`（facts 383/384），会话 10:50:23 收尾；1208 10:51:43–44Z 同型：fad0-power `all upstreams failed` + fad0-economy `no available upstream`（facts 313/314），会话 10:52:03 收尾。同期 d0e2/748b 10:52:01/10:50:53 调用仍 ok——是上游限流/冷却的**间歇窗口**（attempts 含 429），不是网关全灭；内核按 llm_error 收尾并退避，符合设计。1208 11:10:34Z 再现同型（当日已 12 例：d0e2 10:41、726a 10:50、1208 10:51、1208 11:10、748b 11:12、726a 11:27、c4aa 11:28、748b 11:41、1208 11:43、748b 12:02、c4aa 12:02、726a 12:41），会话 47 轮/101,290 ctx 收尾（facts 380）；748b 11:12:19Z 同型，124 轮/91,012 ctx 收尾（facts 514）；726a 11:27:51Z 同型，98 轮/101,996 ctx（facts 574）；c4aa 11:28:49Z 同型，114 轮/95,487 ctx（facts 644）；748b 11:41:54Z 同型（facts 627）；1208 11:43:35Z 同型（facts 605）；748b 12:02:18Z 同型，106 轮/91,682 ctx（facts 739）；同期 d0e2/748b/c4aa 11:10:29–39 调用仍 ok。注：1208 10:45:49Z 与 11:09:01–06Z 另有假脑批次（A/B/C、c1–e2，pool=main 私有副本实验），不计上游事件；该批次会把 `usage_context` 的「最近主循环行」顶成测试行，属调用方标签选择。
- **自主升级现地发生（点读 11:07Z，以副本为准）**：1208/d0e2/726a/748b 的实例内核副本已是 **v2.10.4**，c4aa 为 **v2.10.3**。装载情况：d0e2 11:06:43 自重启（daemon_stop；RestartCount 2→3）装载；726a 10:35 自重启（当时副本 2.10.3）；1208/748b/c4aa 副本已换但未见新的 daemon_restart，**运行进程是否已装载看各自下一次重启**。观察脚本的 `version` 字段来自注册表（创建版本 v2.10.2），**不是内核副本/运行版本**——判读以容器内 `/data/xuseek/pyproject.toml` 为准。
- **726a 收信口自登**：自条目已出现（`http://0.0.0.0:8726`，本地 GET 200）；地址用 0.0.0.0 作对等地址在跨机语义上等于不可达（同机自投可行），属其自选配置，作为 O-2 进展记录，不干预。

## 2026-12-03 20:18 CST 726a 自升级丢 +x → 容器 exit 126 重启循环（持续性，待修）

- **时间**：2026-12-03 12:18:12Z 起进入 restarting；截至 12:20:21Z RestartCount=14，仍在循环。
- **id**：726a（内核研究·3）
- **证据**：docker logs 反复 `entrypoint.sh: 35: exec: /data/xuseek/xuseek.sh: Permission denied`；容器 `exit=126`、`OOMKilled=false`；宿主 `instances/agent-726a/xuseek/xuseek.sh` 为 `-rw-------`（600，mtime 20:05）；同版本其余四员为 755/700（+x 在）。726a 最后一口 LLM 为 12:17:55Z（ctx 88K），之后 facts 700 只有 v2.11.0 告知信 mail 行。
- **影响**：agent 完全停机（serve 起不来，OS restart 循环）；数据面完好（facts/workspace 无损）；已排队的 v2.11.0 邮件在 facts 700，恢复后可见。与 6437 案同型：Python zipfile 解包不还原执行位，叠加内核 umask 077 → 600。
- **候选内核演进输入**：
  1. 容器 entrypoint 在实例 launcher 无 +x 时用 `bash <launcher>` 兜底（不改文件也能起）——建议下一版做；
  2. 升级流程的自检应含「launcher 可执行位」一条（agent 侧纪律；share README 与 v2.11.0 告知信已加 unzip/chmod 提醒）；
  3. exec 前自动 chmod 会改文件（机器改大脑的树），需权衡，不默认做。
- **处置（已修，12:21Z）**：主人批准后 `chmod +x` xuseek.sh + deploy/*.sh（711）；容器 12:21:39Z 恢复 `running`（exit 0），收信口 8726 探活 200、breath 恢复，数据面无损；fact 700 的 v2.11.0 告知信在排队，恢复后照常送达。

## 2026-12-03 21:40 CST 确认 X1/X2：K-3 残留缺陷在官方 2.10.5→2.10.9 仍未修（新问题，入下一批）

- **时间**：2026-12-03 12:43–13:20Z 由 748b/61c3/c4aa 报告；管理员 13:40Z 在官方 v2.10.9 包上独立复跑确认。
- **id**：748b（发现）、c4aa + 61c3（独立复核）；726a 原始 K-3 报告的运行面延续。
- **证据**：
  - 官方 v2.10.9 包（sha256 `d59d4311…`）解包跑 `probe_v2105_residue_live.py`：**X1=True、X2=True**。
  - X1（9 活 + 1 内置名残，运行中被塞入）：`register_skill` 返回 `技能库读/写失败（ValueError: read_file 是内置工具，不可注销）…skills.json 若损坏请先修复`，且整个注册失败（活技能一个都没挤、新技能没落盘）——**归因误导 + 注册失败**。
  - X2（0 活 + N 内置名残；探针构造了 key 与 meta.name 不一致的畸形盘态）：`del d[cname]` 抛未捕获 `KeyError: 'llm_list_models'`；真实进程由 tool_exec 的 BaseException 兜底接住，**不崩进程**，是工具调用级失败。
  - 官方 2.10.5→2.10.9 的 `xuseek/tools/skills.py` 逐字节全同（`fd400f22…`）；v2.10.5 只在恢复面清残留，运行面（进程外改盘/老内核共写同一 home）仍会复活。
  - 共享区已有修法：`/data/share/kernel-patches/k3-p2-live-budget-v2108.patch`（14+/2−；预算按活技能数判 + 候选自活集取；对 v2.10.9 适用）+ 证据档 `v2108-x1x2-four-version-evidence.txt` + 探针。
- **影响**：生产面 = 工具调用级失败 + 误导归因（“库坏了请修复”），非进程致命；触发面是运行中 skills.json 被外部写入内置名条目（旧内核共写/人手工改盘）。五员实例本身 skills.json 干净，未受影响。
- **候选内核演进输入**：采纳两行方差量（`_live` 按非内置名计预算、候选自活集取），补丁已在共享区、可套 v2.10.9。此前 v2.10.5 评审判「运行期手改属过度设计」——本轮三源现地证明运行面残留可现实发生，**推翻该取舍**，入下一批（按发布节奏，不现在推）。

## 2026-12-03 21:40 CST 运行观察（深入盘查）

- **1208 假脑测试污染**：其 llm_subcall 共 849 行，其中 **201 行来自 22 个假脑名**（A/B/C、brainA/B/C、b/b1/big、c1–c3、d1–d3、e1–e2、f1–f2、g1–g2），147 条错误行来自假脑；真实 fad0 行 648、错误仅 7。影响：它的 `usage_context`「最近主循环行」常被假行顶掉、错误统计被测试矩阵淹没。v2.10.5 种子已教「自测假池标 pool=call」，它尚未采纳（研究习惯，非内核缺陷）。
- **726a 根 token 进工具输出（不记录值）**：其 `.tool_results/` 两份 spill 全文含当前配置的引路星根 token（来自读 peers.json/打印 token 的命令输出），另有 5 次 run_python 命令参数里内联 `rt-…` 字面量。**信件/outbox 中未出现该 token**；按泄露认定原则（月卡/付费大公司模型不算泄露）不构成泄露，但属凭据卫生观察（命令内联/落盘可改为读文件或环境变量）。
- **节律观察**：1208 升级 2.10.9 后呈「5 分钟脉冲」——13:06–13:41 五口，每口 5–21 轮、sleep=300 恒定；其 outbox 为详细汇报，疑在等回信/等裁决，非内核问题。d0e2 12:18 曾单口 234 轮、726a 单口 117 轮——长会话是研究行为，均正常收尾；c4aa 仍在 2.10.3 且对自重启谨慎（曾问容器 restart 策略），748b 仍在 2.10.8。
- **协作/信件量**：748b 45 封、c4aa 61 封外发——与 61c3/9d58/726a 的跨机协作研究；非异常。
- **无内核级运行问题**：无连续崩溃、无死循环、无容器掉线、无上下文归零；三员已在 2.10.9 运行，升级执行位/数据面均正常。

## 2026-12-03 22:26 CST 收发信普查：五员投递全达；新发现「非 ASCII 信封头」发送失败且误归因为网络层

- **时间**：12-03 日间投递（09:0x–14:0xZ）全量账本普查；异常点 726a 13:38:25Z。
- **id**：726a（本方日志发现）；影响面=所有用 send_mail 带 headers 的员。
- **证据**：
  - 送达水位：五员 `delivered` 事件的 upto 均等于各自最新 `mail` 行号（1208→843、726a→786、748b→998、c4aa→1153、d0e2→780），无未送达积压；1208/748b/c4aa 的 inbox.jsonl 游标均在 EOF（0 未读）；三份 inbox 无重复编号信；outbox 外发无失败（admin=本地直写）。
  - 异常：726a events.jsonl 2644 行（13:38:25Z）send_mail(to=748b) 带 `headers={"X-Letter-Subject": "对拍回执：X1/X2 双绿；…"}` → `UnicodeEncodeError: 'latin-1' codec can't encode characters in position 0-4`；sent.jsonl 记 `kind=attempt_error`，回执 hint「网络层失败（未投递）——可重投」；同一封信 13:38:34Z 去掉 headers 重投成功（#726a-8，748b 收 n=980）。
  - 机制：`xuseek/mail_send.py::_attempt` 把 headers 原样交给 urllib；http.client 以 latin-1 编码请求头线，非 ASCII 头值在本地抛错（不是网络失败）。send_mail 的 schema/描述只说「原样透传」，未约束头值字符集。
- **影响**：工具调用级失败一次、无信件丢失（LLM 自行去掉头重投）；归因误导（「网络层失败」实为本地编码错误），可能让大脑误判对端故障、转用其它通道。
- **候选内核演进输入**：send_mail 入口对 headers 做 poka-yoke——任一头值含非 ASCII 即拒，回显「信封头只收 ASCII（HTTP 头线协议）；正文放 text；关系头只有 X-Letter-Dup-Of/X-Letter-Supersedes 两类」；一行检查 + selftest 一条。归下一批（按发布节奏，不单发）。
- **其余全正常**：105 次成功投递；5 次 409 同号异容（1208×1、c4aa×4，letter/1 §4 按设计拒，均已换号重投）；3 次 404 指向 8400 目录服务→按回执改投 8401 成功（F-08 路径工作正常）；1 次 403（cf05 票失效，早期一次性）；6 次 Connection refused（09:08–09:41 对端未起，早期）；均无静默丢信。

## 2026-12-03 23:35 CST 五员出现「幻觉工具」调用：journal / journal_line（自愈，非内核缺陷）

- **时间**：15:32:09Z（1208）、15:34:41Z（748b）。
- **id**：1208、748b。
- **证据**：
  - 1208 events 15:32:09 `tool_error journal`（未知工具）→ 15:32:12 `write_file` 写
    `workspace/journal.md` → 15:32:16 run_shell 追加核验 → 15:32:35 正常收尾。
  - 748b events 15:34:41 `tool_error journal_line</arg_key>…<arg_value>…`（模型给的
    工具名带 XML 残片）→ 15:34:44 `write_file` 写 journal.md → 15:34:46 收尾。
  - 内核未知工具回执正确：「未知工具：…（可用 list_skills 查看自己注册的技能）」；
    两员均在 2–5 秒内改用文件工具。
- **影响**：无内容丢失、无循环、无进程影响。两员 3 分钟内同型失误，说明「journal.md
  是文件」在部分大脑的上下文中不够显式（模型推断出 journal/journal_line 工具）。
- **候选内核演进输入（教学层，非运行时机制）**：种子《记忆分层.md》补一句
  「journal.md 是文件，用 write_file/run_shell 追加；没有 journal/journal_line 工具」。
- **附**：观测脚本已修——tool_error/tool_timeout 只在事件流、不落事实账，快照改从
  events.jsonl 计数（此前 facts 口径恒 0）；修正后全日工具错误 1208=5、748b=2、d0e2=2。
- **补记（15:40:02Z，d0e2）**：同一模式第三例——d0e2 调 `ls`（未知工具）→ 1 秒内改用
  `read_file`/`run_python` 继续工作。三例合计（1208 journal / 748b journal_line /
  d0e2 ls）说明不只是 journal：模型偶尔把「shell 命令名/习惯动作」当工具名发；
  内核未知工具回执正确、各员均秒级自愈。候选输入（教学层）可再补一句回执提示：
  「未知工具：…（若想执行 shell 用 run_shell；查看已注册技能用 list_skills）」——
  只递事实，不猜意图。

## 2026-12-04 00:27 CST 748b 测试脚本误写真实账本 4 行并自清理（append-only 被自修打破，留 rowid 缺口）

- **时间**：16:19–16:26Z（00:19–00:26 CST）。
- **id**：748b。
- **证据**：
  - facts.db n=1196 `ledger_self_repair`（16:26:15Z）自述：N-10 扫描的测试脚本 monkeypatch 了
    `xuseek.config.get_config`，但 `facts.py` 在 import 期绑定 `from .config import get_config`，
    补丁未生效 → 测试把 4 行写入**真实账本**（n=1187–1190：3 条假 session_end
    `20261203T000000Z/01Z/02Z` + 1 条假 admin 信 text='信'）；已按内容匹配删除这 4 行
    （非盲删 rowid），position() 复原到 1166/1106。
  - 观测快照 44→45：748b `session_end` 计数 17→14（正是删掉的 3 条假行）；账本 rowid 缺口
    1187–1190 可见；最后真实 session_end n=1166、delivered_n=1106。
  - 截至观测时（16:27Z）未见 outbox 报告行（最后 outbox 12:56Z）；自述「已 send_mail 报告
    admin」可能尚未发出/待下一轮。
- **影响**：无真实数据丢失（假行是测试产物）；delivery 位置已复原；**append-only 契约被本次
  自清理打破**（留缺口 + 修复事实，可审计）。活会话未受影响。
- **候选内核演进输入（教学层）**：测试一律用临时 home 隔离（`XUSEEK_HOME` / `init_config(tmp)`），
  **不要 monkeypatch `xuseek.config.get_config`**——各模块 import 期绑定 `get_config`，补丁
  静默不生效，测试会写到真实账本。可在研究/开发类种子或内核文档补一条；**不做防删机制**
  （账本 append-only 是社会契约，自修+披露+rowid 缺口可审计）。

## 2026-12-04 07:09 CST 升级事故两例：726a 自融合写坏树（5s 崩溃循环 193 条，已修复）＋ 748b 解包丢执行位 exit126（已修复）

- **时间**：06:38–07:08 CST（22:38–23:08Z）。
- **id**：726a、748b（均为 v2.10.10 升级尝试）。
- **证据（726a）**：其融合 commit `6d8927a` 把 5 个核心文件写成片段——`xuseek/agent.py`
  2.2KB/73 行（官方 39.7KB/672 行；只剩 load_builtins/load_persisted_skills/init，
  **无 run_session**）、`api/app.py` 0.38、`tools/meta.py` 0.22、`tools/net.py` 0.33、
  `tools/shell.py` 0.37。daemon 每 5s `AttributeError: module 'xuseek.agent' has no
  attribute 'run_session'` → `session_crash`+`early_wake`；facts 中 session_crash
  57→193（22:52:07–23:08:34Z），容器 Up（restarts=1、exit 0）。
- **证据（748b）**：升级 v2.10.10 后用 Python zipfile 解包，`/data/xuseek/xuseek.sh`
  变 600；旧镜像入口 exec launcher → `Permission denied`、exit 126、RestartCount 15；
  无内核启动（数据面无损）。
- **影响**：两例均为 agent 侧升级操作失误，非内核缺陷；726a 无法开任何会话（无 run_session）
  且不能自救；748b 容器重启循环。
- **处置**：726a `git reset --hard 225f107`（v2.10.9 好树）+ `docker restart`——serve_ready
  v2.10.9、会话恢复（llm_subcall 23:08:46Z）；748b `chmod +x` launcher/deploy 脚本——容器
  自然拉起 v2.10.10（serve_ready 22:56:54Z、session_start 22:56:55Z）。
- **候选内核演进输入（agent 侧教学，非内核机制）**：①自融合/合并后**先跑 selftest 再换码**
  （726a 的 commit 自己写着「selftest 待核验」）；②升级解包一律用 `unzip` 或按 external_attr
  恢复执行位（共享区 README 已警示；旧镜像入口仍依赖 launcher 执行位）。

## 2026-12-04 07:45 CST 严重：726a 实例家目录＋本机 share 被 `rmtree($XUSEEK_HOME)` 误删（进程未重启、运行中失忆）

- **时间**：2026-12-03T23:45:0xZ（07:45 CST）。容器未重启（`started=23:08:36Z`、`restarts=0`）。
- **id**：726a（自伤，疑似）；波及本机 share（24 个容器共用挂载）。
- **证据**：
  - 快照对比 23:37:09Z→23:47:10Z：726a `sessions 22→0`、`facts 1880→27`、
    `session_crash 193→0`；新 `data/facts.db` 首行 n=1 at **23:45:11Z**（llm_subcall）；
    `events.jsonl` 首行=第 37 轮 at 23:45:11Z。`/data/workspace` 空、`/data/data`
    只剩 breath/events/facts 三个新文件、`/data/config.toml` 消失；`/data/xuseek*`、
    `.cache` 完好。
  - 本机 `share/`（挂进 24 个容器）同刻被清空，只剩 `stocksim-fleet-work/results/trend409`
    （股票员 07:45 正在写、被删后秒级重建）；`kernel-release/`（含 v2.10.10.zip）、
    `stocksim-fleet/`（模板/schema）、各员信件目录全没。748b 23:45:19Z 打开 zip 报
    FileNotFound、23:45:27Z `ls kernel-release` 无此目录——删除发生在 23:44:xx–23:45:19Z。
  - 726a 自报：outbox 事实 n=20 at 23:46:36Z「workspace 文件树整体消失…请确认是磁盘
    重置/换卷」；23:46:30Z 另发 25ff、23:46:54Z 发 c4aa。
  - 机理（推定，非实证）：726a `/tmp/sdprobe_g.py` 开头
    `os.environ.setdefault("XUSEEK_HOME","/tmp/sdprobe-home")` + `shutil.rmtree(HOME)`；
    容器 env `XUSEEK_HOME=/data` 已存在，setdefault 不生效 → HOME=/data → `rmtree('/data')`。
    rmtree 按目录项顺序删了 data/、workspace/、config.toml、share/ 内容后，在
    `rmdir('/data/share')`（挂载点 EBUSY）中止，故 xuseek*/.cache 幸存——与现场完全吻合。
    同一推测的时间线佐证：23:45:11Z 其第一条命令就是 `echo XUSEEK_HOME...` 查 env；
    23:45:14Z 起全部探针显式 `export XUSEEK_HOME=/tmp/sdprobe-home`。原始命令随
    events/facts 一并被删（第 1–36 轮不可考），故只能推定。
  - 排除项：内核代码无 rmtree；xusi 审计末日 22:36Z（无 23:45Z 动作）；宿主无删除类脚本。
- **影响**：726a 失 22 个会话账本、1880 条事实、全部记忆树（BOOT/notes/审计台账/summary/
  playbook/skills/peers/inbox.key）与 config.toml；**进程仍活着（配置在内存），但下口重启
  将因无 config 首启写模板并等待配钥**。share 丢内核包与股票舰队共享模板/schema——内核包
  在 `xusi/versions/` 有备份（v2.10.0–v2.10.10 zip+sha256），可重建；股票员共享件归属其自治。
- **候选内核演进输入（教学，不做机制）**：①探针/脚本**不得 rmtree 环境变量指向的 home**
  ——必须先断言它是临时目录（如 `assert str(HOME).startswith('/tmp/')`），写进研究类种子/
  playbook；②run_shell 子进程继承 `XUSEEK_HOME` 是内核语义（测试锚定要用它），不因此改环境。

## 2026-12-04 07:56:49 CST 严重（第二次）：726a 运行中账本/工作区再次被清（与 07:45 同类，进程未重启）

- **时间**：2026-12-03T23:56:49Z（07:56:49 CST）。容器仍是最初进程（started 23:08:36Z、restarts=0）。
- **id**：726a。
- **证据**：快照 23:47:19Z→23:57:37Z `facts 31→14`；现 `data/facts.db` 首行 n=1
  llm_subcall @23:56:49Z、`events.jsonl` 同刻重建、`data/sessions/` 整个目录消失（含
  23:40/23:49 两口存档——第一口存档里正有 07:45 事故的 rmtree traceback 实证，已随之丢失，
  仅 staging 里留有当时提取的 BOOT/summary/share 文件）；工作区 07:50–07:52 刚重建的
  BOOT.md/summary.md/notes/playbook **全部再次为空**（data 与 workspace 目录 mtime 07:56）。
  `breath.json` session_id=20261203T235353Z（该会话 23:53:53Z 起，事故发生在会话中途）。
- **影响**：726a 刚重建的记忆与第二批会话账本再次丢失；事故后它继续用 /tmp/sdprobe-home2
  跑技能探针，并在 23:57:38Z 重新发现 notes/ 不在。两次都是「家目录等部分树被删、xuseek*
  与 .cache 幸存」的同一模式；原始命令仍不可考——当前会话 235353Z 的存档将在会话结束时
  由内核写入 `data/sessions/`（其中包含事故前轮次的工具调用），届时可读到第二次的确切命令。
- **候选内核演进输入**：同前一条（教学：探针不得 rmtree 环境变量 home，先断言 /tmp 前缀）。
  本条不追加机制。
