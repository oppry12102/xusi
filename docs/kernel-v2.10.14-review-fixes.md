# 内核 v2.10.14 修改建议（来自评审）：注销名契约 + detach 进程组长 + 耳故障可见

> 2026-12-04 · 墟司（xusi）评审内核 v2.10.13/v2.10.14（`cb377e5` / `ceaccc7`，评审对象
> `ceaccc7`）后给出的修改建议。本轮把 2026-12-04 11:25 评审（v2.10.13/14）留下的
> 11 条发现逐条在 `ceaccc7` 上复测，按四条原则（本质、简单、解耦、能让 LLM 做就让 LLM 做）定去留：
> **8 条进补丁、1 条按「LLM 能感知且能快速修正」撤回、2 条（挂起时钟语义、PID 1 收尸）
> 只写文档**。撤回条目的复检见 §一.6 与 §二。
> 补丁：`/home/htao/work/xusi/workspace/review-v2.10.14-20261204/v2.10.14-review-fixes.patch`
> （11 文件 +267/−64，`git apply -p1` 干净）。导出副本 selftest 794/794、e2e 全过（见 §三）。
> 性质：建议；内核仓没动，补丁在 `git clone --shared` 导出的 v2.10.14 副本上套用验证。

## 〇、总表

| # | 位置 | 问题 | 一句话 |
|---|---|---|---|
| 1 | `xuseek/tools/skills.py:239` | `unregister_skill(name)` 不校验名字就拼进清单路径 | `"../../workspace/peers"` 能删地址簿、`"../sessions/<id>"` 能删会话存档；与注册同一个 `[A-Za-z0-9_-]+` 契约即可 |
| 2 | `xuseek/detach.py:30-44` | 返回的 pid 不是进程组长 | `setsid` 的组长是已退出的中间进程；孙进程 exec 前 `setpgid(0,0)`，种子教的 `kill -<pid>`/killpg 才杀得掉整组 |
| 3 | `xuseek/cli.py:320-352` | 耳故障事实全仓无读者 | 绑不上/线程崩后大脑照常呼吸、不知道信进不来；开场白加一行「收信口降级中」，恢复后自清（含上一个进程留下的开口） |
| 4 | `xuseek/cli.py:327-342` | `inbox_crash` 无去重；崩溃恢复不记 `inbox_recovered` | 文档承诺「一次故障期一行」；同因 30s 重试会刷事实，恢复也不记账。故障期去重 + 成功后补 recovered |
| 5 | `xuseek/tools/skills.py:68-131` | 旧 `skills.json` 读不出时装空表；迁移静默丢非法条目再删旧文件 | 机器把「读不出」说成「没有」、把「迁移不了」说成「迁移完了」；错误进 `list_skills.errors`，旧文件保留 |
| 6 | `xuseek/tools/shell.py:151` | detach 启动即失败不可见 | **撤回（见 §一.6）**：失败写进 output_file，回执已给路径与 pid；LLM 能自己查/重跑，机器不加提示 |
| 7 | `xuseek/daemon.py:320` | `_sleep_until` 未给墙钟时把单调值当墙钟 | 直调（selftest 多处）会写 50 年后的假 `freeze_gap`；没给 `wake_wall` 就不判冻结 |
| 8 | `xuseek/cli.py:200-205` | 所有 flock `OSError` 都报「已有身体在跑」 | NFS/ENOLCK 等锁不可用也被说成进程冲突；只有 `EAGAIN/EACCES` 是占用，其余如实报因 |
| 9 | 文档/注释 6 处 | `worker_*` 残留、docstring 括号不配对、事实总数旧口径、停滞看门狗旧说法、PID 1 收尸未写 | 见 §一.9，随补丁收齐 |
| 10 | `docs/kernel-os-interface.md` §4.6 | `CLOCK_MONOTONIC` 不含系统挂起时间 | 挂起多久就晚醒多久（`freeze_gap` 可见）；这是明知的取舍，写进接口文档，不改代码 |
| 11 | `docs/container.md` | PID 1 收尸归属未写 | 镜像入口已是 tini；绕过入口且 PID 1 不是 init 时 detach 尸体会积在身体里——写进容器手册 |

各条来源：1–11 来自 2026-12-04 11:25 的 v2.10.13/14 评审记录（夹具复现）；
9 是同一轮的文档对账。更早两轮的未落地项见附录。`code-review` 技能当轮报 9 条，与 1–5、7–9 重合，另提
`_load_all` 吞 `glob` OSError（已并入第 5 条）与 `kill(pid,0)` 僵尸误判（不成立/属测试
夹具，见 §二）。

**按「能让 LLM 做就让 LLM 做」复检（判据：LLM 能否感知 + 能否很快修正）：**

| 处置 | 条目 | 判据 |
|---|---|---|
| 进补丁 | 1、2、5、7、8 | 机器自己的事实/契约错了（假 freeze、pid 契约、路径越界、丢数据），或错误只到 stderr、LLM 感知不到；修的是「机器说真话、守自己的边界」，不是替 LLM 做判断 |
| 进补丁 | 3、4 | 耳故障对 LLM 不可感知（没有信号告诉它去查账）；机器只把已有事实放进开场白并在恢复时闭合，修不修、怎么修仍归 LLM |
| 进补丁 | 9 | 文档与代码同文（机器的话=事实） |
| 只写文档 | 10、11 | 挂起时钟与 PID 1 收尸是部署边界，写清取舍即可 |
| **撤回** | **6** | 命令立即失败写进 `output_file`（回执已给路径与 pid，门铃种子也教验尸）；LLM 能感知、能很快重跑——机器只保留既有回执，不加提示、不加监管 |

## 一、逐条

### 1. `unregister_skill` 路径穿越

**现状（v2.10.14）。** v2.10.14 把技能清单从单文件 `data/skills.json` 改成
`data/skills/<name>.json` 后，注销从「删字典键」变成了「按名字 unlink」：

```python
def unregister_skill(name: str) -> dict:
    try:
        _registry.unregister(name)
    except ValueError as e:
        return {"unregistered": False, "error": str(e)}
    try:
        _delete_meta(name)     # _meta_path = data_dir / "skills" / f"{name}.json"
```

`name` 只在注册面校验（`[A-Za-z0-9_-]+`），注销面没有。实测（v2.10.14 原样）：

```
unregister_skill("../../workspace/peers")              -> {'unregistered': True, ...}
unregister_skill("../sessions/20260101-000000")        -> {'unregistered': True, ...}
注销前: peers.json 存在 = True  会话存档存在 = True
注销后: peers.json 存在 = False 会话存档存在 = False
```

**为什么要紧。** 地址簿是互联身份/凭据的唯一事实源，会话存档是大脑唯一的全文历史；
一个「注销技能」的调用能删它们，且返回成功。旧实现只删 `skills.json` 里的键，天然没有
路径面——这是重构时丢的契约，不是设计取舍。名字是机器自己的参数契约，机器不该替调用者
解释 `..`。

**改法。** 与注册同一个名字校验，放在任何注册表/文件操作之前：

```diff
 def unregister_skill(name: str) -> dict:
+    name = (name or "").strip()
+    if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
+        return {"unregistered": False,
+                "error": "name 须为 ASCII 字母数字/_/-（与 register_skill 同一契约）"}
     try:
         _registry.unregister(name)
```

**配套。** selftest 1 项：写一个带标记的 `workspace/peers.json`，调
`unregister_skill("../../workspace/peers")`，断言拒绝且文件还在；正常注销仍照旧
（既有检查覆盖）。

### 2. detach 返回的 pid 不是进程组长

**现状（v2.10.14）。** `xuseek/detach.py` 双 fork：中间进程 `setsid()` 后成为新会话
组长（pgid=中间进程 pid），再 fork 出孙进程，中间进程退出。孙进程继承的是**中间进程**
的 pgid，但工具返回的是孙进程 pid。实测：

```
[A] detach 返回: {'ok': True, 'pid': 2988629}
PID     PPID   PGID    SID    COMMAND
2988629 1      2988628 2988628 /bin/sh -c …
2988631 2988629 2988628 2988628 sleep 300
kill -9 -<pid>: 失败 ProcessLookupError
kill -TERM <pid> 之后，子进程 ['2988631'] 仍活着
```

**为什么要紧。** 工具回执说「真实 pid」，种子/教学教 `kill -<pid>` 杀整组；pid 不是
组长时这两件事都不成立，而且失败方式是 `ProcessLookupError`/留下孙进程，大脑很难
从「杀成功了」的表面判断实际没杀干净。这是机器自己给的契约，不该让每个大脑自己
用 `ps` 去发现。

**改法。** 孙进程不是会话组长，可以在 exec 前自建进程组（pgid=自己的 pid）：

```diff
             if pid2 > 0:
                 os._exit(0)           # 中间进程退出：孙进程被 PID 1 收养
+            # setsid 的组长是中间进程（已退出）；孙进程继承它的 pgid。
+            # setpgid(0,0) 让返回的 pid 就是组长，kill -<pid>/killpg 杀整组。
+            os.setpgid(0, 0)
             os.write(w, str(os.getpid()).encode())
```

**验证。** 同一夹具：pgid == pid（2993279），`kill -9 -<pid>` 成功、无残留；单写者锁
仍不被孙进程继承（fd 只有 /dev/null + output_file）。

**配套。** selftest 1 项：返回 pid 的 `os.getpgid(pid) == pid`。回执 note 不动
（第 6 条撤回——命令失败在 output_file 可见，归 LLM 自己查）。

### 3. 收信口降级后大脑不知道

**现状（v2.10.13/14）。** v2.10.13 起收信口（耳）绑不上/线程崩不再处死身体，改为
降级继续 + 30s supervisor 重试，并写 `inbox_bind_failed`/`inbox_crash`/
`inbox_recovered` 事实。但全仓没有读者：开场白不报、种子不教、没有工具面提示。
收不到同伴信时身体照常呼吸，大脑能修（改 `peers.json` 自条目/换端口），但没人告诉它。

**为什么要紧。** 「机器报事实、大脑决策」的前提是事实能到大脑眼前；账本里有行、但
开场白不报，等于大脑要自己想到去扫一个它不知道坏了的子系统。耳故障不是进程死，
OS 也不会拉它；这是唯一需要大脑自己介入的降级态。

**改法（节选）。** 开场白加一段纯读状态行（故障行晚于最近恢复行才报，恢复后自清）：

```diff
+def _inbox_outage() -> str:
+    """收信口当前故障的一句话（无故障 = ""）：故障事实晚于最近一次恢复。"""
+    faults = []
+    for _t in ("inbox_bind_failed", "inbox_crash"):
+        _f = facts.last_of_type(_t)
+        if _f:
+            faults.append((_t, _f))
+    if not faults:
+        return ""
+    kind, last = max(faults, key=lambda x: int(x[1].get("n") or 0))
+    rec = facts.last_of_type("inbox_recovered")
+    if rec and int(rec.get("n") or 0) > int(last.get("n") or 0):
+        return ""
+    ...
+
 def opening() -> str:
     ...
+    outage = _inbox_outage()
+    if outage:
+        s += (f"\n\n收信口降级中（{outage}）——经收信口的同伴来信这段时间进不来；"
+              "supervisor 每 30s 重试，端口/地址可用后自愈（恢复记 inbox_recovered）。")
```

**配套。** selftest 3 项：绑不上期间开场白含「收信口降级中」与「绑不上」；端口释放、
起耳成功后开场白不再含该行；上一个进程死在故障期（账本开口、内存无 `_INBOX_DOWN`）
时，本进程起耳成功补 `inbox_recovered`（否则升级后会永久报「降级中」）。接口文档
§4.4 补一句「故障状态由开场白向大脑报出」。

### 4. `inbox_crash` 去重与崩溃恢复的 `inbox_recovered`

**现状（v2.10.14）。** 文档与设计稿都写「一次故障期一行」，但线程崩溃路径每次异常
都 `facts.safe_append("inbox_crash", ...)`；supervisor 30s 重试，同一个崩溃会每 30s
刷一行。且 `_INBOX_DOWN` 只在 bind 失败时设置，崩溃后成功重起**不写**
`inbox_recovered`——故障期没有闭合标记。

**为什么要紧。** 事实账是只增的历史，每 30s 一行的同一崩溃把故障期淹成噪声；没有
recovered 行，第 3 条的开场白（以及任何读账的外部观察）无法判断耳现在到底好没好。
文档承诺的行为应该由实现兑现。

**按原则复检。** 去重不是替大脑做判断：它约束的是机器自己的写入频率（同因 30s 重试
不刷账本），`inbox_recovered` 则是第 3 条让开场白自清所需的唯一事实（机器知道耳何时
恢复）。要不要修、什么时候修仍归大脑。

**改法（节选）。** 故障期说明与事实写入收口到一个 helper，bind 失败和线程崩共用；
成功起耳时若故障期非空，补 `inbox_recovered`：

```diff
+def _inbox_fault(fact_type: str, note: str, **fields) -> None:
+    global _INBOX_DOWN
+    if note == _INBOX_DOWN:      # 同一故障、同一原因：不重复落事实/不刷屏
+        return
+    _INBOX_DOWN = note
+    from . import facts
+    print(f"[serve] 收信口{note}", file=sys.stderr)
+    facts.safe_append(fact_type, **fields)
+
+def _inbox_serve(srv) -> None:
+    try:
+        srv.serve_forever()
+    except Exception as e:
+        _inbox_fault("inbox_crash", f"线程异常退出（{type(e).__name__}: {e}）…",
+                     error=f"{type(e).__name__}: {e}")
+    finally:
+        ...  # 复位线程/服务实例
```

线程体从 `_maybe_start_inbox` 里的闭包提成模块级函数，崩溃/去重这条路径能用假
server 直接驱动（否则 selftest 只能读源码猜）。

**配套。** selftest 1 项：连续两次同一异常 → 只新增一行 `inbox_crash`；随后的成功
起耳在既有 bind 失败用例里验证 `inbox_recovered` 落账。

### 5. 旧 `skills.json` 读不出装空表；迁移静默丢条目

**现状（v2.10.14）。**

- `_migrate_legacy()` 读不出旧文件时只 print stderr、`_load_all()` 返回 `{}`：
  `list_skills()` 回 `{"skills": []}`，没有 `errors`。大脑看到的是「没有技能」，
  而不是「技能库读不出」——与旧实现「损坏时如实报错、不装空表」的纪律相反。
- 迁移遇到非法名字/非对象条目直接 `continue`，然后**无条件** `legacy.unlink()`：
  这些条目只存在于旧文件里，删了就没了（实测：3 条非法条目被丢弃，旧文件删除）。
- `_load_all()` 的 `glob` OSError 也被吞成空表。

**为什么要紧。** 旧文件是那些无法迁移条目的唯一副本；机器可以拒绝迁移，但不能替
大脑删除它读不懂的东西。装空表则让「坏」和「空」不可分，大脑会按空库继续注册，
之后旧文件更难处置。

**改法（节选）。**

```diff
-def _migrate_legacy() -> None:
+def _migrate_legacy() -> list[str]:
+    errors: list[str] = []
     ...
     except Exception as e:
-        print(...)
-        return
+        errors.append(f"旧 skills.json 读不出（{...}）——原样保留，不迁移")
+        return errors
     for name, meta in raw.items():
         if not isinstance(name, str) or not re.fullmatch(...):
-            continue
-        if not isinstance(meta, dict) or _meta_path(name).exists():
-            continue
+            skipped.append(f"{name!r}: 名字不是合法工具名"); continue
+        if not isinstance(meta, dict):
+            skipped.append(f"{name!r}: 条目不是对象"); continue
+        if _meta_path(name).exists():
+            continue
         ...
+    if skipped:
+        errors.append(f"旧 skills.json 有 {len(skipped)} 条无法迁移（…）——"
+                      "旧文件保留；改好或删掉这些条目后再次扫描完成迁移")
+        return errors
     ...
-    except OSError:
-        return {}, []
+    except OSError as e:
+        errors.append(f"data/skills 扫描失败（{type(e).__name__}: {e}）")
+        return {}, errors
```

**配套。** selftest 2 项：坏旧文件 → `list_skills.errors` 有「旧 skills.json」且文件
不删；混合合法 + 非法条目 → 合法条目照迁移、旧文件保留、`errors` 说明无法迁移。
`load_persisted_skills` 的错误前缀从「技能清单跳过」改为如实打印每条原因。

### 6. 撤回：detach 启动即失败不提示

**现状。** launcher 只保证「双 fork + exec /bin/sh 成功」，命令本身立即失败
（命令不存在、首行语法错、解释器缺库）时工具仍返回 `ok:true` + pid，失败只写进
output_file。v2.10.14 退役 wrapper 后，这条路径不再有自动铃/退出码。

**按原则复检。** 这是 LLM 自己起的命令、自己选的名字/参数；失败原因原样落在
`output_file` 里，回执也给了 `output_file` 与 pid（门铃种子教了「验尸 + 断点续跑」）。
LLM **能感知**（读日志/查 pid）也**能很快修正**（改命令重起）。按「能让 LLM 做就让
LLM 做」，机器不需要再加一句「启动成功≠命令成功」的提示，更不需要把 wrapper/监管器
装回来；回执保持原样（它说的是事实：进程已起）。

**本轮处置。** 撤回：不改进 `xuseek/tools/shell.py` 的回执。若实际运行中发现大脑
普遍不看 output_file，再考虑把「查输出」写进种子教学，而不是加机器提示。

### 7. `_sleep_until` 未给墙钟时写假 `freeze_gap`

**现状。** `_sleep_until(wake_at, ..., wake_wall=None)` 到点后：

```python
daemon_facts.note_freeze(wake_wall if wake_wall is not None else wake_at)
```

生产路径总是给 `wake_wall`，但 selftest 多处直调只给单调时钟；`note_freeze` 拿
`time.time() - 单调值`，差值约 50 年，于是每次直调都记一条 `freeze_gap` 并打印
「超唤醒点 1794959064s」。v2.10.14 基线 selftest 输出里实测 3 条。

**为什么要紧。** 假事实进的是真账本（临时 home），既污染测试输出，也让「没给墙钟」
这个调用形态带着一个错误语义——将来任何直调都会踩。冻结判定的两个输入必须都是墙钟。

**改法。**

```diff
-        daemon_facts.note_freeze(wake_wall if wake_wall is not None else wake_at)
+        if wake_wall is not None:
+            daemon_facts.note_freeze(wake_wall)
```

**配套。** selftest 1 项：不给 `wake_wall` 的到点休眠前后，`freeze_gap` 账本行数不变。
补丁后基线那 3 条输出消失（实测 `grep -c 超唤醒点` = 0）。

### 8. 单写者锁把「锁不可用」说成「已有身体」

**现状。** `_acquire_body_lock` 的 `except OSError` 不分类，一律打印「同一实例已有
身体/会话在跑」并 exit 1。`flock` 在 NFS、某些 FUSE、ENOLCK 等情况下会以别的
errno 失败——这时并没有另一个身体，部署者会按错误提示去查进程，永远查不到。

**为什么要紧。** 退出 1 仍然对（拿不到锁就保证不了单写者），但原因必须如实：内核
不撒谎是这套接口的底线。区分「被占用」与「锁机制不可用」只差一个 errno 判断。

**改法。**

```diff
-    except OSError:
+    except OSError as e:
         os.close(fd)
-        print("[serve] 同一实例已有身体/会话在跑（data/serve.lock 被占用）——不并行；…")
+        if e.errno in (errno.EAGAIN, errno.EACCES):
+            print("[serve] 同一实例已有身体/会话在跑（data/serve.lock 被占用）——不并行；…")
+        else:
+            print(f"[serve] 单写者锁加不上（data/serve.lock：{type(e).__name__}: {e}）"
+                  "——无法保证同一 home 单写者，退出；检查文件系统是否支持 flock")
         return EXIT_RUNTIME
```

**配套。** selftest 1 项：把 `fcntl.flock` 打桩成 `OSError(ENOLCK)`，断言 stderr 含
「加不上」、不含「已有身体」。

### 9. 文档 / 注释 6 处

| 位置 | 现状 | 改成 |
|---|---|---|
| `docs/architecture.md:187` | 事实账类型示例仍有 `worker_*`（v2.10.14 已退役） | `serve_ready/inbox_*/…` |
| `docs/kernel-os-interface.md:141` | 持久文件清单仍写 `worker` | `inbox_bind_failed/inbox_crash/inbox_recovered` |
| `xuseek/daemon.py:53`（模块 docstring） | 「工人归属（开机残留交代（breath_residue）…」括号不配对、`工人归属` 已退役 | 删 `工人归属`，补右括号 |
| `xuseek/facts.py:40` | 「大脑：开场白给一行（事实总数 + 读法）」——v2.9.118 已撤事实总数 | 改成「summary 路径 + 当前状态行（残留/耳故障）；消息与历史走 facts_since」 |
| `docs/container.md:51-52` | 「内核有两处机制靠外层守护者拉起……停滞看门狗自裁」——停滞看门狗早已退役 | 只留「大脑申请自重启」；停滞判活归 OS/部署探针 |
| `README.md:42` / `docs/architecture.md:384` | selftest 计数 784 | 794（随新增 10 项检查） |

### 10. 看过、不改代码：`CLOCK_MONOTONIC` 与系统挂起

`_sleep_until` 用 `time.monotonic()` 量剩余时长（v2.10.13 的正确修法：不受 NTP
步进影响），但 `CLOCK_MONOTONIC` **不含系统挂起时间**：主机 suspend 多久，醒来就按
剩余时长续睡多久，墙钟上表现为晚醒。这不改成 `CLOCK_BOOTTIME`/墙钟：墙钟会被 NTP
步进骗，`CLOCK_BOOTTIME` 在容器/命名空间里的语义还依赖宿主；而晚醒本身有
`freeze_gap` 事实可见（`note_freeze` 用墙钟算缺口）。把它写进接口文档 §4.6 是这句
取舍该在的地方。

### 11. 看过、不改代码：PID 1 收尸归部署

detach 的孙进程被 PID 1 收养；镜像入口是 `tini`（Dockerfile ENTRYPOINT、compose 与
裸 run 示例都走它），正常部署没有僵尸问题。若部署绕过镜像入口、容器 PID 1 直接是
python 且没有 init，退出的 detach 进程会变成身体里的僵尸。内核不自己当收尸器
（`waitpid(-1)` 会跟 `subprocess` 抢子进程、把工具退出码吞成 0）；这是部署边界，
写进 `docs/container.md`：用 `--init` 或保留 tini 入口。

## 二、看过、不建议改的

- **detach 命令立即失败：不提示、不按铃（第 6 条整体撤回）。** 失败在 output_file
  可见、回执有路径与 pid，LLM 能自己查/重跑；加回「等命令退出并上报」= 把 v2.10.14
  刚退役的 wrapper 又装回来，加一句提示则是替 LLM 做它自己能做的判断。
- **`kill -TERM <pid>` 只杀组长、子进程还活着。** 这是 POSIX 进程组语义，不是缺陷；
  种子教的是 `kill -9 -<pid>`（整组），第 2 条让这个教法真正可用。
- **`_load_all` 的 `glob` OSError**：已并入第 5 条（进 errors，不再装空表）。
- **`kill(pid,0)` 判活的僵尸误判**（code-review 技能提的 nit）：只影响测试夹具；
  内核生产路径不靠 `kill(pid,0)` 判活。
- **`detach` 的孙进程继承环境变量/umask**：与 `run_shell` 共用 `_subprocess_env()`，
  是既有设计；没有新缺陷。

## 三、验证记录

| 项 | 结果 |
|---|---|
| 补丁 | 11 文件 +267/−64；`git apply -p1` 在 `ceaccc7` 干净副本上通过 |
| selftest（补丁后） | **794/794**，连跑 3 次全过（基线 784；新增 10 项检查）。补丁后 `超唤醒点` 假冻结输出 0 条（基线 3 条） |
| e2e（基线） | 102 项全过，402s（`ceaccc7` 工作副本，`/tmp/xuseek_e2e_dg7zt72t`） |
| e2e（补丁后） | 102 项全过，401s（`/tmp/xuseek_e2e_63zbkyd8`） |
| 负对照（只套测试、生产代码回退） | 10 项新检查中 9 项红；「恢复后开场白不报警」在基线上因从不报警而通过（反向检查）；selftest 正常出汇总、无中途崩溃 |
| 路径穿越夹具 | 补丁后 `unregister_skill("../../workspace/peers")` 拒绝、`peers.json` 与会话存档都在；正常注销照旧 |
| detach 夹具 | 补丁后 pid=pgid（2993279），`kill -9 -<pid>` 成功、无残留；锁 fd 不被继承 |
| 迁移夹具 | 补丁后坏旧文件 → `errors` 如实、文件保留；混合条目 → 合法照迁移、3 条非法保留在旧文件并报错 |
| 锁错误夹具 | 补丁后 `ENOLCK` 打桩 → 「加不上」，不含「已有身体」 |
| 故障期闭合（selftest 内） | 先造一条 `inbox_crash`、清空内存状态，再起耳成功 → `inbox_recovered` 行号晚于故障行，开场白不再报警 |

**操作备注。** 工作副本 baseline 首次 selftest 曾红 1 项（残留 `xuseek/api/__pycache__`
让「观察台已移出内核」检查红）；清掉忽略目录后 784/784。这是评审机 checkout 的陈旧
构建残留，不是内核缺陷，不进补丁。

## 四、墟司侧

- 无接口变更：管理面 `agentops.mail()` 直写账本 + `workspace/inbox.jsonl` 的路径不变；
  第 3 条只多读账本写开场白，不改变投信语义（管理员信不经过收信口，耳坏不影响它）。
- 舰队升级到包含本补丁的内核后，`inbox_crash`/`inbox_recovered` 的「一次故障期一行」
  才真正成立；旧版本实例无需数据迁移（读的都是既有事实类型）。
- 补丁与夹具留档：`/home/htao/work/xusi/workspace/review-v2.10.14-20261204/`。

## 附：更早两轮仍未落地的项（未进本补丁）

以下是 2026-12-04 上午两轮「只要评审」的结论，相关文件在 `92bcaa4..ceaccc7` 之间
**逐字节未变**，问题仍在 `ceaccc7` 上成立。本轮只完成 v2.10.13/14 这一轮
的 11 条；这些项留档以免丢失，下一轮可继续。

| 来源 | 位置 | 问题 |
|---|---|---|
| v2.10.11/12 | `xuseek/httpclient.py` `_open` | HTTPS 走 HTTP 代理时，`Proxy-Authorization` 同时加进隧道内请求（代理凭据发给源站） |
| v2.10.11/12 | 同上，重定向处理 | 跨源重定向不剥 `Authorization`（httpx 会剥） |
| v2.10.11/12 | 同上 | 默认不发 `User-Agent`（实测 `api.github.com/rate_limit` 403） |
| v2.10.11/12 | 同上，`iter_bytes` | `Content-Length` 响应中途断开被读成完整响应（应为 IncompleteRead/ConnectionError） |
| v2.10.11/12 | 同上 | 写超时缺失（上传阶段用 read 超时，最长 600s） |
| v2.10.11/12 | 同上，`proxy=""` | 空串从响亮报错变成静默直连/环境代理 |
| v2.10.11/12 | `mail_send` / 目录 GET | 发信与目录不再跟随重定向（urllib 时代目录 GET 会跟） |
| v2.10.11/12 | `deploy/console/xuseek_console/app.py:173` | `from ..agent import read_session` 越级相对导入 → `GET /v1/sessions/{id}` 500 |
| v2.10.11/12 | `deploy/quadlet/xuseek-console.container` | `Exec=` 被追加到镜像 ENTRYPOINT（Podman 4.9.3 不支持 `Entrypoint=`）→ 容器重启循环 |
| v2.10.11/12 | 文档 5 处 | `config.template.toml:115` 的 `serve --port`；README:78 / DOCKER.md:28 / container.md:30、:200 的 `xuseek.sh token new`（argparse 报错） |
| v2.10.11/12 | `deploy/console/README.md:28` | 「进实例 venv 装依赖」与 compose console 直跑镜像 python 对不上 |
| v2.10.10 第二批 | `xuseek/tools/shell.py` 超时分支 | `p.communicate()` 无超时：逃出进程组的进程持有管道时无限等（原型：2s 超时 → 15s 才回；改法=杀组后 `communicate(timeout=5)`，超时则关管道、`note` 如实说明组外进程持有输出） |
| v2.10.10 第二批 | `deploy/quadlet/xuseek-agent.container:27` | `TimeoutStopSec=20` 无效（生成的 `ExecStop=podman rm -v -f -i` 用 podman 默认 10s；`StopTimeout=` 在 4.9.3 不支持） |
| v2.10.10 第二批 | `deploy/quadlet/README.md` | 没写 rootless 用户单元开机自启要 `loginctl enable-linger` |
| v2.10.10 第二批 | `xuseek/seeds/依赖安装.md:9` | 仍教「外层超时只杀 bash，安装进程孤儿化」——机制已改为杀整组；结论（大包 detach）仍对，只需删过时机制句 |
