"""出生供给走内核已有功能 + 起号去重 + 观察台缺省关（2026-12-02）。

主人三条：① id 是 xusi 起的，起号前先到引路星查重；② 启动时不起内核观察台
（缺省关，观察经管理面），改参数处可开关；③ 引路星是根目录，保持一致。
外加约束：xusi 要充分使用内核已有的功能，不要随便写 workspace 目录——出生
供给（使命 / 身份 / 根）只写进 config [provision]，由内核首启物化。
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
    default_runtime = "docker"
    default_roots = [ROOT]
    display_timezone = "Asia/Shanghai"

    def __init__(self, root):
        self.root = Path(root)

    def instance_home(self, aid):
        return self.root / "instances" / aid

    def unit_name(self, aid):
        return f"xusi-a-{aid}"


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


# ── 出生供给：只写 config，[provision] 三样齐 ─────────────────────────────

def test_render_provision_full(tmp_path, monkeypatch):
    monkeypatch.setattr(brains, "_load_pool", lambda: POOL)
    monkeypatch.setattr(brains, "get_config", lambda: _Cfg(tmp_path))
    text = brains.render_agent_config("盯住一线\n别慌", ["deepseek"],
                                     instance_id="ab12", roots=[ROOT])
    cfg = tomllib.loads(text)
    assert cfg["provision"]["mission"] == "盯住一线\n别慌"
    assert cfg["provision"]["id"] == "ab12"
    assert cfg["provision"]["roots"] == [{"address": ROOT["address"], "token": "rt-x",
                                          "name": "引路星"}]
    assert cfg["brain"]["default"] == "deepseek"
    # 出生配置里不再指「身份卡」（内核 v2.9.117：号只在地址簿 peers.json 的 my_id）
    assert "我的身份" not in text and "my_id" in text


def test_render_provision_escapes(tmp_path, monkeypatch):
    """使命含引号 / 反斜杠 / 换行——逐字往返（TOML 基本字符串 = JSON 转义）。"""
    monkeypatch.setattr(brains, "_load_pool", lambda: POOL)
    monkeypatch.setattr(brains, "get_config", lambda: _Cfg(tmp_path))
    weird = '他说："C:\\path"\n第二行\t带制表'
    cfg = tomllib.loads(brains.render_agent_config(weird, ["deepseek"]))
    assert cfg["provision"]["mission"] == weird


def test_render_no_provision_when_empty(tmp_path, monkeypatch):
    monkeypatch.setattr(brains, "_load_pool", lambda: POOL)
    monkeypatch.setattr(brains, "get_config", lambda: _Cfg(tmp_path))
    text = brains.render_agent_config("", ["deepseek"])
    assert "[provision]" not in text


def test_xusi_never_writes_workspace(tmp_path, monkeypatch):
    """创建只落 config.toml；workspace/ 一个字节都不写——出生文件归内核物化。"""
    def _extract(ver, d):
        Path(d).mkdir(parents=True, exist_ok=True)
        (Path(d) / "xuseek").mkdir()
        (Path(d) / "xuseek" / "__init__.py").write_text("")

    monkeypatch.setattr(versions, "extract", _extract)
    monkeypatch.setattr(brains, "_load_pool", lambda: POOL)
    monkeypatch.setattr(brains, "get_config", lambda: _Cfg(tmp_path))
    monkeypatch.setattr(agentops, "get_config", lambda: _Cfg(tmp_path))   # 实例目录落 tmp，别碰真 instances/
    home = _Cfg(tmp_path).instance_home("agent-ab12")
    rec = {"id": "agent-ab12", "mission": "测试使命", "brains": ["deepseek"],
           "budgets": {}, "timezone": ""}
    agentops._init_workspace(rec, "v2.9.132", [ROOT], "")
    cfg = tomllib.loads((home / "config.toml").read_text(encoding="utf-8"))
    assert cfg["provision"]["id"] == "ab12" and cfg["provision"]["mission"] == "测试使命"
    assert not (home / "workspace").exists()
    assert not hasattr(brains, "write_birth_three")          # 直写出生件已退役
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
    home = _Cfg(tmp_path).instance_home("agent-ab12")
    rec = {"id": "agent-ab12", "mission": "测试使命", "brains": ["deepseek"],
           "budgets": {}, "timezone": ""}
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


# ── create_agent：缺省根 / 缺省无观察台 / 创建地板 ────────────────────────

def _mock_create_env(monkeypatch, tmp_path, taken={"beef"}):
    store = {}
    calls = []
    monkeypatch.setattr(agentops, "get_config", lambda: _Cfg(tmp_path))
    monkeypatch.setattr(agentops, "_resolve_source_choice", lambda v: "v2.10.20")
    monkeypatch.setattr(agentops.dockerctl, "docker_available", lambda: (True, ""))
    monkeypatch.setattr(agentops.registry, "file_lock", contextlib.nullcontext)
    monkeypatch.setattr(agentops.registry, "get_agent", lambda aid: store.get(aid))
    monkeypatch.setattr(agentops.registry, "add_agent",
                        lambda rec: store.setdefault(rec["id"], rec) or rec)
    monkeypatch.setattr(agentops, "_init_workspace",
                        lambda rec, ver, roots=None, extra="": calls.append(("init", list(roots or []))))
    monkeypatch.setattr(agentops, "spawn_and_verify",
                        lambda rec: calls.append(("spawn", rec["console"])))
    monkeypatch.setattr(agentops, "audit", lambda *a, **k: None)
    monkeypatch.setattr(agentops, "_root_directory_ids", lambda: set(taken))
    monkeypatch.setattr(agentops.ports, "allocate", lambda port=None: 8765)
    monkeypatch.setattr(brains, "_load_pool", lambda: POOL)
    return store, calls


def test_create_defaults(tmp_path, monkeypatch):
    store, calls = _mock_create_env(monkeypatch, tmp_path)
    seq = iter(["beef0000aaaa", "d00d0000bbbb", "eeee0000dddd"])
    monkeypatch.setattr(agentops.uuid, "uuid4", lambda: _U(next(seq)))
    rec = agentops.create_agent("测试", "使命", ["deepseek"])
    # 首摇 beef 撞根目录 → 重摇 d00d
    assert rec["id"] == "agent-d00d"
    assert rec["console"] is False                      # 观察台缺省关
    assert rec["roots"] == [ROOT]                      # 不给 roots = 缺省根（引路星；名字保留）
    assert rec["port"] == 8765                         # 端口照常预留
    assert calls == [("init", [ROOT]), ("spawn", False)]
    rec2 = agentops.create_agent("测试2", "使命", ["deepseek"], roots=[], console=True)
    assert rec2["id"] == "agent-eeee" and rec2["roots"] == [] and rec2["console"] is True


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


# ── 观察台开关：起法 / 验收 / 改参 ──────────────────────────────────────

def test_console_default_for_legacy_is_on():
    assert agentops._console({}) is True                   # 存量记录无字段 = 开（行为不变）
    assert agentops._console({"console": False}) is False


def test_compose_render_console_on_off(tmp_path):
    src = tmp_path / "xuseek"
    src.mkdir()
    on = dockerctl._render_compose("u", src, tmp_path, "127.0.0.1", 8765,
                                    "v2.9.132", console=True)
    off = dockerctl._render_compose("u", src, tmp_path, "127.0.0.1", 8765,
                                    "v2.9.132", console=False)
    assert '["serve", "--host", "127.0.0.1", "--port", "8765"]' in on
    assert "/v1/health" in on and "healthcheck:" in on
    assert '["serve", "--no-console"]' in off
    assert "healthcheck" not in off and "8765" not in off
    assert "restart: unless-stopped" in off and "network_mode: host" in off


class _RT:
    def __init__(self, state="active"):
        self.state = state

    def unit_state(self, unit):
        return self.state

    def journal_tail(self, unit, n):
        return "fake log"


def test_wait_ready_without_console(tmp_path, monkeypatch):
    """观察台关着：就绪证据 = 内核守护写过下限承诺文件（晚于本次拉起）；存量旧文件不算。"""
    monkeypatch.setattr(agentops, "get_config", lambda: _Cfg(tmp_path))
    agent = {"id": "agent-ab12", "console": False, "runtime": "docker", "port": 8765}
    marker = _Cfg(tmp_path).instance_home("agent-ab12") / "data" / "stall_floor.json"
    marker.parent.mkdir(parents=True)
    rt = _RT()
    with pytest.raises(agentops.AgentError) as e:
        agentops._wait_ready(agent, 1.2, rt=rt)
    assert "未通过验收" in str(e.value)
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
    # 观察台开着 → 仍走端口验收
    monkeypatch.setattr(agentops, "wait_health",
                        lambda port, aid, timeout=None, *, rt=None: "by-port")
    assert agentops._wait_ready({"id": "x", "console": True, "port": 1, "runtime": "docker"},
                               5, rt=rt) == "by-port"


def test_patch_console(tmp_path, monkeypatch):
    store = {"agent-ab12": {"id": "agent-ab12", "name": "x", "mission": "m", "brains": [],
                           "port": 1, "console": True, "source_version": "v2.9.132",
                           "expose": False}}
    monkeypatch.setattr(agentops, "get_agent_or_404", lambda aid: dict(store[aid]))
    monkeypatch.setattr(agentops.registry, "update_agent",
                        lambda aid, patch: store[aid].update(patch) or dict(store[aid]))
    monkeypatch.setattr(agentops, "audit", lambda *a, **k: None)
    r = agentops.patch_agent("agent-ab12", {"console": False})
    assert r["restart_required"] is True and r["restarted"] is False
    assert store["agent-ab12"]["console"] is False
    # 更老的内核不认 --no-console：关不了，先升级
    store["agent-ab12"].update(source_version="v2.9.96", console=True)
    with pytest.raises(agentops.AgentError) as e:
        agentops.patch_agent("agent-ab12", {"console": False})
    assert versions.CREATE_FLOOR in str(e.value) and store["agent-ab12"]["console"] is True
    # 开 → 任何内核都行
    assert agentops.patch_agent("agent-ab12", {"console": True})["restart_required"] is False


def test_ui_url_without_console(tmp_path, monkeypatch):
    monkeypatch.setattr(agentops, "get_agent_or_404", lambda aid: {
        "id": aid, "port": 8765, "console": False, "expose": False, "runtime": "docker"})
    monkeypatch.setattr(agentops.dockerctl, "unit_state", lambda unit: "active")
    u = agentops.ui_url("agent-ab12")
    assert u == {"id": "agent-ab12", "port": 8765, "token": "", "expose": False,
                 "enabled": False, "active": True}   # 没有入口；不签 token


# ── 观察台关着：管理面读落盘文件（内核观察面的本源）─────────────────────

def test_observe_from_files(tmp_path, monkeypatch):
    monkeypatch.setattr(agentops, "_home", lambda a: tmp_path)
    (tmp_path / "data").mkdir()
    (tmp_path / "workspace" / "playbook").mkdir(parents=True)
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


def test_observe_dispatches_by_console(tmp_path, monkeypatch):
    monkeypatch.setattr(agentops, "get_agent_or_404", lambda aid: {
        "id": aid, "console": False, "runtime": "docker"})
    monkeypatch.setattr(agentops, "_observe_files",
                        lambda a, what, limit: ("files", what, limit))
    assert agentops.observe("agent-ab12", "events", 7) == ("files", "events", 7)
    with pytest.raises(agentops.AgentError):
        agentops.observe("agent-ab12", "nope")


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
    assert m.CreateAgentReq(mission="m", brains=["a"]).console is False
    assert m.CreateAgentReq(mission="m", brains=["a"]).roots is None   # None = 缺省根（引路星）
    assert m.PatchAgentReq(console=False).model_dump(exclude_none=True) == {"console": False}


def test_restart_rerenders_params(tmp_path, monkeypatch):
    """restart 必须走重渲染那条路（_respawn）：rt.restart 只重启现有载体、沿用
    旧启动参数——改参（expose / console）只保存再重启的话新值永远不生效。"""
    calls = []
    monkeypatch.setattr(agentops, "get_agent_or_404", lambda aid: {
        "id": aid, "console": True, "runtime": "docker", "port": 8765})
    monkeypatch.setattr(agentops, "_rt", lambda a: _RT("active"))
    monkeypatch.setattr(agentops, "_unit", lambda a: "u")
    monkeypatch.setattr(agentops, "_notify_carrier_op",
                        lambda *a: calls.append(("notify", a[1])))
    monkeypatch.setattr(agentops, "_respawn", lambda a: calls.append(("respawn", a["console"])))
    monkeypatch.setattr(agentops, "_finalize",
                        lambda aid, desired, action: {"id": aid, "action": action})
    monkeypatch.setattr(agentops.dockerctl, "restart",
                        lambda unit: calls.append(("BAD rt.restart", unit)))
    monkeypatch.setattr(agentops.systemdctl, "restart",
                        lambda unit: calls.append(("BAD systemdctl.restart", unit)))
    assert agentops.restart("agent-ab12")["action"] == "restart"
    assert calls == [("notify", "重启"), ("respawn", True)]
