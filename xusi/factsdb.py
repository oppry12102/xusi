"""机器事实账（data/facts.db）的管理面访问——与内核 xuseek/facts.py 同一条账本纪律。

内核 v2.7.79 起，事实账（SQLite WAL）是机器事实与全部异步消息的**唯一落点**：
mail（管理员投信）/ outbox（大脑外发）/ session_end（会话索引）都是账本行——
mailbox.jsonl / outbox.jsonl / sessions.jsonl 全部退役。管理面只做两件事：

- 投信：append 一条 mail 事实（与内核 `xuseek mail` / 观测台投信表单同语义，
  sender=admin；daemon 休眠中轮询位点，数秒内被唤醒）；
- 只读查询：outbox / mail / session_end 的尾部 N 行（详情页管理员/同伴信箱与呼吸列表用）。

与内核同纪律：
- WAL + busy_timeout：多进程并发写安全（管理面投信与内核收信/外发互不阻塞）；
- 每次调用开库、用完即关：无进程级连接缓存，运行中删/换 facts.db 不分裂账本；
- autocommit（isolation_level=None）：写完即放锁；
- 表结构 = 内核 facts 表的同款 schema（n/at/type/body + idx_facts_type，
  CREATE TABLE IF NOT EXISTS 幂等——空 home 上先投信、内核首启照常用）；
- 坏行单点兜底：body 解不开返回 raw 事实（可见、可跳），不击穿读路径。
"""
from __future__ import annotations

import json
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path


def _iso() -> str:
    """UTC ISO8601 秒级（与内核 clock.iso 同格式：2026-08-04T02:05:15Z）。"""
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _path(home: Path) -> Path:
    return home / "data" / "facts.db"


def _conn(home: Path) -> sqlite3.Connection:
    """每次调用开库（用完由调用方 close）。表结构与内核 facts.py 逐字节同款。
    管理面与内核同机同用户（全原生/同宿主）——直接本地打开 WAL 库。"""
    p = _path(home)
    p.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(str(p), timeout=5, isolation_level=None)
    try:
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA busy_timeout=5000")
        c.execute(
            "CREATE TABLE IF NOT EXISTS facts("
            "n INTEGER PRIMARY KEY AUTOINCREMENT,"
            "at TEXT NOT NULL, type TEXT NOT NULL, body TEXT NOT NULL)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_facts_type ON facts(type)")
        return c
    except Exception:
        c.close()
        raise


def _row(n: int, type: str, body: str) -> dict:
    """单行兜底：body 解析失败返回 raw 事实（与内核 facts._row 同口径）。"""
    try:
        fact = json.loads(body)
    except (ValueError, TypeError):
        return {"n": n, "type": type, "raw": body, "unparseable": True}
    fact["n"] = n
    return fact


def append(home: Path, type: str, **fields) -> dict:
    """追加一条事实（管理面目前只投 mail；永不删）。返回带行号 n 的事实。"""
    fact = {"type": type, "at": _iso(), **fields}
    conn = _conn(home)
    try:
        cur = conn.execute(
            "INSERT INTO facts(at, type, body) VALUES (?,?,?)",
            (fact["at"], type, json.dumps(fact, ensure_ascii=False)))
        fact["n"] = cur.lastrowid
        return fact
    finally:
        conn.close()


def count(home: Path, type: str) -> int:
    """某类型事实行总数（SQL 层 COUNT，不解析 body）——观察面读「跑过几口」用。"""
    try:
        conn = _conn(home)
        try:
            row = conn.execute("SELECT COUNT(*) FROM facts WHERE type = ?",
                               (type,)).fetchone()
            return int(row[0]) if row else 0
        finally:
            conn.close()
    except Exception:
        return 0


def tail(home: Path, type: str | None = None, limit: int | None = None) -> list[dict]:
    """指定类型（None = 全部）最近的 limit 条，按行号升序返回（时间序）。

    「最近 N 条」语义（信箱/会话列表调用方）；LIMIT 在 SQL 层做，不整表解 JSON。
    facts.db 不存在/无行 → []（年轻 agent 首口呼吸前没有账本行）。"""
    q = "SELECT n, type, body FROM facts"
    args: list = []
    if type is not None:
        q += " WHERE type = ?"
        args.append(type)
    conn = _conn(home)
    try:
        if limit:
            rows = conn.execute(q + " ORDER BY n DESC LIMIT ?",
                                args + [int(limit)]).fetchall()
            rows.reverse()
        else:
            rows = conn.execute(q + " ORDER BY n ASC", args).fetchall()
    finally:
        conn.close()
    return [_row(r, t, b) for r, t, b in rows]


def session_stall(home: Path, threshold_s: float) -> tuple[bool, str]:
    """会话是否停滞（win_supervisor._stalled 的账本同款判据，管理面侧收口）：
    末条 session_start 晚于 session_end/crash = 会话中；本会话最新的
    llm_subcall 作活动量——停滞超阈 = stalled。睡眠/驻留（无会话）不判；
    账本读不出/时刻坏不判（可盲不可乱）。threshold_s ≤ 0 = 关。

    用途：仅 win_supervisor 内联看门狗（Windows 原生机无 systemd/docker
    进程级守护可依赖）。管理面 reconcile 不做会话健康判定——长工具调用
    （跑门 40 分钟、拉镜像数小时）期间 llm_subcall 天然沉默，据此重启
    容器是误杀；载体死活归各运行时自己的进程级守护。"""
    if threshold_s <= 0:
        return False, ""
    try:
        conn = _conn(home)
        try:
            def _last(t: str):
                r = conn.execute(
                    "SELECT n, at FROM facts WHERE type=? ORDER BY n DESC LIMIT 1",
                    (t,)).fetchone()
                return (int(r[0]), str(r[1] or "")) if r else (0, "")
            s_n, s_at = _last("session_start")
            e_n, _ = _last("session_end")
            c_n, _ = _last("session_crash")
            act = conn.execute(
                "SELECT at FROM facts WHERE type='llm_subcall' AND n>? "
                "ORDER BY n DESC LIMIT 1", (s_n,)).fetchone()
        finally:
            conn.close()
        if s_n == 0 or s_n <= max(e_n, c_n):
            return False, ""      # 无会话/睡眠驻留：不判
        base_at = str(act[0]) if act else s_at
        t0 = datetime.fromisoformat(base_at.replace("Z", "+00:00"))
        age = time.time() - t0.timestamp()
        if age <= threshold_s:
            return False, ""
        return True, (f"会话活动停滞 {age:.0f}s > {threshold_s:.0f}s"
                      "（活动源=账本 llm_subcall）")
    except Exception:
        return False, ""          # 坏账不判
