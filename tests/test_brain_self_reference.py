"""自指守卫：聚合器自身不能挂自己的聚合腿（网关调网关 ⇒ 成环）。"""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parents[1]))

import pytest  # noqa: E402

from xusi import agentops, brains  # noqa: E402


@pytest.fixture()
def pool(monkeypatch):
    p = {
        "fad0/auto": {"provider": "fad0", "api_key": "k", "cost_class": "agg"},
        "fad0/glm-5.3-flash": {"provider": "fad0", "api_key": "k", "cost_class": "agg"},
        "c150/power": {"provider": "c150", "api_key": "k", "cost_class": "agg"},
        "z.ai/glm-5.3-flash": {"provider": "z.ai", "api_key": "k", "cost_class": "month"},
    }
    monkeypatch.setattr(brains, "_load_pool", lambda: p)
    monkeypatch.setattr(brains, "get_brain", lambda b: p.get(b))
    return p


def test_aggregator_cannot_hold_its_own_legs(pool):
    with pytest.raises(agentops.AgentError) as e:
        agentops._validate_brains(["fad0/auto"], owner="agent-fad0")
    assert "自指" in str(e.value)


def test_normal_agent_may_hold_aggregator_legs(pool):
    out = agentops._validate_brains(["fad0/auto", "z.ai/glm-5.3-flash"], owner="agent-x1")
    assert out == ["fad0/auto", "z.ai/glm-5.3-flash"]


def test_other_aggregator_leg_is_allowed_for_fad0(pool):
    """fad0 挂 c150 的腿不是自指（两个网关互为备援，方向单一即可）。"""
    out = agentops._validate_brains(["c150/power"], owner="agent-fad0")
    assert out == ["c150/power"]
