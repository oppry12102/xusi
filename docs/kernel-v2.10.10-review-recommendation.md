# 内核 v2.10.10 修改建议（来自评审再想）：停机预算还给 OS、探针活动源入账本、会话规则单一读口

> 2026-12-03 · 墟司（xusi）评审内核 v2.10.10 批次（`96b77be`，六个未发布提交）后，按四条
> 原则（本质、简单、解耦、能让 LLM 做就让 LLM 做）把修改建议再想了一遍。
> 上一份 `kernel-v2.10.9-review-recommendation.md` 的建议 1+2 已由 `2996340` 落地（逐项
> 核对无走样）；本批的会话状态入账本/breath 退役、发信本地编码归类、接口正本都方向正确。
> 这一份只处理本轮评审里四个可以做得更好的点，并补两处小洞。
> 补丁：`/home/htao/work/xusi/workspace/review-v2.10.10-20261203/v2.10.10-review-recommendation.patch`
> （13 文件 +170/−62，`git apply -p1` 干净）。导出副本 selftest 803/803、e2e 全过（见 §三）。
> 性质：建议；内核仓没动，补丁在 `git archive` 导出的 v2.10.10 副本上套用验证。

## 〇、四个更好的办法

| 问题 | 就事论事的修法 | 更好的办法 | 为什么更好 |
|---|---|---|---|
| 接口文档/模板说「把 OS 停止预算调到 ≥600/630 就能干净收尾」，但内核自己 10s 就退出了（实测） | 改文档：承认内核 10s 死线，删掉「调大预算」的承诺 | **删掉内核自己的 10s 死线**（`Daemon.stop` 对大循环线程 `join()`），停机等多久归 OS 的 `TimeoutStopSec`/`stop_grace_period` | 本质：停机预算只该有一份，归 OS；简单：删一个 timeout，不加旋钮；解耦：内核不需要知道预算，等它会话走完，OS 决定等不等 |
| 会话停摆探针把 `events.jsonl` 缺失当停滞（会误重启健康会话） | 缺失时改成「不判」 | **活动量改读事实账里本会话最新 `llm_subcall` 行**；`events.jsonl` 只是观察窗（可轮转/可丢），不参与判活 | 本质/解耦：账本是唯一事实源，探针不该依赖一个被文档标为「可丢」的窗口；简单：一条 SQL 替掉文件 stat |
| 会话推导规则在内核写了三份（api/workers/daemon_facts） | 文档写「内核与 xusi 两处，必须一致」 | **内核一个读口 `facts.current_session()`**，三处调用；xusi/宿主探针按接口正本各一份 | 简单/解耦：单一事实源；将来加新的收尾事实类型只改一处 |
| 旧内核 `breath.json` 迁移的 `unlink` 没包异常（删不掉会把守护带进错误循环） | 两处各包一个 try | **迁移整体 best-effort**：`_try_unlink` 响亮一次，删不掉不挡呼吸、下口再试 | 本质：迁移是便利不是先决；旧文件删不掉不该让守护不呼吸 |

另有小洞：接口文档 §7 两处「见 §4.10」（没有 §4.10，管理面投信在 §8）；新探针没有行为测试。

## 一、逐条

### 1. 停机预算还给 OS（删内核 10s 死线）

**现状（v2.10.10）。** `Daemon.stop()` 对大循环线程 `join(timeout=10)`，随后
notify/inbox 各 5s，主线程返回、进程退出。接口文档 §4.1、systemd 单元与 compose
模板却写「要每次干净收尾就把预算调到 ≥600/630s」。

**实测（基线）。** 长工具（`sleep 15`）中 SIGTERM：进程 **10.1s 后退出（rc 0）**，
`session_end` 未写；下一口报 `breath_residue`。**OS 预算 20/30 还是 600/630 都一样**——
进程自己 10s 内就走了，长工具是被进程退出带走的，不是被 OS SIGKILL。所以「调大预算」
是一句做不到的承诺。

**按原则看。** 停机时长是部署决策，接口文档把预算归给 OS；内核却私藏一个 10s 的更短
死线，两套预算打架。最本质的修法不是改文档去解释第二套预算，而是**把第二套删掉**：
内核只负责「等会话走到轮次边界」（长工具/长 read 由各自的 600s 上限兜底），等多久由
OS 的停止预算说话。

**改法。**

```diff
--- a/xuseek/daemon.py
+++ b/xuseek/daemon.py
@@
         facts.safe_append("daemon_stop", at_epoch=time.time())
         if self._thread:
-            self._thread.join(timeout=10)
+            # 不设内核自己的停机死线：等多久归 OS 的停止预算（systemd
+            # TimeoutStopSec / compose stop_grace_period）。会话线程会等到
+            # 轮次边界（长工具/长 read 最多 600s）；预算不够时 OS SIGKILL，
+            # 下口按 session_start 无收尾报 breath_residue（事实，可接受）。
+            self._thread.join()
```

接口文档 §4.1、systemd/compose 注释同步成真实口径：预算 ≥ 操作时长 = 干净收尾
（600s 工具 → ≥630s；模板的 20/30s = 快速停机，长工具被 OS SIGKILL，留残留事实）。

**验证（补丁后）。** 同一夹具：SIGTERM 后进程等到 15s 工具跑完才退（13.1s 后），
`session_end` 写入，rc 0，下一口 **0 条** `breath_residue`。补丁前是同夹具 10.1s、
无 `session_end`、残留 1 条。

**代价（明说）**：没有 OS 守护的裸跑，SIGTERM 落在长工具上会等到工具跑完（最多
600s）；操作者可以再 SIGKILL。这正是把预算交给 OS 的另一面；接口文档 §4.1 已写。

### 2. 会话停摆探针：活动量入账本，不读可丢的 events.jsonl

**现状。** `deploy/healthcheck/session-watchdog.py` 的门取账本会话行（对），活动量取
`data/events.jsonl` 的 mtime；文件不在时 `age = thr + 1` → **当停滞**（实测删掉
events.jsonl，探针输出「会话活动停滞 61s」、退出 1）。而接口文档 §5.2 自己说
`events.jsonl` 可轮转/截断/丢（只影响观察窗）。

**按原则看。** 探针要回答「会话在不在动」；事实账是唯一事实源，`events.jsonl` 是
观察窗（明说可丢）。让判活依赖一个可丢的窗口，正是把观察面当事实面。旧停滞守卫的
「可盲不可乱」也指向：看不到活动源时不动作。更好的办法不是给缺失加一个分支，而是
**换活动源**：本会话最新 `llm_subcall` 行（每次模型调用都落账；主/子调用都是大脑的
活动），`at` 即活动时刻；没有就退到 `session_start` 的 `at`。

**改法（节选）。**

```python
s_n, s_at, s_sid = _last(conn, "session_start")
e_n, _, _ = _last(conn, "session_end")
c_n, _, _ = _last(conn, "session_crash")
if not s_sid or s_n <= max(e_n, c_n):
    return 0                      # 睡眠/驻留：不判
act = conn.execute(
    "SELECT at FROM facts WHERE type='llm_subcall' AND n > ? "
    "ORDER BY n DESC LIMIT 1", (s_n,)).fetchone()
base_at = str(act[0]) if act else s_at
```

`events.jsonl` 不再参与判活；接口文档 §3.2/§5.2 同步。阈值公式不变：> 最慢脑 read
上限 + 工具封顶 600（长工具/长 read 期间没有 `llm_subcall` 是正常，阈值要盖住）。

**配套。** selftest 新增探针行为 5 项（无会话/活会话+新活动/活会话+活动很旧/带重启
命令/session_end 收口），负对照里「活会话+新活动 → 0」在基线（events 版）会红。

### 3. 会话规则单一读口 `facts.current_session()`

**现状。** 「末条 `session_start` 晚于 max(末条 `session_end`, 末条 `session_crash`)」
在 `api/app.py`、`workers.py`、`daemon_facts.py` 各写一份；接口文档 §9 还写「内核与
xusi 两处实现」。

**按原则看。** 同一事实一条推导，是单一事实源的老账（墙公式、路径、地址簿读口都是
这么收的）。三份代码将来加第三种收尾事实就会漂移。收成一个读口：

```python
def current_session() -> dict | None:
    """当前进行中的会话 = 末条 session_start 晚于 max(末条 session_end,
    末条 session_crash)。返回那条 session_start 行，否则 None。"""
    start = last_of_type("session_start") or {}
    if not str(start.get("session_id") or ""):
        return None
    end_n = int((last_of_type("session_end") or {}).get("n") or 0)
    crash_n = int((last_of_type("session_crash") or {}).get("n") or 0)
    return start if int(start.get("n") or 0) > max(end_n, crash_n) else None
```

`/v1/status`、`workers.owner`、开机残留交代三处调用；接口文档 §9 改为「内核一个读口；
xusi 与宿主探针各一份（跨仓/宿主无法共享代码）」。行为不变（既有 status/workers/
残留测试直接覆盖），无新增检查。

### 4. 旧 breath.json 迁移 best-effort

**现状。** `_consume_legacy_breath` 两处 `p.unlink(missing_ok=True)` 没有
`try/except OSError`（旧版 `consume_breath_residue` 是包了的）。删不掉（权限/不可变/
属主不对称）时异常会一路抛到 `_loop` → `_bail` → 5s 重试，**守护永远不开始呼吸**。

**改法。** 一个 `_try_unlink(p)`：`OSError` 时 stderr 响亮一次，不挡呼吸、下口再试。

### 5. 小洞

- 接口文档 §7 两处「见 §4.10」改为「见 §8」（文档没有 §4.10）。
- 新探针的行为测试（见 §一.2 配套）进 selftest，不再只检查文件存在。

## 二、看过、没动的

- **会话状态入账本/breath 退役**整体判断正确：`session_start` 每会话一行、残留按
  session_id 去重、旧文件迁移一次再删（除 unlink 要包好）、`session_crash` 带
  session_id——都自洽。把状态文件换成账本事实是这一批最大的减法。
- **发信本地编码错误归类**：一个 `isinstance` 分支 + schema 一句 ASCII 教学，机器报
  它知道的事实（本地未发请求），修法交给大脑；不设头值白名单闸。正确。
- **sd_notify 门控 / 技能满 10 拒绝**（上一批）：不回头。
- **接口正本与备份安全法**：§5.3 的 `.backup`/冷备连 wal/shm 写得对；§6 代际兼容表
  与新代码一致。
- **默认模板的快速停机**（20/30s）：保留；它现在是「OS 预算短 = 长工具被 SIGKILL +
  残留事实」的诚实取舍，不再是假承诺。
- **xusi 状态页**：按接口正本 §6/§8 读账本；本轮无 xusi 代码改动。

## 三、验证记录

全部在内核 v2.10.10（`96b77be`）用 `git archive` 导出的副本上做，内核仓没动。

| 项 | 结果 |
|---|---|
| 基线 | selftest 795/795；e2e 全过 399s |
| 补丁能不能套上 | `git apply -p1` 干净。13 文件，+170 / −62；套用后与验证树逐文件一致 |
| selftest（补丁后） | 803 项、失败 0（+8：停机无死线源检查/接口指针/迁移 unlink/探针 5 态；计数同步 803） |
| e2e（补丁后） | 全过，401 秒（S16c 的 SIGTERM 落在 6s 模拟延迟里，等它走完再退——新停机语义） |
| 负对照（只套测试） | 803 项中 5 红：停机源检查、§4.10 指针、迁移 unlink、探针「活会话+新活动 → 0」、文档计数（795≠803） |
| 停机夹具（补丁前） | 15s 工具中 SIGTERM → 10.1s 退出、rc 0、无 session_end；下口 breath_residue 1 条 |
| 停机夹具（补丁后） | 同一夹具 → 13.1s 退出（等到工具跑完）、rc 0、session_end 1 条；下口 breath_residue 0 条 |
| 探针缺活动源（补丁前） | 删 events.jsonl → 「会话活动停滞 61s」、exit 1 |
| 探针（补丁后） | 活动量取账本 `llm_subcall`；无 events 依赖；selftest 5 态全绿 |

## 四、墟司侧

- **本轮无 xusi 代码改动。** 会话规则在接口正本 §6；xusi 状态页按同一规则（账本
  `session_start` 晚于 max(end, crash)）读。
- 上一份的 xusi shim 前置与 ready 账本读口已在 xusi 侧落地，本轮不重复。

---

## 附：相关文件

补丁与夹具在 `workspace/review-v2.10.10-20261203/`：

- `v2.10.10-review-recommendation.patch`——13 文件 +170/−62，`git apply -p1`。
- `apply_edits.py`——在导出副本上逐条套用的脚本（原文各断言恰好一次）。
- `selftest-only.patch`——负对照用（只套测试）。
- `stop_budget_probe.py`——停机预算夹具（长工具中 SIGTERM；探针五态在 selftest 里）。

```bash
K=<内核导出目录>            # git -C <内核仓> archive 96b77be | tar -x -C <导出目录>
git -C <导出目录> init -q && git -C <导出目录> add -A && \
  git -C <导出目录> -c user.email=x@y -c user.name=x commit -qm base
git -C <导出目录> apply -p1 v2.10.10-review-recommendation.patch
<venv>/bin/python -m xuseek selftest        # 在导出目录里跑：803/803
<venv>/bin/python tests/run_e2e.py          # 约 6–7 分钟
```
