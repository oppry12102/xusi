#!/usr/bin/env python3
"""实时守望五员（v2.10.2 观察期）：只在「新事件」时输出一行，无事件静默。

覆盖：
- facts：session_end 新增；llm_subcall 错误行（error 非空，带 pool/brain/http_status）。
- events：tool_error / tool_timeout / session_crash / daemon_error 新行。
- 容器：不在 running / 被重启（RestartCount 增加）。
- breath：存在且 mtime 超过 900s（会话中挂死前兆；睡眠期无 breath 不判）。

每行 flush（管道下 Python 默认块缓冲会让守望全程无输出——已实测）。
"""
import json
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path('/home/oppry/work/xusi')
IDS = ['1208', 'd0e2', '726a', '748b', 'c4aa']
EV_ERRS = ('tool_error', 'tool_timeout', 'session_crash', 'daemon_error')
BREATH_STALE_S = 900


def emit(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def db_state(aid: str):
    db = ROOT / 'instances' / f'agent-{aid}' / 'data' / 'facts.db'
    if not db.exists():
        return None
    c = sqlite3.connect(f'file:{db}?mode=ro', uri=True)
    se = c.execute("select count(*) from facts where type='session_end'").fetchone()[0]
    lerr = c.execute("select count(*) from facts where type='llm_subcall' "
                     "and json_extract(body,'$.error') is not null").fetchone()[0]
    last_err = c.execute("select n,at,body from facts where type='llm_subcall' "
                         "and json_extract(body,'$.error') is not null "
                         "order by n desc limit 1").fetchone()
    c.close()
    return se, lerr, last_err


def ev_offset(aid: str) -> int:
    p = ROOT / 'instances' / f'agent-{aid}' / 'data' / 'events.jsonl'
    return p.stat().st_size if p.exists() else 0


def ev_new(aid: str, off: int):
    p = ROOT / 'instances' / f'agent-{aid}' / 'data' / 'events.jsonl'
    if not p.exists():
        return off, []
    with p.open('rb') as f:
        f.seek(off)
        raw = f.read()
        new_off = f.tell()
    out = []
    for ln in raw.decode('utf-8', 'replace').splitlines():
        try:
            e = json.loads(ln)
        except Exception:
            continue
        if e.get('event') in EV_ERRS:
            out.append((e.get('_logged_at') or e.get('at') or '?',
                        e.get('event'), e.get('tool') or '', str(e.get('error') or '')[:120]))
    return new_off, out


def containers():
    try:
        r = subprocess.run(['docker', 'ps', '-a', '--format',
                            '{{.Names}}\t{{.State}}\t{{.Status}}'],
                           capture_output=True, text=True, timeout=10)
        out = {}
        for ln in r.stdout.splitlines():
            parts = ln.split('\t')
            if len(parts) >= 2 and parts[0].startswith('xusi-a-agent-'):
                out[parts[0].removeprefix('xusi-a-agent-')] = parts[1]
        return out
    except Exception:
        return {}


def restarts(aid: str) -> int | None:
    try:
        r = subprocess.run(['docker', 'inspect', f'xusi-a-agent-{aid}',
                            '--format', '{{.RestartCount}}'],
                           capture_output=True, text=True, timeout=10)
        return int(r.stdout.strip()) if r.returncode == 0 and r.stdout.strip() else None
    except Exception:
        return None


def main():
    state = {}
    for aid in IDS:
        s = db_state(aid)
        state[aid] = {
            'se': s[0] if s else 0,
            'lerr': s[1] if s else 0,
            'ev_off': ev_offset(aid),
            'restarts': restarts(aid),
            'cstate': None,
            'stale': False,
        }
    tick = 0
    while True:
        tick += 1
        for aid in IDS:
            st = state[aid]
            s = db_state(aid)
            if s:
                se, lerr, last_err = s
                if se > st['se']:
                    reason = ''
                    try:
                        db = ROOT / 'instances' / f'agent-{aid}' / 'data' / 'facts.db'
                        c = sqlite3.connect(f'file:{db}?mode=ro', uri=True)
                        row = c.execute("select body from facts where type='session_end' "
                                        "order by n desc limit 1").fetchone()
                        c.close()
                        reason = str(json.loads(row[0]).get('stop_reason') or '')[:110]
                    except Exception:
                        pass
                    emit(f"{aid} session_end +{se - st['se']} {reason}")
                    st['se'] = se
                if lerr > st['lerr'] and last_err:
                    n, at, body = last_err
                    try:
                        d = json.loads(body)
                    except Exception:
                        d = {}
                    emit(f"{aid} llm_error #{n} {at} pool={d.get('pool')} "
                         f"brain={d.get('brain')} http={d.get('http_status')} "
                         f"{str(d.get('error') or '')[:130]}")
                    st['lerr'] = lerr
            off, evs = ev_new(aid, st['ev_off'])
            st['ev_off'] = off
            for ts, ev, tool, err in evs:
                emit(f"{aid} {ev} {tool} {err}")
        if tick % 3 == 0:
            cs = containers()
            for aid in IDS:
                st = state[aid]
                if cs and cs.get(aid) not in (None, 'running'):
                    if cs.get(aid) != st.get('cstate'):
                        emit(f"{aid} 容器状态={cs.get(aid)}")
                st['cstate'] = cs.get(aid) if cs else st.get('cstate')
                rc = restarts(aid)
                if rc is not None and st['restarts'] is not None and rc > st['restarts']:
                    emit(f"{aid} 容器重启 RestartCount {st['restarts']}->{rc}")
                st['restarts'] = rc if rc is not None else st['restarts']
        for aid in IDS:
            br = ROOT / 'instances' / f'agent-{aid}' / 'data' / 'breath.json'
            st = state[aid]
            if br.exists():
                age = time.time() - br.stat().st_mtime
                if age > BREATH_STALE_S and not st['stale']:
                    emit(f"{aid} breath 停滞 {int(age)}s（会话中，> {BREATH_STALE_S}s）")
                    st['stale'] = True
                elif age <= BREATH_STALE_S:
                    st['stale'] = False
            else:
                st['stale'] = False
        time.sleep(20)


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(0)
