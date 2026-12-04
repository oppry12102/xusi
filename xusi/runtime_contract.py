"""Runtime 协议契约（单一事实源）。

agentops 只依赖这组方法；systemdctl / dockerctl / barectl 三后端必须同形。
`manager_running` 属管理面自身，不在此协议；`spawn_agent` 各后端签名不同，
也不在契约内。
"""
from __future__ import annotations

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
