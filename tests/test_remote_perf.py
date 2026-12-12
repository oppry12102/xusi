"""远端通道防僵死与详情页减往返契约测试（2026-12-12）。"""
from pathlib import Path
import json
import subprocess
from unittest.mock import patch

import pytest

from xusi import remote


_HOST = {"name": "demo", "host": "10.0.0.1", "user": "ubuntu", "port": 22}


def test_ssh_opts_have_keepalive_and_compression():
    cmd = remote._build_ssh(_HOST, "direct", {}, "echo ok")
    joined = " ".join(cmd)
    assert "ServerAliveInterval=10" in joined
    assert "ServerAliveCountMax=2" in joined
    assert "Compression=yes" in joined


def test_run_remote_resets_mux_on_timeout():
    called = {"reset": 0, "invalid": 0}
    with patch.object(remote, "resolve_link", return_value=("direct", {})), \
         patch.object(remote.subprocess, "run", side_effect=subprocess.TimeoutExpired(["ssh"], 10)), \
         patch.object(remote, "reset_mux", side_effect=lambda h: called.__setitem__("reset", called["reset"] + 1)), \
         patch.object(remote, "invalid_link", side_effect=lambda h: called.__setitem__("invalid", called["invalid"] + 1)):
        with pytest.raises(remote.RemoteError, match="超时"):
            remote.run_remote(_HOST, "echo ok", timeout=10)
    assert called == {"reset": 1, "invalid": 1}


def test_run_remote_resets_mux_on_rc_255():
    called = {"reset": 0, "invalid": 0}
    fake = subprocess.CompletedProcess(["ssh"], 255, "", "Broken pipe")
    with patch.object(remote, "resolve_link", return_value=("direct", {})), \
         patch.object(remote.subprocess, "run", return_value=fake), \
         patch.object(remote, "reset_mux", side_effect=lambda h: called.__setitem__("reset", called["reset"] + 1)), \
         patch.object(remote, "invalid_link", side_effect=lambda h: called.__setitem__("invalid", called["invalid"] + 1)):
        cp = remote.run_remote(_HOST, "echo ok", timeout=10)
    assert cp.returncode == 255
    assert called == {"reset": 1, "invalid": 1}


def test_reset_mux_unlinks_stale_socket_on_timeout(tmp_path):
    sock = tmp_path / "stale-mux"
    sock.write_text("", encoding="utf-8")
    with patch.object(remote, "_mux_path", return_value=str(sock)), \
         patch.object(remote.subprocess, "run", side_effect=subprocess.TimeoutExpired(["ssh"], 5)) as mrun:
        remote.reset_mux(_HOST)
    assert not sock.exists()
    assert mrun.call_args.kwargs.get("timeout") == 5


def test_remote_agent_status_single_agent_call():
    payload = {"id": "agent-5040", "name": "新知", "desired_state": "running"}
    fake = subprocess.CompletedProcess(["ssh"], 0, json.dumps(payload), "")
    with patch.object(remote, "run_remote", return_value=fake) as mrun:
        res = remote.remote_agent_status(_HOST, "agent-5040", timeout=25)
    assert res["id"] == "agent-5040"
    cmd = mrun.call_args.args[1]
    assert "agentops.status" in cmd and "list_status" not in cmd
    assert mrun.call_args.kwargs.get("timeout") == 25


def test_remote_mailbox_both_single_ssh_call():
    payload = {"outbox": {"messages": [{"text": "a"}]}, "inbox": {"messages": [{"text": "b"}]}}
    fake = subprocess.CompletedProcess(["ssh"], 0, json.dumps(payload), "")
    with patch.object(remote, "run_remote", return_value=fake) as mrun:
        res = remote.remote_mailbox_both(_HOST, "agent-5040", limit=40, timeout=25)
    assert res == payload
    assert mrun.call_count == 1
    assert 'box="outbox"' in mrun.call_args.args[1] and 'box="inbox"' in mrun.call_args.args[1]


def test_webui_remote_detail_guards():
    html = (Path(__file__).resolve().parent.parent / "xusi" / "webui" / "index.html").read_text(encoding="utf-8")
    assert "if (fromPoll && refreshing) return;" in html
    assert "detailAbort.abort()" in html
    assert 'mb("both")' in html
    assert "agentsCache.find(a => a.id === id)" in html
