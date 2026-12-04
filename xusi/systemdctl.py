"""systemd 用户单元操控：agent 的进程生命周期全部交给 systemd —— 掉线保护 =
Restart=always，掉电/崩溃/误杀自动拉起，manager 重启后按期望态 reconcile。

只做子进程封装，不含业务。所有调用带超时，失败抛 SystemdError（带 stderr 摘要）。
"""
from __future__ import annotations

import os
import shlex
import subprocess
from pathlib import Path
from typing import Any

MANAGER_UNIT = "xusi.service"

# 默认 PyPI 镜像：本机直连 pypi.org 不可达（DNS 通但 TCP/TLS 握手挂死），
# 大脑 `pip install --user` 自装依赖时会卡在网络层分钟级。spawn 时经
# systemd-run --setenv 注入（内核自己不装包，只给大脑工具环境用）。
# 覆盖：env XUSI_UV_INDEX_URL（也同步设 PIP_INDEX_URL 兜底 pip 回落路径）。
# 设空串 = 关镜像，回退到 pypi.org（不保证可达）。
DEFAULT_UV_INDEX_URL = "https://pypi.tuna.tsinghua.edu.cn/simple"


class SystemdError(RuntimeError):
    pass


def _run(cmd: list[str], timeout: float = 30) -> str:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as e:
        raise SystemdError(f"命令超时：{' '.join(cmd[:3])} …（{e.timeout}s）") from e
    if r.returncode != 0:
        err = (r.stderr or r.stdout or "").strip().splitlines()
        raise SystemdError(err[-1] if err else f"exit {r.returncode}: {' '.join(cmd[:4])}")
    return r.stdout


def spawn_agent(unit: str, source_dir: str, home: str, *,
                version: str = "") -> None:
    """以瞬态单元拉起一个 agent（Restart=always → 崩溃自动重启）。

    version：Runtime 协议对齐项（dockerctl 用它拼镜像 tag）；systemd 用它判
    内核是否支持 sd_notify 门控（当前创建地板 ≥2.10.20 恒有）。
    TimeoutStopSec=20 > xuseek daemon 的 10s 优雅停窗，保证轮边界落盘后再退。
    PyPI 镜像经 --setenv 注入（大脑自装依赖用，见 DEFAULT_UV_INDEX_URL）。
    看门狗 = systemd 原生 `WatchdogSec`：daemon 发 sd_notify 心跳，超时无心跳
    即由 systemd 杀掉并按 Restart 拉起；内核不再自带 stall timer/脚本。

    启动路径 = 一个显式动作（内核契约 v2.10.20）：cwd=源码根、`exec serve`；
    serve 首启物化世界（幂等），配置错误按 78 交 OS。
    """
    if unit_state(unit) == "active":
        raise SystemdError(f"单元 {unit} 已在运行")
    url = os.environ.get("XUSI_UV_INDEX_URL", DEFAULT_UV_INDEX_URL)
    cmd = [
        "systemd-run", "--user", "--collect",
        "--unit", unit,
        "-p", "Restart=always",
        "-p", "RestartSec=5",
        "-p", "TimeoutStopSec=20",
        "-p", "RestartPreventExitStatus=78",
    ]
    # sd_notify 心跳只有内核 ≥ 2.10.0 会发；更老的内核配 WatchdogSec 会被
    # 周期性误杀。创建地板已 ≥2.10.20，保留版本门只为不误伤存量。
    try:
        _v = tuple(int(x) for x in (version or "").lstrip("vV").split(".")[:3])
    except ValueError:
        _v = ()
    if len(_v) == 3 and _v >= (2, 10, 0):
        cmd += ["-p", "Type=notify", "-p", "NotifyAccess=main",
                "-p", "WatchdogSec=1800"]
    if url:
        cmd += ["--setenv", f"UV_INDEX_URL={url}", "--setenv", f"PIP_INDEX_URL={url}"]
    py = "/usr/bin/env python3"
    inner = (
        f"cd {shlex.quote(str(source_dir))} && "
        f"exec {py} -m xuseek --home {shlex.quote(str(home))} serve"
    )
    cmd += ["--", "/bin/sh", "-c", inner]
    _run(cmd)
    stall_timer_remove(unit)   # 清旧版内核遗留的呼吸看门狗 timer（幂等）


def stall_timer_remove(unit: str) -> None:
    """清理旧版内核遗留的呼吸看门狗 timer（<unit>-stall.timer/.service）。

    v2.10.0 起内核不再带 stall_check.py / 自建看门狗——新部署用单元
    `WatchdogSec` + sd_notify。本函数只做存量清理：停单元、删文件、
    daemon-reload；找不到/没权限一律静默（清理不是硬依赖）。"""
    tunit = f"{unit}-stall"
    for suffix in (".timer", ".service"):
        try:
            _run(["systemctl", "--user", "stop", tunit + suffix], timeout=15)
        except SystemdError:
            pass
    d = Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))) / "systemd" / "user"
    for p in (d / f"{tunit}.timer", d / f"{tunit}.service"):
        try:
            p.unlink()
        except OSError:
            pass
    try:
        _run(["systemctl", "--user", "daemon-reload"], timeout=15)
    except SystemdError:
        pass
    try:
        _run(["systemctl", "--user", "reset-failed",
              f"{tunit}.timer", f"{tunit}.service"], timeout=15)
    except SystemdError:
        pass
