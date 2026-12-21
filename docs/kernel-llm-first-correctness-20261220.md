# 内核 LLM-first 最小正确集修订（2026-12-20）

> 基线：`v2.10.48`（`27fa837`）  
> 范围：基线之后的本次工作区修订，不是此前 46 个上游提交的总变更日志  
> 原则：**机器是身体，大脑是主体；简单不是少功能，而是每项职责只留在正确的一层。**

## 1. 背景与目标

本轮从一轮代码评审出发，但没有逐条恢复旧兼容、旧重试和旧迁移机制，而是重新按以下边界裁决：

- **机器必须做**：协议与标量校验、原子写、并发互斥、数据完整性、资源与进程边界。
- **LLM 自己做**：语义判断、判重、供应商异常适配、恢复策略、世界文件迁移。
- **部署面做**：运行环境、代理桥接、服务起停和版本升级通知。
- **观察面做**：新旧历史数据的展示归一，不改写内核账本。

目标不是让机器“更能自动恢复”，而是让错误停在正确的层：机器保证事实不丢、协议有效、写入原子、进程可死；其余判断交还 LLM。

## 2. 配置：原子热重载与严格标量

涉及：`xuseek/config.py`

### 2.1 热重载不再生效零可用脑配置

`reload_config()` 现在先完整加载候选配置，再决定是否替换现役 `_CFG`：

- TOML 写坏：抛错，保留旧配置；
- 文件暂缺、为空或没有任何可用脑：抛错，保留旧配置；
- 至少一个可用脑且解析合法：下一口生效。

实现只有一道门：候选配置无可用脑时不赋值。没有分别为空文件、文件暂缺、编辑器原子替换增加恢复分支。

启动期行为不变：`serve` 缺配置或没有可用脑仍返回 `EX_CONFIG=78`。

### 2.2 标量只接受真实 TOML 类型

| 字段 | 接受 | 拒绝 |
|---|---|---|
| `temperature` | 有限数值；`""` 或不写该键时不传参数 | 字符串数字、布尔、NaN/inf、`default`/`omit`/`none` 别名 |
| `timeout` | 非布尔的有限正数 | 0、负数、字符串、布尔、NaN/inf |
| `vision` | TOML `true` / `false` | `"false"`、0/1 等需要猜测真假的值 |

这里只校验机械形状。机器仍不判断模型是否真正具备视觉能力；能力声明归管理员，选择归 LLM。

## 3. 唤醒：从通用条件 DSL 收敛为白名单

涉及：`xuseek/tools.py`、`xuseek/daemon.py`、`xuseek/delivery.py`

`wake_on` 不再公开任意顶层字段等值匹配，也不再接受 `n`、任意 `from` 或自定义键。公开契约只剩：

| 写法 | 含义 |
|---|---|
| `[{}]` | 任意新 `mail` / `bell` |
| `[{"type":"mail"}]` | 任意新信 |
| `[{"type":"bell"}]` | 任意新铃 |
| `[{"type":"mail","from":"admin"}]` | 仅管理员来信；停机驻留使用 |
| `[]` | 不响应事件，只靠定时 |

数组多元素仍是 OR；`wake_on=None` 仍等价 `[{}]`。

`end_session()` 与 daemon 共用 `delivery.valid_wake_on()` 这一份纯校验：

- LLM 传非法条件：工具当场返回错误，不结束会话；
- daemon 内部遇到非法条件：响亮抛错，不再静默跳过并形成永久沉睡。

需要更细的事件筛选时，先按白名单唤醒，再由 LLM 自己读 facts 判断；不把业务过滤塞回调度器。

## 4. 异常交接：只递事实，不新增恢复状态机

涉及：`xuseek/daemon.py`、`xuseek/agent.py`

### 4.1 通用异常结局交接

上一口未以 `end_session` 正常收尾时，下一口 opening 会收到一行的机械事实，包含上一口的会话号和 `stop_reason`，例如 `empty_output`。

这适用于空产出、LLM 调用错误和会话崩溃，不为某一种结局另建分类、重试或退避框架。原有默认节律 `600s / 任意新事件` 不变。

### 4.2 空产出仍不做语义故障转移

HTTP 200 的 `output` 继续原样返回。脑池只在异常时按池序转移，不判断 `output=[]`、仅 reasoning 或正文为空是否“有效”。

LLM 可以在下一口读事实、报告问题或提议管理员调整池序；机器不自动替它判断空产出的含义。

### 4.3 送达读账失败仍响亮终止本口

送达位置不确定时继续执行可能造成漏办或重复动作。因此 SQLite/I/O 错误仍走 `session_crash` 和既有默认节律，没有增加局部降级、隐藏重试或第二套送达状态。

### 4.4 系统提示路径统一为 POSIX 形式

BOOT、summary、初心、经验库、种子源和技能路径现在以完整 `.as_posix()` 路径注入，避免 Windows 反斜杠与手工拼接斜杠混用，便于 Git Bash 和 Python 直接读取。

## 5. 地址簿：一个跨进程写事务

涉及：`xuseek/peers.py`

`set_id()` 与 `add_peer()` 现在共用同一个 `_transaction()`：

1. 打开 `workspace/peers.lock` sidecar；
2. 用现有 `compat.lock_fd` 加跨进程独占锁；
3. 在锁内读取地址簿；
4. 修改；
5. 原子替换 `peers.json`；
6. 解锁并关闭 fd。

既有固定 `peers.tmp` 只会在锁内使用。没有引入新数据库、新地址簿服务或第二套存储。

验证使用四个真实进程并发写入 40 个不同联系人，全部保留，未出现覆盖丢失或临时文件竞争。

## 6. 观察面与工具输出

### 6.1 WebUI 投信回执

涉及：`deploy/console/xuseek_console/webui/index.html`

前端成功判断从已经退役的 `r.posted` 改为当前后端契约 `r.ok`。只有失败时才保留输入框，避免实际成功后误报失败并重复投递。

页面教学同步改为公开命令 `python3 -m xuseek send`。

### 6.2 新旧外发历史在观察面合并

涉及：`deploy/console/xuseek_console/app.py`

`/v1/outbox` 分别读取：

- 新 `sent(to="admin")` 行；
- 旧 `outbox` 行。

观察面按账本行号排序后应用 limit。内核发信路径和账本格式不变，也不做原地数据迁移。

### 6.3 toolout GC 只认完整内核文件名

涉及：`xuseek/tools.py`

清理模式由宽泛的 `[0-9]*.log` 改为：

```text
^[0-9]+-[0-9]+\.log$
```

即真实生成的 `<time_ns>-<pid>.log`。例如 `12345-notes.log` 这类用户文件，即使数字开头，也不会被当作内核日志删除。

## 7. 代理与升级迁移：明确不恢复旧机制

涉及：`xuseek/httpclient.py`、`xuseek/config.template.toml`、`README.md`、`docs/release-checklist.md`

### 7.1 代理

传输层只接受 `http://` 代理。错误文案现在明确指出：SOCKS 应由部署侧桥接。

没有恢复内核 `socks5` / `socks5h` 协议实现。既有 SOCKS 配置需要在部署或 LLM 层自建 HTTP↔SOCKS 桥接。

### 7.2 旧 temperature 别名

`default` / `omit` / `none` 不做解析迁移。升级时删除该键，或写 `temperature = ""`。

### 7.3 旧 `workspace/inbox.jsonl`

内核不自动重放旧 inbox 文件。升级通知必须告诉 LLM：

1. 读取旧文件和既有判重记录；
2. 自己判断哪些信尚未办理；
3. 决定需要执行的动作；
4. 完成后自行归档旧文件。

这样既保留旧数据，也避免机器把已处理信件当新信重复执行。

### 7.4 严格工具 JSON 不变

工具参数仍只走 `json.loads()`。畸形参数回给 LLM 自修；没有恢复 Kimi 专用的重复 JSON 解析分支。

## 8. Windows 部署与测试设施

### 8.1 Windows smoke 回到公开部署契约

涉及：`deploy/windows/smoke_test.py`

- 回执教学改为 `python3 -m xuseek send`；
- 删除对已删除模块 `xuseek.tools.shell` 的导入；
- 不再维护第二套杀树测试，杀树由 canonical selftest/e2e 覆盖；
- smoke 自身 stdout/stderr 也显式配置 UTF-8，避免只给 serve 子进程传 UTF-8 环境、主进程却在 GBK 控制台打印 `✓` 时崩溃。

### 8.2 可选停摆探针跨平台化

涉及：`deploy/healthcheck/session-watchdog.py`

重启命令由 `os.execvp()` 改为 `subprocess.call()`，使命令退出码在 Windows 与 POSIX 上都能正确返回。

### 8.3 测试不靠跳段变绿

本次同步修正了 Windows/POSIX 测试契约：

- 文件锁统一通过 `compat.lock_fd` 验证；
- 杀树探针记录真实 Python 子进程 PID；Windows 用 `tasklist` 查活，POSIX 用 `os.kill(..., 0)`；
- 0600 只在 POSIX 上断言，Windows 权限仍归 OS/ACL；
- 端口占用用不启用 `SO_REUSEADDR` 的真实占用 socket；
- `sd_notify` 在具备 `AF_UNIX` 时验证真实报文，其它平台验证既有 no-op 契约；
- 路径比较统一规范化分隔符；
- 防重复送达改查精确的 `mail#n` / `bell#n` 指针，不再只查正文缺席；
- e2e 终末长睡、S0 入队和 S6 时窗消除脚本兜底竞态，并记录 fallback 请求序号与场景。

## 9. 明确没有引入的机制

本轮没有新增：

- 空产出语义识别或自动切脑；
- Kimi 专用参数解析；
- 内核 SOCKS 协议实现；
- 旧 inbox 自动迁移框架；
- temperature 别名兼容层；
- 送达错误局部重试状态机；
- 新配置项、新守护线程、新存储层。

保留的必要复杂只有两类：地址簿跨进程锁和唤醒条件单点校验。它们分别保证数据不丢和进程不永久沉睡，属于 LLM 无法替代的机械职责。

## 10. 验证结果

验证日期：2026-12-20。

| 验证 | 结果 |
|---|---|
| Windows 完整 selftest | **674 项检查，0 失败；未跳过任何段** |
| Windows 兼容矩阵 | **14/14 通过** |
| 完整 Windows e2e | **全部通过，212 秒；`fallbacks=0`** |
| Python 编译检查 | 通过 |
| `git diff --check` | 通过 |
| Windows 原生真实智能体 smoke | **7/7 通过** |
| GBK 默认控制台入口 | 不再出现 `UnicodeEncodeError` |

真实智能体 smoke 使用隔离 home 和真实 `fad0/auto`，不是 mock，覆盖：

1. `serve_ready` 落账；
2. 收信口监听；
3. peer POST 200 并落 facts `mail` 行；
4. 管理员投信；
5. LLM 通过 `python3 -m xuseek send` 回执；
6. serve 退出码 0；
7. `daemon_stop` 干净停机事实。

测试实例已全部退出，未触碰在役实例。

## 11. 当前边界与后续事项

- 本轮修改尚未提交、打包或部署。
- 当前环境没有可用 Linux 运行时，因此本轮未执行 Linux 侧测试；发布前仍需补跑 Linux selftest/e2e。
- 真实 Windows smoke 使用测试脑和隔离实例，不等同于生产流量验收。
- 以下既有问题不属于本轮引入，也未在本批扩大处理：
  - HTTP 代理绝对 URI、`NO_PROXY` 的 host:port 与收信 token 风险；
  - 未认证慢连接造成的收信线程资源风险；
  - `stop.request` 启动清理竞态。

## 12. 一句话总结

**这次修订不是把旧机制加回来，而是把职责放回原位：机器只做可靠的身体，LLM 重新成为判断、迁移和恢复的主体。**
