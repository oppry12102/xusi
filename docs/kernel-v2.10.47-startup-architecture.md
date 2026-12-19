# 内核 v2.10.47 启动架构建议：进程启动一律 boot，机器报事实、LLM 管恢复

> 2026-12-19 · 针对 `99053cf`（v2.10.47）启动流程的架构专项建议（与同日 `kernel-v2.10.47-review-recommendation.md`
> 的 10 条缺陷修复互补，见 §六的叠加关系）。
> 结论：本批「Plan B 指针输入 + 扁平 continuation + 启动不写世界文件」的方向是对的，但启动时保留了
> 一个**跨重启恢复 pending continuation 的状态机**——它替 LLM 做了「重启后该等还是该醒」的决定，
> 既造成部署/强杀盲区，又多出一层同进程绕账本读回结果的复杂度。
> 建议改成：**进程启动一律先 boot 一口；机器只在首口给一行 `boot_note` 机器事实（pid/版本/上一口结局）；
> 运行期直接消费 `run_session` 返回的 `continuation`，异常终局的事件基线用现成的 `delivery.max_n()`**。
> 补丁：`/home/htao/work/xusi/workspace/review-99053cf-20261219/boot-arch/v2.10.47-boot-architecture.patch`
> （10 文件 +187/−88，`git apply -p1` 干净；**`agent.py` 零改动**；机器代码 `xuseek/*.py` 3 文件 **+33/−40，净减 7 行**）。
> 导出副本 selftest 667/667（基线 666）、负对照（只套测试）7 红 1 绿、e2e 106 项全过（386s，基线 105 项 385s）、与上一份补丁叠加后 selftest 687/687。
> 性质：建议；内核仓未改动，补丁在 `git archive` 导出的 `99053cf` 副本上套用验证。
> 判断依据：本质、简单、解耦、能让 LLM 做就让 LLM 做。

## 〇、总表

| # | 位置 | 问题 | 改法 | 实测证据 |
|---|---|---|---|---|
| 1 | `daemon_facts.py`、`daemon.py`、`continuation.py` | 跨重启恢复旧 `wake_at`：升级/改配置后重启容器，新进程接着睡旧闹钟（最长数小时不读新代码/新配置）；驻留实例重启也永不重读 `初心.md` | **进程启动一律先 boot 一口**，删 `initial_continuation()` 与 `from_last_result()` | 睡前 `wake_after_s=7200` 重启，0.4s 内出生 **0 次** |
| 2 | `daemon_facts.py`、`agent.py` | 机器查出了「上一口未收尾/强杀」，却只用于自己的调度，不告诉 LLM；强杀重启与正常定时醒的开场白逐字节相同 | 首口 `opening` 附一行 **`boot_note()`**：pid、版本、上一口会话号与「已收尾 stop_reason / 未收尾 / 首次启动」 | 强杀重启的 user 消息只有 `开始你的新一次呼吸。`，无 crash/boot 标识 |
| 3 | `daemon.py`（`agent.py` 不动） | 同进程同步调用 `run_session()`，却不用返回值，前后查两次 `max_n()` + 查 `last_of_type("session_end")` + 解析 ISO 时间戳把刚写的结果读回来 | 运行期直接用 `res = runner(...) or {}` 读 `continuation`；异常终局的事件基线取现成的 `self._signals.max_n()` | 删掉 `_before_n`/`_tail_n`/`_now_ts`/`from_iso`；`agent` 不背调度字段；旧信不热循环、新铃恰醒一口 |
| 4 | `docs/architecture.md`、`seeds/内核自升级.md`、`seeds/门铃.md` | 文档与种子仍写「重启按账本恢复 pending continuation / 驻留跨重启恢复」 | 改为「启动一律 boot，首口看 `boot:` 行；驻留由 LLM 看完后重申」 | 与代码同文 |

**看过、暂不改动**：`Daemon(on_exit=…)` 回调与 `cli` 的 `stop` Event（可用 `Daemon.wait()` 再省一层，但无缺陷，
不并入本补丁扩大 diff）；`InboxSource` 与 `InboxSupervisor` 线程同名 `xuseek-inbox`（改成两个名字即可，属排障便利，
非架构缺陷）；`stop.request` 1s 轮询与每轮 `reload_config()`（前者是 Windows 无控制台形态必需，后者支撑配置热载，均保留）。

## 一、现状链路：机器在启动时替 LLM 做了恢复决策

`99053cf` 的启动分两段：

1. **进程段**：`serve` → `_body_config`（验 `config.toml` + 可用脑）→ `_acquire_body_lock` → `ensure_dirs`
   （只建目录）→ `_serve_daemon_only`（清旧停机旗）→ `Daemon.start()`（拉起收信游标、收信口监督、大循环三个线程）。
2. **大循环启动决策**（`daemon_facts.initial_continuation()`，`daemon_facts.py:22-38`）：
   - 比较末条 `session_start` / `session_crash` / `session_end` 行号；
   - 有未收尾会话或最近崩溃 → 返回 `None`（立即开一口）；
   - 否则取末条 `session_end.continuation`，若是 `action="run"` → **恢复等待**（睡到旧 `wake_at` 或匹配 `wake_on`）；
   - `exit`/`restart`/无 continuation → 返回 `None`（立即开一口）。
3. **大脑第一口实际看到的输入**（实测渲染 `99053cf`）：
   - system：身份 + 世界/种子源/`BOOT.md`/`summary.md`/初心路径指针 + 工具与通道纪律 + 版本 + 时间；
   - user（以上次被强杀、账本里有 `mail#3` 的老实例重启为例）：
     ```text
     events since 0 (1): mail#3

     开始你的新一次呼吸。

     本口会话号：20261219T150123Z-2556b4
     ```

## 二、问题 1：跨重启恢复旧定时器——过度设计，且部署/重启不安全

**实测（探针 `sec_boot_arch` ① 的原样对照）。** 写入一条正常收尾的 `session_end`
（`continuation = make("run", wake_after_s=7200)`），随后启动新 `Daemon`：**0.4s 内出生 0 次**——
新进程接着睡旧进程剩下的 2 小时。

**为什么要紧（按原则）。**
- **重启往往正是为了换码、换配置、换环境**。`git pull` 自升级、`config.toml` 调整后 `docker compose restart` /
  `systemctl restart`，管理员预期的是「新身体起来看一眼」；旧逻辑却让新身体接着睡旧闹钟，最长数小时不读新代码、
  不读新配置。种子《内核自升级》教的「新一口查 `serve_ready`」在这种情况下根本不会发生。
- **驻留实例重启后永不重读世界**。驻留（`wake_after_s=null`）实例被重启时直接恢复驻留等待——哪怕管理员刚改了
  `初心.md` 或 `BOOT.md` 再重启，它也不会醒来读。
- **进程启动本身就是一次唤醒（boot）**。新进程是否该接着睡，应该由醒着的 LLM 看完 `serve_ready`、`BOOT.md`、
  `summary.md` 和新事件后自己决定（一次轻量呼吸的成本），而不是由死进程留下的墙钟闹钟替它决定。

**改法。** `Daemon._loop` 起手 `cont = None`，**一律先 boot 一口**；删除 `daemon_facts.initial_continuation()`
（17 行）与 `continuation.from_last_result()`（5 行，全仓仅启动恢复与循环回读两处调用）。

**代价（明知）。** 驻留实例每次进程重启会多一口轻量会话（读 BOOT/summary + 重新 `end_session` 驻留，
约几百到一两千 token）；换来零启动恢复分支、重启/部署即刻生效。

## 三、问题 2：机器知道「上次没走完」，却不告诉 LLM——首口补一行 `boot_note`

**现状与实测。** `initial_continuation()` 明明已经查出 `session_start` 晚于 `session_end`（被强杀/崩溃），
却只拿它决定「要不要立即 boot」，**没把事实写给 LLM**。实测强杀后重启与正常睡 600s 醒来，user 消息都是
`开始你的新一次呼吸。`，LLM 无法区分「计划内醒来」与「我死在半路被拉起来了」，也就不会主动检查写了一半的文件、
发了半截的信、起了没收尸的工人。

**按原则看。** 「上次会话有没有收尾」是**机器账本里现成的物理事实**；而「怎么收拾现场」是**语义判断，归 LLM**。
机器该做的是把事实如实摆出来，而不是自己做完调度判断就把事实藏起来。

**改法**（`daemon_facts.py`，约 17 行替换原 17 行）：

```python
def boot_note() -> str:
    """开机第一口的一行机器事实：本进程 pid/版本 + 上一口会话结局。

    只读账本生命周期行，不读世界文件、不判新旧、不做恢复决策——
    新进程一律先 boot 一口，怎么恢复/再睡多久由 LLM 自决。"""
    end = last_result()
    start = facts.last_of_type("session_start")
    crash = facts.last_of_type("session_crash")

    def _n(row) -> int:
        return int(row.get("n") or 0) if isinstance(row, dict) else 0

    if not _n(start) and not _n(end):
        prev = "首次启动"
    elif max(_n(start), _n(crash)) > _n(end):
        who = (start.get("session_id") if _n(start) >= _n(crash)
               else crash.get("session_id")) or "（未建会话）"
        prev = f"上一口 {who} 未收尾（强杀/崩溃/重启）"
    else:
        prev = f"上一口 {end.get('session_id')} 已收尾（{end.get('stop_reason')}）"
    return f"boot: pid={os.getpid()} version={__version__}；{prev}。"
```

`Daemon._loop` 只在进程第一口把它拼进 `opening`：

```python
                if first:
                    res = runner(should_stop=self._stop.is_set,
                                 opening=self._state.boot_note()
                                 + "\n\n开始你的新一次呼吸。") or {}
                    first = False
                else:
                    res = runner(should_stop=self._stop.is_set) or {}
```

- 有未送达事件指针时，`user` 消息仍以 `events since …` 开头，`boot:` 行紧随其后（不破坏现有指针解析）；
- 无事件指针时，`user` 消息第一行即 `boot: pid=… version=…；…`；
- **边界红线（不重建 `opening()`）**：`boot_note()` 存在的唯一理由是补偿「跨进程失忆」——LLM 无法从当前对话分辨
  「正常睡醒」与「进程重启/被强杀拉起」，且上一口的收尾事实在上一个进程里；若只给「boot」二字让 LLM 自己查账，
  每次启动都要多烧一轮工具调用。因此它**只读三条生命周期账本行、只输出一行**，**不读** `BOOT.md`/`summary.md`
  正文、**不判** mtime 新旧、**不写**行动建议；`pid`/`version` 虽与 `serve_ready` 同源，但放进对话可让 LLM 零工具调用即见。

## 四、问题 3：同进程绕账本读回结果——直接消费返回值，基线用现成的 `signals.max_n()`

**现状。** `agent.run_session()` 同步返回 `result`（已含 `continuation`），`daemon._loop`（`daemon.py:176-199`）
却弃之不用，改为：会话前查 `_before_n = max_n()` → 会话后查 `_tail_n = max_n()` → 查 `last_result()` →
比行号 `_new` → `from_iso(_row["at"])` 算 `_now_ts` → `continuation.from_last_result(_row)`。

**按原则看。** `daemon` 与 `agent` 在同一线程同步调用，这不是进程边界，绕 SQLite 读回自己刚写完的 `session_end`
不是解耦，是仪式性开销。同时要注意反向边界：**也不能为了省这几行，让 `agent` 往返回字典里多塞一个调度专用的
`end_n` 字段**——那是把调度层的账本行号关注点泄漏进会话层。`daemon` 直接用已有的 `delivery.max_n()` 读口即可，
`agent.py` 保持原样。

**改法。** `daemon._loop` 删除 `_before_n` / `_tail_n` / `_new` / `_now_ts` / `from_iso` / `from_last_result`，直接：

```python
                cont = res.get("continuation")
                if cont is None:
                    cont = continuation.make(
                        "run", wake_after_s=continuation.DEFAULT_WAKE_AFTER_S,
                        wake_on=[{}])
                    cont_base = self._signals.max_n()
                action = cont.get("action", "run")
                if action == "restart":
                    self._self_restart(res.get("session_id"))
                    break
```

- `session_end` 仍由 `agent._persist_session` 照常落账（观测台状态推导、`delivery.position()` 读 `delivered_n` 均不变）；
- **热循环防护不丢**：无 continuation（`llm_error` / 空产出 / 崩溃 / 取消）时，事件基线取此刻账尾
  `self._signals.max_n()`——本口收尾之前的旧信不催（等 600s 默认节律），之后新来的 mail/bell 照常立即叫醒；
- **明知的微秒级窗口**：若一封新信恰好在 `session_end` 落账后、`max_n()` 读取前的微秒级间隙落账，它会被并入基线，
  不触发「提前几秒醒」，但**绝不丢信**——600s 默认节律到点时，`delivery.take(position())` 照常把它送进开场白。
  不为这个微秒级窗口让 `agent` 多背一个 `end_n` 字段；且 `max_n()` 对任何自定义 `runner`（哪怕不写 `session_end`）都成立；
- 启动时 `facts.db` 若异常，也已统一走 `_loop` 的 `try/except` 兜底，不再有 `initial_continuation()` 在 `try` 外
  静默杀死 daemon 线程而 `serve` 空挂的窗口。

## 五、验证记录

全部在 `git archive 99053cf` 的独立导出副本上进行（内核工作区未改动）。

| 项目 | `99053cf` 基线 | 套用本架构补丁后 |
|---|---|---|
| `git apply --check -p1` | — | 干净；套用树与验证树逐字节一致；无行尾空格 |
| 机器代码 `xuseek/*.py` | — | 3 文件 **+33/−40（净减 7 行）**；**`agent.py` 零改动** |
| `python -m xuseek selftest` | 666/666 | **667/667**（`sec_daemon` 内 4 条旧恢复检查换为 3 条 `boot_note` 检查；新增 `sec_boot_arch` 3 条真 `_loop` 行为检查） |
| 负对照（原样代码只套 `tests/`） | — | **7 红 1 绿**（1 绿为「`llm_error` 旧信不热循环」正向守卫，原样与新码均通过） |
| 睡前 `wake_after_s=7200` 重启 | 0.4s 内出生 **0 次**（续睡旧闹钟） | **立即 boot 1 次**，首口带 `boot: … 上一口 prev-long 已收尾（end_session）` |
| 强杀未收尾 / 无号崩溃行 | 开场白与正常醒相同 | `boot_note()` 如实报 `未收尾` / `（未建会话） 未收尾` |
| 运行期账本回读 | 每口前后 `max_n`×2 + `last_of_type` + `from_iso` | 首口 `boot_note` 之后**不读 `session_end`**（探针断言 `last_result` 调用 0 次；runner 只回 `continuation` 即可） |
| `llm_error` 退避 | 旧信不催、新信叫醒 | 旧信 0.2s 内仅 1 次调用（不热循环）；新铃恰醒第 2 口后睡稳 |
| `tests/run_e2e.py` | 105 项全过（385s） | **106 项全过（386s）**：S8 驻留重启、S16b 第二回启动已按「重启即 boot」补剧本并断言 `boot:` 行（S8 新增 1 项真进程检查），S10 自重启断言同步加强 |
| 与 `v2.10.47-review-recommendation.patch` 叠加 | — | selftest **687/687**；兼容矩阵 Linux **14/14**（见 §六） |

## 六、与 v2.10.47 评审建议补丁的叠加关系

两份补丁在同日 `99053cf` 基线上各自独立验证。若两份都采纳：
- **无冲突文件**：`agent.py`、`continuation.py`、`seeds/内核自升级.md`、`seeds/门铃.md`、`tests/run_e2e.py` 均可干净叠加。
- **三方合并有 6 处相邻行冲突**（`docs/architecture.md`、`xuseek/daemon.py`、`xuseek/daemon_facts.py`、
  `tests/selftest.py`、`tests/sections/agent_loop.py`、`tests/sections/regressions.py`），均为「两份补丁改了同一段的相邻行」，
  无语义冲突：`daemon.py` 取本补丁的 `first = True` 并保留上一份的 `_last_loop_err` 去重 stderr；两份测试注册表与新增 section 同时保留；
  文档与 `boot_note` 段取本补丁文本（已不含 `exit`）。
- **一处 1 行测试适配**：上一份 `sec_v21047_review` 里测「大循环持续异常去重」的 `_BadState47` 桩，抛错方法名需从
  `initial_continuation` 改为 `boot_note`（因为 `_loop` 不再调前者）。改后联合树 selftest **687/687**、兼容矩阵 **14/14**。

## 七、墟司（xusi）侧影响

- **零接口破坏**：`serve_ready`、`session_start`/`session_end`、`delivery.position()`、观察台 `/v1/status`
  的账本推导规则均未变；xusi 启动验收仍读最新 `serve_ready` 行即可。
- **重启语义变可预期**：xusi 或管理员对实例执行重启（升级内核/改配置）后，实例**下一拍就会出生一口**并落新的
  `session_end`，验收不用再担心「容器起来了但还在睡旧定时器」。
- **驻留实例升级**：重启后会多一口 boot 会话再自行驻留；管理面若向驻留实例投管理员信，不受任何影响。
- **成本提示**：频繁重启的实例每次重启多一口轻量会话；正常部署/升级频率下可忽略。

## 附：留档位置（htao 侧）

`/home/htao/work/xusi/workspace/review-99053cf-20261219/boot-arch/`：
- `v2.10.47-boot-architecture.patch`（本份补丁，sha256 `bf31d0291b84c4be387ba3665db41ab4fddf3b34c8208307565bf7fc3cdd2ab7`）
- `apply_boot_arch.py`（锚点套用脚本，每处断言原文恰好出现一次）
- `selftest.log`、`neg_control.log`、`compat_matrix.log`、`e2e.log`
