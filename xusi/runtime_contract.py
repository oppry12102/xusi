"""Runtime 协议契约（单一事实源）。

agentops 只依赖这组方法；systemdctl / dockerctl / barectl / winctl /
windockerctl 五后端必须同形。`manager_running` 属管理面自身，不在此协议；
`spawn_agent` 各后端签名不同，也不在契约内。
"""
from __future__ import annotations

import sys
from types import ModuleType

REQUIRED = (
    "unit_state",
    "unit_brief",
    "unit_load_state",
    "stop",
    "restart",
    "main_stopped",
    "kill_signal",
    "reset_failed",
    "journal_tail",
)


def missing(module: ModuleType) -> list[str]:
    """返回模块缺失的 Runtime 方法名（按 REQUIRED 顺序；空列表 = 合规）。"""
    return [name for name in REQUIRED if not callable(getattr(module, name, None))]


def assert_contract(module: ModuleType) -> None:
    lack = missing(module)
    if lack:
        raise RuntimeError(
            f"Runtime 模块 {module.__name__} 缺少协议方法：{', '.join(lack)}"
        )


def platform_runtimes() -> tuple[str, ...]:
    """本平台可用的运行时集合（部署事实，不是配置）。

    Windows 原生机只有 win（系统进程 supervisor）/ docker（原生容器）；
    POSIX 侧 systemd / bare / docker（win 载体 spawn 自带 os.name 守卫）。
    create/patch 据此闸门——晚失败（解压渲染后 spawn 爆炸回滚）是最贵的
    失败方式；违选当场 400 给可行动提示。"""
    return ("win", "docker") if sys.platform == "win32" else (
        "systemd", "bare", "docker")
