# Windows 原生运行时（winsvc）

> 2026-12-06 实现并验收。xusi 在 WSL 里管理 Windows 原生 xuseek agent：
> 任务计划程序不是载体，WMI 进程创建才是。

## 1. 定位

`runtime="winsvc"` 的 agent 跑在 **Windows 侧**（不是 WSL 里），home 在
`D:\work\xusi\instances\agent-<id>`（WSL 视图 `/mnt/d/work/xusi/instances/agent-<id>`）。
xusi 仍然只在 WSL 跑，通过两座桥管理：

- **WSL interop**：`powershell.exe` / `python.exe` 绝对路径调用；
- **WMI**：`Invoke-CimMethod Win32_Process Create` 拉起 launcher（当前用户，
  不需要管理员）。

状态以**内核自己的事实账** `serve_ready` 行为准：该行存在且 pid 活着 =
`active`；launcher 还活着但尚未落账 = 启动中（`inactive`，创建验收继续等）。

### 为什么不用任务计划程序

本机非提权上下文里 `Register-ScheduledTask` 和 `schtasks /Create` 都返回
`Access is denied`；任务计划程序注册需要管理员。xusi 管理面跑在 WSL 用户
systemd 服务里，不应要求每次创建/删除都提权。WMI 进程创建对当前用户可用
（既有 Windows agent 78b9 的原生启动就是这条路），因此 winsvc v1 采用
「WMI + 自有 launcher」。

> 早期 xuseek2 的 `deploy/windows/install-task.ps1` 仍然保留给需要登录自启的
> 管理员手动部署；它已修掉两个真实 bug（`$Home` 与 PowerShell 只读自动变量
> 冲突、`conhost --headless` 不等待子进程），但 xusi winsvc **不依赖**它。

## 2. 前置条件

Windows 侧：

- Python ≥ 3.11（实测 `D:\work\xuseek-win-venv\Scripts\python.exe`，3.12.2）；
- `tzdata`（Windows 没有 IANA 时区库）；
- Git for Windows 的 `C:\Program Files\Git\bin\bash.exe`（内核 shell 工具需要
  POSIX shell；没有它内核不再退回 cmd.exe）；
- 当前 Windows 用户对 `D:\work\xusi\instances` 可读写；
- WSL interop 可用（能从 WSL 执行 `powershell.exe`）。

WSL 侧：

- `wslpath` 可用（WSL 自带）；
- `[winsvc]` 配置里的 PowerShell 绝对路径存在；
- 所选版本包的内核支持 Windows（当前用 `v2.10.33-wincmp`）。

## 3. 配置

`etc/xusi.toml`：

```toml
[winsvc]
home_root_wsl = "/mnt/d/work/xusi/instances"
home_root_win = 'D:\work\xusi\instances'
python = 'D:\work\xuseek-win-venv\Scripts\python.exe'
shell = 'C:\Program Files\Git\bin\bash.exe'
powershell = "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
schtasks = "/mnt/c/Windows/System32/schtasks.exe"   # 预留；winsvc v1 不使用
```

`home_root_wsl` 是管理面看到的位置，`home_root_win` 是同一目录的 Windows
写法；`instance_home(agent_id, "winsvc")` 用前者，launcher 内用后者。

## 4. 创建与生命周期

CLI：

```bash
python -m xusi create --name "WinAgent" --mission @mission.md \
  --brains fad0-power,fad0-economy --runtime winsvc \
  --source-version v2.10.33-wincmp --roots - --id 7e57
```

WebUI「新建 agent」的运行时下拉框有 **Windows 原生（WMI 托管）** 选项——
选中后与 systemd/docker/bare 走同一条 `agentops` 生命周期。

管理命令：

```bash
xusi status                    # 显示 Windows:active / Windows:inactive
xusi stop    agent-7e57
xusi start   agent-7e57
xusi restart agent-7e57
xusi mail    agent-7e57 "..."  # 落 facts 一行 mail；休眠中会被唤醒
xusi mailbox agent-7e57 --box inbox|outbox
xusi fs-list agent-7e57 [--path workspace]
xusi delete  agent-7e57        # 必须先 stop；home 进 D:\work\xusi\instances\.trash
```

创建验收：`spawn_and_verify` → WMI 拉起 launcher → 等待
`unit_state=="active"` **且** `serve_ready` 事实的时间晚于本次拉起时刻。
失败回滚会 `stop` + 注销注册表 + home 挪 `.trash`。

## 5. 目录布局

```
D:\work\xusi\instances\agent-<id>\
├── config.toml            # xusi 创建时渲染一次（含 [provision]）
├── run-agent.ps1          # xusi 每次 spawn 生成/刷新（不依赖内核部署脚本）
├── xuseek\                # 版本包解压出的实例私有源码副本
├── data\
│   ├── facts.db           # 内核事实账（WAL，Windows 侧持有）
│   ├── winsvc.launcher.pid
│   └── winsvc.exit
└── logs\
    ├── stdout.log
    ├── stderr.log
    └── launcher.log
```

`run-agent.ps1`：

- 设 `XUSEEK_HOME/XUSEEK_SHELL/PYTHONUTF8/PYTHONIOENCODING`，并把 venv 的
  `Scripts` 前插 `PATH`（agent 的 `python` 与内核同环境）；
- 用命名 Mutex `Local\xusi-winsvc-<home名>` 保证**同一 home 只有一个 launcher**
  （CLI start 与管理面 reconcile 并发时，输者直接退出）；
- 写 `data/winsvc.launcher.pid`，循环起
  `python -m xuseek --home <home> serve`（`-WindowStyle Hidden`，stdout/stderr
  重定向），`WaitForExit` 后写 `winsvc.exit` 和 `launcher.log`；
- **自动重启**：内核退出码 78（配置错误）不重启；其他退出（含大脑申请的
  `daemon_restart`，内核按契约 exit 0）按 2s→4s→8s…最多 60s 退避后重起，
  运行超过 60s 后退避复位。每轮日志轮转为 `*.log.prev`。

launcher 自身由 WMI 拉起，父进程是 WmiPrvSE，不占终端；Python 内核是它的
子进程（venv Python 下可能再出现一个 base Python 的 supervisor/body 子进程，
属正常）。

停止：先写 `data/winsvc.stop`（launcher 见旗后**不再拉起**）**和内核停机旗
`data/stop.request`**（内核 1s 一拍看见即消费 → 落 `daemon_stop` 事实 → 退出 0；
**不依赖控制台**，WSL 起的 Windows 进程没有控制台、CTRL_BREAK 投不进去），
3–4 秒退出；若内核不认停机旗（旧内核）或超时，再给内核 pid 发 `CTRL_BREAK`
（内核 SIGBREAK → 干净停），仍不行则 `Stop-Process -Force`，并按命令行兜底
清理同 home 的全部 python/supervisor/launcher 进程，最后删旗。删除要求先停止，
避免两步误删。

## 6. 邮件、文件与跨 OS SQLite

- **投信**：`xusi mail` 从 WSL 向 Windows 上的 `data/facts.db` 追加一行
  `mail`。内核的守护轮询账本，休眠中会被唤醒；实测第二封信 6 秒内回执。
- **读信**：`xusi mailbox --box inbox|outbox` 只读查询。
- **跨 OS 注意**：WSL 侧对 DrvFs 上的 WAL 库执行
  `PRAGMA journal_mode=WAL` 会 `disk I/O error`。`factsdb` 已对 winsvc home
  分流：读**先做快照副本再读**（直接跨 OS 打开正在被写的 WAL 库会拿到
  `database disk image is malformed`——曾让 `xusi start` 直接崩掉），
  写跳过 WAL 开关、保留 `busy_timeout`。写路径本机实测可用，但跨 OS 的
  SQLite 写锁不是强保证——不要把管理面投信当作高并发写通道，也不要在
  agent 运行时用外部工具直接改 `facts.db`。
- **判活不能只看 pid**：Windows 会回收 pid，且「已退出但句柄未释放」的进程
  `OpenProcess(pid)` 照样成功——只凭账本里的 pid 判活，会把已死的内核当成
  活的，管理面于是**静默跳过拉起**（agent 再也起不来）。现判据是
  `GetExitCodeProcess == STILL_ACTIVE(259)`，再加一道「进程出生时刻 ≤
  serve_ready 落账时刻」的关卡（分辨 pid 被回收后给了别的进程）。
- **文件通道**：`fs-*` 走 xusi 的开放区（`upload/` 可写、`workspace/` 只读），
  与 systemd/docker 完全一致。

## 7. 限制

- **v1 不支持跨载体切换**：`systemd`/`docker`/`bare` 之间可停止后切换；
  涉及 winsvc 的切换直接拒绝（home 在 Windows 盘、路径/环境/权限模型不同）。
  需要换载体时保留 id 重建：
  `xusi create --id <4hex> --runtime winsvc ...`（先备份/迁移 home）。
- **launcher 自带失败/自重启，但没有 Windows 登录自启**：非 78 退出按
  2s 起退避重起（大脑 `daemon_restart` 也走这条）；`xusi stop` 用
  `data/winsvc.stop` 抑制重启。Windows 登录自启仍可另行在启动文件夹放一个
  调用 `run-agent.ps1` 的快捷方式，但要注意 xusi 的期望态是 stopped 时
  不应自启。
- **agent 以当前 Windows 用户权限运行**（非管理员），`run_shell` 继承该
  权限；不要用 winsvc 跑需要管理员的操作。
- 版本包必须是 Windows 可用的内核；普通 Linux 版内核在 Windows 上会在
  shell/路径/依赖处失败。当前推荐 `v2.10.33-wincmp`。

## 8. 排障

1. `xusi status` 看 `Windows:active/inactive`；
2. `xusi events <id>` / `xusi sessions <id>` / `xusi mailbox <id> --box outbox`；
3. 看 `D:\work\xusi\instances\agent-<id>\logs\{launcher,stderr,stdout}.log`；
4. `serve_ready` 事实：`data/facts.db` 的 `type='serve_ready'` 行带 pid/version；
5. 确认没有旧进程：PowerShell 查 `python.exe` 命令行含该 home；
6. 确认 WSL interop：`/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe -NoProfile -Command "whoami"`；
7. WMI 创建失败：`Invoke-CimMethod Win32_Process Create` 的 `ReturnValue` 非 0；
   常见是路径/权限/命令引号；
8. 自动重启看 `logs/launcher.log` 的 `kernel exit=... restart in ...`；若应停
   未停，检查 `data/winsvc.stop` 是否存在、是否有旧 launcher 占着 Mutex。
9. 启动报「主池没有可用大脑」：旧手工 config 可能把 `api_key` 写成
   `env:某个变量`，依赖旧启动脚本注入；xusi launcher 只注入
   `XUSEEK_HOME/XUSEEK_SHELL/PYTHONUTF8/PYTHONIOENCODING`。用
   `xusi patch <id> --brains ...` 按密钥池重渲染大脑段，或换明文 key。

## 9. 验收记录（2026-12-06）

- `xusi create --id 7e57 --runtime winsvc --source-version v2.10.33-wincmp`：
  创建成功，`Windows:active`，内核 PID 落 `serve_ready`。
- `stop` 3.6s 干净退出；`start`/`restart` 后重新 `active`。
- `mail` 两封：第一封会话内回执；第二封在 `end_session(sleep_seconds=3600)`
  休眠中投递，6 秒内唤醒并回执。
- `mailbox --box inbox/outbox`、`fs-list/fs-write/fs-read/fs-delete` 全部通过。
- `xusi delete`：停进程、注册表移除、home 进 `.trash`，无残留 python。
- `tests/test_runtime_contract.py` 的契约包含 winsvc（手工跑 `missing()` = []；
  venv 未装 pytest，未跑 pytest 本体）。
- 测试 agent `agent-7e57` 验收后已删除。
- 现有 Windows agent 78b9 已于同日迁入 xusi：
  - 旧 home `D:\work\xusi\win-agents\researcher` 停进程后改名为备份
    `researcher.bak-20261206-204518`，状态复制到
    `D:\work\xusi\instances\agent-78b9`；旧路径保留为指向新 home 的 junction
    （使命里写死的 workspace 路径继续有效）；
  - 旧 config 的大脑 key 是 `env:XUSEEK_TEST_KEY`（旧手工脚本注入），迁入后
    用 `xusi patch agent-78b9 --brains fad0-power,fad0-economy` 按密钥池重渲染；
  - 旧 outbox/sessions/BOOT/交付文档、self 地址 `192.168.3.6:8631` 收信口
    均保留，`xusi status` = `Windows:active`；
  - `start_researcher.py` 已改为调用 `xusi start agent-78b9` 的包装器
    （旧脚本留 `.bak-20261206-xusi`）。
  - 迁移遗留：旧路径 junction 不在 agent home 内，删除 agent 时需手动移除；
    备份目录 `researcher.bak-20261206-204518` 由管理员手动清理。
- launcher 重启循环/单实例/stop 旗实测：强杀内核整树（不设旗）后 2 秒由同一
  launcher 拉起（新 `serve_ready` / 8631 恢复）；`xusi stop` 写旗后 5 秒仍
  inactive；CLI start 与管理面 reconcile 并发只留一个 launcher（Mutex）。
- venv/home 已统一到 `D:\work`：venv `D:\work\xuseek-win-venv`，home 根
  `D:\work\xusi\instances`；旧 `D:\xusi` 空目录仍在，管理员可手工删除。
