"""事件流合成测试：facts.db + 会话存档/快照 → 详细事件流（v2.10.45+ 无 events.py）。"""
import json
from pathlib import Path

from xusi import agentops, factsdb


def _open(home: Path):
    return agentops._events_from_facts(home, 80)


def _ev_types(evs):
    return [e["event"] for e in evs]


def test_archive_events_full_detail(tmp_path):
    """会话存档：开场送达、思考/正文、工具调用（参数+结果+exit_code）、结束汇总。"""
    (tmp_path / "data" / "sessions").mkdir(parents=True)
    factsdb.append(tmp_path, "session_start", session_id="s1")
    factsdb.append(
        tmp_path, "llm_subcall", brain="fad0/flash", model="flash", pool="main",
        attempt=1, status="completed", duration_ms=1500, context_window=100000,
        usage={"input_tokens": 100, "output_tokens": 20,
               "input_tokens_details": {"cached_tokens": 60},
               "output_tokens_details": {"reasoning_tokens": 7}})
    factsdb.append(tmp_path, "session_end", session_id="s1",
                   stop_reason="end_session", rounds=1, context_tokens=100,
                   max_context_tokens=100000, wake_after_s=None, delivered_n=0)
    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "boot: pid=1 ...\n\nevents since 0 (1): mail#1"},
        {"type": "reasoning", "content": [{"type": "reasoning_text", "text": "先看看文件"}]},
        {"type": "message", "role": "assistant",
         "content": [{"type": "output_text", "text": "我来执行工具"}]},
        {"type": "function_call", "call_id": "c1", "name": "run_shell",
         "arguments": '{"command": "echo hi"}'},
        {"type": "function_call", "call_id": "c2", "name": "end_session",
         "arguments": '{"action": "run", "wake_after_s": 60}'},
        {"type": "function_call_output", "call_id": "c1",
         "output": '{"ok": true, "exit_code": 0, "output": "hi\\n", "timed_out": false}'},
        {"type": "function_call_output", "call_id": "c2",
         "output": '{"__end_session__": true, "wake_after_s": 60}'},
    ]
    (tmp_path / "data" / "sessions" / "s1.json").write_text(json.dumps({
        "messages": msgs,
        "result": {"elapsed_s": 12.34, "started_at": "2026-01-01T00:00:00Z",
                   "ended_at": "2026-01-01T00:00:12Z"},
    }, ensure_ascii=False), encoding="utf-8")
    evs = _open(tmp_path)
    assert _ev_types(evs) == [
        "session_start", "delivered", "llm_request", "llm_response",
        "tool_exec", "tool_exec", "session_end"]
    delivered, req, resp, t1, t2, end = evs[1:]
    assert delivered["when"] == "start" and delivered["session_id"] == "s1"
    assert "mail#1" in delivered["preview"]
    assert req["round"] == 1 and req["attempt"] == 1
    assert resp["round"] == 1 and resp["content"] == "我来执行工具"
    assert resp["reasoning"] == "先看看文件"
    assert resp["tool_count"] == 2
    assert resp["elapsed_s"] == 1.5 and resp["context_tokens"] == 100
    assert resp["cached_tokens"] == 60 and resp["reasoning_tokens"] == 7
    assert t1["tool"] == "run_shell" and t1["exit_code"] == 0
    assert "echo hi" in t1["args"] and "hi" in t1["preview"]
    assert t2["tool"] == "end_session" and t2["wake_after_s"] == 60
    assert end["elapsed_s"] == 12.34 and end["rounds"] == 1
    assert end.get("wake_after_s") is None and "wake_on" not in end


def test_tool_error_and_timeout_classification(tmp_path):
    """工具结果：异常/未知工具 → tool_error；timed_out → tool_timeout；exit!=0 仍 tool_exec。"""
    (tmp_path / "data" / "sessions").mkdir(parents=True)
    factsdb.append(tmp_path, "session_start", session_id="s1")
    factsdb.append(tmp_path, "llm_subcall", brain="b", model="m", pool="main",
                   attempt=1, status="completed", duration_ms=10, usage={})
    factsdb.append(tmp_path, "session_end", session_id="s1", stop_reason="end_session")
    msgs = [
        {"role": "user", "content": "开"},
        {"type": "function_call", "call_id": "c1", "name": "run_shell", "arguments": "{}"},
        {"type": "function_call_output", "call_id": "c1",
         "output": '{"error": "boom", "traceback": "tb"}'},
        {"type": "function_call", "call_id": "c2", "name": "run_shell", "arguments": "{}"},
        {"type": "function_call_output", "call_id": "c2",
         "output": '{"ok": false, "timed_out": true, "output": "partial"}'},
        {"type": "function_call", "call_id": "c3", "name": "run_shell", "arguments": "{}"},
        {"type": "function_call_output", "call_id": "c3",
         "output": '{"ok": false, "timed_out": false, "exit_code": 2, "output": "", "error": "bad"}'},
    ]
    (tmp_path / "data" / "sessions" / "s1.json").write_text(json.dumps(
        {"messages": msgs, "result": {}}, ensure_ascii=False), encoding="utf-8")
    evs = _open(tmp_path)
    tools = [e for e in evs if e["event"].startswith("tool_")]
    assert [e["event"] for e in tools] == ["tool_error", "tool_timeout", "tool_exec"]
    assert tools[0]["preview"] == "boom"
    assert tools[1]["timed_out"] is True and tools[1]["preview"] == "partial"
    assert tools[2]["exit_code"] == 2 and tools[2]["preview"] == "bad"


def test_partial_mid_delivery_retry_and_subcall(tmp_path):
    """运行中快照：中途送达（delivered mid）、腿失败重试（llm_error + llm_request）、子调用。"""
    (tmp_path / "data" / "sessions").mkdir(parents=True)
    factsdb.append(tmp_path, "session_start", session_id="s1")
    factsdb.append(tmp_path, "llm_subcall", brain="b1", model="m1", pool="main",
                   attempt=1, duration_ms=500, error_class="HttpError", error="HTTP 500")
    factsdb.append(tmp_path, "llm_subcall", brain="b2", model="m2", pool="main",
                   attempt=2, status="completed", duration_ms=800, usage={})
    factsdb.append(tmp_path, "llm_subcall", brain="b2", model="m2", pool="call",
                   attempt=1, status="completed", duration_ms=300,
                   usage={"input_tokens": 5, "output_tokens": 2})
    factsdb.append(tmp_path, "llm_subcall", brain="b2", model="m2", pool="main",
                   attempt=1, status="completed", duration_ms=600, usage={})
    factsdb.append(tmp_path, "session_end", session_id="s1", stop_reason="end_session")
    msgs = [
        {"role": "user", "content": "开"},
        {"type": "message", "role": "assistant",
         "content": [{"type": "output_text", "text": "第一轮"}]},
        {"type": "function_call", "call_id": "c1", "name": "run_shell", "arguments": '{"command":"a"}'},
        {"type": "function_call_output", "call_id": "c1", "output": '{"ok":true,"exit_code":0,"output":"a"}'},
        {"role": "user", "content": "new events (1): mail#2"},
        {"type": "message", "role": "assistant",
         "content": [{"type": "output_text", "text": "第二轮"}]},
        {"type": "function_call", "call_id": "c2", "name": "run_shell", "arguments": '{"command":"b"}'},
        {"type": "function_call_output", "call_id": "c2", "output": '{"ok":true,"exit_code":0,"output":"b"}'},
    ]
    (tmp_path / "data" / "sessions" / "s1.partial.json").write_text(
        json.dumps(msgs, ensure_ascii=False), encoding="utf-8")
    evs = _open(tmp_path)
    types = _ev_types(evs)
    assert "llm_error" in types and "llm_subcall" in types
    err = next(e for e in evs if e["event"] == "llm_error")
    assert err["round"] == 1 and err["attempt"] == 1 and "HTTP 500" in err["error"]
    resps = [e for e in evs if e["event"] == "llm_response"]
    assert [e["round"] for e in resps] == [1, 2]
    assert [e["content"] for e in resps] == ["第一轮", "第二轮"]
    mids = [e for e in evs if e["event"] == "delivered" and e.get("when") == "mid"]
    assert len(mids) == 1 and "mail#2" in mids[0]["preview"]
    sub = next(e for e in evs if e["event"] == "llm_subcall")
    assert sub["pool"] == "call" and sub["context_tokens"] == 5
    # 输出顺序：中途送达在该轮 llm_request 之前
    i_mid = evs.index(mids[0])
    i_req2 = next(i for i, e in enumerate(evs)
                  if e["event"] == "llm_request" and e.get("round") == 2)
    assert i_mid < i_req2


def test_mail_clipped_and_limit_tail(tmp_path):
    """大正文 mail 事件被裁剪（带原长）；limit 取最后 n 条（旧→新）。"""
    (tmp_path / "data").mkdir()
    factsdb.append(tmp_path, "mail", **{"from": "admin"}, text="X" * 5000)
    factsdb.append(tmp_path, "bell", note="铃" * 300)
    evs = _open(tmp_path)
    mail = next(e for e in evs if e["event"] == "mail")
    assert mail["text_chars"] == 5000
    assert len(mail["text"]) <= agentops._EVENT_TEXT_MAX + 1
    assert _ev_types(agentops._events_from_facts(tmp_path, 1)) == ["bell"]
    # 200 条超过上限时只返回尾部
    for i in range(5):
        factsdb.append(tmp_path, "note_evt", i=i)
    tail = agentops._events_from_facts(tmp_path, 3)
    assert [e.get("i") for e in tail] == [2, 3, 4]
