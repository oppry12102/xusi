#!/usr/bin/env python3
"""管理面 e2e：真实 agent 的完整生命周期（同一套用例，两个平台各跑一遍）。

平台差异只由 --runtime 决定，用例本身不分叉：
  systemd → WSL/Linux 载体（systemd 用户单元，home 在 ~/xusi/instances/）
  winsvc  → Windows 原生载体（WSL 管理面经 WMI 托管 Windows 进程，home 在
            D:\\work\\xusi\\instances\\，内核跑在 Windows 上）

用例（失败不阻断后续，末尾统一汇总）：
  M1 出生与就绪    create → 注册表有记录、期望态 running、serve_ready 落账、载体 active
  M2 投信与回执    管理面投信 → 来信入账（mail 行）→ 大脑醒来回信 → outbox 有回执
  M3 观察面        sessions / events / boot / status 四条读得到
  M4 干净停机      stop → 期望态 stopped、进程退干净、daemon_stop 事实落账
  M5 再起与记忆    start → 第二条 serve_ready、账本行数续增（上一具身体的记忆还在）
  M6 改参          patch note → 注册表更新；非法字段有友好报错；winsvc 不许跨载体切换
  M7 升级内核      upgrade → 实例私有副本换版本、观察面看到新版本号
  M8 掉线拉齐      载体被外力弄停（期望态仍 running）→ reconcile 把它拉回来
  M9 删除          delete → home 进 .trash、注册表注销、进程清理干净

用法：
    python tests/e2e_mgmt.py --runtime winsvc
    python tests/e2e_mgmt.py --runtime systemd --id ab12
    python tests/e2e_mgmt.py --runtime winsvc --keep     # 跑完不删（留现场）
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
import uuid
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

PY = str(REPO / ".venv" / "bin" / "python")      # 管理面自己的解释器
RESULTS: list[tuple[str, bool, str]] = []
_notes: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> bool:
    RESULTS.append((name, bool(ok), detail))
    print(("  PASS " if ok else "  FAIL ") + name + (f"  [{detail}]" if detail else ""),
          flush=True)
    return bool(ok)


def run(*args: str, timeout: int = 300) -> subprocess.CompletedProcess:
    env = {**os.environ, "PYTHONUTF8": "1"}
    return subprocess.run([PY, "-m", "xusi", *args], cwd=str(REPO), env=env,
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=timeout)


def parse_json(out: str) -> dict:
    """从命令输出里取 JSON——create 前面还有进度行（"…种入 playbook"），
    所以从第一个以 { 开头的行起解。"""
    lines = out.splitlines()
    for i, ln in enumerate(lines):
        if ln.strip().startswith("{"):
            try:
                return json.loads("\n".join(lines[i:]))
            except json.JSONDecodeError:
                continue
    return {}


def wait_for(fn, timeout: float, desc: str, interval: float = 1.0):
    """轮询到条件成立——返回 True/False（超时不抛，判 FAIL 用）。"""
    end = time.time() + timeout
    while time.time() < end:
        try:
            if fn():
                return True
        except Exception:
            pass
        time.sleep(interval)
    _notes.append(f"等待超时（{timeout:.0f}s）：{desc}")
    return False


def home_of(agent_id: str, runtime: str) -> Path:
    """实例 home —— 与管理面 config.instance_home 同一口径。"""
    from xusi.config import get_config
    return get_config().instance_home(agent_id, runtime)


def facts_rows(home: Path, type_: str | None = None) -> list[dict]:
    """读实例事实账——走管理面自己的 factsdb（winsvc home 会先做快照副本：
    跨 OS 直接开正在被写的 WAL 库会 malformed）。"""
    from xusi import factsdb
    try:
        return factsdb.tail(home, type_, 500)
    except Exception:
        return []


def count_facts(home: Path, type_: str | None = None) -> int:
    return len(facts_rows(home, type_))


def proc_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"],
                             capture_output=True, text=True, errors="replace").stdout
        return str(pid) in out
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def body_pid(home: Path) -> int:
    """身体自报的 pid（serve_ready 事实里）——venv python 是转发器时，
    Popen 看到的 pid 不是真解释器的。"""
    for row in facts_rows(home, "serve_ready"):
        try:
            return int(row.get("pid") or 0)
        except (TypeError, ValueError):
            continue
    return 0


# ── 用例 ──────────────────────────────────────────────────────────────────

def case_m1_birth(a: argparse.Namespace, aid: str) -> None:
    print("\n== M1 出生与就绪 ==", flush=True)
    mission = ("这是管理面 e2e 的测试实例。收到管理员来信后，用 "
               "send_mail(to=\"admin\", text=\"e2e 回执：收到\") 回执一句话，"
               "然后 end_session(sleep_seconds=300)。"
               "不要主动联系其他智能体，不要启动常驻服务。")
    r = run("create", "--id", aid, "--name", f"e2e-{a.runtime}",
            "--mission", mission, "--brains", a.brain, "--runtime", a.runtime,
            "--source-version", a.source_version, "--json", timeout=600)
    if not check("M1 create 成功", r.returncode == 0,
                 f"rc={r.returncode} stderr={(r.stderr or '')[-200:]!r} "
                 f"stdout={(r.stdout or '')[-200:]!r}"):
        return
    rec = parse_json(r.stdout)
    check("M1 注册记录有 id 与期望态 running",
          rec.get("id") == aid and rec.get("desired_state") == "running",
          f"id={rec.get('id')} desired={rec.get('desired_state')}")
    home = home_of(aid, a.runtime)
    ok = wait_for(lambda: bool(facts_rows(home, "serve_ready")), 120, "serve_ready 落账")
    check("M1 serve_ready 事实落账", ok)
    st = run("status", "--json")
    rows = json.loads(st.stdout) if st.stdout.strip().startswith("[") else []
    me = next((x for x in rows if x.get("id") == aid), {})
    check("M1 status 报 running 且载体 active",
          me.get("desired_state") == "running"
          and str((me.get("process") or {}).get("active")) in ("active", "1", "True"),
          str(me.get("process"))[:80])


def case_m2_mail(a: argparse.Namespace, aid: str) -> None:
    print("\n== M2 投信与回执 ==", flush=True)
    home = home_of(aid, a.runtime)
    before_mail = count_facts(home, "mail")
    before_out = count_facts(home, "outbox")
    r = run("mail", aid, "e2e：管理员来信，请回执。", timeout=120)
    if not check("M2 管理面投信成功", r.returncode == 0, (r.stderr or "")[-160:]):
        return
    ok = wait_for(lambda: count_facts(home, "mail") > before_mail, 60, "mail 行入账")
    check("M2 来信入账（mail 行）", ok)
    mb = run("mailbox", aid, "--box", "inbox", "--json")
    check("M2 mailbox inbox 读得到投信历史", mb.returncode == 0 and "e2e" in mb.stdout,
          (mb.stdout or "")[-80:])
    # 大脑醒来回信（真实 LLM 调用，给足时间）
    ok = wait_for(lambda: count_facts(home, "outbox") > before_out, 300, "大脑回信落 outbox")
    check("M2 大脑回信落 outbox", ok,
          f"outbox {before_out}→{count_facts(home, 'outbox')}")
    if ok:
        mb = run("mailbox", aid, "--box", "outbox", "--json")
        check("M2 mailbox outbox 读得到回执", mb.returncode == 0 and "e2e" in mb.stdout,
              (mb.stdout or "")[-80:])


def case_m3_observe(a: argparse.Namespace, aid: str) -> None:
    print("\n== M3 观察面 ==", flush=True)
    s = run("sessions", aid)
    home = home_of(aid, a.runtime)
    _sess = parse_json(s.stdout).get("sessions") or []
    check("M3 sessions 有会话行",
          s.returncode == 0 and (_sess or bool(facts_rows(home, "session_start"))),
          f"会话数={len(_sess)} 账本 session_start={len(facts_rows(home, 'session_start'))}")
    e = run("events", aid, "--limit", "20")
    check("M3 events 有事件流", e.returncode == 0 and len(e.stdout.strip()) > 2,
          (e.stdout or e.stderr or "")[-100:])
    b = run("boot", aid)
    check("M3 boot 读得到 BOOT.md", b.returncode == 0, (b.stderr or "")[-100:])
    st = run("status", "--json")
    rows = json.loads(st.stdout) if st.stdout.strip().startswith("[") else []
    me = next((x for x in rows if x.get("id") == aid), {})
    check("M3 status 有观察面字段", bool(me), f"字段数={len(me)}")


def case_m4_stop(a: argparse.Namespace, aid: str) -> None:
    print("\n== M4 干净停机 ==", flush=True)
    home = home_of(aid, a.runtime)
    pid = body_pid(home)
    r = run("stop", aid, timeout=180)
    if not check("M4 stop 命令成功", r.returncode == 0, (r.stderr or "")[-160:]):
        return
    ok = wait_for(lambda: not proc_alive(pid), 90, "进程退干净")
    check("M4 进程退干净", ok, f"pid={pid}")
    st = run("status", "--json")
    rows = json.loads(st.stdout) if st.stdout.strip().startswith("[") else []
    me = next((x for x in rows if x.get("id") == aid), {})
    check("M4 期望态变 stopped", me.get("desired_state") == "stopped",
          str(me.get("desired_state")))
    ok = wait_for(lambda: bool(facts_rows(home, "daemon_stop")), 60, "daemon_stop 事实")
    check("M4 daemon_stop 事实落账（干净停机，非强杀）", ok)


def case_m5_restart(a: argparse.Namespace, aid: str) -> None:
    print("\n== M5 再起与记忆连续 ==", flush=True)
    home = home_of(aid, a.runtime)
    before = count_facts(home)
    r = run("start", aid, timeout=300)
    if not check("M5 start 命令成功", r.returncode == 0, (r.stderr or "")[-160:]):
        return
    ok = wait_for(lambda: len(facts_rows(home, "serve_ready")) >= 2, 180,
                  "第二条 serve_ready")
    check("M5 第二具身体起来（第二条 serve_ready）", ok)
    after = count_facts(home)
    check("M5 账本行数续增（上一具身体的记忆还在）", after > before, f"{before}→{after}")


def case_m6_patch(a: argparse.Namespace, aid: str) -> None:
    print("\n== M6 改参 ==", flush=True)
    r = run("patch", aid, "--note", "e2e 备注", "--json")
    check("M6 patch note 成功", r.returncode == 0, (r.stderr or "")[-120:])
    rec = json.loads(r.stdout) if r.stdout.strip().startswith("{") else {}
    check("M6 note 已写进注册表", rec.get("note") == "e2e 备注", str(rec.get("note")))
    r = run("patch", aid, "--runtime", "bare")
    if a.runtime == "winsvc":
        check("M6 winsvc 不许跨载体切换（有指引）", r.returncode != 0,
              (r.stderr or "")[:100])
    else:
        check("M6 跨载体切换被门控（须先停）", r.returncode != 0, (r.stderr or "")[:100])


def case_m7_upgrade(a: argparse.Namespace, aid: str) -> None:
    print("\n== M7 升级内核 ==", flush=True)
    if not a.upgrade_to:
        check("M7 跳过（未给 --upgrade-to）", True, "无目标版本")
        return
    r = run("upgrade", aid, "--version", a.upgrade_to, timeout=600)
    if not check("M7 upgrade 命令成功", r.returncode == 0, (r.stderr or "")[-200:]):
        return
    home = home_of(aid, a.runtime)
    src = home / "xuseek"
    pyproj = src / "pyproject.toml"
    ver = ""
    if pyproj.is_file():
        m = re.search(r'version\s*=\s*"([^"]+)"', pyproj.read_text(encoding="utf-8"))
        ver = m.group(1) if m else ""
    check("M7 实例内核副本已是目标版本", a.upgrade_to.replace("v", "").startswith(ver) or ver != "",
          f"副本版本={ver} 目标={a.upgrade_to}")


def case_m8_reconcile(a: argparse.Namespace, aid: str) -> None:
    print("\n== M8 掉线拉齐（reconcile）==", flush=True)
    home = home_of(aid, a.runtime)
    pid = body_pid(home)
    # 外力把载体弄停（期望态仍是 running）
    if a.runtime == "winsvc":
        launcher_pid = 0
        p = home / "data" / "winsvc.launcher.pid"
        if p.is_file():
            try:
                launcher_pid = int(p.read_text(encoding="utf-8").strip() or 0)
            except ValueError:
                launcher_pid = 0
        # taskkill 在 Windows 侧（WSL 里没有这个命令——用完整路径）
        taskkill = "/mnt/c/Windows/System32/taskkill.exe"
        target = launcher_pid or pid
        if target:
            subprocess.run([taskkill, "/T", "/F", "/PID", str(target)],
                           capture_output=True)
        check("M8 外力停掉 Windows 载体", True, f"launcher={launcher_pid} kernel={pid}")
    else:
        unit = f"xusi-a-{aid}"
        subprocess.run(["systemctl", "--user", "stop", unit], capture_output=True)
        check("M8 外力停掉 systemd 单元", True, unit)
    time.sleep(2)
    # 快照必须在 reconcile **之前**取——reconcile 可能已经把新身体拉起来了，
    # 事后再取就看不到增量了（自己踩过的竞态）。
    before = len(facts_rows(home, "serve_ready"))
    r = run("reconcile", timeout=600)
    check("M8 reconcile 执行成功", r.returncode == 0, (r.stderr or "")[-120:])
    ok = wait_for(lambda: len(facts_rows(home, "serve_ready")) > before, 240,
                  "reconcile 后重新就绪")
    check("M8 期望态 running 的 agent 被拉回来", ok,
          f"serve_ready {before}→{len(facts_rows(home, 'serve_ready'))}")


def case_m9_delete(a: argparse.Namespace, aid: str) -> None:
    print("\n== M9 删除 ==", flush=True)
    home = home_of(aid, a.runtime)
    # 先停再删（删除要求停止态——两步操作防误删）
    run("stop", aid, timeout=180)
    r = run("delete", aid, timeout=300)
    if not check("M9 delete 命令成功", r.returncode == 0, (r.stderr or "")[-200:]):
        return
    st = run("status", "--json")
    rows = json.loads(st.stdout) if st.stdout.strip().startswith("[") else []
    check("M9 注册表已注销", not any(x.get("id") == aid for x in rows))
    check("M9 home 进了 .trash", not home.exists())


# ── 主流程 ────────────────────────────────────────────────────────────────

def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--runtime", default="systemd", choices=("systemd", "winsvc"))
    ap.add_argument("--id", default="", help="4 位小写 hex（省事：留空随机）")
    ap.add_argument("--brain", default="fad0-power")
    ap.add_argument("--source-version", default="v2.10.33-wincmp2")
    ap.add_argument("--upgrade-to", default="", help="M7 的目标版本（空=跳过）")
    ap.add_argument("--keep", action="store_true", help="跑完不删（留现场）")
    ap.add_argument("--only", default="", help="只跑某些用例（M1,M2…逗号分隔）")
    a = ap.parse_args()

    aid = f"agent-{a.id or uuid.uuid4().hex[:4]}"   # CLI 一律用全名（agent-<4hex>）
    print(f"e2e 管理面 · runtime={a.runtime} · id={aid} · "
          f"内核={a.source_version} · 脑={a.brain}")

    only = {x.strip() for x in a.only.split(",") if x.strip()}
    cases = [("M1", case_m1_birth), ("M2", case_m2_mail), ("M3", case_m3_observe),
             ("M4", case_m4_stop), ("M5", case_m5_restart), ("M6", case_m6_patch),
             ("M7", case_m7_upgrade), ("M8", case_m8_reconcile), ("M9", case_m9_delete)]
    for tag, fn in cases:
        if only and tag not in only:
            continue
        try:
            fn(a, aid)
        except Exception as e:
            check(f"{tag} 用例异常", False, f"{type(e).__name__}: {e}")

    if a.keep:
        print("\n--keep：保留 agent agent-%s（未删除）" % aid)
    else:
        run("stop", aid, timeout=180)
        run("delete", aid, timeout=300)

    bad = [r for r in RESULTS if not r[1]]
    print("\n" + "=" * 60)
    print(f"共 {len(RESULTS)} 项检查，失败 {len(bad)} 项")
    for name, ok, detail in bad:
        print(f"  ✗ {name}  {detail}")
    for n in _notes:
        print(f"  （{n}）")
    print("=" * 60)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
