"""注册表：etc/agents.json —— 管理面自己的簿记（agent 档案 + 期望态）。

注册表记的是管理面侧的事实：id/name/端口/暴露开关/期望态/创建时的
mission·brains·budgets·roots 快照（出生配置已渲染进 config.toml，
此后归 agent 自治，快照仅供展示）。

写入原子（tmp + os.replace，600——roots 快照含根 token 明文），进程内加锁；
进程间用 etc/.registry.lock 的 flock 互斥——serve 进程（reconcile 线程）与
CLI 进程互不可见，进程内锁管不住这两者（file_lock，见下）。
"""
from __future__ import annotations

try:  # POSIX flock；Windows = msvcrt 范围锁（进程退出自动释放）
    import fcntl
except ImportError:
    fcntl = None
    import msvcrt
import hmac
import json
import os
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_LOCK = threading.RLock()

# flock 载体：file_lock 的深度计数被 _LOCK 保护（同取同放），嵌套调用
# （create 的外层锁 + add_agent 的内层锁）复用同一 fd，不会对新 fd 二次
# flock 自锁。
_lock_fd = None
_lock_depth = 0

# 期望态：running（常驻呼吸）/ stopped（停机，不自动拉起）/ paused（SIGSTOP 冻结）
DESIRED_STATES = ("running", "stopped", "paused")


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _agents_file() -> Path:
    from .config import get_config
    return get_config().agents_file


@contextmanager
def file_lock():
    """跨进程互斥（flock 建议锁）：注册表/端口分配的临界段在 CLI 进程与 serve
    进程（reconcile 线程）之间互斥。锁文件内容无意义，仅作 flock 载体（"a"
    打开避免 truncate 竞态）。与 _LOCK 同取同放、深度计数复用同一 fd——嵌套
    （如 create_agent 外层持锁后调 add_agent）不会二次 flock 自锁。"""
    global _lock_fd, _lock_depth
    with _LOCK:
        if _lock_depth == 0:
            f = _agents_file().parent / ".registry.lock"
            f.parent.mkdir(parents=True, exist_ok=True)
            _lock_fd = open(f, "a")
            try:
                os.chmod(f, 0o600)
            except OSError:
                pass
            if fcntl is not None:
                fcntl.flock(_lock_fd, fcntl.LOCK_EX)
            else:
                _lock_fd.seek(0)
                msvcrt.locking(_lock_fd.fileno(), msvcrt.LK_LOCK, 1)
        _lock_depth += 1
    try:
        yield
    finally:
        with _LOCK:
            _lock_depth -= 1
            if _lock_depth == 0:
                if fcntl is not None:
                    fcntl.flock(_lock_fd, fcntl.LOCK_UN)
                else:
                    _lock_fd.seek(0)
                    msvcrt.locking(_lock_fd.fileno(), msvcrt.LK_UNLCK, 1)
                _lock_fd.close()
                _lock_fd = None


def _load() -> dict:
    f = _agents_file()
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("agents"), list):
            return data
    except FileNotFoundError:
        pass
    except Exception:
        pass
    return {"agents": []}


def _save(data: dict) -> None:
    f = _agents_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        tmp.chmod(0o600)   # roots 快照含根 token 明文，比 644 更稳
    except OSError:
        pass
    tmp.replace(f)


def list_agents() -> list[dict]:
    with _LOCK:
        return list(_load()["agents"])


def get_agent(agent_id: str) -> dict | None:
    with _LOCK:
        for a in _load()["agents"]:
            if a.get("id") == agent_id:
                return a
    return None


def find_by_access_token(token: str) -> dict | None:
    """按专属 token 找 agent 记录（authtok.verify 的第二路比对用）。

    记录字段 `access_token` = {"token", "created_at"}（缺失/null = 未签发）。
    逐条 compare_digest（bytes 形）——早退的 str == 会泄露前缀时序。
    不加缓存：_load() 每次读盘本就是本模块的既有模式（get_agent 同款），
    换来 CLI regen/clear 对 serve 进程免重启即时生效。"""
    if not token:
        return None
    tb = token.encode("utf-8")
    with _LOCK:
        for a in _load()["agents"]:
            at = a.get("access_token")
            if isinstance(at, dict) and at.get("token"):
                if hmac.compare_digest(str(at["token"]).encode("utf-8"), tb):
                    return a
    return None


def add_agent(rec: dict) -> dict:
    with _LOCK, file_lock():
        data = _load()
        data["agents"].append(rec)
        _save(data)
    return rec


def update_agent(agent_id: str, patch: dict) -> dict | None:
    """合并更新（浅合并顶层键），自动刷新 updated_at。"""
    with _LOCK, file_lock():
        data = _load()
        for a in data["agents"]:
            if a.get("id") == agent_id:
                a.update(patch)
                a["updated_at"] = now_iso()
                _save(data)
                return a
    return None


def remove_agent(agent_id: str) -> bool:
    with _LOCK, file_lock():
        data = _load()
        before = len(data["agents"])
        data["agents"] = [a for a in data["agents"] if a.get("id") != agent_id]
        if len(data["agents"]) == before:
            return False
        _save(data)
    return True


