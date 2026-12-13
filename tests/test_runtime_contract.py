"""Runtime 后端契约：systemd/docker/bare/win/windocker 必须同形。

这些方法被 agentops._rt() 全量调用；任何后端漏一个，manage 生命周期就会
在运行期 NameError。契约单源在 xusi/runtime_contract.py。
"""
import pytest

from xusi import barectl, dockerctl, systemdctl, winctl, windockerctl
from xusi.runtime_contract import REQUIRED, missing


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
