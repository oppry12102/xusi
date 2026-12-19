# 内核 v2.10.47（99053cf）修改建议：空产出当轮收口、事件匹配下推、删冗余 exit、配置退 78、故障留痕

> **配套架构建议**：启动流程的「跨重启恢复旧定时器 → 一律 boot + `boot_note`」见同日
> `kernel-v2.10.47-startup-architecture.md`（叠加关系见该文 §六）。

> 2026-12-19 · 评审内核 `926677f`→`99053cf`（v2.10.47，2 提交 c48b4e5 + 99053cf，43 文件 +1004/−1408：
> Plan B 指针输入、durable continuation、EventSource、删 `seed.py` 种子交还 LLM、启动门合并 `_body_config`）
> 后写的修改建议，并结清 v2.10.44–v2.10.46 几轮仍未落地的条目——全部在 `99053cf` 原样上重新实测过。
> 本批方向成立：只送事件指针、扁平 continuation、输入源统一生命周期、启动不往世界写文件，都是减法。
> 问题集中在四处：空产出失去收口会无限烧 token；新教的 `--type mail|bell` 读法在 shell 与 CLI 都行不通；
> `first_matching` 退化成无上限全表扫；`exit` 与 `restart` 完全同义。另有几处删过头的静默吞错与文档/下游旧契约。
> 补丁：`/home/htao/work/xusi/workspace/review-99053cf-20261219/v2.10.47-review-recommendation.patch`
> （30 文件 +488/−225，`git apply -p1` 干净；机器代码 `xuseek/*.py` 11 文件 +133/−67）。
> 导出副本 selftest 683/683（基线 666，+17 检查）、负对照（只套测试）14 红 3 绿、e2e 105 项全过（385s，与基线相同）、兼容矩阵 Linux 14/14。
> 性质：建议；内核仓未改动，补丁在 `git archive` 导出的 `99053cf` 副本上套用验证。
> 判断只依据四条原则：本质、简单、解耦、能让 LLM 做就让 LLM 做（复审时撤回了初稿里 4 处过度设计，见 §十一）。
> **舰队升级前先看 §十三：`c640`、`d7f5`、`ea9c` 三台 config 里的 `temperature = "default"` 会让升级后的 serve 起不来。**

## 〇、总表

| # | 位置 | 问题 | 一句话改法 | 来源 |
|---|---|---|---|---|
| 1 | `agent.py`、`config.py` | 空产出（无工具调用且无正文）不收口；默认不限轮数、未声明窗口时无墙，且每轮喂看门狗 | 复用 `llm.output_text`，3 行当轮按 `empty_output` 收口 | 本批回归（`e87cfde` 起） |
| 2 | `agent.py`、`seeds/门铃.md` | 系统提示教 `--type mail\|bell`：shell 里是管道（rc=127），加引号查 0 行，只查 mail 会漏夹在中间的 bell | 改为 `facts since N`，不带 `--type` | 本批新发现 |
| 3 | `delivery.py`、`facts.py` | `first_matching` 无 SQL `LIMIT`：每 5 秒把位置后全部 mail/bell 物化解析 | `since_any` 补 `where`（5 行），每条件下推 `LIMIT 1` 取最小 `n`（12 行） | 本批新发现 |
| 4 | `continuation.py`、`tools.py`、`daemon.py` | `exit` 与 `restart` 都退 0、重启后都立即 boot；在 `Restart=always` 下 `exit` 根本停不掉 | 删掉 `exit`，只留 `run`/`restart`（驻留用 `run + wake_after_s=null`） | 本批新发现 |
| 5 | `cli.py`、`config.py` | 配置写坏退 1 + 25–33 行 traceback，不点名脑；违反 78 契约且触发 systemd 无效重启 | 包一层 `[brains.X]` 上下文；启动门与其余命令接住退 78（共约 8 行，无软回退） | v2.10.46 #2 未落地 |
| 6 | `inbox_store.py`、`agent.py`、`daemon.py` | 游标落账失败静默卡死；会话逃逸异常、大循环异常（含开机恢复）零 stderr | `drain` 保留返回 offset 契约、同因一行 stderr；逃逸口各一行；开机恢复挪进 `try` | v2.10.46 #3 未落地（已按四原则瘦身） |
| 7 | `tools.py` | >4MiB 输出仍 `read_text()` 整读进内存再切片（50MiB 输出峰值 RSS 169MB） | 大文件只 `seek` 读头尾字节，`truncated` 报 `bytes`，保留 `[exit …]` 尾行 | v2.10.44 起未落地 |
| 8 | `peers.py` | `peers.json` 的 `peers` 为非空列表时 `mail_send.send` 抛 `AttributeError` | `peers.read` 加 2 行形状校验，统一回 `address_book_unreadable` | v2.10.45 起未落地 |
| 9 | `deploy/console/xuseek_console/app.py` | `GET /v1/sessions/{id}` 越级相对导入 100% 500；缺档抛 `FileNotFoundError` 也是 500 | 改 `from xuseek.agent import read_session`，接 `OSError/ValueError` 回 404 | v2.10.12 既有 |
| 10 | `tests/`、`README.md`、`docs/`、`deploy/`、种子 | e2e S12 断言恒真；`compat_matrix.py` 跑到一半崩；README/接口正本/部署文档仍写首启物化、`stop=true`、`sleep_seconds`、BOOT/初心注入 | S12 改断 `"continuation" not in`；`compat_matrix` 删重复工具段；文档与种子同文 | 本批 + 前轮遗留 |

**v2.10.46 建议的结清说明**：第 1/2/3/6/7/9/10 条并入本份；原第 4/5 条（`playbook_stale` 与开场白补事实行）
随本批删除 `seed.py` 与 `daemon_facts.opening()` 而**关闭**——不重建开场白叙事层，账本已有 `session_end` /
`inbox_start_failed` 等事实，读不读归大脑；原第 8 条（游标重扫落 `inbox_rescan` 事实）**撤回**（理由见 §十一）。

## 一、空产出当轮收口（`agent.py`）

**现状。** `e87cfde` 删了空产出断路器，`docs/llm-layer.md` 写「空产出交调用方处理」。主循环也是调用方，
但拿到没有 `function_call` 的 `msg` 后只追加一行 `[meter]` 就进入下一轮。`llm.py:54` 对上游
`output: []` 或仅 `reasoning` 项原样透传（MiniMax 类模型思考 token 撞 `max_output_tokens` 时正是这个形状），
而 `config.py:101` 注释仍写「撞了由空产出断路器收场」。

**实测（`99053cf` 原样）。** 假脑分别返回 `[]` 与 `[{"type":"reasoning"}]`，跑满 8 轮不自停（探针保险丝叫停）。
生产 `run_session` 默认 `max_rounds=0`（不限轮数）；`context_window` 未声明时上下文墙为 0（不设墙）；
循环每轮调 `notify.watchdog()`，systemd `WatchdogSec` 永远不会触发。

**为什么要紧（按原则）。** 空产出时大脑没有执行任何工具，**在会话内无从感知、无法自救**；机器每轮重发整个
上下文，烧的是真实 token。这不是替大脑判「要不要停」（纯文本回复仍照常继续，见下），而是对**零动作响应**
的物理收口，与 `llm_error` 同级。

**改法**（`xuseek/agent.py`，3 行，复用现成单点解析器）：

```python
            tool_calls = [i for i in msg if i.get("type") == "function_call"]
            if not tool_calls and not llm.output_text(msg).strip():
                stop_reason = "empty_output"     # 零动作响应（无工具调用且无正文）：当轮收口
                break
```

配套：`config.py:101` 注释改为「撞了由主循环按 empty_output 当轮收口」。

**实测（套用后）。** `[]` / 纯 `reasoning` 均第 1 轮 `stop_reason="empty_output"`；纯文本回复仍进入第 2 轮
（不破坏「结束只认 `end_session`」契约）；原样代码在负对照中该用例 5 轮不停（红）。

**代价。** 偶发空产出会提前结束本口，按默认节律 600s（或新事件）再醒，与 `llm_error` 同一条规则。

## 二、系统提示读账教学去掉 `--type mail|bell`（`agent.py`、`seeds/门铃.md`）

**现状。** `agent.py:46` 写：`正文用 python3 -m xuseek facts since N --type mail|bell 读`；`seeds/门铃.md:23`
写 `--type mail`。而 `cli.py` 的 `--type` 只做单值等值过滤（`facts.since` 的 `AND type = ?`）。

**实测（`99053cf` 原样）。**
- shell 照抄 `--type mail|bell`：被当成管道，rc=127（`bell: not found` + `BrokenPipeError`）；
- 加引号 `--type 'mail|bell'`：返回 `{"rows": [], "count": 0}`；
- 只查 `--type mail`：夹在两封 mail 中间的 `bell#n` 被跳过，而 `delivered_n` 已越过它，指针不再重送。

**改法。** 系统提示改为「正文用 `python3 -m xuseek facts since N` 读（不带 --type，mail/bell 按行号一次读全）」；
`seeds/门铃.md` 同步。指针本身已带 `type#n`，不带过滤最简单，也不会漏行。

## 三、`first_matching` 改为 SQL `LIMIT 1` 下推（`facts.py`、`delivery.py`）

**现状。** `delivery.py:70` 调 `facts.since_any(pos, list(CORE_TYPES))`（无 `limit`），在 `_wait_events`
里每 5 秒把位置之后的全部 mail/bell 读出并逐条 `json.loads`，再在 Python 里匹配 `wake_on`。

**实测（5 万条位置后 bell 积压）。**

| `wake_on` | `99053cf` 原样 | Python 分批 100 条（复审中试过，否决） | 本补丁（SQL `LIMIT 1` 下推） |
|---|---|---|---|
| `[{}]`（第一条即匹配） | 273.0ms | 慢（仍逐批开连接） | **1.37ms** |
| `[{"type":"mail","from":"admin"}]`（尾部命中/无匹配） | 321.1ms | **600.9ms**（500 次连接） | **1.23ms / 1.30ms** |
| `[{"n": 49999}]` | 全量扫 | 全量扫 | **1.26ms** |

**改法。** `facts.since_any` 增加与 `facts.since` 完全同形的 `where` 参数（`CASE WHEN json_valid(body)`
兜底，5 行）；`first_matching` 删掉全量循环，每个条件把非 `type`/`n` 字段下推 `where`、`LIMIT 1` 取首条
（带 `n` 时起点取 `max(pos, n-1)`），多条件取最小行号（12 行）：

```python
    best = None
    for cond in wake_on:
        if not isinstance(cond, dict):
            continue
        typ = cond.get("type")
        types = [typ] if typ in CORE_TYPES else list(CORE_TYPES)
        where = {k: v for k, v in cond.items() if k not in ("type", "n")}
        n = cond.get("n")
        start = max(pos, n - 1) if isinstance(n, int) and not isinstance(n, bool) else pos
        rows = facts.since_any(start, types, limit=1, where=where)
        if rows and all(rows[0].get(k) == v for k, v in cond.items()):
            if best is None or int(rows[0]["n"]) < int(best["n"]):
                best = rows[0]
    return best
```

**等价性验证。** 2000 组随机条件（含 `{}`、多条件 OR、`type`、`from`、自定义键、`n`、布尔 `n`、非 `CORE_TYPES`
类型）与原实现逐条对拍，命中行号 100% 一致；内存从 O(积压量) 降为 O(条件数)。

## 四、删掉冗余的 `action="exit"`（`continuation.py`、`tools.py`、`daemon.py`）

**现状与实测。** `continuation.normalize` 接受 `run/exit/restart`，但 `daemon._loop` 里 `restart` 与 `exit`
都置停止位并调 `on_exit()`（进程退 0）；`daemon_facts.initial_continuation()` 对两者都返回 `None`
（下次启动立即 boot 新一口）。唯一差别只是 `restart` 多落一行 `daemon_restart`。
在仓库自带的 `deploy/systemd/xuseek-serve.service`（`Restart=always`）与 `compose.example.yaml`
（`unless-stopped`）下，大脑调 `exit` 想退出，5 秒后会被 OS 拉起并立刻开新会话。

**按原则看。** 大脑的意图只有三种：继续呼吸（`run`）、驻留待唤（`run` + `wake_after_s=null` +
`wake_on=[{"type":"mail","from":"admin"}]`）、换掉身体（`restart`）。「永久停机」在 `Restart=always`
下本来就是部署者/OS 的决策，不是进程内动作能对抗的。为 `exit` 发明专属退出码或重启拦截，是在给冗余动作
加新机制（复审已撤回该乙案）。

**改法。** `normalize` 与 `end_session` 只认 `("run", "restart")`；schema `enum` 改为 `["run", "restart"]`，
描述注明驻留写法；删掉 `daemon.py` 不可达的 `if action == "exit":` 分支；`daemon_facts.py`、
`seeds/工具与环境.md`、`docs/architecture.md` 与 `tests/sections/agent_loop.py` 同步。

**代价。** 大脑若已习惯写 `action="exit"`，会当场收到工具报错 `action 必须是 run/restart`，下一轮换 `restart` 即可。

## 五、配置写坏：点名脑名 + 启动门退 78（`config.py`、`cli.py`）

**现状与实测（`99053cf` 原样，真子进程 `serve`）。** `[brains.b1]` 写 `temperature = "default"` 或 `timeout = "default"`：
rc=**1**、stderr **25 行 traceback**，末行 `ValueError: could not convert string to float: 'default'`，
不点名哪个脑；TOML 语法错同样 traceback。`docs/kernel-os-interface.md` §2 契约是 `78（EX_CONFIG）→ 不重启`，
`xuseek-serve.service` 的 `RestartPreventExitStatus=78` 因此拦不住，systemd 会白拉 5 次。

**改法（不恢复任何软回退/校验 helper，共约 8 行）。**
1. `config._load_brains` 在单个脑的构造外包一层 `try/except Exception`，抛
   `ValueError(f"[brains.{name}] 配置值非法：{type(e).__name__}: {e}") from None`——给出脑名与原值，不逐键写包装器。
2. `cli._body_config` 与 `main()` 里其余命令的 `init_config` 接住 `(ValueError, OSError)`（`TOMLDecodeError`
   与 `UnicodeDecodeError` 都是 `ValueError` 子类），打一行 stderr、返回 `EXIT_CONFIG`（78）。

**实测（套用后）。** 坏值与坏 TOML 均为 rc=78、stderr 一行（含 `[brains.bad]`），无 traceback。

## 六、故障留痕与开机恢复兜底（`inbox_store.py`、`agent.py`、`daemon.py`）

**现状与实测（`99053cf` 原样）。**
- `inbox_store.drain` 把 `record_row` 异常静默吞掉、返回行首 offset：外层 `_run_loop` 感知不到异常，
  游标持续卡死时 stderr 为空、无 `inbox_error` 事实。
- `agent.run_session` 外层接住逃逸 `BaseException` 后只 `safe_append("session_crash")`（写不进即吞），返回 `{}`，零 stderr。
- `daemon._loop` 外层异常只 `record_error`（同样 `safe_append`），零 stderr；且 `initial_continuation()`
  在 `while` 的 `try` **之外**——开机读账一抛错，daemon 线程直接死，而 `serve` 主线程还在空等停机信号，进程不死也不呼吸。

**改法（按四原则瘦身后的版本）。**
1. `inbox_store.py`：**保留 `drain` 返回已落账 offset 的契约**（`tests/sections/comm.py:519` 直接测这个返回值；
   且账本写不进时往同一个库写 `inbox_error` 也会失败）。只在 `except Exception as e:` 里按错误串去重打一行
   stderr（`_LAST_DRAIN_ERR`，4 行）。游标停行首、恢复续读语义不变。
2. `agent.py`：逃逸异常出口打一行 stderr（每次会话至多一次，无需去重状态）。
3. `daemon.py`：外层异常按错误串用局部变量 `_last_loop_err` 去重打一行 stderr（与既有 `_last_reload_err` 同构）；
   把 `initial_continuation()` 挪进循环的 `try`（`_need_init` 标志，3 行），开机读账失败改为落 `daemon_error`
   + 一行 stderr + 5s 重试，不再静默死线程。

**明确不改**：`inbox_server.py:67`（钥匙 `chmod` 失败）与 `:110`（坏票留痕写失败）的 `except OSError: pass`
**保持原样**——后者由未鉴权请求触发，写不进时逐请求打 stderr 等于送日志放大 DoS（见 §十一）。

## 七、`run_shell` 大输出只读头尾（`tools.py`）

**现状与实测。** 子进程输出重定向到 `data/toolout/*.log` 本是为了不进内存，但 `tools.py:181` 读回时
`out_path.read_text()` 整读再切片。实测 50MiB 输出、`max_output_chars=1000`：只回 1116 字符，子进程峰值 RSS 却达
**169MB**（容器无内存上限时压的是宿主）。

**改法。** 文件 ≤4MiB 走原逻辑（`truncated={"chars": …}` 不变，`max_output_chars=0` 与负数语义不变）；
>4MiB 时不整读：`limit<=0` 直接给截断标注 + `[exit …]` 尾行；`limit>0` 只读头 `limit//2` 与尾
`limit - limit//2` 字节，`decode("utf-8","replace")` 拼接截断标注与 `[exit …]` 尾行，`truncated={"bytes": fsize}`。

**实测（套用后）。** 同样 50MiB 输出，峰值 RSS 为 **15,520 KB（约 15MB，基线 169,052 KB）**，头尾与 `[exit 0, …]`
完整保留。

**边界。** 不加 toolout 总字节闸、不加 `RLIMIT_FSIZE`：写盘硬限额归 OS/部署（见 §十一）。

## 八、地址簿 `peers` 形状校验（`peers.py`）

**现状与实测。** `peers.read` 只校验顶层是 `dict`，不校验 `peers` 字段。`peers.json` 写成
`{"my_id":"abcd","peers":["root"]}` 时，`mail_send.send("root", "hi")` 在 `(book.get("peers") or {}).get(to)`
处抛 `AttributeError: 'list' object has no attribute 'get'`。

**改法（2 行）。** `peers.read` 在顶层校验后加：

```python
    if d.get("peers") is not None and not isinstance(d["peers"], dict):
        return None, f"地址簿 peers 应为 JSON 对象（{p}：收到 {type(d['peers']).__name__}）"
```

`identity` / `own_entry` / `mail_send._book` 全部经此读口，发信自动回 `address_book_unreadable` + `detail`，
大脑可自行修正文件。

## 九、观察台 `/v1/sessions/{id}` 500（`deploy/console/xuseek_console/app.py`）

**现状与实测（v2.10.12 起既有）。** `session_detail` 里写 `from ..agent import read_session`——
`deploy/console/` 不在 `xuseek` 包内，相对导入越级，`TestClient` 实测存在与不存在的会话都 500
（`ImportError: attempted relative import beyond top-level package`）。即便改对导入，`agent.read_session`
缺档抛 `FileNotFoundError`，原代码判 `if d is None:` 也接不住，仍会 500 而非 404。

**改法。** 改为 `from xuseek.agent import read_session`，用 `try/except (OSError, ValueError)` 包住调用，
抛 `HTTPException(404, …)` 并区分「账本有 `session_end` 行但存档丢了/坏了」与「账本也无此行，id 可能打错」。

**实测（套用后）。** 真路由 `TestClient`：存在的会话 200，不存在的会话 404。

## 十、测试、文档与种子同文

- **`tests/run_e2e.py`（S12）**：原断言 `_se12.get("requested_sleep_seconds") is None` 在字段删除后恒真，
  改为 `"continuation" not in _se12`（真正钉住「异常终局无 continuation → 默认节律」）。
- **`tests/compat_matrix.py`**：第 5 节（约 65 行）测的是 `tools.run_shell`/`run_python`（旧 `stdout`/`stderr`
  键 + 已删的 `run_python`），与 selftest 完全重复且从工具面收敛起就崩。整节删除（连同无人调用的 `kill_pid`），
  让脚本只测 `compat.py` 原语与自重启退场。Linux 由「第 16 项崩」变为 **14/14 通过**。
- **`tests/sections/regressions.py` + `tests/selftest.py`**：新增 `sec_v21047_review`（17 项检查，覆盖 §一–§九）。
- **README / 接口正本 / 部署文档**：`README.md`（1b 步补 `mkdir -p workspace/playbook`、第 2 步与多实例注释、
  `end_session(action="restart")`、形态段的 BOOT 快照/`stop=true`/`sleep_seconds`/原样送进对话/开场白中断事实/
  初心全文注入等旧说法、目录树去掉 `seed`）、`docs/kernel-os-interface.md`（首启只建目录不播种、收信口故障读
  `facts` 而非开场白、`workspace/inbox.key`、`session_start` 写者归 agent）、`docs/architecture.md`、
  `docs/root-mission.md`、`deploy/README.md`、`docs/container.md`、`DOCKER.md`、`compose.example.yaml`、
  `deploy/systemd/xuseek-serve.service` 注释、`deploy/console/API.md` 全部改到与代码一致。
- **种子**：`seeds/工具与环境.md` 去掉 `exit` 并写明驻留配方；`seeds/记忆分层.md` 把残留的 `sleep=0` 改为
  `wake_after_s=0`，并补一句「见到指针先读账再收尾，没读就 `end_session` 的正文不会再送」；`seeds/门铃.md` 去掉 `--type mail`。

## 十一、看过、不建议改的（含四原则复审撤回的初稿条目）

1. **`inbox_server` 两处 `pass` 不改回 stderr**（复审撤回）：坏票留痕由未鉴权外部请求触发，逐请求打 stderr 是日志放大面；
   `chmod` 失败在 30s 重试里只会刷屏。
2. **不给 `exit` 加专属退出码 / 重启拦截**（复审撤回）：直接删 `exit`，不引入新 OS 退出码契约。
3. **不加 `data/toolout/` 总量闸 / `RLIMIT_FSIZE`**（复审撤回）：内存/磁盘硬墙归 OS 与部署，内核只修自己整读文件的实现。
4. **配置不恢复 `_num`/`_timeout_val` 等校验 helper**：只包一层脑名上下文 + 78，不做软回退、不猜默认值。
5. **不重建 `daemon_facts.opening()` 叙事层**（结清 v2.10.46 #4/#5）：上口的结局、崩溃、收信口故障都已在
   `facts.db`（`session_end.stop_reason`、`session_crash`、`inbox_start_failed`），种子已教大脑用 `facts` 自读；
   机器再往开场白复制一遍是双写。
6. **不加 `inbox_rescan` 事实类型**（撤回 v2.10.46 #8）：rename 换代/截断归零重扫的语义已在 `inbox_store.drain`
   文档串写明；舰队 22 台无一做 inbox 归档轮换，不为假想流程新增事实类型。
7. **`run_shell` 的 `timeout: true` 按 1.0s 处理，不单独加拒 bool**：工具结果 1 秒超时明确回到对话，大脑当场可见、
   下一轮即可改正（与空产出、整读爆内存这类「大脑无从感知」的机器内部故障不同）。
8. **Plan B「模型回过话 = 送到」保持不动**：指针模式下，大脑看到 `mail#n` 却没读账就收尾，正文不会再送。
   这与「机器只记送到哪、不替大脑记办没办」一致；用种子教学（先读账再收尾）解决，不加已读回执状态。
9. **`_wait_continuation` 的 `scheduled_s` 在重启恢复后按剩余秒数记**：仅影响 `early_wake` 遥测口径，不影响唤醒正确性，不动。

## 十二、验证记录

全部验证在 `git archive 99053cf` 的独立导出副本上进行（内核工作区未改动；e2e 在单独副本上跑，跑时未改任何文件）。

| 项目 | `99053cf` 基线 | 套用补丁后 |
|---|---|---|
| `git apply --check -p1` | — | 干净；套用树与验证树逐字节一致 |
| `python -m xuseek selftest` | 666/666 | **683/683**（+17 检查） |
| 负对照（原样代码只套 `tests/`） | — | **14 红 3 绿**（3 绿为纯文本不结束、按 `n` 命中、多条件取最小 `n` 三条正向契约守卫） |
| `tests/run_e2e.py` | 105 项全过（385s） | **105 项全过（385s，含修正后的 S12）** |
| `tests/compat_matrix.py`（Linux，`--shell /bin/sh`） | 第 16 项 `AttributeError: run_python` 崩 | **14/14 通过** |
| 空产出 `[]` / 纯 `reasoning` | 8 轮不停（不限轮数） | 第 1 轮 `empty_output` 收口；纯文本仍继续 |
| 系统提示 `--type mail\|bell` | shell rc=127；加引号 0 行 | 改为 `facts since N` |
| `first_matching`（5 万行积压） | 273–321ms/次，全量物化 | **1.2–1.4ms/次**，2000 组随机对拍 100% 一致 |
| 配置写坏（坏值 / 坏 TOML） | rc=1，25–33 行 traceback | rc=78，一行 stderr 点名 `[brains.X]` |
| `drain` 落账持续失败 | 0 行 stderr，游标静默卡死 | 同因 1 行 stderr，游标停行首，恢复续读不丢信 |
| 50MiB `run_shell` 输出（保留 1000 字符） | 峰值 RSS **169,052 KB** | 峰值 RSS **15,520 KB**，`truncated` 报 `bytes` |
| 观察台 `GET /v1/sessions/{id}` | 200/404 均 500 | 存在 200，缺档 404 |

## 十三、墟司（xusi）侧与舰队升级注意

1. **先改 3 台实例的 `config.toml` 再升级**（只读核实于 2026-12-19，三台现跑 `2.10.41`）：
   - `xusi-a-agent-c640`：`brains."kimi/k3.1-pro".temperature = "default"`
   - `xusi-a-agent-d7f5`：`brains."volcengine/glm-5.4".temperature = "default"`
   - `xusi-a-agent-ea9c`：`brains."volcengine/deepseek-v4.1-flash".temperature` 与 `brains."volcengine/qwen3.8-flash".temperature = "default"`

   自 `8bac87c`（2.10.46）起 `"default"` 不再被容忍（应写 `""` 表示不带该参数，或写数字）。不改就升 2.10.46+，
   `serve` 会起不来；本补丁第 5 条至少能让它退 78 并点名是哪个脑。
2. **xusi 状态推导改读 `continuation`**（xusi 仓配套，不在本内核补丁内）：
   `/home/htao/work/xusi/xusi/agentops.py:1310-1354` 的 `_wake_at` / `_daemon_block` 仍读
   `session_end.stop_requested` 与 `requested_sleep_seconds`。实例升 2.10.47 后，驻留与定时唤醒都会被 xusi
   误显示成「sleeping，600s 后醒」。建议按字段是否存在分流（舰队尚有 17 台在 2.10.38–2.10.42）：
   - 有 `continuation`：`action=="run" and wake_at is None` → `parked`；否则 `next_wake_at = continuation.wake_at`；
   - 无 `continuation`：有 `stop_requested` 按旧规则，否则 `at + 600s`。
3. **种子交还 LLM 后的存量实例**：本批起 `serve` 不再播种/覆盖 `workspace/playbook/`，系统提示给了
   `xuseek/seeds/` 路径指针。舰队 22 台的 playbook 与新种子均有差异（18 日晚新建的 5 台差 3 篇，其余 17 台
   11 篇全不同），且旧 playbook 仍教 `send_mail`/`http_get` 等已删工具。升级后如需让大脑对齐手册，可由管理面
   投一封管理员信提示「种子源在 `xuseek/seeds/`， playbook 归你自己 diff/更新」，不需要内核加机制。

## 附：留档位置（htao 侧）

`/home/htao/work/xusi/workspace/review-99053cf-20261219/`：
- `v2.10.47-review-recommendation.patch`（本份补丁，sha256 `cdbf9460570d04381f96c69aaef401843b08a4a9685dd8f0b9b0425cb392d856`）
- `apply_v21047.py`（锚点套用脚本，每处断言原文恰好出现一次）
- `probes/probe_v21047.py`、`probes/apply_rethink.py`（原样探针与四原则复审原型）
- `logs/`（`selftest_patched.log`、`neg_control_st.log`、`compat_matrix.log`、`e2e_baseline.log`、`e2e_patched.log`、`probe_v21047.log`）
