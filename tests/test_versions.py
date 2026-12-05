from xusi import versions


def test_resolve_normalizes_v_prefix(monkeypatch):
    """仓库文件名带 v、实例 pyproject 不带：同一版本必须归一，否则升级判等失败。"""
    monkeypatch.setattr(versions, "list_versions", lambda: [
        {"version": "v2.10.29"}, {"version": "v2.10.28"}])
    assert versions.resolve("2.10.29") == "v2.10.29"
    assert versions.resolve("v2.10.29") == "v2.10.29"
    assert versions.resolve("2.10.28") == "v2.10.28"


def test_resolve_keeps_unknown_or_ambiguous(monkeypatch):
    """仓库没有的版本原样返回；同数字核心多候选（后缀版）不猜。"""
    monkeypatch.setattr(versions, "list_versions", lambda: [
        {"version": "v2.7.5-10"}, {"version": "v2.7.5-2"}])
    assert versions.resolve("2.10.30") == "2.10.30"
    assert versions.resolve("2.7.5-10") == "v2.7.5-10"   # 精确同名优先
    assert versions.resolve("2.7.5") == "2.7.5"          # 核心歧义，原样返回
