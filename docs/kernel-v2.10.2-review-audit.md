# 对《内核 v2.10.2 修改建议（评审）》的审核

- 被审文档：`/home/oppry/work/xusi/docs/kernel-v2.10.2-review-recommendation.md`（未跟踪，2026-12-03 17:43 生成）
- 审核基线：当前内核仓 `262a2f0`、当前 xusi 仓 `92fe1ca`
- 结论：**整体质量较高、大多数意见成立；但第 1 条对当前 xusi 已过时，第 2 条是部署选择而非内核缺陷，且漏掉了现地观察中的 K-2/R-02/K-3 三条。**

## 逐条结论

| # | 评审意见 | 审核 | 依据 |
|---|---|---|---|
| 1 | xusi docker 拉起仍要求 `docker-entrypoint.sh`，是阻断 | **已过时/不成立（当前仓）** | 当前 `xusi/dockerctl.py` 检查的是 `xuseek.sh`；`agentops.py` 按版本选 `xuseek.sh`/旧 `docker-entrypoint.sh`；v2.10.1 配套 `92fe1ca` 已改。不要照此 diff 再删一遍，否则会破坏版本门 |
| 2 | 容器部署没有「活着却不动」兜底，建议 `deploy/healthcheck/breath-watchdog.sh` | **问题成立；方案合理但属可选部署件** | 内核确实只剩 compose restart；脚本放 `deploy/`、由宿主 cron/systemd timer 跑，符合「OS 管进程」；需明确只判会话期（无 breath 不动作）与阈值 > 最慢脑 read+600。不建议因此把看门狗恢复进内核 |
| 3 | systemd 模板 `Restart=on-failure` 不拉起 0 退出；StartLimit 放错段 | **成立** | `deploy/systemd/xuseek-serve.service:14`、`:17`；e2e S10 断言自重启 rc=0；应改 `Restart=always`，StartLimitIntervalSec/Burst 移到 `[Unit]`。xusi 的 systemdctl 已是 `Restart=always` |
| 4 | `clear_tool_result` 清后不作废旧墙口径 | **成立（高）** | `agent.py` clear 分支不重置 `last_context_tokens` / `brain.last_input_tokens`；下一轮顶部仍按清理前计数判墙，清了白清。应采纳 |
| 5 | 收信口起不来零输出；环回自条目仍绑 0.0.0.0 | **成立（高）** | `cli.py:189-221` 无号/无自条目静默返回 0；`build_server("0.0.0.0")` 恒通配。诊断+按声明地址 bind 合理；这也解释了新五员中 1208/d0e2/726a 一直无收信口且无提示 |
| 6 | 种子教容器里写 systemd/compose sidecar | **成立（文档）** | `常驻服务.md`/`对等协作.md`/`计划任务.md`/`微信聊天渠道.md` 对容器读者不可执行；容器内可执行路径是 detach + coldstart 清单，持久服务由部署写 compose sidecar。建议改写，不必新增内核机制 |
| 7 | 发信种子仍教不存在的 `last_error` | **成立（低）** | 代码不写该字段；`xuseek/seeds/发信.md:49,87` 仍教。应改教 `sent.jsonl` 的 status / `key_refresh` |
| 8 | in-process 收信口没有 e2e | **成立（中）** | `tests/run_e2e.py` S14 测独立 `xuseek inbox`；S16 无自条目所以没走 in-process 起口。S16d 建议合理 |
| 9 | 文档/注释 stale（README/Dockerfile/container/architecture/root-mission/config/daemon/e2e） | **大部分成立** | 逐点抽查：README:10「python 环境全在里面」、Dockerfile:5 selftest 命令、Dockerfile:33-38 uv/venv 注释、container.md「--no-console 不绑端口」、architecture「入口 shim」、root-mission Type=simple、config「眼睛」、daemon「眼睛变迁」均仍在；可低风险修 |

## 评审漏掉/判断偏窄的

- **K-2（d0e2）**：`usage_context` 读 `llm_subcall` 无 `pool` 过滤；评审 §二说「子调用边角没有实证问题，不改」不成立——主循环工具执行后的 `llm_call` 子调用行会顶掉主循环行，修法约 5 行。
- **R-02（c4aa）**：`usage.py::compose` 与 `usage_context` 两份账单派生实现，脏数据下读数矛盾；评审未提，应单点收敛到 `usage.compose`。
- **K-3（726a）**：脑写技能可静默顶替核心工具名（run_shell 等）且跨重启存活；评审未覆盖，属宪法级设计取舍。
- **K-4/K-5（726a）**：webui boot_file chars/bytes 漂移；inbox 去重只看最近 300 行——低优先但成立。
- **K-01（748b）**：rewrite_context 静默丢信；评审未提，**最高优先级**，详见 `kernel-v2.10.2-observations.md`。

## 验证声明

- 评审称补丁后 selftest 748/0、e2e 399s；当前基线 737，新增 11 项与 748 吻合，数量合理。
- 补丁路径 `/home/htao/work/xusi/workspace/review-v2.10.2-20261203/` 在当前机不可见，**未能独立复跑该补丁**；建议只按逐条 diff 采纳，不直接信任整包。
- 第 1 条尤其不能照单全收：当前 xusi 已有正确版本门，评审依据的是旧 xusi 副本。

## 建议采纳顺序

1. **先修 K-01 / K-1（本次现地最高价值）**；K-01 属“静默丢信”，K-1 属容量闸残余。
2. **采纳评审 #3/#4/#5/#7/#8**（低风险、直接可验证）。
3. **#9 文档批量修**；#6 种子改写。
4. **#2 作为可选部署件**（不进内核运行时）；**#1 不采纳**（已过时）。
5. **K-2/R-02/K-3/K-4/K-5** 并入下一轮内核小修队列。
