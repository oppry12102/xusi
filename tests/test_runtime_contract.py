"""Runtime 后端契约：systemd/docker/bare/win/windocker 必须同形。

这些方法被 agentops._rt() 全量调用；任何后端漏一个，manage 生命周期就会
在运行期 NameError。契约单源在 xusi/runtime_contract.py（含平台 × 载体
合法性矩阵——create/patch 的闸门数据源）。
"""
import sys

import pytest

from xusi import barectl, dockerctl, systemdctl, winctl, windockerctl
from xusi.runtime_contract import REQUIRED, missing, platform_runtimes


@pytest.mark.parametrize("module", [systemdctl, dockerctl, barectl, winctl,
                                    windockerctl],
                         ids=["systemd", "docker", "bare", "win",
                              "windocker"])
def test_runtime_contract(module):
    assert missing(module) == [], (
        f"{module.__name__} 缺少 Runtime 协议方法：{missing(module)}"
    )


def test_contract_does_not_include_manager_or_spawn():
    """manager_running 属管理面自身；spawn_agent 签名各后端不同——都不在契约内。"""
    assert "manager_running" not in REQUIRED
    assert "spawn_agent" not in REQUIRED


def test_platform_runtimes_matrix(monkeypatch):
    """平台 × 载体矩阵（部署事实）：Windows 原生机只有 win/docker；
    POSIX 只有 systemd/bare/docker（win 的 spawn 自带 os.name 守卫）。"""
    monkeypatch.setattr(sys, "platform", "win32")
    assert platform_runtimes() == ("win", "docker")
    monkeypatch.setattr(sys, "platform", "linux")
    assert platform_runtimes() == ("systemd", "bare", "docker")


def test_create_rejects_runtime_not_of_platform():
    """create 的平台闸门：违选当场 AgentError（在解压/渲染/锁之前——零副作用）。
    本测试按真实宿主平台断言对侧必死。"""
    from xusi import agentops

    doomed = "systemd" if sys.platform == "win32" else "win"
    with pytest.raises(agentops.AgentError, match="本平台"):
        agentops.create_agent("闸门机", "闸门测试", ["z.ai/glm-5.3-flash"],
                              runtime=doomed)
