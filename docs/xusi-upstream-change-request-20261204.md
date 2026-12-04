# xusi 上游修改建议（基于 `702c3d3`）

- 提交：`702c3d3 配套内核 v2.10.25：serve 单一入口 / 薄发送器 / 创建地板 2.10.20`
- 环境：WSL Ubuntu / Python 3.12 / Docker 29.1.3 / 内核包 `xuseek v2.10.21`
- 结论：新版对无启动器内核的适配已经正确；但 `systemdctl.py` 的函数缺失会让 systemd 运行时与 `doctor` 直接崩溃，docker 首次构建还有一个墙内必现的 ghcr 挂死点。

## 概要

| 优先级 | 文件 | 问题 | 影响 |
|---|---|---|---|
| **P0** | `xusi/systemdctl.py` | Runtime 协议函数与 `manager_running` 缺失 | `python -m xusi doctor` 直接 AttributeError；systemd agent 的 create/start/stop/status/delete 全部 NameError |
| **P1** | `xusi/dockerctl.py` + 内核 Dockerfile | `COPY --from=ghcr.io/astral-sh/uv` 首次构建墙内静默挂死 | 新版本第一次 `create --runtime docker` 可能卡满 30 分钟构建超时 |
| P2 | `xusi/__main__.py` (`cmd_doctor`) | “运行中的 agent 单元”只数 systemd 单元 | 有容器 agent 在跑时仍显示 0，误导排障 |

---

## P0：`xusi/systemdctl.py` 丢失 Runtime 协议函数（阻塞）

### 现象

```text
$ python -m xusi doctor
...
AttributeError: module 'xusi.systemdctl' has no attribute 'manager_running'
```

systemd 运行时同理：`spawn_agent()` 内部第一行就调用 `unit_state(unit)`，但该函数不在模块里——新建 systemd agent 会 `NameError`。

### 证据

当前 `xusi/systemdctl.py`（702c3d3，111 行）只有：

```
_run / spawn_agent / stall_timer_remove
```

但调用面远不止这些：

- `xusi/systemdctl.py:53`：`spawn_agent()` 内 `if unit_state(unit) == "active":`
- `xusi/__main__.py:361`：`mgr_running = systemdctl.manager_running()`
- `xusi/agentops.py` 的 Runtime 分派（`_rt(agent)` 默认返回 `systemdctl`）大量调用：
  `rt.unit_state` / `rt.unit_brief` / `rt.unit_load_state` / `rt.main_stopped` /
  `rt.kill_signal` / `rt.stop` / `rt.restart` / `rt.reset_failed` / `rt.journal_tail`
  —— 见 `agentops.py:649,665,680,747,749,753,756,766,776,785,787,797,903,936,941,1055,1118-1124,1476-1493`

### 根因（可定位到具体提交）

`git log -S "def unit_state" -- xusi/systemdctl.py` 显示：

```
96dc60e 管理面配套内核 v2.9.133：创建地板、就绪标记、OS 看门狗
a05b688 ...
```

```text
git diff --stat 96dc60e^ 96dc60e -- xusi/systemdctl.py
 1 file changed, 22 insertions(+), 222 deletions(-)
```

`96dc60e`（2026-12-03）在改 spawn/看门狗时把 **222 行**一起删了，其中包括：
`_stall_timer_files / ensure_stall_timer / unit_state / unit_brief / unit_load_state /
unit_property / stop / restart / main_stopped / kill_signal / reset_failed /
manager_running / journal_tail`。
父提交 `a05b688` 的文件是完整的。之后 `2f4e066`、`9dc50a2`、`702c3d3` 都没把函数补回来。

### 建议修改

1. **从 `a05b688:xusi/systemdctl.py` 恢复上述协议函数**：
   `unit_state / unit_brief / unit_load_state / unit_property / stop / restart /
   main_stopped / kill_signal / reset_failed / manager_running / journal_tail`。
   `_stall_timer_files`、`ensure_stall_timer` 是已退役的旧看门狗，可不恢复；
   `spawn_agent` 保留 702c3d3 的新版本——它已经正确实现
   `cd 源码根 && exec python3 -m xuseek --home … serve`。
2. **补 `manager_running()`**（`barectl.manager_running()` 恒 True 只适用于 bare；
   systemd 版需要看 `xusi.service` 本身）：

```python
def manager_running() -> bool:
    """管理面自身（xusi.service）是否在跑——doctor 的端口三态判据。"""
    try:
        return unit_state(MANAGER_UNIT) == "active"
    except SystemdError:
        return False
```

3. **加一个协议面回归测试**，防止再次误删：

```python
# tests/test_runtime_surface.py
from xusi import systemdctl

REQUIRED = [
    "unit_state", "unit_brief", "unit_load_state", "unit_property",
    "stop", "restart", "main_stopped", "kill_signal", "reset_failed",
    "manager_running", "journal_tail", "spawn_agent", "stall_timer_remove",
]

def test_systemdctl_runtime_surface():
    missing = [n for n in REQUIRED if not hasattr(systemdctl, n)]
    assert not missing, f"systemdctl 缺少 Runtime 协议函数: {missing}"
```

### 验证

```bash
python -m xusi doctor        # 不应再 AttributeError
python -m xusi status        # systemd 存量 agent 应能正常显示
# 新建一个 systemd agent（或对存量执行 stop/start）验证 spawn 不再 NameError
```

---

## P1：docker 首次构建可能被 `ghcr.io` 的 uv 阶段挂死

### 现象

内核包 `xuseek-v2.10.21.zip` 的 `Dockerfile` 有：

```dockerfile
COPY --from=ghcr.io/astral-sh/uv:latest /uv /bin/uv
```

在墙内首次 `xusi create --runtime docker`（镜像 tag 不存在、触发构建）时，
buildx 解析 `COPY --from=ghcr.io/...` **不走 daemon 的 registry-mirrors、也没有超时**，
会静默挂死；实测 `docker pull ghcr.io/astral-sh/uv:latest` 超过 5 分钟无进展。
`compose build` 的超时是 1800s，用户会看到 create 卡半小时。

`xusi/dockerctl.py:113` 的 `_prepull_bases()` 目前只解析 `FROM` 行，不覆盖
`COPY --from=` 的镜像引用，所以预热也救不了它。

### 建议修改（二选一或都做）

**A. 预热 `COPY --from` 镜像（最小改动，推荐先做）：**

```python
text = df.read_text(encoding="utf-8", errors="replace")
bases = []
for ln in text.splitlines():
    # ... 现有 FROM 解析 ...
    pass
for m in re.finditer(r"COPY\s+--from=([^\s]+)", text):
    img = m.group(1)
    if "/" in img or ":" in img:       # 排除 --from=0 这类阶段序号
        bases.append(img)
for img in dict.fromkeys(bases):
    subprocess.run(["docker", "pull", img], timeout=180, check=False)
```

**B. 提供“跳过 uv 段”的逃生开关（ghcr 完全不可达时）：**

- 配置项（如 `[manager] docker_skip_uv = true`）或环境变量 `XUSI_DOCKER_NO_UV=1`；
- 构建前把实例 Dockerfile 的 `COPY --from=ghcr.io/astral-sh/uv` 行去掉
  （内核零第三方依赖，不需要 uv；大脑要 uv 时容器内 `pip install --user uv`）：

```python
def _strip_uv_copy(df: Path) -> None:
    text = df.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines(keepends=True)
    kept = [ln for ln in lines
            if not re.match(r"\s*COPY\s+--from=ghcr\.io/astral-sh/uv", ln)]
    if len(kept) != len(lines):
        df.write_text("".join(kept), encoding="utf-8")
```

**长期更干净的做法**：内核 Dockerfile 把 uv 做成可选阶段（例如
`ARG UV_IMAGE=""` + 单独 Dockerfile/构建变体），或文档明确要求先
`docker pull` 镜像站上的 uv 副本。当前 xusi 侧加 A+B 即可闭环。

### 验证

- 清掉 `xuseek:v2.10.21` 镜像后重新 `create --runtime docker`，应在可接受时间内完成；
- 网络阻断 ghcr.io 时，A 失败但 B 仍能构建出可运行镜像（内核不用 uv）。

---

## P2：`doctor` 的“运行中的 agent 单元”不统计容器 agent

### 现象

有 docker agent 在跑（`docker ps` 显示 `Up (healthy)`）时：

```text
[INFO] 运行中的 agent 单元：0 个
```

### 原因

`xusi/__main__.py` 的 `cmd_doctor` 用
`systemctl --user list-units "xusi-a-*"` 计数，只覆盖 systemd 运行时。

### 建议

- 改为遍历注册表，按 `_rt(agent).unit_state(unit) == "active"` 统计（systemd + docker + bare 统一）；
- 或最小改动：把文案改成“运行中的 systemd agent 单元”，避免误导；
- 可在同一处顺带打印容器数（`docker ps` 计数）作为 INFO。

---

## 附：本地临时补丁（供上游对照）

本机部署在 702c3d3 上临时做了三件事，均未提交：

1. `systemdctl.py`：从 `a05b688` 恢复 Runtime 协议函数 + `manager_running`（本建议 P0）；
2. `dockerctl.py`：`_prepull_bases` 解析 `COPY --from`（P1-A）；
3. `dockerctl.py`：`XUSI_DOCKER_NO_UV=1` 时去 uv 段（P1-B）。

已实测：`xusi doctor` 全绿；v2.10.21 容器 agent 的 create / restart / status /
events / sessions / mailbox / boot / fs 全部正常。上游修掉 P0/P1 后，这三处本地补丁即可删除。
