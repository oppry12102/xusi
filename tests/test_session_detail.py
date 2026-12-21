"""会话详情 summary 取值测试：summary_md > final_summary > 窗口内 summary.md > 末条正文。"""
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

from xusi import agentops


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _setup(tmp_path: Path, monkeypatch, result: dict, messages=None):
    monkeypatch.setattr(agentops, "get_agent_or_404", lambda aid: {"id": aid})
    monkeypatch.setattr(agentops, "_home", lambda a: tmp_path)
    (tmp_path / "data" / "sessions").mkdir(parents=True)
    (tmp_path / "workspace").mkdir(parents=True)
    if result is not None:
        (tmp_path / "data" / "sessions" / "s1.json").write_text(
            json.dumps({"messages": messages or [], "result": result},
                       ensure_ascii=False), encoding="utf-8")


def _messages():
    return [
        {"role": "system", "content": "sys"},
        {"type": "message", "role": "assistant",
         "content": [{"type": "output_text", "text": "末条模型正文"}]},
    ]


def test_prefers_archived_summary_md(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch, {"session_id": "s1", "summary_md": "本口交代 A"})
    (tmp_path / "workspace" / "summary.md").write_text("后来的 summary", encoding="utf-8")
    r = agentops.session_detail("agent-ab12", "s1")["result"]
    assert r["final_summary"] == "本口交代 A"
    assert r["summary_source"] == "summary_md"


def test_old_final_summary_still_works(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch, {"session_id": "s1", "final_summary": "旧档总结"})
    r = agentops.session_detail("agent-ab12", "s1")["result"]
    assert r["final_summary"] == "旧档总结"
    assert r["summary_source"] == "final_summary"


def test_window_summary_md_for_existing_v48_archive(tmp_path, monkeypatch):
    now = time.time()
    _setup(tmp_path, monkeypatch, {
        "session_id": "s1", "started_at": _iso(now - 60), "ended_at": _iso(now + 60)})
    p = tmp_path / "workspace" / "summary.md"
    p.write_text("# summary · s1\n本口做了什么", encoding="utf-8")
    os.utime(p, (now, now))
    r = agentops.session_detail("agent-ab12", "s1")["result"]
    assert r["final_summary"] == "# summary · s1\n本口做了什么"
    assert r["summary_source"] == "summary_md_window"


def test_stale_summary_md_outside_window_falls_back(tmp_path, monkeypatch):
    now = time.time()
    _setup(tmp_path, monkeypatch, {
        "session_id": "s1", "started_at": _iso(now - 7200), "ended_at": _iso(now - 3600)},
        messages=_messages())
    p = tmp_path / "workspace" / "summary.md"
    p.write_text("新会话写的 summary（非本口）", encoding="utf-8")
    os.utime(p, (now, now))
    r = agentops.session_detail("agent-ab12", "s1")["result"]
    assert r["final_summary"] == "末条模型正文"
    assert r["summary_source"] == "last_message"


def test_no_summary_anywhere_empty(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch, {"session_id": "s1"}, messages=[])
    r = agentops.session_detail("agent-ab12", "s1")["result"]
    assert r["final_summary"] == ""
    assert r["summary_source"] == ""


def test_invalid_session_id_rejected(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch, None)
    with pytest.raises(agentops.AgentError):
        agentops.session_detail("agent-ab12", "../etc")
