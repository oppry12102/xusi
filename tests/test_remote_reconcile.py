"""远端开机一次性 reconcile：CLI、现有状态机、单元安装与升级接入。"""
import json
import subprocess
from types import SimpleNamespace

import sys

import pytest

from xusi import agentops, remote
from xusi import __main__ as cli


def _cp(cmd, rc=0, out="", err=""):
    return subprocess.CompletedProcess(cmd, rc, out, err)


def test_reconcile_cli_full_json_and_exit_codes(monkeypatch, capsys):
    report = [
        {"id": "a", "action": "none", "error": None},
        {"id": "b", "action": "respawned", "error": None},
    ]
    monkeypatch.setattr(agentops, "reconcile", lambda: report)
    assert cli.cmd_reconcile(SimpleNamespace()) == 0
    assert json.loads(capsys.readouterr().out) == report

    failed = [*report, {"id": "c", "action": "none", "error": "boom"}]
    monkeypatch.setattr(agentops, "reconcile", lambda: failed)
    assert cli.cmd_reconcile(SimpleNamespace()) == 1
    # 失败不丢后续条目，调用方能拿到完整报告。
    assert json.loads(capsys.readouterr().out) == failed


class _RT:
    def __init__(self, state="active", frozen=False):
        self.state = state
        self.frozen = frozen
        self.calls = []

    def unit_state(self, unit):
        return self.state

    def main_stopped(self, unit):
        return self.frozen

    def kill_signal(self, unit, sig):
        self.calls.append(("signal", unit, sig))

    def stop(self, unit):
        self.calls.append(("stop", unit))
        self.state = "inactive"


def test_existing_reconcile_state_machine_is_reused(monkeypatch):
    agents = [
        {"id": "run-missing", "desired_state": "running", "runtime": "systemd"},
        {"id": "run-frozen", "desired_state": "running", "runtime": "systemd"},
        {"id": "paused", "desired_state": "paused", "runtime": "systemd"},
        {"id": "stopped", "desired_state": "stopped", "runtime": "systemd"},
        {"id": "run-error", "desired_state": "running", "runtime": "systemd"},
        {"id": "stopped-after", "desired_state": "stopped", "runtime": "systemd"},
    ]
    rts = {
        "run-missing": _RT("not-found"),
        "run-frozen": _RT("active", frozen=True),
        "paused": _RT("inactive"),
        "stopped": _RT("active"),
        "run-error": _RT("failed"),
        "stopped-after": _RT("active"),
    }
    spawned = []
    monkeypatch.setattr(agentops.registry, "list_agents", lambda: agents)
    monkeypatch.setattr(agentops, "_unit", lambda a: a["id"])
    monkeypatch.setattr(agentops, "_rt", lambda a: rts[a["id"]])
    monkeypatch.setattr(agentops, "_wait_ready", lambda *a, **k: None)
    monkeypatch.setattr(agentops, "audit", lambda *a, **k: None)

    def spawn(a):
        spawned.append(a["id"])
        if a["id"] == "run-error":
            raise RuntimeError("boom")

    monkeypatch.setattr(agentops, "_spawn_unit", spawn)
    report = agentops.reconcile()
    by_id = {r["id"]: r for r in report}
    assert by_id["run-missing"]["action"] == "respawned"
    assert by_id["run-frozen"]["action"] == "sigcont-rescue"
    assert by_id["paused"]["action"] == "respawned+sigstop"
    assert by_id["stopped"]["action"] == "stopped"
    assert "boom" in by_id["run-error"]["error"]
    # 一个实例失败不影响后续实例完成拉齐。
    assert by_id["stopped-after"]["action"] == "stopped"
    assert spawned == ["run-missing", "paused", "run-error"]
    assert ("signal", "run-frozen", "SIGCONT") in rts["run-frozen"].calls
    assert ("signal", "paused", "SIGSTOP") in rts["paused"].calls


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX 专有（os.geteuid/systemd 安装语义）——Windows 基线剔除")
def test_install_reconcile_unit_is_absolute_oneshot_and_idempotent(tmp_path, monkeypatch):
    root = tmp_path / "remote-root"
    monkeypatch.setattr(cli, "ROOT", root)
    monkeypatch.setattr(cli.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(cli.sys, "executable", str(root / ".venv/bin/python"))
    calls = []
    monkeypatch.setattr(cli.subprocess, "run",
                        lambda cmd, **kwargs: calls.append(cmd) or _cp(cmd))

    unit = cli._install_reconcile_unit()
    first = unit.read_text()
    assert f"WorkingDirectory={root}\n" in first
    assert f"ExecStart={root}/.venv/bin/python -m xusi reconcile\n" in first
    assert "Type=oneshot" in first
    assert "TimeoutStartSec=0" in first
    assert "WantedBy=default.target" in first
    assert "Restart=" not in first
    assert "serve" not in first
    assert "xusi.service" not in first
    assert calls == [
        ["systemctl", "--user", "daemon-reload"],
        ["systemctl", "--user", "enable", "xusi-reconcile.service"],
    ]

    assert cli._install_reconcile_unit() == unit
    assert unit.read_text() == first
    assert len(calls) == 4
    # 安装路径没有 enable --now/start/restart，也不触碰远端管理面。
    assert all("--now" not in x for cmd in calls for x in cmd)
    assert all(x not in {"start", "restart", "xusi.service"}
               for cmd in calls for x in cmd)


def test_install_reconcile_host_checks_systemd_and_linger(monkeypatch):
    h = {"name": "h", "user": "root", "dir": "/r", "python": "python3"}
    calls = []

    def run(_h, cmd, timeout=0):
        calls.append(cmd)
        if cmd.startswith("ps -p 1"):
            return _cp(cmd, out="systemd\n")
        if cmd.startswith("loginctl show-user"):
            return _cp(cmd, out="Linger=no\n")
        return _cp(cmd)

    remote_calls = []
    monkeypatch.setattr(remote, "run_remote", run)
    monkeypatch.setattr(remote, "xusi_cmd",
                        lambda _h, argv, timeout=0: remote_calls.append((argv, timeout)) or _cp(argv))
    assert remote.install_reconcile_host(h) is True
    assert any("loginctl enable-linger" in cmd for cmd in calls)
    assert remote_calls == [(["install-reconcile"], 120)]

    # 无 systemd：明确跳过，不把安装/升级变成失败。
    monkeypatch.setattr(remote, "run_remote", lambda _h, cmd, timeout=0: _cp(cmd, rc=1))
    assert remote.install_reconcile_host(h) is False


def test_install_reconcile_host_propagates_remote_failure(monkeypatch):
    h = {"name": "h", "user": "root"}
    monkeypatch.setattr(remote, "run_remote",
                        lambda _h, cmd, timeout=0: _cp(cmd, out="Linger=yes\n"))
    monkeypatch.setattr(remote, "xusi_cmd", lambda *a, **k: _cp(a, rc=2, err="bad"))
    with pytest.raises(remote.RemoteError, match="bad"):
        remote.install_reconcile_host(h)


def test_upgrade_git_and_tar_both_install_boot_unit(monkeypatch):
    h = {"name": "h", "dir": "/r"}
    events = []
    monkeypatch.setattr(remote, "install_reconcile_host", lambda _h: events.append("install") or True)
    monkeypatch.setattr(remote, "run_remote",
                        lambda _h, cmd, timeout=0: events.append(cmd) or
                        _cp(cmd, out="__XUSI_GIT__" if cmd.startswith("[ -d") else ""))
    remote.upgrade_host(h)
    assert events == ["[ -d /r/.git ] && echo __XUSI_GIT__", "cd /r && git pull origin main", "install"]

    events.clear()
    monkeypatch.setattr(remote, "run_remote", lambda _h, cmd, timeout=0: _cp(cmd))
    monkeypatch.setattr(remote, "_push_code", lambda _h: events.append("push"))
    remote.upgrade_host(h)
    assert events == ["push", "install"]


def test_install_host_provisions_after_code_push(monkeypatch):
    h = {"name": "h", "user": "root", "dir": "/r", "python": "python3"}
    events = []

    def run(_h, cmd, timeout=0):
        if "docker info" in cmd or "docker compose version" in cmd:
            return _cp(cmd, out="__OK__")
        if "[ -f /r/etc/xusi.toml ]" in cmd:
            return _cp(cmd, out="EXISTS")
        return _cp(cmd)

    monkeypatch.setattr(remote, "run_remote", run)
    monkeypatch.setattr(remote, "_push_code", lambda _h: events.append("push"))
    monkeypatch.setattr(remote, "install_reconcile_host", lambda _h: events.append("reconcile") or True)
    monkeypatch.setattr(remote, "push_brains", lambda _h: None)
    monkeypatch.setattr(remote, "xusi_cmd", lambda *a, **k: _cp(a, out="OK"))
    list(remote.install_host(h))
    assert events == ["push", "reconcile"]


def test_adopt_keeps_upgrade_before_stop_serve(monkeypatch):
    h = {"name": "h", "user": "root"}
    events = []
    monkeypatch.setattr(remote, "_detect_root", lambda _h: "/r")
    monkeypatch.setattr(remote, "run_remote", lambda *a, **k: _cp(a, rc=1))
    monkeypatch.setattr(remote, "load_hosts", lambda: [dict(h)])
    monkeypatch.setattr(remote, "save_hosts", lambda hosts: None)
    monkeypatch.setattr(remote, "upgrade_host", lambda _h: events.append("upgrade"))
    monkeypatch.setattr(remote, "_stop_serve", lambda _h: events.append("stop-serve"))
    monkeypatch.setattr(remote, "xusi_cmd", lambda *a, **k: _cp(a, out="OK"))
    list(remote.adopt_host(h))
    assert events == ["upgrade", "stop-serve"]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX 专有（os.geteuid/systemd 安装语义）——Windows 基线剔除")
def test_remote_reconcile_uses_long_timeout(monkeypatch):
    h = {"name": "h"}
    seen = {}
    monkeypatch.setattr(remote, "find_host", lambda name: h)

    def op(_h, rfn, rest, timeout=0):
        seen.update(rfn=rfn, rest=rest, timeout=timeout)
        return _cp([], out="[]\n")

    monkeypatch.setattr(remote, "remote_agent_op", op)
    args = SimpleNamespace(rfn="reconcile", host="h", rest=[], json=False)
    assert cli.cmd_remote(args) == 0
    assert seen == {"rfn": "reconcile", "rest": [], "timeout": 1900}
