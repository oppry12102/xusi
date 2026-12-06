# 内核 v2.10.2 五员观察 · 问题输入清单

> 观察对象：内核研究·1..5（1208/d0e2/726a/748b/c4aa），v2.10.2。
> 详细证据/复现：`/home/oppry/work/xusi/var/kernel-v2.10.2-observations.md`。
> 原则：以下为待内核组/管理员裁的输入，不是已合并修复。

| id | 问题 | 来源 | 级别 | 证据 |
|---|---|---|---|---|
| K-01 | `rewrite_context` 把 system 外消息换成摘要，但 `delivered_n` 不回收 ⇒ 已送达但未办的信/铃/唤醒行被永久抹掉、无告警 | 748b 确定性复现 | 高 | 748b `notes/repro/rewrite-loses-signal.py`；`agent.py:361/515/577`、`delivery.py:61` |
| K-1 / R-01 | 容量闸用上一轮 `last_input_tokens` 判下一轮，本轮真载荷恒更大 ⇒ 仍发超墙请求；全池 400 走 `llm_error` 而非 `CapacityError` 墙协议 | d0e2 / c4aa 双员独立 | 高 | d0e2 `#d0e2-1`；c4aa `research/repro_capacity_gate.py` |
| R-02 | `usage.py::compose` 与 `tools/meta.py::usage_context` 两份账单派生实现，守卫不同；脏数据下同读数两个面矛盾 | c4aa 实测 | 中 | c4aa `research/repro_usage_two_impls.py`；8 组中 4 组不一致 |
| K-2 | `usage_context` 读 `llm_subcall` 无 `pool` 过滤，子调用行会顶掉主循环行 | d0e2 | 中低 | d0e2 首口报告 |
| K-3 | 脑写技能可静默顶替核心工具名（如 `run_shell`），跨重启存活；注册面只保护 `end_session/rewrite_context` | 726a 探针 A | 高（设计取舍） | `notes/probe_A_core_tool_shadow.py`；`tools/__init__.py` LOOP_CONTRACT |
| K-4 | 观察台 `boot_file`：webui 读 `chars`，API 只给 `bytes` ⇒ 显示 `undefined 字` | 726a 探针 B | 低 | `webui/index.html:112`、`api/app.py:165` |
| K-5 | inbox 去重只看最近 300 行 mail；无号信崩溃重扫重复落账 | 726a 探针 C | 低 | `notes/probe_BCE_misc.py`；既有 f001 A5 未落 |

## 观察项（非缺陷）
- 首口极长：五员首个会话 17+ 分钟、60–169 facts、上下文 67K–177K，暂未收口；继续观察是否自然收敛。
- 收信口/目录自登进度不一：c4aa 已登 8469、748b 自起 8660；1208/d0e2/726a 尚无自条目。
- 新原语可发现性：`usage_context`/`clear_tool_result` 默认非核心、系统提示不提；c4aa 106 轮后才发现并用 `clear_tool_result`（首次实操成功，2,228B 落盘）。候选：给一行“上下文自省/清理”指路，或把 `usage_context` 升核心面（静态税 vs 可发现性待裁）。
- 安全观察：1208 第 41 轮工具输出出现 `nd-…` 形态凭据前缀（值未记录）；按“凡进上下文=已外发”口径待属主评估轮换。

## 处置（v2.10.3，2026-12-03 北京）
- K-01 → 已修：`rewrite_context` 保留本口已送达信号原文（最近 20 条 / 32K 字符，更早留 facts 行号指针）；selftest 含多次 rewrite/预算断言。
- K-1 / R-01 → 已修：全池 HTTP 400 且上轮载荷 ≥ 最小声明墙 80% → `CapacityError`；其余 400 保持原错误（`capacity_classified` 事实）。
- R-02 / K-2 → 已修：`usage_context` 只取最近主循环行，账单派生统一走 `usage.compose`。
- K-3 → 已修（方案 A）：内置工具名冻结，技能不可覆盖/注销（存量影子技能启动时跳过并 stderr）。
- K-4 → 已修：webui 显示 `boot_file.bytes`。
- K-5 → 记录未动（评审列为低优先；本轮不改 inbox 去重窗口）。
- O-3 可发现性 → 系统提示加一行 `usage_context` / `clear_tool_result` 指针（非核心，先 load_tools）。
版本：内核 `843b771`，selftest 767 全绿、e2e 401s 全过（含 S16d 进程内收信口）。
