#!/usr/bin/env python3
"""等 8902 恢复 jixia 帖子：公开面 139..146/151 全 200 时输出一行。"""
import json, time, urllib.parse, urllib.request, tomllib
from pathlib import Path
ROOT=Path('/home/oppry/work/xusi')
try:
    cfg=tomllib.loads((ROOT/'etc/xusi.toml').read_text(encoding='utf-8'))
    rt=(cfg.get('default_roots') or [{}])[0].get('token','')
except Exception:
    rt=''
def jt():
    u='http://www.oppry.com:8400/directory?token='+urllib.parse.quote(rt)
    try:
        with urllib.request.urlopen(u,timeout=8) as r:
            d=json.loads(r.read().decode())
        items=d if isinstance(d,list) else (d.get('items') or d.get('entries') or d.get('agents') or [])
        e=[a for a in items if a.get('id')=='8902']
        return e[0].get('token','') if e else ''
    except Exception:
        return ''
def code(tid,tok):
    try:
        req=urllib.request.Request(f'http://222.128.12.37:8802/threads/{tid}',headers={'X-Jixia-Token':tok})
        with urllib.request.urlopen(req,timeout=6) as r: return r.status
    except Exception as e: return getattr(e,'code',0) or 0
last=None
while True:
    t=jt(); cur={i:code(i,t) if t else 0 for i in (139,140,141,142,143,144,145,146,151)}
    if cur!=last:
        print(time.strftime('%H:%M:%S'),'jixia threads',cur)
        last=cur
    if all(v==200 for v in cur.values()):
        print(time.strftime('%H:%M:%S'),'jixia restore complete')
        break
    time.sleep(20)
