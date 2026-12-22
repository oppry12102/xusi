"""出生文件直写 + 起号去重 + 观察台/端口退役。

主人三条：① id 是 xusi 起的，起号前先到引路星查重；② 内核 v2.10.12 起观察台
移出内核（deploy/console 归部署侧）——管理面不绑观察台端口、compose 恒为纯
守护，就绪看内核落盘事实（serve_ready）；③ 引路星是根目录，保持一致。
统一出生：config.toml 只放运行时接线性配置；创建时 xusi 直接写初始世界文件
（workspace/playbook/初心.md、workspace/peers.json）；启动后不再触碰 workspace。
端口自 v2.10.x 起不再分配（内核不发端口了），本套不再断言 port。
"""
import contextlib
import json
import os
import subprocess
import time
import tomllib
from pathlib import Path

import pytest

from xusi import agentops, brains, dockerctl, factsdb, versions

ROOT = {"address": "http://www.oppry.com:8400", "token": "rt-x", "name": "引路星"}
POOL = {"deepseek": {"api_key": "k", "base_url": "http://x", "model": "m"}}


class _Cfg:
    """配置桩——形状对齐真实 XusiConfig 的家目录 API（instance_home 带 runtime
    参数、agent_home 由记录反查）。"""

    default_runtime = "docker"
    default_roots = [ROOT]
    display_timezone = "Asia/Shanghai"

    def __init__(self, root):
        self.root = Path(root)

    def instance_home(self, aid, runtime=None):
        return self.root / "instances" / aid

    def agent_home(self, agent):
        return self.instance_home(str(agent["id"]))

    def unit_name(self, aid):
        return f"xusi-a-{aid}"


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    """真实配置对象（隔离共享目录）——给 dockerctl._render_compose 用。"""
    from xusi.config import XusiConfig
    c = XusiConfig()
    c.share_dir = tmp_path / "share"
    monkeypatch.setattr("xusi.config.get_config", lambda: c)
    return c


class _U:
    def __init__(self, h):
        self.hex = h


class _Resp:
    def __init__(self, body):
        self._b = body.encode()

    def read(self):
        return self._b

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


# ── 出生：config 只运行时；初始世界文件创建时直写 ──────────────────────

def test_render_config_runtime_only(tmp_path, monkeypatch):
    monkeypatch.setattr(brains, "_load_pool", lambda: POOL)
    monkeypatch.setattr(brains, "get_config", lambda: _Cfg(tmp_path))
    text = brains.render_agent_config(["deepseek"])
    cfg = tomllib.loads(text)
    assert "provision" not in cfg
    assert cfg["brain"]["default"] == "deepseek"
    assert "我的身份" not in text


def test_render_config_never_has_provision(tmp_path, monkeypatch):
    monkeypatch.setattr(brains, "_load_pool", lambda: POOL)
    monkeypatch.setattr(brains, "get_config", lambda: _Cfg(tmp_path))
    text = brains.render_agent_config(["deepseek"])
    assert "[provision]" not in text and "mission" not in tomllib.loads(text)


def test_initial_world_files(tmp_path, monkeypatch):
    weird = '他说："C:\\path"\n第二行\t带制表'
    home = tmp_path / "agent-ab12"
    calls = []
    monkeypatch.setattr(agentops, "_run_kernel_cli",
                        lambda src, h, argv: calls.append((src, h, list(argv))))
    agentops._write_initial_world(home, tmp_path / "src", weird, "ab12", [ROOT])
    mission = home / "workspace" / "playbook" / "初心.md"
    assert mission.read_text(encoding="utf-8") == weird + "\n"
    assert calls == [
        (tmp_path / "src", home, ["id", "ab12"]),
        (tmp_path / "src", home,
         ["peer", "add", "root", ROOT["address"], "rt-x", "--name", "引路星"]),
    ]
    assert not (home / "workspace" / "peers.json").exists()  # peers schema 归内核写


def test_xusi_writes_initial_world_files(tmp_path, monkeypatch):
    """创建时写 config + 初始世界文件；启动后不再触碰 workspace（无内核出生配置）。"""
    def _extract(ver, d):
        Path(d).mkdir(parents=True, exist_ok=True)
        (Path(d) / "xuseek").mkdir()
        (Path(d) / "xuseek" / "__init__.py").write_text("")

    monkeypatch.setattr(versions, "extract", _extract)
    monkeypatch.setattr(brains, "_load_pool", lambda: POOL)
    monkeypatch.setattr(brains, "get_config", lambda: _Cfg(tmp_path))
    monkeypatch.setattr(agentops, "get_config", lambda: _Cfg(tmp_path))
    calls = []
    monkeypatch.setattr(agentops, "_run_kernel_cli",
                        lambda src, h, argv: calls.append(list(argv)))
    home = _Cfg(tmp_path).instance_home("agent-ab12")
    rec = {"id": "agent-ab12", "mission": "测试使命", "brains": ["deepseek"],
           "budgets": {}, "timezone": "", "runtime": "docker"}
    agentops._init_workspace(rec, "v2.10.45", [ROOT], "")
    cfg = tomllib.loads((home / "config.toml").read_text(encoding="utf-8"))
    assert "provision" not in cfg
    mission = home / "workspace" / "playbook" / "初心.md"
    assert mission.read_text(encoding="utf-8").strip() == "测试使命"
    assert calls[0] == ["id", "ab12"]
    assert calls[1] == ["peer", "add", "root", ROOT["address"], "rt-x", "--name", "引路星"]
    assert not (home / "workspace" / "peers.json").exists()  # 由内核 CLI 独占写入
    assert not hasattr(brains, "write_birth_three")          # 旧直写三件套已退役
    assert not hasattr(agentops, "repair_birth")


def test_instance_kernel_git_baseline(tmp_path, monkeypatch):
    """创建时给实例内核副本留一次基线提交（五员实测风险：/data/xuseek 无 git，
    改坏无法回滚）。机器只留锚、不代管之后的改动。"""
    def _extract(ver, d):
        Path(d).mkdir(parents=True, exist_ok=True)
        (Path(d) / "xuseek").mkdir()
        (Path(d) / "xuseek" / "__init__.py").write_text("")
        (Path(d) / "xuseek" / "cli.py").write_text("# kernel\n")

    monkeypatch.setattr(versions, "extract", _extract)
    monkeypatch.setattr(brains, "_load_pool", lambda: POOL)
    monkeypatch.setattr(brains, "get_config", lambda: _Cfg(tmp_path))
    monkeypatch.setattr(agentops, "get_config", lambda: _Cfg(tmp_path))
    monkeypatch.setattr(agentops, "_run_kernel_cli", lambda *a, **k: None)
    home = _Cfg(tmp_path).instance_home("agent-ab12")
    rec = {"id": "agent-ab12", "mission": "测试使命", "brains": ["deepseek"],
           "budgets": {}, "timezone": "", "runtime": "docker"}
    agentops._init_workspace(rec, "v2.9.132", [ROOT], "")
    src = home / "xuseek"
    assert (src / ".git").is_dir()
    out = subprocess.run(["git", "-C", str(src), "log", "--oneline"],
                         capture_output=True, text=True, timeout=30)
    assert "baseline v2.9.132" in out.stdout


# ── 起号：注册表 + 根目录两处查重 ────────────────────────────────────────

def test_gen_id_skips_ids_taken_at_root(monkeypatch):
    monkeypatch.setattr(agentops, "get_config", lambda: _Cfg("/nonexistent"))
    monkeypatch.setattr(agentops.registry, "get_agent", lambda aid: None)
    urls = []

    def fake_urlopen(url, timeout=None):
        urls.append(url)
        return _Resp(json.dumps({"entries": [{"id": "beef"}, {"id": "CAFE"},
                                             {"name": "无号条目"}]}))

    monkeypatch.setattr(agentops.urllib.request, "urlopen", fake_urlopen)
    seq = iter(["beef0000aaaa", "cafe0000bbbb", "d00d0000cccc"])
    monkeypatch.setattr(agentops.uuid, "uuid4", lambda: _U(next(seq)))
    assert agentops.gen_id(taken=agentops._root_directory_ids()) == "agent-d00d"
    assert urls == ["http://www.oppry.com:8400/directory?token=rt-x"]   # 查一次，不逐号查


def test_root_unreachable_refuses_to_assign(monkeypatch):
    """根目录问不到就不起号（撞号的事后处置是换号——全链路）。错误信息不带 token。"""
    monkeypatch.setattr(agentops, "get_config", lambda: _Cfg("/nonexistent"))

    def boom(url, timeout=None):
        raise OSError("connection refused")

    monkeypatch.setattr(agentops.urllib.request, "urlopen", boom)
    with pytest.raises(agentops.AgentError) as e:
        agentops._root_directory_ids()
    assert "查询失败" in str(e.value) and "rt-x" not in str(e.value)


# ── create_agent：缺省根 / 缺省运行时 / 创建地板 ─────────────────────────

def _mock_create_env(monkeypatch, tmp_path, taken={"beef"}):
    store = {}
    calls = []
    monkeypatch.setattr(agentops, "get_config", lambda: _Cfg(tmp_path))
    monkeypatch.setattr(agentops, "_resolve_source_choice", lambda v: "v2.10.45")
    monkeypatch.setattr(agentops.dockerctl, "docker_available", lambda: (True, ""))
    monkeypatch.setattr(agentops.registry, "file_lock", contextlib.nullcontext)
    monkeypatch.setattr(agentops.registry, "get_agent", lambda aid: store.get(aid))
    monkeypatch.setattr(agentops.registry, "add_agent",
                        lambda rec: store.setdefault(rec["id"], rec) or rec)
    monkeypatch.setattr(agentops, "_init_workspace",
                        lambda rec, ver, roots=None, extra="": calls.append(("init", list(roots or []))))
    monkeypatch.setattr(agentops, "spawn_and_verify",
                        lambda rec: calls.append(("spawn", rec["runtime"])))
    monkeypatch.setattr(agentops, "audit", lambda *a, **k: None)
    monkeypatch.setattr(agentops, "_root_directory_ids", lambda: set(taken))
    monkeypatch.setattr(brains, "_load_pool", lambda: POOL)
    return store, calls


def test_create_defaults(tmp_path, monkeypatch):
    store, calls = _mock_create_env(monkeypatch, tmp_path)
    seq = iter(["beef0000aaaa", "d00d0000bbbb", "eeee0000dddd"])
    monkeypatch.setattr(agentops.uuid, "uuid4", lambda: _U(next(seq)))
    rec = agentops.create_agent("测试", "使命", ["deepseek"])
    # 首摇 beef 撞根目录 → 重摇 d00d
    assert rec["id"] == "agent-d00d"
    assert rec["roots"] == [ROOT]                      # 不给 roots = 缺省根（引路星；名字保留）
    assert rec["runtime"] == "docker"                 # 缺省运行时取配置默认
    assert "port" not in rec                          # 端口已废（v2.10.x 起不再分配）
    assert "console" not in rec                       # 观察台已随内核移出
    assert calls == [("init", [ROOT]), ("spawn", "docker")]
    rec2 = agentops.create_agent("测试2", "使命", ["deepseek"], roots=[])
    assert rec2["id"] == "agent-eeee" and rec2["roots"] == []


def test_create_below_floor_refused(tmp_path, monkeypatch):
    store, calls = _mock_create_env(monkeypatch, tmp_path)
    monkeypatch.setattr(agentops, "_resolve_source_choice", lambda v: "v2.9.96")
    with pytest.raises(agentops.AgentError) as e:
        agentops.create_agent("测试", "使命", ["deepseek"])
    assert versions.CREATE_FLOOR in str(e.value)
    assert store == {} and calls == []                 # 零副作用


def test_create_root_down_refused(tmp_path, monkeypatch):
    store, calls = _mock_create_env(monkeypatch, tmp_path)

    def boom():
        raise agentops.AgentError("根目录查询失败，无法为 id 去重")

    monkeypatch.setattr(agentops, "_root_directory_ids", boom)
    with pytest.raises(agentops.AgentError):
        agentops.create_agent("测试", "使命", ["deepseek"])
    assert store == {} and calls == []


def test_create_explicit_id_keeps_number(tmp_path, monkeypatch):
    """显式 --id（重建保号场景）：只查本机注册表，跳过引路星在册查重。"""
    store, calls = _mock_create_env(monkeypatch, tmp_path, taken={"ab12"})
    rec = agentops.create_agent("测试", "使命", ["deepseek"], agent_id="ab12")
    assert rec["id"] == "agent-ab12"
    with pytest.raises(agentops.AgentError) as e:
        agentops.create_agent("测试2", "使命", ["deepseek"], agent_id="ab12")
    assert "撞号" in str(e.value)


# ── 观察台与端口：已随内核退役（回归锁面只出不进）───────────────────────

def test_observation_surface_retired():
    """内核 v2.10.12 起观察台移出内核：管理面不再有 console 开关、ui_url 入口
    （观察一律读落盘文件），compose 恒为纯守护。"""
    assert not hasattr(agentops, "_console")
    assert not hasattr(agentops, "ui_url")


def test_compose_body_is_pure_daemon(tmp_path, cfg):
    """compose 恒为纯守护：只起 serve，不绑观察台端口、不配 healthcheck。"""
    src = tmp_path / "xuseek"
    src.mkdir()
    y = dockerctl._render_compose("u", src, tmp_path, "v2.10.28")
    assert 'command: ["serve"]' in y
    assert "healthcheck" not in y
    assert "--port" not in y and "8765" not in y
    assert "ports:" not in y
    assert 'image: "xuseek:v2.10.28"' in y
    assert 'container_name: "u"' in y
    assert 'working_dir: "/data/xuseek"' in y
    assert "network_mode: host" in y and "restart: unless-stopped" in y
    assert 'HOME: "/data"' in y and 'XUSEEK_HOME: "/data"' in y


class _RT:
    def __init__(self, state="active"):
        self.state = state

    def unit_state(self, unit):
        return self.state

    def journal_tail(self, unit, n):
        return "fake log"


def test_wait_ready_reads_serve_ready_fact(tmp_path, monkeypatch):
    """就绪证据 = 内核守护写过 serve_ready 事实/文件（晚于本次拉起）；
    存量旧文件不算；载体没起来 = 不过。"""
    monkeypatch.setattr(agentops, "get_config", lambda: _Cfg(tmp_path))
    home = _Cfg(tmp_path).instance_home("agent-ab12")
    agent = {"id": "agent-ab12", "runtime": "docker"}
    rt = _RT()
    with pytest.raises(agentops.AgentError) as e:
        agentops._wait_ready(agent, 1.2, rt=rt)
    assert "未通过验收" in str(e.value)
    marker = home / "data" / "serve_ready.json"
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text("{}")
    assert agentops._wait_ready(agent, 5, rt=rt) is None
    old = time.time() - 500
    os.utime(marker, (old, old))
    with pytest.raises(agentops.AgentError):
        agentops._wait_ready(agent, 1.2, rt=rt)
    # 载体没起来 = 不过
    marker.write_text("{}")
    with pytest.raises(agentops.AgentError):
        agentops._wait_ready(agent, 1.2, rt=_RT("failed"))


def test_wait_ready_accepts_serve_ready_fact_row(tmp_path, monkeypatch):
    """账本里的 serve_ready 行也算就绪证据（内核 v2.10.9 起写事实，不写文件）。"""
    monkeypatch.setattr(agentops, "get_config", lambda: _Cfg(tmp_path))
    home = _Cfg(tmp_path).instance_home("agent-ab12")
    agent = {"id": "agent-ab12", "runtime": "docker"}
    factsdb.append(home, "serve_ready", at=time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                                           time.gmtime()))
    assert agentops._wait_ready(agent, 5, rt=_RT()) is None


def test_patch_rejects_retired_and_owned_fields(tmp_path, monkeypatch):
    store = {"agent-ab12": {"id": "agent-ab12", "name": "x", "mission": "m", "brains": [],
                           "source_version": "v2.10.28", "expose": False}}
    monkeypatch.setattr(agentops, "get_agent_or_404", lambda aid: dict(store[aid]))
    monkeypatch.setattr(agentops.registry, "update_agent",
                        lambda aid, patch: store[aid].update(patch) or dict(store[aid]))
    monkeypatch.setattr(agentops, "audit", lambda *a, **k: None)
    # console 已随内核退役：不再是可改字段
    with pytest.raises(agentops.AgentError) as e:
        agentops.patch_agent("agent-ab12", {"console": False})
    assert "不可修改的字段" in str(e.value)
    # mission/budgets 归 agent 自治
    with pytest.raises(agentops.AgentError) as e:
        agentops.patch_agent("agent-ab12", {"mission": "新使命"})
    assert "自治" in str(e.value)
    # 簿记层字段照旧可改、不重启
    r = agentops.patch_agent("agent-ab12", {"name": "改名", "note": "备注"})
    assert store["agent-ab12"]["name"] == "改名"
    assert r["restart_required"] is False and r["restarted"] is False


# ── 观察台关着：管理面读落盘文件（内核观察面的本源）─────────────────────

def test_observe_from_files(tmp_path, monkeypatch):
    monkeypatch.setattr(agentops, "_home", lambda a: tmp_path)
    (tmp_path / "data").mkdir()
    (tmp_path / "workspace" / "playbook").mkdir(parents=True)
    # 旧内核标记：有 events.py 才读 events.jsonl（新内核走 facts 推导）
    (tmp_path / "xuseek" / "xuseek").mkdir(parents=True)
    (tmp_path / "xuseek" / "xuseek" / "events.py").write_text("", encoding="utf-8")
    (tmp_path / "data" / "events.jsonl").write_text(
        '{"event":"a"}\n{坏行\n{"event":"b"}\n{"event":"c"}\n', encoding="utf-8")
    factsdb.append(tmp_path, "session_end", session_id="s1",
                   at="2026-12-01T00:00:00Z", requested_sleep_seconds=60)
    assert [e["event"] for e in agentops._observe_files({}, "events", 10)] == ["a", "b", "c"]
    assert [e["event"] for e in agentops._observe_files({}, "events", 2)] == ["b", "c"]
    st = agentops._observe_files({}, "status", 10)
    assert st["observed_via"] == "files"
    assert st["daemon"] == {"state": "sleeping", "session_count": 1,
                           "current_session": None, "next_wake_at": "2026-12-01T00:01:00Z"}
    assert st["mission_file"] == {"exists": False, "bytes": 0}
    (tmp_path / "data" / "breath.json").write_text('{"session_id": "s2"}', encoding="utf-8")
    assert agentops._observe_files({}, "status", 10)["daemon"] == {
        "state": "running_session", "session_count": 1,
        "current_session": "s2", "next_wake_at": None}


def test_observe_reads_files_for_any_runtime(tmp_path, monkeypatch):
    """观察一律读落盘文件——与运行时/观察台无关（内核 v2.10.12 起）。"""
    monkeypatch.setattr(agentops, "get_agent_or_404", lambda aid: {
        "id": aid, "runtime": "docker"})
    monkeypatch.setattr(agentops, "_observe_files",
                        lambda a, what, limit: ("files", what, limit))
    assert agentops.observe("agent-ab12", "events", 7) == ("files", "events", 7)
    with pytest.raises(agentops.AgentError):
        agentops.observe("agent-ab12", "nope")


def test_observe_events_derived_from_facts(tmp_path, monkeypatch):
    """新内核没有 events.py：事件流从 facts.db 最近事实推导（含 llm_request + 响应）。"""
    monkeypatch.setattr(agentops, "_home", lambda a: tmp_path)
    (tmp_path / "data").mkdir()
    factsdb.append(tmp_path, "session_start", session_id="s1")
    factsdb.append(tmp_path, "llm_subcall", brain="fad0/flash", model="flash",
                   status="completed", duration_ms=1234,
                   usage={"input_tokens": 321, "output_tokens": 12})
    factsdb.append(tmp_path, "session_end", session_id="s1",
                   stop_reason="ok", rounds=1)
    evs = agentops._observe_files({}, "events", 10)
    assert [e["event"] for e in evs] == [
        "session_start", "llm_request", "llm_response", "session_end"]
    assert evs[2]["brain"] == "fad0/flash"
    assert evs[2]["elapsed_s"] == 1.23
    assert evs[2]["context_tokens"] == 321
    assert evs[2]["status"] == "completed"
    assert agentops._observe_files({}, "events", 2)[-1]["event"] == "session_end"


# ── API 模型：缺省值即新世界 ────────────────────────────────────────────

def _models():
    """按文件路径加载 api/models.py——导入 xusi.api 包会注册全部路由（要
    python-multipart），与这几个字段的缺省值无关。"""
    import importlib.util
    p = Path(versions.__file__).parent / "api" / "models.py"
    spec = importlib.util.spec_from_file_location("xusi_api_models_under_test", p)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_api_model_defaults():
    m = _models()
    req = m.CreateAgentReq(mission="m", brains=["a"])
    assert req.roots is None        # None = 缺省根（引路星）
    assert req.runtime is None      # None = 缺省取 [manager].default_runtime
    assert req.timezone == ""       # 缺省 = 管理面宿主时区
    assert "console" not in m.CreateAgentReq.model_fields   # 观察台已退役
    assert m.PatchAgentReq(note="n").model_dump(exclude_none=True) == {"note": "n"}


def test_restart_rerenders_params(tmp_path, monkeypatch):
    """restart 必须走重渲染那条路（_respawn）：rt.restart 只重启现有载体、沿用
    旧启动参数——改参（runtime 等）只保存再重启的话新值永远不生效。"""
    calls = []
    monkeypatch.setattr(agentops, "get_agent_or_404", lambda aid: {
        "id": aid, "runtime": "docker", "source_version": "v2.10.28"})
    monkeypatch.setattr(agentops, "_rt", lambda a: _RT("active"))
    monkeypatch.setattr(agentops, "_unit", lambda a: "u")
    monkeypatch.setattr(agentops, "_notify_carrier_op",
                        lambda *a: calls.append(("notify", a[1])))
    monkeypatch.setattr(agentops, "_respawn", lambda a: calls.append(("respawn", a["runtime"])))
    monkeypatch.setattr(agentops, "_finalize",
                        lambda aid, desired, action: {"id": aid, "action": action})
    monkeypatch.setattr(agentops.dockerctl, "restart",
                        lambda unit: calls.append(("BAD rt.restart", unit)))
    monkeypatch.setattr(agentops.systemdctl, "restart",
                        lambda unit: calls.append(("BAD systemdctl.restart", unit)))
    assert agentops.restart("agent-ab12")["action"] == "restart"
    assert calls == [("notify", "重启"), ("respawn", "docker")]


def test_daemon_status_reads_continuation(tmp_path, monkeypatch):
    from datetime import datetime, timezone
    monkeypatch.setattr(agentops, "_home", lambda a: tmp_path)
    (tmp_path / "data").mkdir()
    # 取消泊停（v2.10.56）：continuation wake_at=None → sleeping（不再 parked）
    factsdb.append(tmp_path, "session_end", session_id="c1",
                   continuation={"action": "run", "wake_at": None,
                                 "wake_on": [{"type": "mail", "from": "admin"}]})
    st = agentops._daemon_block(tmp_path)
    assert st["state"] == "sleeping" and st["next_wake_at"] is None
    # 新内核：continuation 定时 → sleeping + wake_at 格式化
    factsdb.append(tmp_path, "session_end", session_id="c2",
                   continuation={"action": "run", "wake_at": 1796000000.0,
                                 "wake_on": [{}]})
    st = agentops._daemon_block(tmp_path)
    assert st["state"] == "sleeping"
    assert st["next_wake_at"] == datetime.fromtimestamp(
        1796000000.0, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    # 旧内核字段：无 continuation 时 stop_requested 也只是 sleeping（无泊停），无假唤醒点
    factsdb.append(tmp_path, "session_end", session_id="c3", stop_requested=True)
    st = agentops._daemon_block(tmp_path)
    assert st["state"] == "sleeping" and st["next_wake_at"] is None
    # 旧账本残留 admin-only wake_on：状态一律 sleeping（内核 v2.10.56 已拒绝该条件）
    factsdb.append(tmp_path, "session_end", session_id="c4",
                   at="2026-12-20T13:03:01Z", stop_reason="end_session",
                   wake_after_s=None, wake_on=[{"type": "mail", "from": "admin"}])
    st = agentops._daemon_block(tmp_path)
    assert st["state"] == "sleeping" and st["next_wake_at"] is None
    # 数字 wake_after_s → sleeping, next = at + N
    factsdb.append(tmp_path, "session_end", session_id="c5",
                   at="2026-12-20T13:03:01Z", stop_reason="end_session",
                   wake_after_s=120, wake_on=[{"type": "mail"}, {"type": "bell"}])
    st = agentops._daemon_block(tmp_path)
    assert st["state"] == "sleeping" and st["next_wake_at"] == "2026-12-20T13:05:01Z"
    # wake_after_s=null + 事件 → sleeping 但无定时（不得回落到默认 600s 假时间）
    factsdb.append(tmp_path, "session_end", session_id="c6",
                   at="2026-12-20T13:03:01Z", stop_reason="end_session",
                   wake_after_s=None, wake_on=[{"type": "mail"}, {"type": "bell"}])
    st = agentops._daemon_block(tmp_path)
    assert st["state"] == "sleeping" and st["next_wake_at"] is None
    # 异常终局无 wake_after_s → 内核默认节律 600s
    factsdb.append(tmp_path, "session_end", session_id="c7",
                   at="2026-12-20T13:03:01Z", stop_reason="llm_error: x")
    st = agentops._daemon_block(tmp_path)
    assert st["state"] == "sleeping" and st["next_wake_at"] == "2026-12-20T13:13:01Z"
