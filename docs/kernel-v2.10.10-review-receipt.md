# 内核 v2.10.10 建议的落地回执

> 2026-12-04 · 墟司（xusi）管理员回执，对应
> `docs/kernel-v2.10.10-review-recommendation.md`（评审基线 96b77be）。
> 性质：回执。四条主建议 + 两处小洞**全部采纳**，按条手工合并进正典仓的
> 未发布批次 v2.10.10（评审补丁基于 96b77be，本树已到 541744b+未知工具教学，
> 未直接 `git apply`）。

## 一、处置

| 建议 | 处置 | 落点 |
|---|---|---|
| 1. 删内核自己的 10s 停机死线 | **采纳** | `Daemon.stop()` 改 `self._thread.join()`（无超时）：停机预算单源归 OS（systemd `TimeoutStopSec` / compose `stop_grace_period`）；长工具/长 read 各自 600s 上限兜底。接口文档 §4.1、systemd 单元与 compose 注释同步为真实口径 |
| 2. 探针活动源入账本 | **采纳** | `session-watchdog.py` 活动量改读本会话最新 `llm_subcall` 行（退 `session_start.at`），删「events.jsonl 缺失=停滞」误判；`deploy/README` 同步 |
| 3. 会话规则单一读口 | **采纳** | 新增 `facts.current_session()`；`api/app.py`、`workers.owner`、`daemon_facts.consume_session_residue` 三处调用；接口文档 §9 写明「内核一个读口，xusi/宿主探针跨仓各一份」 |
| 4. 旧 breath.json 迁移 best-effort | **采纳** | `_try_unlink`：删不掉只响亮一次，不挡呼吸、下口再试 |
| 小洞：§4.10 指针 | **采纳** | 接口文档两处 → §8（管理面） |
| 小洞：探针无行为测试 | **采纳** | selftest 增探针 5 态（无会话/活会话+新活动/活会话+活动很旧/带重启命令/session_end 收口） |

另：本批同时含「未知工具回执教学」（tool_exec：工具名与工具面一致、shell 用
run_shell、写文件用 write_file、技能用 list_skills）——与评审无关，随批入仓。

## 二、基线漂移

- 评审基于 `96b77be`（selftest 795/795）；落点时正典仓已到 `541744b`（run_shell
  超时杀整组，796）并另有未知工具教学改动。
- 最终 selftest **805/805**（+8：停机无死线源检查、§4.10 指针、迁移 unlink、
  探针 5 态）；README/architecture 计数同步 805。
- 评审补丁（13 文件 +170/−62）未直接套用；按条手工合并，语义逐项对齐。

## 三、验证

| 项 | 结果 |
|---|---|
| selftest | **805/805 全绿** |
| e2e | **400s 全过**（最终树全量） |
| 停机夹具（评审提供） | 补丁前：15s 工具中 SIGTERM → 10.1s 退出、无 session_end、下口残留 1；补丁后：13.1s 退出（等工具跑完）、session_end 1、下口残留 0 |
| 探针 5 态 | selftest 内置（无会话 0 / 活+新活动 0 / 活+旧活动 1 / 带命令 exec / 收口 0） |
| 迁移删不掉 | selftest：monkeypatch unlink 抛 PermissionError → 交代照常、不抛、文件保留 |

## 四、保留与备注

- 评审 §二「看过、没动」的条目（会话入账本方向、发信编码归类、sd_notify 门控、
  接口正本/备份安全法、默认模板快速停机）维持不变。
- 接口正本 `docs/kernel-os-interface.md` 仍是规则正本；xusi 与宿主探针跨仓/跨宿主
  各一份实现（无法共享代码）。
- 未发布状态不变：v2.10.10 只在正典仓，未打包/未投放 share/未发告知信。
