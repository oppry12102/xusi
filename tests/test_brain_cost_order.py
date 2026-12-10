"""池序按成本类排（管理面元数据 cost_class → create/patch 自动排）。"""
import sys

sys.path.insert(0, str(__import__("pathlib").Path(__file__).parents[1]))

from xusi import brains  # noqa: E402


def _pool(**specs):
    """最小池：名字 → {'cost_class': ...}。"""
    return {k: (v if isinstance(v, dict) else {"cost_class": v}) for k, v in specs.items()}


def test_sorted_by_cost_class_stable_within_class():
    p = _pool(a={"cost_class": "agg"}, s={"cost_class": "self"},
              m1={"cost_class": "month"}, m2={"cost_class": "month"},
              pd={"cost_class": "paid"})
    # 类内相对序 = 管理员给的相对序（输入里 m1 在 m2 前 ⇒ 输出也在前）
    assert brains.order_by_cost(["pd", "m1", "s", "m2", "a"], p) == \
        ["a", "s", "m1", "m2", "pd"]


def test_auto_entrance_is_first_within_its_class():
    """托底入口（model=auto）要排同类第一：主脑＝第一条，不能是某条点名腿。"""
    p = _pool(named={"cost_class": "agg", "model": "glm-5.3-flash"},
              auto={"cost_class": "agg", "model": "auto"},
              m={"cost_class": "month"})
    assert brains.order_by_cost(["named", "auto", "m"], p) == ["auto", "named", "m"]


def test_selfhost_not_first_when_other_legs_exist():
    p = _pool(s={"cost_class": "self"}, m={"cost_class": "month"})
    out = brains.order_by_cost(["s", "m"], p)
    assert out[0] == "m"          # 主脑不作自托管腿
    assert out[-1] == "s"        # 自托管仍留在池里（换腿备线）


def test_selfhost_is_default_when_it_is_the_only_leg():
    p = _pool(s={"cost_class": "self"})
    assert brains.order_by_cost(["s"], p) == ["s"]


def test_undeclared_cost_class_falls_back_to_paid_and_warns(capsys):
    p = _pool(u={}, pd={"cost_class": "paid"})
    out = brains.order_by_cost(["u", "pd"], p)
    assert out == ["pd", "u"]                    # 未声明 ⇒ 当最贵，排后
    assert "cost_class" in capsys.readouterr().err  # 且要大声


def test_invalid_cost_class_falls_back_to_paid(capsys):
    p = _pool(x={"cost_class": "weekly"})
    out = brains.order_by_cost(["x"], p)
    assert out == ["x"]
    assert "cost_class" in capsys.readouterr().err


def test_validate_selection_returns_cost_ordered(monkeypatch):
    """create/patch 共用 validate_selection ⇒ 排池序只有这一处口径。"""
    p = _pool(pd={"cost_class": "paid", "api_key": "k"},
              a={"cost_class": "agg", "api_key": "k"})
    monkeypatch.setattr(brains, "_load_pool", lambda: p)
    assert brains.validate_selection(["pd", "a"]) == ["a", "pd"]
