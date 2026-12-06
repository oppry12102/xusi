#!/usr/bin/env python3
"""观察内核研究五员（v2.10.2）快照：只读 registry/facts/events，不干预。"""
import json
import os
import sqlite3
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path('/home/oppry/work/xusi')
IDS = {'1208', 'd0e2', '726a', '748b', 'c4aa'}
TYPES_ERR = ('tool_error', 'tool_timeout', 'session_crash', 'daemon_error',
             'echo_loop_watch', 'tool_result_cleared', 'context_compacted')


def root_token():
    try:
        import tomllib
        cfg = tomllib.loads((ROOT / 'etc' / 'xusi.toml').read_text(encoding='utf-8'))
        return (cfg.get('default_roots') or [{}])[0].get('token', '')
    except Exception:
        return ''


def root_ids(tok):
    if not tok:
        return set()
    try:
        u = 'http://www.oppry.com:8400/directory?token=' + urllib.parse.quote(tok)
        with urllib.request.urlopen(u, timeout=8) as r:
            d = json.loads(r.read().decode('utf-8', 'replace'))
        items = d if isinstance(d, list) else (d.get('items') or d.get('entries') or d.get('agents') or [])
        return {str(a.get('id')) for a in items if isinstance(a, dict)}
    except Exception:
        return set()


def main():
    reg = json.loads((ROOT / 'etc' / 'agents.json').read_text(encoding='utf-8'))
    ags = reg.get('agents') if isinstance(reg, dict) else reg
    regmap = {a.get('id', '').removeprefix('agent-'): a for a in ags}
    tok = root_token()
    registered = root_ids(tok)
    out = {'at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), 'agents': {}}
    for aid in sorted(IDS):
        a = regmap.get(aid) or {}
        home = ROOT / 'instances' / f'agent-{aid}'
        db = home / 'data' / 'facts.db'
        row = {'name': a.get('name'), 'version': a.get('source_version'),
               'desired': a.get('desired_state'), 'port': a.get('port'),
               'root_registered': aid in registered}
        if db.exists():
            try:
                c = sqlite3.connect(f'file:{db}?mode=ro', uri=True)
                row['facts'] = c.execute('select count(*) from facts').fetchone()[0]
                row['sessions'] = c.execute("select count(*) from facts where type='session_end'").fetchone()[0]
                row['last'] = c.execute('select type,at from facts order by n desc limit 1').fetchone()
                row['errors'] = {t: c.execute('select count(*) from facts where type=?', (t,)).fetchone()[0]
                                 for t in ('session_crash', 'daemon_error')}
                row['observe'] = {t: c.execute('select count(*) from facts where type=?', (t,)).fetchone()[0]
                                  for t in ('echo_loop_watch', 'context_compacted', 'tool_result_cleared')}
                row['ready_fact'] = bool(c.execute(
                    "select 1 from facts where type='serve_ready' limit 1").fetchone())
                r = c.execute("select at,body from facts where type='llm_subcall' order by n desc limit 1").fetchone()
                if r:
                    try:
                        d = json.loads(r[1])
                        row['last_llm'] = {'at': r[0], 'ctx': (d.get('usage') or {}).get('input_tokens'),
                                           'window': d.get('context_window'), 'brain': d.get('brain')}
                    except Exception:
                        pass
                c.close()
            except Exception as e:
                row['db_error'] = type(e).__name__
        # tool_error/tool_timeout 只在事件流（agent.py log），不落事实账——
        # 快照从 events.jsonl 全量计（与 watch 脚本同源；事实账只查 crash/daemon_error）
        _te = _tt = 0
        try:
            for _line in open(home / 'data' / 'events.jsonl', encoding='utf-8', errors='replace'):
                if '"event": "tool_error"' in _line:
                    _te += 1
                elif '"event": "tool_timeout"' in _line:
                    _tt += 1
        except OSError:
            pass
        row.setdefault('errors', {})['tool_error'] = _te
        row.setdefault('errors', {})['tool_timeout'] = _tt
        row['breath'] = (home / 'data' / 'breath.json').exists()
        _file_ready = (home / 'data' / 'serve_ready.json').exists()
        row['ready'] = bool(row.get('ready_fact')) or _file_ready
        row['ready_src'] = ('fact' if row.get('ready_fact')
                            else ('file' if _file_ready else 'none'))
        out['agents'][aid] = row
    print(json.dumps(out, ensure_ascii=False, sort_keys=True))


if __name__ == '__main__':
    main()
