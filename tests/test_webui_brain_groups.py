"""创建智能体对话框的脑分组回归（分组＝池条目声明的 group 字段，不是名字前缀）。"""
from pathlib import Path


def _html() -> str:
    return (Path(__file__).parents[1] / "xusi" / "webui" / "index.html").read_text()


def test_groups_are_driven_by_declared_field_not_name_prefix():
    """四列按 group 字段分；**不再按名字前缀嗅探**。

    前缀嗅探在 provider/model 命名下已失效：月卡腿（z.ai/glm-5.3-flash 等）
    会整列落进"其他"——这正是本轮要治的病。"""
    html = _html()
    assert 'const PAYG = ' not in html, "名字前缀嗅探必须去掉"
    for cls in ("free", "pro", "flash", "agg"):
        assert 'cls: "%s"' % cls in html, "缺分组列 %s" % cls
    assert '(b.group || "") === g.cls' in html, "分组必须按 group 字段过滤"


def test_four_group_titles_present():
    html = _html()
    for title in ('title: "免费"', 'title: "pro"', 'title: "flash"', 'title: "聚合"'):
        assert title in html, "缺分组标题 %s" % title
    # 未声明 group 的条目落"其他"列（不猜）
    assert 'title: "其他"' in html


def test_group_field_is_exposed_to_ui():
    """UI 要拿到 group 字段 ⇒ pool_summary 必须带它（否则列全空）。"""
    src = (Path(__file__).parents[1] / "xusi" / "brains.py").read_text()
    assert '"group": group_of(spec)' in src
