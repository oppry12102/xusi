"""管理面自身的存活判据（不是 agent Runtime 协议）。

`doctor` 需要知道 `xusi.service`（管理面）是否在跑；这是宿主/管理面层的事实，
不应混进 systemdctl/dockerctl/barectl 的 agent Runtime 协议。
"""
from __future__ import annotations

import subprocess

MANAGER_UNIT = "xusi.service"


def manager_running() -> bool:
    """管理面自己的 systemd 用户服务是否 active。

    查询失败（无 systemd、权限、超时）一律按未运行——doctor 会给出可行动提示。
    """
    try:
        r = subprocess.run(
            ["systemctl", "--user", "is-active", MANAGER_UNIT],
            capture_output=True, text=True, timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return r.returncode == 0 and (r.stdout or "").strip() == "active"
