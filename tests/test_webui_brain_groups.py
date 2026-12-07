"""创建智能体对话框的脑分组回归。"""
from pathlib import Path


def test_qwen4_local_is_in_free_group_not_other():
    html = (Path(__file__).parents[1] / "xusi" / "webui" / "index.html").read_text()
    free_line = next(line for line in html.splitlines()
                     if 'title: "免费"' in line and 'test:' in line)
    assert 'n === "qwen4-local"' in free_line
    # qwen4-local 不能被 qwen-local 的旧前缀规则漏到“其他”。
    assert 'n.startsWith("qwen-local")' in free_line
