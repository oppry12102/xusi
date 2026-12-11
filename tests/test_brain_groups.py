"""脑的选择面分组（free/pro/flash/agg）：池声明 → 摘要带出 → CLI 整组选。"""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parents[1]))

from xusi import brains  # noqa: E402


def _pool(**specs):
    return {k: dict(v) for k, v in specs.items()}


def test_group_of_reads_declared_field():
    assert brains.group_of({"group": "pro"}) == "pro"
    assert brains.group_of({"group": "PRO"}) == "pro"
    assert brains.group_of({}) == ""              # 未声明 ⇒ 空（落"其他"，不猜）
    assert brains.group_of({"group": "whatever"}) == ""   # 不认识的类 ⇒ 空


def test_group_members_by_pool_order():
    pool = _pool(a={"group": "free"}, b={"group": "pro"}, c={"group": "free"})
    assert brains.group_members("free", pool) == ["a", "c"]
    assert brains.group_members("pro", pool) == ["b"]
    assert brains.group_members("agg", pool) == []


def test_unknown_group_is_rejected_loudly():
    try:
        brains.group_members("premium", {})
    except ValueError as e:
        assert "premium" in str(e)
    else:
        raise AssertionError("不认识的组名必须响亮拒绝")


def test_pool_summary_carries_group():
    """摘要（给 UI）必须带 group，否则分组列全空。"""
    pool = _pool(x={"group": "flash", "model": "m", "api_key": "k"})
    orig = brains._load_pool
    try:
        brains._load_pool = lambda: pool
        rows = brains.pool_summary()
    finally:
        brains._load_pool = orig
    assert rows[0]["group"] == "flash"
    assert "api_key" not in rows[0]          # 摘要绝不回 key
