"""端口诊断（管理面侧）：主机级端口三态，给 doctor/管理面自检用。

内核 v2.10.12 起观察台移出内核、agent 不再预留观察端口——本模块不再分配/
校验 agent 端口，只剩管理面自身端口的主机级诊断（doctor 用）。
"""
from __future__ import annotations

import socket
import subprocess


def _kernel_listening_ports() -> set[int]:
    """ss -tlnH 抓内核里所有 TCP 监听端口（listen 状态）。"""
    out: set[int] = set()
    try:
        r = subprocess.run(["ss", "-tlnH"], capture_output=True, text=True, timeout=5)
        for line in r.stdout.splitlines():
            parts = line.split()
            if len(parts) >= 4:
                try:
                    out.add(int(parts[3].rsplit(":", 1)[1].split("%")[0]))
                except (ValueError, IndexError):
                    continue
    except Exception:
        pass
    return out


def _can_bind(port: int, host: str) -> bool:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 0)
            s.bind((host, port))
        return True
    except OSError:
        return False


def port_host_state(port: int) -> str:
    """主机级端口三态（doctor 查管理面端口用）：

    - "free"：无内核监听、双 bind 试探通过（可直接起服务）
    - "listening"：内核已有进程监听（ss -tlnH 可见）
    - "blocked"：无可见监听但 bind 被拒（刚停止的 TIME_WAIT 窗口或 ss 盲区）"""
    if port in _kernel_listening_ports():
        return "listening"
    if _can_bind(port, "0.0.0.0") and _can_bind(port, "127.0.0.1"):
        return "free"
    return "blocked"

