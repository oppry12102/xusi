# daemon 接口归一化架构设计：最小端口 + 门面

> 2026-12-19 · 整理自当日 daemon 接口架构讨论
> 性质：历史设计方案留档。该方案提出后，当天后续讨论进一步转向 **LLM-first continuation 架构**（LLM 通过 `session_end.continuation` 决定下一次何时、因何醒来；daemon 退化为通用等待 + 执行器）。本文保留“daemon 端口化与门面化”这一版 idea，供接口设计参考；与现役 v2.10.47 的差异见文末。

## 一句话

**最本质的 daemon 接口 = “生命周期 + 一个事件等待 + 一个持久化状态机”；它和外界只交换：
`SessionOutcome`（控制结果）、`InputSource`（信号入口）、`facts/delivery`（持久状态与信号谓词）、`Supervisor`（OS 生命周期）。
除此之外的细节都不应该出现在 daemon 的接口里。**

---

## 一、核心模型

从本质上看，daemon 不应该是一个“知道 `agent`、`inbox_store`、`facts`、`delivery` 所有具体实现”的总控类，而应该是一个**只依赖最小端口（port）的持久化调度器**。这样既能继续缩小耦合，又能让以后新增输入源、会话执行器、状态存储时不改 daemon 主体。

用最小化的 ports & adapters（六边形）思想，但**只设必要端口，不引入插件框架**：

```
                    ┌─────────────────────────────┐
OS / systemd / 容器 │ start() / stop() / on_exit   │
                    └──────────────┬──────────────┘
                                   │
                         ┌─────────▼─────────┐
                         │   Daemon core     │
                         │  持久化状态机      │
                         │  wait_event       │
                         └──┬──────┬──────┬──┘
                            │      │      │
              ┌─────────────┘      │      └──────────────┐
              ▼                    ▼                     ▼
       SessionRunner        InputSource(s)         State/Signal Port
       (agent.py)           (inbox_store.py)       (daemon_facts + delivery)
              │                    │                     │
              └──────写入/读取─────┴────── facts.db ──────┘
                              唯一持久化真相
```

daemon 核心只依赖 4 个最小抽象：

| 端口 | 方向 | 最小契约 |
|---|---|---|
| `SessionRunner` | daemon → agent | `run(*, should_stop, opening) -> SessionOutcome` |
| `InputSource` | inbox/adapter → daemon | `start(wake_callback)` / `stop(timeout)` / `alive()` |
| `State/Signal` | daemon ↔ facts/delivery | 读状态/决策 + 写 daemon 事实；查未送达信号 |
| `Supervisor` | daemon → OS | `ready()` / `stopping()` / `watchdog()` |

---

## 二、接口具体长什么样

### 1. Daemon ↔ Agent：只交换“控制结果”，不交换会话全文

当时 daemon 虽只调 `agent.run_session`，但返回值是很大的会话结果 dict（rounds、成本、上下文、stop/restart 等混在一起），daemon 只用到其中几个控制字段。

更好的契约是定义一个很小的 `SessionOutcome`：

```python
@dataclass(frozen=True)
class SessionOutcome:
    session_id: str | None
    sleep_seconds: float | None = None
    stop: bool = False
    restart: bool = False
    delivered_n: int | None = None
    ended_by_brain: bool = False
```

- daemon 只依赖这 6 个控制字段；
- 会话详情（messages、usage、成本、rounds、stop_reason 全文）继续写进 `session_end` 事实与 `data/sessions/<id>.json`，**不进入 daemon 的接口**；
- `should_stop: Callable[[], bool]` 作为协作式取消令牌，保持 `_stop.is_set` 的最简形式；
- `opening: str` 仍由调用方传入，agent 不需要知道 `daemon_facts.opening` 的存在；
- 会话崩溃由 agent 自己捕获并返回空/最小 outcome，daemon 不处理 session 内部错误。

接口可以只是：

```python
class SessionRunner(Protocol):
    def __call__(
        self,
        *,
        should_stop: Callable[[], bool],
        opening: str,
    ) -> SessionOutcome: ...
```

以后增加不同类型的执行器（单步执行器、子 agent runner、远程 worker runner）都只要返回 `SessionOutcome`，daemon 主体不动。

### 2. Daemon ↔ InputSource：输入适配器自己管线程/游标/轮询

当时 daemon 仍知道 `inbox_store.start(stop, on_mail=..., poll_s=lambda: _MAIL_POLL_S)` 甚至线程对象，这是输入实现细节泄漏。

更好的接口：

```python
class InputSource(Protocol):
    def start(self, wake: Callable[[], None]) -> None: ...
    def stop(self, timeout: float | None = None) -> None: ...
    def alive(self) -> bool: ...
```

- daemon 只负责 `start(wake)` / `stop` / `alive` 监督；
- 收信线程、游标、轮询间隔、错误重试全部归 `inbox_store` / 具体 adapter；
- adapter 写入 `facts.mail` 后调用 `wake()`；daemon 不关心信号来自 `inbox.jsonl`、HTTP 队列、文件 watcher 还是 cron；
- 以后加一个 `WebhookInput` / `QueueInput` / `CronInput`，只要实现三方法 + 写事实 + `wake()`，daemon 不需要任何改动；
- daemon 的 `_ensure_inbox()` 可泛化成 `_ensure_inputs()`，甚至支持多个 input sources。

### 3. Daemon ↔ State/Signal：所有状态事实集中到 `daemon_facts` 门面

当时 daemon 直接 `facts.safe_append(...)` 写以下事实，说明 daemon 仍知道具体事实类型/schema：

- `serve_ready`
- `daemon_stop`
- `daemon_error`
- `config_reload_failed`
- `daemon_restart`
- `session_crash`（已归 agent）

更好的边界：

- **daemon 不直接 import `facts`**；
- 所有 daemon 产生/消费的事实都通过 `daemon_facts` 门面：

```python
daemon_facts.mark_ready(pid, version)
daemon_facts.mark_stop()
daemon_facts.record_error(e)
daemon_facts.record_reload_failed(err)
daemon_facts.record_restart(session_id)
daemon_facts.last_result()
daemon_facts.entry_action(...)
daemon_facts.after_session_action(...)
daemon_facts.opening()
```

- 信号/送达读取单独保留 `delivery` 门面：

```python
delivery.position()
delivery.first_undelivered(pos, parked=False, mail_only=False)
delivery.floor_after(outcome)
```

- daemon 只做状态转移和调用；事实类型命名、字段、去重、观测归 `daemon_facts`。

这样未来换存储（SQLite→其他 append log）、加事实类型、改字段，只动 `daemon_facts/delivery/facts`，daemon 核心不变。

### 4. Daemon ↔ Supervisor/OS：保持 notify 端口

`notify` 当时已经是极简三函数，建议保持为可注入端口：

```python
class Supervisor(Protocol):
    def ready(self) -> None: ...
    def stopping(self) -> None: ...
    def watchdog(self) -> None: ...
```

- daemon 不自己起心跳线程；
- systemd/容器/测试 stub 都可替换；
- `Daemon.start()/stop()/on_exit` 作为最外层生命周期 API，保持稳定。

---

## 三、Daemon 主体因此变成什么

理想状态下，`daemon.py` 核心只包含：

1. 生命周期：`start()` / `stop()` / `on_exit`
2. 等待原语：`wait_event(deadline, sources=[wake, stop, timer])`
3. 状态转移：

```text
state = derive(facts/delivery)
action = entry_action(state)
→ run_session / park / sleep
result = session_runner(...)
action = after_session_action(result, pending)
→ park / run / restart / sleep
```

4. watchdog 只由控制线程等待期与 session runner 进度发
5. 不 import `agent` / `inbox_store` / `facts` 的具体实现；只拿注入的端口

构造方式可以是：

```python
Daemon(
    runner=agent.run_session,
    inputs=[inbox_store.InboxSource(...)],
    facts=daemon_facts,
    delivery=delivery,
    supervisor=notify,
    on_exit=...,
)
```

默认装配放在 `serve` / composition root，而不是写死在 daemon 类内部。

---

## 四、为什么这是“简单、解耦、可扩展”的最好平衡

### 简单

- 只有 4 个端口，不引入事件总线/依赖注入框架/消息队列；
- 端口都是普通函数或 3 个方法的小 protocol；
- 事实账仍是唯一跨迭代状态，没有新持久化层。

### 解耦

- daemon 不知道：收信文件、游标、轮询间隔、线程对象、会话存档、成本、模型、summary；
- inbox 不知道：何时跑会话、什么规则唤醒；
- agent 不知道：daemon 的循环/sleep/stop 状态机，只接收 `should_stop` + `opening`；
- 未来更换输入源、会话执行器、状态存储、supervisor，都只替换 adapter。

### 可扩展

扩展路径非常直接：

- 新输入源 → 写事实 + 调 `wake()` + 实现 `InputSource`；
- 新执行模式 → 实现 `SessionRunner` 返回 `SessionOutcome`；
- 新信号类型 → 写 facts + 扩展 `delivery.first_undelivered` 谓词；
- 新观测/调度策略 → 改 `daemon_facts` 纯决策函数；
- 新部署 supervisor → 替换 `Supervisor` adapter。

而不是每加一项功能就往 `daemon._loop` 里塞 if，或让 daemon 直接 import 新模块。

---

## 五、建议的落地顺序

1. **先定义 `SessionOutcome` 并让 agent 返回它**（保留 `run_session` 兼容入口；daemon 只读这 6 个字段）；
2. **把 `inbox_store` 封装成 `InputSource` 对象**：`start(wake)`/`stop`/`alive()`；daemon 只持有 `inputs`，删掉 `_MAIL_POLL_S`/线程细节；
3. **daemon 的所有事实写入移到 `daemon_facts` 门面**，daemon 删除 `from . import facts`；
4. **Daemon 构造函数注入依赖**（默认给真实实现，serve 处显式装配）；
5. **完成 `entry_action`/`after_session_action` 纯函数化**，`_loop` 只执行动作；
6. 用 fake `SessionRunner` / fake `InputSource` / fake Supervisor 做单元测试；e2e 保持不变。

---

## 六、后续演化与现役状态（附注）

该方案在当天下午先被实现为 daemon 端口化与门面化，但随后讨论指出：**它仍是“内核为中心、LLM 在边缘”**——daemon 继续解释 stop/park/restart/sleep 等控制字段，控制反转没有真正完成。

随后收敛出的 LLM-first continuation 架构成为现役主线：

- LLM 通过 `end_session` 留下一份扁平、一次性的 `continuation`（`action` / `wake_at` / `wake_on`）；
- daemon 不再有 `SessionOutcome` 的 stop/sleep/restart 控制字段解释器，只是“等待 trigger → 调 runner → 执行 continuation”的事件循环；
- 无 continuation 时落机械默认：`run / 600s / 任意新事件`；
- 之后 Plan B 进一步把 LLM 输入收成事件指针/路径指针，正文由 LLM 自己读 facts/文件；
- 进程启动一律 boot，首口附一行 `boot_note` 机器事实。

在 v2.10.47 现役代码中，这版端口化 idea 保留了以下结构：

| 保留 | 位置/形式 |
|---|---|
| Daemon 可注入 runner/sources/signals/supervisor | `xuseek/daemon.py` `Daemon.__init__` |
| 输入源统一生命周期 `start(wake) / alive() / stop()` | `inbox_store.InboxSource`、`inbox_server.InboxSupervisor` |
| 默认装配放在 serve / composition root | `xuseek/serve.py` `serve_daemon_only()` |
| daemon 事实写入集中门面 | 模块级 `mark_ready/mark_stop/record_error/record_reload_failed/record_restart` 等（`daemon_facts.py` 已并入 `daemon.py`） |

已随架构演进删除或替换的部分：

- `SessionOutcome` 控制契约 → 改为 `session_end.continuation` + runner 返回 dict 中的 `continuation`；
- `entry_action` / `after_session_action` 策略函数 → 删除，控制权归 LLM；
- `park` / `stop_requested` / `requested_sleep_seconds` 等旧控制字段 → 删除（仅 xusi 侧保留旧事实兼容读取）；
- 独立的 `daemon_facts.py` → 并入 `daemon.py`；
- daemon 对 `facts/delivery/agent` 的默认导入仍在，端口注入主要用于测试替换，而非强制隔离。
