# 内核 v2.10.2 修改建议（来自评审）：OS 归位四刀的配套补齐

> 2026-12-03 · 墟司（xusi）评审内核 v2.9.129–v2.10.2 后给出的修改建议，供内核仓跟进。
> 评审基线 `262a2f0`（v2.10.2）。评审途中上游从 v2.10.1（`e891796`）推到 v2.10.2，
> 本份以最新为准；v2.10.1 的结论在 v2.10.2 上逐条复测过。
> 这一份取代 `kernel-v2.9.128-review-recommendation.md`。
> **范围按最新口径：不考虑兼容旧智能体。** 存量实例、旧 playbook、旧 `.venv` 的迁移
> 不列为问题；判断只针对新部署、新出生的智能体和当前 v2.10.2 代码。
> 结论：OS 归位四刀（服务监管 / 看门狗 / 环境安装 / 安装锁）方向正确，v2.9.129–v2.10.1
> 内核目录净减 442 行，selftest 与 e2e 全绿。配套有三处没跟上（xusi 拉起前置、容器挂死
> 兜底、systemd 模板的重启策略），另在 v2.10.2 新代码里发现两处（clear_tool_result 的
> 墙口径、发信种子的 `last_error`），其余是文档/注释 stale 与一条 e2e 缺口。
> 最要紧的一条不在内核仓：**xusi 的 docker 拉起仍要求 `docker-entrypoint.sh`；v2.10.1
> 删掉它以后，新建/拉起 docker 实例会直接抛错**。这条不解决，v2.10.x 无法经 xusi 部署。
> 性质：修改建议 + 已套用验证的补丁。墟司没有动内核仓；补丁在 `git archive` 导出的
> v2.10.2 副本上套用，selftest 748/748、e2e 全过（见 §三）。
> 补丁：`/home/htao/work/xusi/workspace/review-v2.10.2-20261203/v2.10.2-review-fixes.patch`
> （19 文件 +325/−71，`git apply -p1` 干净）。

## 〇、总表

| # | 位置 | 问题 | 一句话 |
|---|---|---|---|
| 1 | `xusi/dockerctl.py:287`、`agentops.py:1019` | docker 拉起仍要求 `docker-entrypoint.sh` | v2.10.1 删了它 → 新建/拉起 docker 实例直接抛错（墟司侧，阻断） |
| 2 | 容器部署（`deploy/healthcheck/` 新增） | 没有「活着却不动」的兜底 | compose restart 只看进程死；宿主侧小脚本补旧体内看门狗语义 |
| 3 | `deploy/systemd/xuseek-serve.service:14` | `Restart=on-failure` 不拉起干净的 0 退出 | 大脑自重启（S10 断言 rc=0）会变成停机；改 `Restart=always` |
| 4 | `xuseek/agent.py:470-488`（v2.10.2） | `clear_tool_result` 清后不作废旧墙口径 | 清完下一轮仍拿清之前的计数判墙，直接收口——清了白清 |
| 5 | `xuseek/cli.py:189-221` | 收信口起不来时零输出；环回自条目也绑 `0.0.0.0` | 无自条目/坏簿/端口被占都静默；同机语义被放大成全网卡监听 |
| 6 | 种子 4 篇（`常驻服务.md` 等） | 教容器里写 systemd / compose sidecar | 容器内没有 systemd、也改不到宿主 compose；改教 detach + coldstart 清单 |
| 7 | `xuseek/seeds/发信.md:87`（v2.10.2） | 仍教不存在的 `last_error` 字段 | 代码已不写该字段；改教台账的 status / `key_refresh` |
| 8 | `tests/run_e2e.py` | in-process 收信口没有 e2e | S14 测的是独立 `xuseek inbox`；补 S16d 真链路 |
| 9 | 文档/注释若干 | 一批 stale | 见 §一.9 |

（第 1 条是墟司侧改动，内核补丁不含；第 2–9 条在内核补丁里。）

## 一、逐条

### 1. xusi 的 docker 拉起前置（阻断，墟司侧）

**现状。** `xusi/xusi/dockerctl.py:287`（`spawn_agent` 开头）：

```python
src = Path(source_dir)
if not (src / "docker-entrypoint.sh").is_file():
    raise DockerError(
        f"实例内核副本不含入口 shim docker-entrypoint.sh（{src}——实例目录"
        f"被改动？）：容器运行时要求内核 ≥ v2.7.80，请从版本仓库重新解压"
        f"或重建实例")
```

`xusi/xusi/agentops.py:1019` 在切运行时到 docker 时也有同样检查。内核 v2.10.1
（`d71eee0`）删除了 `docker-entrypoint.sh`。

**为什么要紧。** 这不是旧智能体兼容问题——**新实例同样被拦**：

- `agentops.create` 缺省取版本仓库最新包；把 v2.10.x 放进仓库后，新建 docker 实例
  → `spawn_and_verify` → `_spawn_unit` → `spawn_agent` → 抛 `DockerError`。
- `upgrade_kernel`（`agentops.py:844`）停 → 换副本 → `start()` → `_spawn_unit` →
  同样抛错；实例停在 `desired_state=stopped`，再 start 仍被同一前置拦下。
- `reconcile` 在宿主重启后按期望态拉起，也走同一条路。

新镜像的 ENTRYPOINT 已经指向 `/data/xuseek/xuseek.sh`（xusi 布局与镜像默认一致），
compose 不需要再指 shim；这个前置只剩「检查旧文件在不在」的功能。

**改法（xusi 侧）。**

```diff
--- a/xusi/dockerctl.py
+++ b/xusi/dockerctl.py
@@
     src = Path(source_dir)
-    if not (src / "docker-entrypoint.sh").is_file():
-        raise DockerError(
-            f"实例内核副本不含入口 shim docker-entrypoint.sh（{src}——实例目录"
-            f"被改动？）：容器运行时要求内核 ≥ v2.7.80，请从版本仓库重新解压"
-            f"或重建实例")
     state = unit_state(unit)
```

```diff
--- a/xusi/agentops.py
+++ b/xusi/agentops.py
@@
-                # 入口 shim 是内核地板（≥ KERNEL_FLOOR）的必有件——文件缺失
-                # 只可能是实例目录被改动，仍做防御性检查（消息不再谈版本）
-                if not (versions.kernel_dir(Path(_home(agent)))
-                        / "docker-entrypoint.sh").is_file():
-                    raise AgentError(
-                        "实例内核副本不含入口 shim docker-entrypoint.sh（实例目录被改动？）"
-                        "——请从版本仓库重新解压或重建实例")
             runtime_new = rt_new
```

**同轮建议清掉的 xusi 死线**（不是阻断，但会在 v2.10.x 上误导排障）：

- `xusi/config.py:86` 的 `stall_s` 在 docker 模式渲染成 `XUSEEK_STALL_S` env；
  内核 v2.9.133 起没有任何读者。要么删掉，要么改作宿主侧看门狗（见第 2 条）的阈值来源。
- `xusi/systemdctl.py:107` 的 `ensure_stall_timer` 找 `xuseek/stall_check.py`——该文件
  v2.9.92 就已不存在，这个 timer 实际上一直静默不建。systemd 运行时改用
  `Type=notify` + `WatchdogSec`（见 §四）后可以整段删掉。
- `docker_extras`（`XUSEEK_EXTRAS` build arg）新 Dockerfile 已不声明；渲染它只会让
  compose 多一行死参数，可顺手删。

**配套。** 镜像默认 ENTRYPOINT 保持 `/data/xuseek/xuseek.sh`；裸克隆布局在 compose
`entrypoint` 里覆盖成 `/data/xuseek.sh`（`compose.example.yaml` 已这么写）。

### 2. 容器部署没有「活着却不动」的兜底

**现状。** v2.9.133 把体内看门狗整个删了：systemd 部署由 daemon 的 `sd_notify` 心跳 +
`WatchdogSec` 覆盖；容器部署只剩 compose `restart`——它只对进程死动作。`docs/container.md`
与 `deploy/README.md` 写的是「要更强就加宿主级 healthcheck/autoheal」，但没有可照抄的
配方。`data/serve_ready.json` 的 mtime 不能当判活：长睡/驻留期它本来就不动。

**为什么要紧。** 旧体内看门狗处理的是「进程活着、健康口照绿、会话循环却挂了」这类死法
（v2.7.66 的 a06a 实案）；`compose restart` 看不见它。容器是新部署的主力形态，这一刀把
安全网拿走，却没有等价的 OS 侧落地。

**改法。** 新增宿主侧部署件 `deploy/healthcheck/breath-watchdog.sh`（POSIX sh，全文见补丁）：

```sh
#!/bin/sh
set -eu
home=${1:?用法: breath-watchdog.sh <实例目录> [阈值秒] [重启命令...]}
thr=${2:-1800}
if [ "$#" -ge 2 ]; then shift 2; else shift 1; fi
breath="$home/data/breath.json"
[ -f "$breath" ] || exit 0            # 睡眠/驻留没有 breath.json：不判
age=$(( $(date +%s) - $(stat -c %Y "$breath") ))
[ "$age" -gt "$thr" ] || exit 0
echo "breath 停滞 ${age}s > ${thr}s：$breath" >&2
if [ "$#" -eq 0 ]; then
    echo "（未给重启命令：只报不动）" >&2
    exit 1
fi
exec "$@"
```

宿主侧接 cron 或 systemd timer：

```bash
*/1 * * * * /opt/xuseek/deploy/healthcheck/breath-watchdog.sh \
  /srv/agents/astock 1800 docker restart astock
```

阈值与旧公式同口径：大于「最慢脑 read 上限 + 工具封顶 600」。只在 `breath.json` 存在
（会话进行中）时判，所以睡眠/驻留不会被误杀——与旧体内眼睛同语义，代码在内核之外。

**配套。** `deploy/README.md` 加一条使用说明；`docs/architecture.md:86` 的 OS 边界清单
加一行；selftest 4 项（语法、无 breath 不动作、超阈执行重启、超阈未给命令响亮退出）。

### 3. systemd 模板 `Restart=on-failure` 与自重启契约冲突

**现状。** `deploy/systemd/xuseek-serve.service:14` 是 `Restart=on-failure`，而
`xuseek/agent.py` 的自重启（`end_session(restart=true)`）走 SIGTERM → 干净退出 **0**
（e2e S10 明确断言 `proc.poll() == 0`）。README 与 `docs/root-mission.md` 的示例都是
`Restart=always`。

**为什么要紧。** 大脑申请的重启会变成停机：systemd 把干净退出 0 视为成功，不拉起。
另外 `StartLimitBurst=5` 现在写在 `[Service]`，且默认 `StartLimitIntervalSec=10s` 配
`RestartSec=5` 永远到不了 5 次——crash-loop 保护形同虚设。

**改法。** 模板改成：

```ini
[Unit]
Description=xuseek agent serve
After=network-online.target
# 60s 内连续 5 次拉起失败就停下等人工，不无限重启
StartLimitIntervalSec=60
StartLimitBurst=5

[Service]
Type=notify
WorkingDirectory=%h/agent
ExecStart=%h/agent/xuseek.sh serve --no-console
# 阈值必须 > 最慢脑 read 上限 + 工具封顶 600（缺省 600+600；留余量取 1800）
WatchdogSec=1800
NotifyAccess=main
# 大脑申请自重启 = 干净退出 0——on-failure 不会拉起，必须 always
Restart=always
RestartSec=5
TimeoutStopSec=20
```

**配套。** selftest 1 项（`Type=notify` / `WatchdogSec` / `Restart=always` 在场）。

### 4. v2.10.2：`clear_tool_result` 清后不作废旧墙口径

**现状。** `xuseek/agent.py:470-488` 的 `__clear_tool_result__` 分支把旧工具输出换成占位、
原文落盘，但没有重置 `last_context_tokens`（本轮实测）与 `brain.last_input_tokens`
（容量闸口径）。`rewrite_context` 在 `:522` 两样都重置了；clear 是漏掉的兄弟。

**为什么要紧。** 实测（v2.10.2，桩脑报 `input_tokens=200`、墙 100）：

```
上游原样：stop_reason = max_context_tokens(池内无脑装得下 200)；rounds=2；chat_calls=2
补丁后  ：stop_reason = end_session（LLM 声明本次完成）；rounds=3；chat_calls=3
```

清掉大输出本来就是为了把上下文拉回来；但下一轮顶部的墙检查（`agent.py:325-332`）先看到
清之前的 200，直接按墙协议收口——**恰好在 clear 最有用的场景里，会话在清完的下一轮
开始前就结束了**。不重置就会「清了白清」。

**改法。** 清成功时作废旧口径（3 行）：

```diff
--- a/xuseek/agent.py
+++ b/xuseek/agent.py
@@
                         log({"event": "tool_result_cleared",
                              "call_id": result.get("call_id"), "bytes": _nb,
                              "path": _rel, "at": iso(),
                              "line": f"工具结果已清理：{_rel}（{_nb} 字节）"})
+                        # 载荷已变小：上一轮的实测口径作废——否则下一轮顶部会拿
+                        # 清之前的旧计数判墙，清了个寂寞（f004 案 C 补）。
+                        last_context_tokens = None
+                        if hasattr(brain, "last_input_tokens"):
+                            brain.last_input_tokens = None
```

**配套。** selftest 1 项：桩脑在 clear 那一轮报 200（> 墙 100），补丁后第 4 次 chat 必须
到达 `end_session`；上游原样会在第 4 次 chat 前收口（负对照红）。

### 5. 收信口起不来时零输出；环回自条目也绑 `0.0.0.0`

**现状。** `xuseek/cli.py:189-221`：

- `_self_inbox_port` 无号 / 无自条目 / 坏簿都返回 0；`_maybe_start_inbox` 直接
  `return False`，**一个字都不打**。新实例出生时 `peers.json` 只有 admin/roots/my_id，
  没有自条目（`cli._ensure_workspace_files`），收信口要等大脑自己写进地址簿后才起；
  在那之前，操作者只能靠「没看见在听」反推。
- 端口被占（同机别的服务、外部 inbox）时，supervisor 每 30s 打一行一模一样的
  「绑不上」，一天 2880 行。
- `build_server("0.0.0.0", port)` 恒绑通配：自条目写 `http://127.0.0.1:8455`
  （同机语义）时也对外监听。

**为什么要紧。** 收信口是身体的一部分；耳没起是操作事实，必须让人看见。同机语义被
放大成全网卡监听是行为与声明不一致。按「耳朵与身体同生共死」的方向，这两种边角都该
按它自己声明的地址来。

**改法。** 自地址解析返回 `(bind_host, port, 未启动原因)`；环回地址绑环回，其余绑
通配；未启动原因同一原因只说一次（supervisor 重试不刷屏）。以下是节选，完整见补丁：

```diff
--- a/xuseek/cli.py
+++ b/xuseek/cli.py
@@
-_INBOX_STARTED = False
-_INBOX_SRV = None
+_INBOX_STARTED = False
+_INBOX_SRV = None
+_INBOX_WHY = ""     # 上一次已说明的未启动原因（同因不随 30s 重试刷屏）
+
+
+def _self_inbox_addr(cfg) -> tuple[str, int, str]:
+    """自地址 = peers.json 自条目 address 的 (bind_host, port, 未启动原因)。"""
+    book = cfg.workspace_dir / "peers.json"
+    if not book.exists():
+        return "", 0, f"地址簿 {book} 不存在（顶层 my_id + 自条目 address 才收信）"
+    try:
+        d = json.loads(book.read_text(encoding="utf-8"))
+    except Exception as e:
+        return "", 0, f"地址簿读不了（{type(e).__name__}: {e}）"
+    if not isinstance(d, dict):
+        return "", 0, "地址簿读不了（不是 JSON 对象）"
+    mid = cfg.my_id()          # 形状校验归 config 单点
+    if not mid:
+        return "", 0, "地址簿还没有 my_id（先定号，再写自条目）"
+    try:
+        addr = ((d.get("peers") or {}).get(mid) or {}).get("address") or ""
+        from urllib.parse import urlparse
+        u = urlparse(str(addr))
+        port = int(u.port or 0)
+        host = (u.hostname or "").lower()
+    except Exception as e:
+        return "", 0, f"地址簿条目读不了（{type(e).__name__}: {e}）"
+    if not port:
+        return "", 0, f"自条目 {mid} 没有带端口的 address"
+    return ("127.0.0.1" if host in ("127.0.0.1", "localhost") else "0.0.0.0"), port, ""
+
+
+def _inbox_note(why: str) -> None:
+    global _INBOX_WHY
+    if why and why != _INBOX_WHY:
+        _INBOX_WHY = why
+        print(f"[serve] 收信口未启动：{why}", file=sys.stderr)
@@
-    port = _self_inbox_port(cfg)
-    if not port:
-        return False
+    bind, port, why = _self_inbox_addr(cfg)
+    if not port:
+        _inbox_note(why)
+        return False
     from . import inbox_server
     try:
-        srv = inbox_server.build_server("0.0.0.0", port)
+        srv = inbox_server.build_server(bind, port)
     except OSError as e:
-        print(f"[serve] 收信口 in-process 绑不上 :{port}（{e}）——可能已有"
-              "外部 worker，跳过", file=sys.stderr)
+        _inbox_note(f"绑不上 {bind}:{port}（{e}）——端口被占，30s 后重试")
         return False
```

**配套。** selftest 3 项：环回自条目只绑 127.0.0.1；端口被占说明一次；无自条目说明一次
（负对照：上游原样三项全红，其中两项的 stderr 为空/重复）。

### 6. 种子教容器里做不到的配方

**现状。** `常驻服务.md:5-7`、`对等协作.md:126-129` 与 `:211-213`、`计划任务.md:71-72`
与 `:85-86`、`微信聊天渠道.md:33-36` 与 `:57-58` 让大脑写 **systemd user unit** 或
**compose sidecar**。容器里没有 systemd，容器内的大脑也改不到宿主 compose。同时
autostart 与 `worker_ctl --name` 都已退役，容器里的常驻服务只剩 `run_shell(detach)`。

**为什么要紧。** 这是机器在教一个大脑做不到的接口（「机器的话=事实」的反面）。容器是
主力形态；照做只会得到一次失败的尝试。按「能让 LLM 做就让 LLM 做」，容器里可执行的
路径是把清单交给大脑自己：

- 用 `run_shell(detach=true, output_file=…)` 起；活到容器重建为止，完工/死亡由 wrapper
  按铃。
- 把要恢复的清单写进工作区根的 `coldstart.md`；每次开机第一口按清单重起。
- 要跨重建持久，`send_mail` 请管理员写成宿主 compose sidecar（部署决策）。

**改法（种子节选）。**

```diff
--- a/xuseek/seeds/常驻服务.md
+++ b/xuseek/seeds/常驻服务.md
@@
-- **其他常驻服务**：写成 **systemd user unit**（bare）或 **compose sidecar**
-  （container），由 OS 起停/重启/看日志。内核不再提供 worker_ctl/pidfile/probe/
-  autostart，也不维护第二份进程表。
+- **其他常驻服务**：bare 写成 **systemd user unit**；container 的持久服务由
+  部署写 **compose sidecar**（宿主侧）。由 OS 起停/重启/看日志。内核不再提供
+  worker_ctl/pidfile/probe/autostart，也不维护第二份进程表。
@@
 - 收信口与 serve 同生共死：身体重启（systemd/docker）把耳一起带回。
+- **容器里没有 systemd、也改不到宿主 compose**：容器内的常驻服务用
+  `run_shell(detach=true, output_file=…)` 起——活到容器重建为止，完工/死亡由
+  wrapper 按铃。把要恢复的清单写进工作区根的 `coldstart.md`，每次开机第一口按
+  清单重起；要跨重建持久，`send_mail` 请管理员把它写成宿主 compose sidecar
+  （部署决策，不是机器能替你做的事）。
```

`对等协作.md`、`计划任务.md`、`微信聊天渠道.md` 同口径（保留 bare 的 systemd 配方，
容器给 detach + coldstart；`计划任务.md` 的「载体重建后」边界改成 bare 由 OS 重起、
容器按清单自己重起）。

**配套。** selftest 1 项：`常驻服务.md` 含 `coldstart` 与 `detach=true`（负对照红）。

### 7. v2.10.2：发信种子仍教不存在的 `last_error`

**现状。** `xuseek/seeds/发信.md:86-87` 说「目录条目上的 `last_error` 就是这个信号」。
v2.10.2 的 `mail_send.py` 已不写 `last_error`（上游自己的 selftest 断言
`"last_error" not in peers[...]` 与 `不标 last_error`），同一次提交还把种子里教这个
字段的「健康注记」条目删了——只剩这一句没删干净。

**为什么要紧。** 大脑会去地址簿里找一个永远不出现的字段，把「目录陈旧」误判成别的病；
这正是「机器的话=事实」要防的。实际可观测的是 `sent.jsonl` 台账的 status 与
`key_refresh` 行（连续 401/403 且刷新后票不变）。

**改法。**

```diff
--- a/xuseek/seeds/发信.md
+++ b/xuseek/seeds/发信.md
@@
-  （`refused: true`），不响铃、不给活着的同伴标 last_error。
+  （`refused: true`），不响铃、不在地址簿写失败注记（地址簿机器不写）。
@@
-- **目录本身陈旧救不了**：对方换了票却没回根重登，刷新拿回的还是死票——条目上
-  的 `last_error` 就是这个信号。函告对方重登（或报根），别反复重投。
+- **目录本身陈旧救不了**：对方换了票却没回根重登，刷新拿回的还是死票——连续
+  401/403 且刷新后票不变，就是这个信号（看 `sent.jsonl` 台账的 status 与
+  `key_refresh` 行）。函告对方重登（或报根），别反复重投。
```

**配套。** selftest 1 项：`"last_error" not in SEEDS["发信.md"]`（负对照红）。

### 8. in-process 收信口没有 e2e

**现状。** `tests/run_e2e.py` 的 S14 测的是独立命令 `python -m xuseek inbox`；
v2.9.132 起默认是 serve 进程内起口，这条真实链路（serve 读 `peers.json` 自条目 → 起
HTTP → 投信 → 游标落 mail 行）只有 selftest 的 build+GET，没有真进程。

**为什么要紧。** 这是 v2.9.132 的核心行为（耳随身体），也是第 5 条那类「静默没起」
最容易被漏掉的地方。补一条 e2e 比在文档里写「已验证」更可靠。

**改法。** 新增 S16d（约 30 行）：临时 home + 地址簿自条目（`127.0.0.1:<空口>`）+
`serve --no-console`；等 `GET /` 200；用 `inbox.key` 投一封；等账本 `mail` 行出现；
`SIGTERM` 退出 0。两条检查：「serve 自起收信口：投信 200 → 游标落 mail 行」与
「干净停机 rc=0」。

**配套。** 无新 selftest。

### 9. 文档 / 注释 stale

| 位置 | 现状 | 改成 |
|---|---|---|
| `README.md:10` | 「无需安装……python 环境全在里面」 | 运行时由机器提供（python ≥ 3.11 + `pip install .`，建议 venv） |
| `README.md:36` | 「存量实例目录里已有的 `.venv`」 | 「目录里已有的 `.venv`」 |
| `Dockerfile:5` | `docker run --rm xuseek:astock selftest`（新 ENTRYPOINT 下会 127） | `docker run --rm --entrypoint /app/xuseek.sh xuseek:astock selftest` |
| `Dockerfile:33-38` | 注释说 `xuseek.sh` 会探测 uv、烘培 `/app/.venv` | 内核 launcher 不探测/不安装；uv 留给大脑/管理员 |
| `docs/container.md:67-69` | `--no-console`「不绑任何端口」「自启钩子」 | 不绑**观察台**端口；有自条目时会起收信口；去掉「自启钩子」 |
| `docs/architecture.md:71-74` | 「容器入口 shim 优先」「镜像 /app 是兜底副本」 | 入口由部署方写明（镜像默认 `/data/xuseek/xuseek.sh`）；镜像只是系统环境与构建上下文 |
| `docs/architecture.md:413` | 「deps 只解析主依赖/启动器无 extras 段」 | 该模块与测试已删，去掉 |
| `docs/root-mission.md:52` | systemd 示例 `Type=simple`，无 `WatchdogSec` | `Type=notify` + `WatchdogSec=1800` + `NotifyAccess=main`（与 deploy 模板一致） |
| `docs/root-mission.md:63-66` | 「HOME 指向能看见 `~/.local/bin/uv` 的用户」 | 运行时由系统 python 或实例 `.venv` 提供；删掉 uv PATH 兜底说法 |
| `xuseek/config.py:61-62` | 「与停滞判活阈值下限共用 / 眼睛」 | 只作 shell 执行护栏；部署侧看门狗阈值须大于最慢脑 timeout + 它 |
| `xuseek/daemon.py:56` | 「脉搏残留/眼睛变迁/冻结/唤醒归因」 | 去掉「眼睛变迁」 |
| `tests/run_e2e.py:35` | S8 头注「重启即起手先看账」 | 该检查已随 autostart 删除（S10 仍覆盖重启后新身体首口）；删尾巴 |
| `tests/run_e2e.py:831-836` | 「重启 ①」整段注释已无对应代码 | 删掉，只留「重启 ②」一句 |

**配套。** 无（文档/注释；selftest 的计数元检查同步 748）。

## 二、看过、没动的

- **`tls: self_signed` 无 pin = 不验链。** v2.10.2 明确测试过（`_tls_context` 返回
  `CERT_NONE`），是设计而不是缺陷；`tls: "insecure"` 别名未教，能不用就不用。本份
  只修了发信种子的 `last_error`，没有动 TLS 行为。
- **`usage_context` 读最近一条 `llm_subcall`。** 主循环里调用时最近一条就是本轮主调用；
  子调用与它并批的边角没有实证的问题，不改。
- **`facts.since` 全量读封锁。** 内部调用全部带 type 或 limit；工具/API 都有缺省。
  这条护栏本身是 v2.10.2 的正确补法。
- **落盘文件名只哈希「调用号 + 前 200 字符」**（v2.9.125 的 spill 与 v2.10.2 新加的
  clear 都是）。同号同开头、尾巴不同的两份会互相覆盖，会话存档里的指针会指到后一份。
  v2.9.128 那份已建议哈希全文，v2.10.2 仍未采纳，clear 又复制了一份；属既有项，
  本补丁没有重复（改法是两处各去掉 `[:200]`）。
- **`worker_ctl` 对旧 `--name/--probe` 没有退役提示。** 按「不考虑兼容旧智能体」不修；
  新种子不再教这个入口。
- **`xuseek.sh` 不复用失效 `.venv`。** 环境归 OS；解释器路径失效时 `-x` 为假会回落
  python3，版本太低时响亮报错。删掉 `.venv` 即可（文档已写）。
- **镜像仍随带 uv。** 给大脑/管理员用，保留；只改注释。
- **`--no-console` 仍会起收信口。** 这是「耳随身体」的设计，不改代码，只改文档措辞。
- **旧舰队数字与迁移影响。** 按最新口径不在本份范围。

## 三、验证记录

全部在内核 v2.10.2（`262a2f0`）用 `git archive` 导出的副本上做，内核仓没动。

| 项 | 结果 |
|---|---|
| 基线 | selftest 737 项、失败 0（2026-12-03，`262a2f0`） |
| 补丁能不能套上 | `git apply -p1` 干净。19 文件，+325 / −71 |
| selftest（补丁后） | 748 项、失败 0（+11 项新检查；README/架构计数同步 748） |
| e2e（补丁后） | 全过，399 秒；新增 S16d 两项全绿（serve 自起收信口 → 投信 → mail 行；干净停机 rc=0） |
| 负对照（只套测试、不套生产） | 748 项中 12 项红：11 项新检查全红 + 文档计数（737≠748）。逐项与 §一 对应 |
| clear 墙口径复现 | 上游原样：`stop_reason=max_context_tokens(池内无脑装得下 200)`、rounds=2、chat_calls=2；补丁后：`end_session`、rounds=3、chat_calls=3（selftest 变体含 load_tools，第 4 次 chat 到达） |
| 收信口 in-process 真链路 | v2.10.1/v2.10.2（该段未变）：serve 起口 → 投信 200 → 账本 mail 行（from=beef）→ `serve_ready.json` → SIGTERM rc=0 |
| 收信口未启动说明 | 无簿/有 my_id 无自条目/坏 JSON 三例上游原样零 stderr；补丁后各说明一次（坏簿报「读不了」，不是「没有 my_id」）；端口被占上游每 30s 重复、补丁后一次 |
| 部署垫片 | 建 `--system-site-packages` venv / 复用 / 缺 launcher rc=127，均实测 |
| xusi 阻断 | 静态核对：`dockerctl.spawn_agent` 前置 → `_spawn_unit` → `start`/`upgrade_kernel`/`reconcile`；未在 xusi 仓执行（另一仓） |

## 四、墟司侧

1. **先改 `dockerctl.spawn_agent` 与 `agentops.py` 的 shim 前置**（第 1 条的两段 diff）。
   不解决则 v2.10.x 的 zip 一投放，新建/升级 docker 实例全部失败。
2. **systemd 运行时改用 `Type=notify` + `WatchdogSec`。** `spawn_agent` 的
   `systemd-run` 增加：

   ```
   -p Type=notify -p WatchdogSec=1800 -p NotifyAccess=main
   ```

   保留 `-p Restart=always`（自重启是干净退出 0，`on-failure` 不拉起）。删掉
   `ensure_stall_timer`（`stall_check.py` 早已不存在，timer 一直没建）。
3. **容器运行时接宿主侧看门狗（可选但建议）。** 用第 2 条的
   `deploy/healthcheck/breath-watchdog.sh` 给每个实例接一条宿主 cron/systemd timer，
   阈值取实例最慢脑 timeout + 600。注意它读的是宿主侧 bind mount 的实例目录，
   不是容器内路径。
4. **清理 `stall_s` / `XUSEEK_STALL_S` 渲染与 `docker_extras` 渲染。** 内核已无读者；
   若保留 `stall_s`，把它改成宿主看门狗的阈值来源。
5. **文档同步。** xusi 的 README / `docs/container-runtime.md` 里「入口 shim 起
   stall_watch」的说法已与 v2.10.x 不符，随本轮一起改。

---

## 附：相关文件

补丁与夹具在 `workspace/review-v2.10.2-20261203/`：

- `v2.10.2-review-fixes.patch`——19 文件 +325/−71，`git apply -p1`。
- `apply_edits.py`——在导出副本上逐条套用的脚本（原文各断言恰好一次）。
- `selftest-only.patch`——负对照用（只套测试，不套生产）。
- `clear_wall_probe.py`、`inbox_probe.py`、`serve_inproc_probe.py`——三个复现/验证夹具。

```bash
K=<内核导出目录>            # git -C <内核仓> archive 262a2f0 | tar -x -C <导出目录>
git -C <导出目录> init -q && git -C <导出目录> add -A && \
  git -C <导出目录> -c user.email=x@y -c user.name=x commit -qm base
git -C <导出目录> apply -p1 v2.10.2-review-fixes.patch
<venv>/bin/python -m xuseek selftest        # 在导出目录里跑：748/748
<venv>/bin/python tests/run_e2e.py          # 约 6–7 分钟
```
