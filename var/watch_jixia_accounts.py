#!/usr/bin/env python3
"""等 f002-f005 账号解除 banned；状态变化时输出一行。"""
import os, subprocess, tomllib, time
from pathlib import Path
h=[x for x in tomllib.loads(Path('/home/oppry/work/xusi/etc/hosts.toml').read_text())['host'] if x['name']=='hdhz-nas'][0]
env=dict(os.environ, SSHPASS=h['password'])
ssh=['sshpass','-e','ssh','-o','StrictHostKeyChecking=no','-o','ConnectTimeout=8',f"{h['user']}@{h['host']}",'-p',str(h['port'])]
code='import sqlite3; c=sqlite3.connect("file:/data/workspace/jixia/jixia.db?mode=ro",uri=True); print(c.execute("select id,status from accounts where id in (\'f002\',\'f003\',\'f004\',\'f005\') order by id").fetchall())'
cmd=f"docker exec xusi-a-agent-8902 python3 -c {subprocess.list2cmdline([code])}"
last=None
while True:
    try:
        r=subprocess.run(ssh+[cmd],capture_output=True,text=True,timeout=20,env=env)
        cur=r.stdout.strip()
        if cur and cur!=last:
            print(time.strftime('%H:%M:%S'),cur)
            last=cur
        if cur and 'banned' not in cur:
            print(time.strftime('%H:%M:%S'),'accounts restored')
            break
    except Exception as e:
        pass
    time.sleep(25)
