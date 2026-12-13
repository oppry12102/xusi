"""factsdb.session_stall 判据：docker 载体停滞看门狗的事实源。

判据与 win_supervisor._stalled 同款（会话中 + llm_subcall 停滞超阈）；
睡眠/驻留/无账本/坏账一律不判（可盲不可乱）。合成账本逐案例锁定。
"""
import time

import pytest

from xusi import factsdb


@pytest.fixture
def home(tmp_path):
    (tmp_path / "data").mkdir(parents=True)
    return tmp_path


def test_no_session_never_stalls(home):
    factsdb.append(home, "serve_ready", pid=1)
    assert factsdb.session_stall(home, 1) == (False, "")


def test_threshold_zero_disables(home):
    factsdb.append(home, "session_start", at="2026-01-01T00:00:00Z")
    assert factsdb.session_stall(home, 0) == (False, "")


def test_ended_session_not_stalled(home):
    factsdb.append(home, "session_start", at="2026-01-01T00:00:00Z")
    factsdb.append(home, "session_end", at="2026-01-01T00:01:00Z")
    assert factsdb.session_stall(home, 1) == (False, "")


def test_stale_session_with_old_activity_stalls(home, monkeypatch):
    factsdb.append(home, "session_start", at="2026-01-01T00:00:00Z")
    factsdb.append(home, "llm_subcall", at="2026-01-01T00:00:30Z")
    # 假时钟：把「现在」推到活动之后很久
    fake_now = time.mktime(time.strptime(
        "2026-01-01T02:00:00Z", "%Y-%m-%dT%H:%M:%SZ")) - time.timezone
    monkeypatch.setattr(factsdb.time, "time", lambda: fake_now)
    stalled, why = factsdb.session_stall(home, 1800)
    assert stalled and "停滞" in why


def test_fresh_activity_not_stalled(home, monkeypatch):
    factsdb.append(home, "session_start", at="2026-01-01T00:00:00Z")
    factsdb.append(home, "llm_subcall", at="2026-01-01T00:00:30Z")
    fake_now = time.mktime(time.strptime(
        "2026-01-01T00:01:00Z", "%Y-%m-%dT%H:%M:%SZ")) - time.timezone
    monkeypatch.setattr(factsdb.time, "time", lambda: fake_now)
    assert factsdb.session_stall(home, 1800) == (False, "")


def test_crash_after_start_not_stalled(home):
    factsdb.append(home, "session_start", at="2026-01-01T00:00:00Z")
    factsdb.append(home, "session_crash", at="2026-01-01T00:00:10Z")
    assert factsdb.session_stall(home, 1) == (False, "")
