"""remote —— 控制端 fan-out：多台远端 xusi 的批操作（纯 ssh/ssh+cat，零新依赖）。

主机清单 etc/hosts.toml（与 WebUI「远端机器」页同源，600 权限）：每台远端
一条 [[host]]，name 唯一。远端是零管理机器：~/work/xusi 自洽目录（全队目录
统一，与本地部署同构）由控制端推送维护（remote install），命令 = ssh 过去
执行 `<python> -m xusi <cmd>`——远端没有 serve 进程，CLI 直调 agentops
（跨进程并发由 registry.file_lock 兜底）。

设计约束：
- 零新依赖：系统 ssh + sshpass（控制端 apt 一行）；不用 paramiko。
- 控制端不存 admin token——CLI 直调不鉴权 HTTP，鉴权就是 ssh 登录。
- 推送 tar 结构性排除数据目录（etc/instances/.git/.venv），永不覆盖远端数据。
"""
from __future__ import annotations

import hashlib
import json
import re
import shlex
import shutil
import sys
import subprocess
import tarfile
import tempfile
import time
import tomllib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from .config import ROOT, get_config

REMOTE_DIR = "~/work/xusi"   # 远端自洽目录（per-host 可覆盖 dir=）——全队统一在
                             # ~/work/xusi 下，与本地部署/控制端同构（决议 2026-09-05）
REMOTE_PY = "python3.12"     # 远端 python（deadsnakes 3.12；per-host 可覆盖 python=）

# 中国网络适配（2026-09-13 hdhz-nas 实踩固化）：docker.io 直连常超时，镜像加速
# 列表是回退（任一失败自动走直连，恒安全）；ghcr 的 uv 基础镜像走南大镜像
# 拉取后打本地 tag，构建即命中
_DOCKER_REG_MIRRORS = ["https://docker.m.daocloud.io", "https://docker.1ms.run"]
_GHCR_UV_MIRROR = "ghcr.nju.edu.cn/astral-sh/uv:latest"
SSH_TIMEOUT = "15"


class RemoteError(Exception):
    pass


def hosts_file() -> Path:
    return get_config().etc_dir / "hosts.toml"


# 清单条目白名单（save_hosts 序列化用；未知键丢弃）
HOST_FIELDS = ("name", "host", "port", "user", "password", "key", "dir", "python",
               "brains", "via", "proxy")

# WebUI 编辑不到的键：整表替换时按盘面旧条目保留（收编回写的 dir/python、
# 手工配置的 key/via/brains 不能因为改了个密码就静默丢掉——匹配与显式
# 清除规则见 save_hosts）
_HOST_KEEP = ("key", "dir", "python", "brains", "via")


def load_hosts(*, missing_ok: bool = False) -> list[dict]:
    f = hosts_file()
    try:
        data = tomllib.loads(f.read_text(encoding="utf-8"))
    except FileNotFoundError:
        if missing_ok:
            return []
        raise RemoteError(f"主机清单不存在：{f}——先建 etc/hosts.toml"
                          f"（格式见 docs/remote.md，或用 WebUI「远端机器」页）")
    except Exception as e:
        raise RemoteError(f"主机清单解析失败：{e}")
    hosts = data.get("host", [])
    if not isinstance(hosts, list):
        raise RemoteError("hosts.toml 需要 [[host]] 数组")
    for h in hosts:
        for key in ("name", "host", "user"):
            if not h.get(key):
                raise RemoteError(f"host 条目缺 {key!r} 字段：{h}")
    return [dict(h) for h in hosts]


def _dump_hosts(hosts: list[dict]) -> str:
    lines = [
        "# 远端机器清单（控制端 fan-out；WebUI「远端机器」页同源维护）",
        "# password 先明文（文件 600）；有 key 则 ssh 优先走 key。",
        "",
    ]
    for h in hosts:
        lines.append("[[host]]")
        for key in HOST_FIELDS:
            v = h.get(key)
            if v is None or v == "":
                continue
            if isinstance(v, str):
                lines.append(f'{key} = {json.dumps(v, ensure_ascii=False)}')  # TOML 基本串
            else:
                lines.append(f"{key} = {v}")
        lines.append("")
    return "\n".join(lines)


def save_hosts(hosts: list[dict]) -> None:
    """整表替换写盘（原子 + 600）。条目字段白名单（HOST_FIELDS）之外丢弃；
    port 归一为 int；name/host/user 三者缺一报错。CLI 与 WebUI 共用。

    _HOST_KEEP 键例外：请求没带的从盘面旧条目带回——WebUI 只渲染 6 列，
    不带回会把收编/手工写入的 key/dir/python 等静默清掉。两条规则：
    - 旧条目匹配：先按 host+user+port（机器身份）；miss 再按 name 兜底——
      WebUI 里改名不丢保留键，同名换机/同机双行（prod 与 test 不同 dir）
      也不会串到别行的 key/dir/brains。
    - 显式清除：键**出现且值为 null** = 明确删除（不带回）；键根本不出现
      才沿用旧值。TOML 无 null，落盘即「键不存在」——这是 API/CLI 层的
      清除逃生舱（如 key 改回密码登录），WebUI 渲染不到的键发不出 null。"""
    prev_name: dict[str, dict] = {}
    prev_addr: dict[tuple, dict] = {}
    try:
        for old in load_hosts():
            if old.get("name"):
                prev_name[old["name"]] = old
            if old.get("host") and old.get("user"):
                prev_addr[(old["host"], old["user"], old.get("port"))] = old
    except RemoteError:
        pass   # 盘面没有/坏了：无旧值可带回，按纯整表替换走
    norm = []
    for h in hosts:
        # 显式 null = 清除该键（与「键缺席 = 沿用旧值」区分）
        cleared: set[str] = set()
        rec: dict = {}
        for k in HOST_FIELDS:
            if k not in h:
                continue
            v = h[k]
            if v is None:
                cleared.add(k)   # 显式 null = 清键（并抑制 keep-back 回带）
                continue
            if v == "":
                continue
            rec[k] = int(v) if k == "port" else str(v)
        # 旧条目匹配：身份键（host+user+port）优先于 name 标签——同名被
        # 另一台机器复用、或同机双行改名时，name 命中会把别行的保留键污染
        # 过来；身份 miss 才回退 name（覆盖换 host/换口的情形）
        old = prev_addr.get((rec.get("host") or "", rec.get("user") or "",
                             rec.get("port"))) \
            or prev_name.get(rec.get("name") or "")
        if old:
            for k in _HOST_KEEP:
                if k not in rec and k not in cleared and old.get(k):
                    rec[k] = old[k]
        if not rec.get("name") or not rec.get("host") or not rec.get("user"):
            raise RemoteError(f"host 条目缺 name/host/user 字段：{rec.get('name', rec)}")
        norm.append(rec)
    f = hosts_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".toml.tmp")
    tmp.write_text(_dump_hosts(norm), encoding="utf-8")
    try:
        tmp.chmod(0o600)
    except OSError:
        pass
    tmp.replace(f)


def find_host(name: str) -> dict:
    for h in load_hosts():
        if h.get("name") == name:
            return h
    raise RemoteError(f"清单里没有这台机器：{name}")


# ── ssh 通道（ControlMaster 复用 + 链路竞速）─────────────────────────────
#
# 实测（海外机直连）：新建连接 2-4s（握手+认证多轮往返），复用通道单命令
# ~0.6s。所以每条机器一条 ControlMaster 保温长连接（ControlPersist=120s）；
# 多链路候选（direct/via 跳板/proxy 代理）并行计时探测，最快者当选并缓存
# etc/link_cache.json（TTL 600s），连接层失败（ssh rc 255/超时）使缓存失效，
# 下一次调用重新竞速——代理哪天变快会自动换过去。
#
# 传输不用 scp：上传 = ssh+cat（单往返）、下载 = ssh+cat（单往返），
# 免去 scp 的第二条连接。


_COMMON_OPTS = ("-o", "BatchMode=no", "-o", "StrictHostKeyChecking=accept-new",
                "-o", f"ConnectTimeout={SSH_TIMEOUT}", "-o", "GSSAPIAuthentication=no",
                "-o", "ServerAliveInterval=10", "-o", "ServerAliveCountMax=2",
                "-o", "Compression=yes")


def _mux_path(h: dict, kind: str, opts: dict) -> str:
    key = (f"{h.get('user')}@{h.get('host')}:{h.get('port', 22)}-{kind}-"
           f"{opts.get('proxy') or opts.get('relay') or ''}")
    return f"/tmp/xusi-mux-{hashlib.sha1(key.encode()).hexdigest()[:12]}"


def _build_ssh(h: dict, kind: str, opts: dict, remote_cmd: str) -> list[str]:
    """完整 ssh 命令：ControlMaster 复用 + 按链路（direct/via/proxy）追加选项。"""
    args: list[str] = []
    if h.get("password"):
        args += ["sshpass", "-p", h["password"]]
    args += ["ssh"] + list(_COMMON_OPTS)
    if h.get("key"):
        args += ["-i", str(Path(h["key"]).expanduser())]
    args += ["-o", "ControlMaster=auto", "-o", f"ControlPath={_mux_path(h, kind, opts)}",
             "-o", "ControlPersist=120"]
    if kind == "proxy":
        m = re.match(r"^(socks5h?|http)://(.+)$", opts.get("proxy", ""))
        if not m:
            raise RemoteError(f"proxy 格式应为 socks5h://host:port（或 socks5:// http://）："
                              f"{opts.get('proxy')!r}")
        scheme, addr = m.group(1), m.group(2)
        x = "5" if scheme.startswith("socks") else "connect"
        args += ["-o", f"ProxyCommand=nc -X {x} -x {addr} %h %p"]
    elif kind == "via":
        relay = find_host(opts["relay"])
        inner = ["ssh"] + list(_COMMON_OPTS) + ["-p", str(relay.get("port", 22)),
                                                "-W", "%h:%p",
                                                f"{relay['user']}@{relay['host']}"]
        if relay.get("key"):
            inner += ["-i", str(Path(relay["key"]).expanduser())]
        inner_str = " ".join(inner)
        if relay.get("password"):
            inner_str = f"sshpass -p {shlex.quote(relay['password'])} {inner_str}"
        args += ["-o", f"ProxyCommand={inner_str}"]
    args += ["-p", str(h.get("port", 22)), f"{h['user']}@{h['host']}", remote_cmd]
    return args


def _link_candidates(h: dict) -> list[tuple[str, dict]]:
    """链路候选：direct 恒在；via（清单里的跳板机）/ proxy（socks5h/socks5/http）
    配了才参与竞速。"""
    cands: list[tuple[str, dict]] = [("direct", {})]
    if h.get("via"):
        cands.append(("via", {"relay": h["via"]}))
    if h.get("proxy"):
        cands.append(("proxy", {"proxy": h["proxy"]}))
    return cands


_LINK_TTL = 600.0


def _link_cache_file() -> Path:
    return get_config().etc_dir / "link_cache.json"


def _load_link_cache() -> dict:
    try:
        data = json.loads(_link_cache_file().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_link_cache(data: dict) -> None:
    f = _link_cache_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(f)


def invalid_link(h: dict) -> None:
    """连接层失败后失效该机缓存——下一次调用重新竞速（写命令不做自动重试，
    避免双发；WebUI 30s 轮询自然重试，会走新链路）。"""
    key = h.get("name") or h.get("host")
    data = _load_link_cache()
    if key in data:
        del data[key]
        _save_link_cache(data)


def _probe(h: dict, kind: str, opts: dict, timeout: int = 18) -> float | None:
    """计时探测一条链路（冷连接全程：握手+认证+echo）。探测同时把该链路的
    ControlMaster 保温（ControlPersist）——当选链路即是暖通道，后续命令免握手。"""
    t0 = time.monotonic()
    try:
        cp = subprocess.run(_build_ssh(h, kind, opts, "echo ok"),
                            capture_output=True, text=True, encoding="utf-8",
                            errors="replace", timeout=timeout)
    except (subprocess.TimeoutExpired, FileNotFoundError, RemoteError):
        return None
    if cp.returncode != 0:
        return None
    return time.monotonic() - t0


def resolve_link(h: dict) -> tuple[str, dict]:
    """链路竞速：多候选时并行探测，最快者当选并缓存（TTL 600s）；全失败回
    direct。单候选（只有直连）直接返回，不探测。"""
    cands = _link_candidates(h)
    if len(cands) == 1:
        return cands[0]
    key = h.get("name") or h.get("host")
    cache = _load_link_cache()
    ent = cache.get(key) or {}
    link = ent.get("link")
    if link and time.time() - float(ent.get("at", 0)) < _LINK_TTL:
        for kind, opts in cands:
            if kind == link and opts == ent.get("opts"):
                return (kind, opts)
    with ThreadPoolExecutor(max_workers=len(cands)) as ex:
        futs = {i: ex.submit(_probe, h, kind, opts)
                for i, (kind, opts) in enumerate(cands)}
        res = {i: f.result() for i, f in futs.items()}
    ok = [(t, i) for i, t in res.items() if t is not None]
    if not ok:
        return ("direct", {})
    best_i = min(ok)[1]
    kind, opts = cands[best_i]
    cache[key] = {"link": kind, "opts": opts, "at": time.time()}
    _save_link_cache(cache)
    return (kind, opts)


def run_remote(h: dict, cmd: str, *, timeout: int = 300) -> subprocess.CompletedProcess:
    """在远端执行一条 shell 命令（非交互，输出捕获；链路自动竞速）。"""
    kind, opts = resolve_link(h)
    try:
        # errors=replace：远端输出被 head -c 截断多字节字符（CJK 常见）时，
        # 严格 utf-8 会把整个 fan-out 炸成 UnicodeDecodeError——替换符无损可读
        cp = subprocess.run(_build_ssh(h, kind, opts, cmd), capture_output=True,
                            text=True, encoding="utf-8", errors="replace",
                            timeout=timeout)
    except FileNotFoundError:
        raise RemoteError("本机缺少 ssh/sshpass（或 proxy 链路缺 nc）——控制端先 "
                          "sudo apt-get install sshpass netcat-openbsd")
    except subprocess.TimeoutExpired:
        reset_mux(h)
        invalid_link(h)
        raise RemoteError(f"远端命令超时（{timeout}s）：{cmd[:80]}")
    if cp.returncode == 255:
        reset_mux(h)      # 僵死/断链的 mux 立刻拆掉，不让它继续毒害后续所有复用请求
        invalid_link(h)   # ssh 连接层失败（连不上/认证失败）——下次重新竞速
    return cp


def probe_host(h: dict, *, timeout: int = 20) -> dict:
    """连通性体检（WebUI 机器簿的加入/编辑校验与健康指示用）：ssh 通 = 可用。
    返回 {ok, hostname?, seconds?, error?}——失败不抛，带原因。不写任何状态。"""
    t0 = time.time()
    try:
        cp = run_remote(h, "hostname && echo __XUSI_OK__", timeout=timeout)
    except RemoteError as e:
        return {"ok": False, "error": str(e)}
    except Exception as e:
        # 畸形清单条目（手改缺 user 等）会让 _build_ssh 抛 KeyError 之类——
        # 体检承诺「失败不抛」，单机兜住，health 并发里才不至于整接口 500
        return {"ok": False, "error": f"体检异常：{e}"}
    if cp.returncode == 0 and "__XUSI_OK__" in (cp.stdout or ""):
        return {"ok": True,
                "hostname": (cp.stdout or "").splitlines()[0].strip(),
                "seconds": round(time.time() - t0, 1)}
    err = (cp.stderr or cp.stdout or "").strip()[:200] or f"rc={cp.returncode}"
    return {"ok": False, "error": err}


def xusi_cmd(h: dict, argv: list[str], *, timeout: int = 300) -> subprocess.CompletedProcess:
    """远端执行 `cd <dir> && <python> -m xusi <argv>`——远端 xusi 的自洽目录
    就是它的 cwd（模块路径 + 注册表/instances 都锚定那里）。"""
    d = h.get("dir", REMOTE_DIR)
    py = h.get("python", REMOTE_PY)
    inner = " ".join(shlex.quote(a) for a in argv)
    return run_remote(h, f"cd {d} && {py} -m xusi {inner}", timeout=timeout)



# ── 大件分片传输（慢链路：sustained 流必堵，小片+逐片校验+断点续传可过。
#    tx-sv-1/2 实案：10MB 流 180s 必死，256KB-1MB 片 + md5 逐片校验全过；
#    d019 1.3GB 大件直推两连断尾，分片全过——2026-11-25/26）──

_CHUNK_THRESHOLD = 2 * 1024 * 1024   # 超过 2MB 自动走分片；小件直传零开销
_CHUNK_SIZE = 1 * 1024 * 1024        # 片大小 1MB（sv 链路实测全过）


def _md5_file(p) -> str:
    h = hashlib.md5()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def _scp_to_direct(h: dict, local: Path, remote_path: str) -> None:
    """scp_to 的原始单流直传（小件用）。"""
    kind, opts = resolve_link(h)
    if remote_path.startswith("~/"):
        tail = remote_path[2:]
        dd = tail.rsplit("/", 1)[0] if "/" in tail else "."
        cmd = f'mkdir -p "$HOME"/{shlex.quote(dd)} && cat > "$HOME"/{shlex.quote(tail)}'
    else:
        dd = remote_path.rsplit("/", 1)[0] if "/" in remote_path else "."
        cmd = f"mkdir -p {shlex.quote(dd)} && cat > {shlex.quote(remote_path)}"
    try:
        cp = subprocess.run(_build_ssh(h, kind, opts, cmd), input=local.read_bytes(),
                            capture_output=True, timeout=180)
    except FileNotFoundError:
        raise RemoteError("本机缺少 ssh/sshpass——控制端先 sudo apt-get install sshpass")
    if cp.returncode != 0:
        err = (cp.stderr or b"").decode(errors="replace")[:200]
        raise RemoteError(f"上传失败：{err}")


def scp_to_chunked(h: dict, local: Path, remote_path: str) -> None:
    """分片上传：1MB 片 + 逐片 md5 校验 + 断点续传（片目录按目标路径锚定，
    跨调用可续）+ 远端拼装终校验。失败片保留，重调即续传。"""
    total = local.stat().st_size
    lmd5 = _md5_file(local)
    key = hashlib.sha1(remote_path.encode()).hexdigest()[:12]
    rdir = f"/tmp/xusi-chunks/{key}"
    ldir = Path(tempfile.mkdtemp(prefix="xusi-chunks-"))
    try:
        chunks = []
        with open(local, "rb") as f:
            i = 0
            while True:
                b = f.read(_CHUNK_SIZE)
                if not b:
                    break
                cpath = ldir / f"part-{i:04d}"
                cpath.write_bytes(b)
                chunks.append((cpath, hashlib.md5(b).hexdigest()))
                i += 1
        n = len(chunks)
        print(f"[xusi] 分片上传 → {h.get('name', '?')}: {total:,}B = {n} 片", file=sys.stderr)
        for idx, (cpath, cmd5) in enumerate(chunks):
            rpath = f"{rdir}/part-{idx:04d}"
            done = False
            for att in range(1, 4):
                try:
                    cp = run_remote(h, f"md5sum {shlex.quote(rpath)} 2>/dev/null | cut -d' ' -f1", timeout=30)
                    if (cp.stdout or "").strip() == cmd5:
                        done = True
                        break
                    _scp_to_direct(h, cpath, rpath)
                    cp = run_remote(h, f"md5sum {shlex.quote(rpath)} | cut -d' ' -f1", timeout=45)
                    if (cp.stdout or "").strip() == cmd5:
                        done = True
                        break
                except Exception as e:
                    reset_mux(h)
                    print(f"[xusi] 片 {idx+1}/{n} 第{att}次: {str(e)[:50]}", file=sys.stderr)
            if not done:
                raise RemoteError(f"片 {idx+1}/{n} 三连败——片保留于 {rdir}，重调即续传")
            print(f"[xusi] 片 {idx+1}/{n} ✓", file=sys.stderr)
        cp = run_remote(h, f"cat {shlex.quote(rdir)}/part-* > {shlex.quote(remote_path)} && "
                                  f"md5sum {shlex.quote(remote_path)} | cut -d' ' -f1", timeout=120)
        got = (cp.stdout or "").strip()
        if got != lmd5:
            run_remote(h, f"rm -f {shlex.quote(remote_path)}", timeout=30)
            raise RemoteError(f"拼装 md5 不符（{got[:12]}≠{lmd5[:12]}）——片保留于 {rdir}，重调即续传")
        run_remote(h, f"rm -rf {shlex.quote(rdir)}", timeout=30)
        print(f"[xusi] 分片上传完成并终校验 ✓", file=sys.stderr)
    finally:
        shutil.rmtree(ldir, ignore_errors=True)


def scp_from_chunked(h: dict, remote_path: str, local: Path) -> None:
    """分片下载：远端 split → 逐片 cat 拉回+校验 → 本地拼装终校验（对称）。"""
    key = hashlib.sha1(remote_path.encode()).hexdigest()[:12]
    rdir = f"/tmp/xusi-chunks/{key}"
    cp = run_remote(h, f"mkdir -p {shlex.quote(rdir)} && split -b {_CHUNK_SIZE} -d "
                              f"{shlex.quote(remote_path)} {shlex.quote(rdir)}/part- && ls "
                              f"{shlex.quote(rdir)} | wc -l && md5sum {shlex.quote(remote_path)} | cut -d' ' -f1",
                           timeout=300)
    lines = (cp.stdout or '').strip().splitlines()
    n = int(lines[0]); rmd5 = lines[1].strip() if len(lines) > 1 else ''
    local.parent.mkdir(parents=True, exist_ok=True)
    tmp = local.with_suffix(local.suffix + ".parts")
    tmp.write_bytes(b"")
    for i in range(n):
        rp = f"{rdir}/part-{i:02d}"
        part = local.with_suffix(f".p{i:02d}")
        done = False
        for att in range(1, 4):
            try:
                scp_from(h, rp, part)
                if _md5_file(part):
                    done = True
                    break
            except Exception as e:
                reset_mux(h)
                print(f"[xusi] 片 {i+1}/{n} 第{att}次: {str(e)[:50]}", file=sys.stderr)
        if not done:
            raise RemoteError(f"片 {i+1}/{n} 三连败——已拉部分保留于 {tmp}，重调即续传")
        with open(tmp, "ab") as fo, open(part, "rb") as fi:
            fo.write(fi.read())
        part.unlink()
    if _md5_file(tmp) != rmd5:
        raise RemoteError(f"拼装 md5 不符（{rmd5[:12]}）——重调即续传")
    shutil.move(str(tmp), str(local))
    run_remote(h, f"rm -rf {shlex.quote(rdir)}", timeout=30)



def scp_to(h: dict, local: Path, remote_path: str) -> None:
    """上传：ssh + cat 单往返（mkdir 与写文件合并一条命令）。~ 前缀显式换
    "$HOME" 引号拼接（quote 会把 ~ 变字面量，文件曾写进远端字面「~/」目录）；
    绝对路径原样 quote；其余按远端 cwd 相对路径。"""
    if Path(local).is_file() and Path(local).stat().st_size > _CHUNK_THRESHOLD:
        scp_to_chunked(h, Path(local), remote_path)
        return
    _scp_to_direct(h, Path(local), remote_path)


def _scp_to_orig_doc_placeholder():
    kind, opts = resolve_link(h)
    if remote_path.startswith("~/"):
        tail = remote_path[2:]
        d = tail.rsplit("/", 1)[0] if "/" in tail else "."
        cmd = f'mkdir -p "$HOME"/{shlex.quote(d)} && cat > "$HOME"/{shlex.quote(tail)}'
    else:
        d = remote_path.rsplit("/", 1)[0] if "/" in remote_path else "."
        cmd = f"mkdir -p {shlex.quote(d)} && cat > {shlex.quote(remote_path)}"
    try:
        cp = subprocess.run(_build_ssh(h, kind, opts, cmd), input=local.read_bytes(),
                            capture_output=True, timeout=180)
    except FileNotFoundError:
        raise RemoteError("本机缺少 ssh/sshpass——控制端先 sudo apt-get install sshpass")
    if cp.returncode != 0:
        err = (cp.stderr or b"").decode(errors="replace")[:200]
        raise RemoteError(f"上传失败：{err}")


def scp_from(h: dict, remote_path: str, local: Path) -> None:
    """下载：ssh + cat 单往返（stdout 原样落盘，二进制安全）。
    大件（>2MB）自动走分片拉（对称 scp_to_chunked——sv 系慢链路拉大件同样会堵）。"""
    probe = run_remote(h, f"stat -c %s {shlex.quote(remote_path)} 2>/dev/null", timeout=30)
    try:
        if int((probe.stdout or "0").strip() or 0) > _CHUNK_THRESHOLD:
            scp_from_chunked(h, remote_path, local)
            return
    except (ValueError, RemoteError):
        pass  # stat 失败/远端无文件——维持直拉，让 cat 的报错说话
    kind, opts = resolve_link(h)
    cp = subprocess.run(_build_ssh(h, kind, opts, f"cat {shlex.quote(remote_path)}"),
                        capture_output=True, timeout=300)
    if cp.returncode != 0:
        err = (cp.stderr or b"").decode(errors="replace")[:200]
        raise RemoteError(f"下载失败：{err}")
    local.parent.mkdir(parents=True, exist_ok=True)
    local.write_bytes(cp.stdout)


# ── 代码 tar（推送载体）─────────────────────────────────────────────────


def build_code_tar() -> Path:
    """打代码包：xusi/ + docs/ + versions/（结构性排除 etc/instances/.git/.venv
    ——数据目录永远不进 tar，推送不可能覆盖远端数据）。

    **versions/ 只带最新一个内核 zip**（+ 其 .sha256）：历史 zip 有 60 多个、30MB，
    每次推代码都整包带过去 → 慢链路主机会超时（2026-12-10 实测 tx-sv-1/sv-2
    反复超时）。远端已推到的旧 zip 留在原地（tar 只覆盖不删），新 agent 需要
    旧版本时用远端自有的那份；控制端按需另推。
    """
    root = ROOT.parent
    tar_path = Path(tempfile.mkdtemp(prefix="xusi-tar-")) / "xusi-code.tgz"
    with tarfile.open(tar_path, "w:gz") as tf:
        for sub in ("xusi/xusi", "xusi/docs"):
            for p in sorted((root / sub).rglob("*")):
                if "__pycache__" in p.parts or p.suffix == ".pyc":
                    continue
                tf.add(p, arcname=p.relative_to(root))
        # versions/：只带最新一个 zip（按仓库自己的版本序）+ 其 sha256
        from . import versions as _v
        try:
            lst = _v.list_versions()
        except Exception:
            lst = []
        if lst:
            newest = lst[0]["file"]                      # list_versions：新→旧
            for name in (newest, newest + ".sha256"):
                f = root / "xusi" / "versions" / name
                if f.is_file():
                    tf.add(f, arcname=f.relative_to(root))
    return tar_path


# ── 单机操作（远端 argv 组装）───────────────────────────────────────────


def _files_to_remote(h: dict, argv: list[str]) -> list[str]:
    """把指向本地文件的参数搬到远端：@file（mission/extra-config）与 --spec 的
    路径先 scp 到远端临时目录，再改写为远端路径。其余原样透传。"""
    out = argv[:]
    for i, a in enumerate(out):
        if a.startswith("@") and len(a) > 1:
            local = Path(a[1:]).expanduser().resolve()
            remote_path = f"/tmp/xusi-remote/{local.name}"
            scp_to(h, local, remote_path)
            out[i] = "@" + remote_path
        elif a == "--spec" and i + 1 < len(out):
            local = Path(out[i + 1]).expanduser().resolve()
            remote_path = f"/tmp/xusi-remote/{local.name}"
            scp_to(h, local, remote_path)
            out[i + 1] = remote_path
    return out


def remote_status(h: dict, *, timeout: int = 60) -> dict:
    """单机 status：`test -d`、可收编探测与 `xusi status --json` 合并成一条
    ssh 命令（免二次握手）→ {host, installed, rows} / {host, installed,
    error} / {host, installed=False, adoptable_root}。"""
    d = h.get("dir", REMOTE_DIR)
    py = h.get("python", REMOTE_PY)
    inner = " ".join(shlex.quote(a) for a in ["status", "--json"])
    cmd = (f"if [ -d {d} ]; then cd {d} && {py} -m xusi {inner}; "
           f'else wd=$(systemctl --user cat xusi.service 2>/dev/null '
           f'| grep -m1 "^WorkingDirectory=" | cut -d= -f2-); '
           f'if [ -n "$wd" ]; then echo __XUSI_ADOPTABLE__ "$wd"; '
           f'else echo __XUSI_NOT_INSTALLED__; fi; fi')
    cp = run_remote(h, cmd, timeout=timeout)
    out = cp.stdout or ""
    if "__XUSI_ADOPTABLE__" in out:
        root = out.split("__XUSI_ADOPTABLE__", 1)[1].strip().splitlines()[0]
        return {"host": h.get("name", ""), "installed": False,
                "adoptable_root": root}
    if "__XUSI_NOT_INSTALLED__" in out:
        return {"host": h.get("name", ""), "installed": False, "rows": []}
    if cp.returncode != 0:
        return {"host": h.get("name", ""), "installed": True,
                "error": (cp.stderr or cp.stdout).strip()[:200]}
    try:
        rows = json.loads(out)
    except Exception:
        return {"host": h.get("name", ""), "installed": True,
                "error": "输出不是 JSON（远端版本过旧？先 remote upgrade）"}
    return {"host": h.get("name", ""), "installed": True, "rows": rows}


def fan_out(fn, hosts: list[dict]) -> list[dict]:
    """并行 fan-out：保持清单顺序返回。"""
    with ThreadPoolExecutor(max_workers=min(16, max(1, len(hosts)))) as ex:
        return list(ex.map(fn, hosts))


def remote_create(h: dict, argv: list[str], *, timeout: int = 900) -> subprocess.CompletedProcess:
    return xusi_cmd(h, ["create"] + _files_to_remote(h, argv), timeout=timeout)


def remote_agent_op(h: dict, op: str, argv: list[str], *, timeout: int = 300
                    ) -> subprocess.CompletedProcess:
    return xusi_cmd(h, [op] + argv, timeout=timeout)


def remote_agent_status(h: dict, agent_id: str, *, timeout: int = 30) -> dict:
    """单查 1 个远端 agent 状态（详情「状态」tab）：inline python 直调远端
    agentops.status(agent_id)，免跑全机 list_status，且兼容未升级的存量远端。"""
    d = h.get("dir", REMOTE_DIR)
    py = h.get("python", REMOTE_PY)
    code = ("import json,sys; from xusi import agentops; "
            "print(json.dumps(agentops.status(sys.argv[1]), ensure_ascii=False))")
    cp = run_remote(h, f"cd {d} && {py} -c {shlex.quote(code)} {shlex.quote(agent_id)}",
                    timeout=timeout)
    if cp.returncode != 0:
        err = (cp.stderr or cp.stdout or "").strip().splitlines()
        msg = err[-1] if err else f"rc={cp.returncode}"
        if msg.startswith("xusi.agentops.AgentError: "):
            msg = msg[len("xusi.agentops.AgentError: "):]
        raise RemoteError(msg)
    try:
        return json.loads(cp.stdout)
    except Exception:
        raise RemoteError("远端状态输出不是 JSON（远端版本过旧？先 remote upgrade）")


def remote_mailbox_both(h: dict, agent_id: str, *, limit: int = 50,
                        timeout: int = 30) -> dict:
    """单次 SSH 同取 outbox + inbox（详情「管理员」tab）：减少一次并发 SSH 往返
    与 mux 争抢，且无需远端升级。"""
    d = h.get("dir", REMOTE_DIR)
    py = h.get("python", REMOTE_PY)
    code = ('import json,sys; from xusi import agentops; '
            'aid,lim=sys.argv[1],int(sys.argv[2]); '
            'print(json.dumps({"outbox":agentops.mailbox(aid,limit=lim,box="outbox"),'
            '"inbox":agentops.mailbox(aid,limit=lim,box="inbox")}, ensure_ascii=False))')
    cp = run_remote(h, f"cd {d} && {py} -c {shlex.quote(code)} "
                     f"{shlex.quote(agent_id)} {int(limit)}", timeout=timeout)
    if cp.returncode != 0:
        err = (cp.stderr or cp.stdout or "").strip().splitlines()
        msg = err[-1] if err else f"rc={cp.returncode}"
        if msg.startswith("xusi.agentops.AgentError: "):
            msg = msg[len("xusi.agentops.AgentError: "):]
        raise RemoteError(f"收信失败：{msg}")
    try:
        return json.loads(cp.stdout)
    except Exception:
        raise RemoteError("远端邮箱输出不是 JSON（远端版本过旧？先 remote upgrade）")


# ── 接入 / 升级 ──────────────────────────────────────────────────────────


def _sudo(h: dict, cmd: str) -> str:
    """sudo 包装：root 直登免 sudo（AutoDL 等容器镜像无 sudo 包）；免密用 -n；
    有密码（清单里那份，ubuntu 默认同 sudo 密码）则 echo | sudo -S（先明文
    阶段；进程列表短暂可见，接受）。"""
    if h.get("user") == "root":
        return cmd
    if h.get("password"):
        return f"echo {shlex.quote(h['password'])} | sudo -S {cmd}"
    return f"sudo -n {cmd}"


def _push_code(h: dict) -> None:
    """打代码 tar → ssh+cat 上传 → 解压到远端自洽目录的父目录（tar 内路径以
    xusi/ 开头、目录名锚定——只覆盖代码目录；数据目录结构性免疫）。
    前提：dir 的末段必须是 xusi（零管理机用缺省 ~/work/xusi 即满足）。"""
    tar = build_code_tar()
    d = h.get("dir", REMOTE_DIR)
    parent = d.rsplit("/", 1)[0] if "/" in d else "."
    try:
        scp_to(h, tar, "/tmp/xusi-code.tgz")
    finally:
        shutil.rmtree(tar.parent, ignore_errors=True)
    cp = run_remote(h, f"mkdir -p {parent} && tar xzf /tmp/xusi-code.tgz -C {parent} "
                       f"&& rm -f /tmp/xusi-code.tgz", timeout=120)
    if cp.returncode != 0:
        raise RemoteError(f"远端解压失败：{(cp.stderr or '').strip()[:200]}")


def reset_mux(h: dict) -> None:
    """关掉该机全部链路的保温连接——强制下一命令走新会话（如刚改过用户组，
    或 TCP 半开僵死超时）。带短超时与 socket 文件清理兜底，永不卡死。"""
    target = f"{h['user']}@{h['host']}"
    for kind, opts in _link_candidates(h):
        mp = _mux_path(h, kind, opts)
        try:
            subprocess.run(["ssh", "-O", "exit", "-o", f"ControlPath={mp}", target],
                           capture_output=True, timeout=5)
        except (subprocess.TimeoutExpired, OSError):
            pass
        try:
            Path(mp).unlink(missing_ok=True)
        except OSError:
            pass


def install_reconcile_host(h: dict) -> bool:
    """远端启用开机一次性 reconcile；不启动它，也不恢复远端管理面。

    返回 False = PID1 非 systemd，无法提供用户单元；安装/升级本身仍成功。
    路径由远端 `install-reconcile` 自己取 ROOT/sys.executable，控制端不猜。
    """
    no_sysd = run_remote(h, "ps -p 1 -o comm= | grep -q systemd",
                         timeout=30).returncode != 0
    if no_sysd:
        return False
    cp = run_remote(h, "loginctl show-user $(id -un) -p Linger", timeout=30)
    if "Linger=yes" not in (cp.stdout or ""):
        cp = run_remote(h, _sudo(h, "loginctl enable-linger $(id -un)"), timeout=60)
        if cp.returncode != 0:
            raise RemoteError(f"开启 linger 失败：{(cp.stderr or cp.stdout).strip()[-200:]}")
    cp = xusi_cmd(h, ["install-reconcile"], timeout=120)
    if cp.returncode != 0:
        raise RemoteError(f"启用开机 reconcile 失败：{(cp.stderr or cp.stdout).strip()[-300:]}")
    return True


def install_host(h: dict):
    """新机接入（讨论稿 §七引导清单，含环境检查与配齐）：sudo 检查 → python3.12
    （deadsnakes）→ docker（容器运行时环境：缺失则装、用户不在组则加、验证
    可用——缺省运行时看远端自己的 etc/xusi.toml default_runtime，本队现配
    docker）→ linger → 低端口放开（sysctl.d）→ 推代码 tar → 播种 brains →
    doctor 自检。幂等：已就绪的步骤跳过（sysctl 重设无害）。
    返回步骤日志（含 doctor 输出）。"""
    def step(cmd: str, desc: str, timeout: int = 900) -> None:
        yield desc
        cp = run_remote(h, cmd, timeout=timeout)
        if cp.returncode != 0:
            out = (cp.stderr or cp.stdout).strip()[-400:]
            raise RemoteError(f"{desc} 失败：{out}")

    # ① 环境检查：提权可用性（root 直登免 sudo；否则免密或密码同登录密码——
    # 装 python/docker 全靠它）
    if h.get("user") == "root":
        yield "环境检查：root 直登，免 sudo…"
    else:
        yield "环境检查：sudo…"
        cp = run_remote(h, f"{_sudo(h, 'true')}", timeout=60)
        if cp.returncode != 0:
            raise RemoteError("sudo 不可用（免密或密码同登录密码都试过）——"
                              "请先在远端配好 sudo，或把 sudo 密码写进清单 password 字段")

    # ② python：缺省要 3.12（deadsnakes，与主流一致可升级）；Debian 系没有
    # deadsnakes PPA（Ubuntu 专属）——python3 ≥ 3.11 即满足 tomllib 门槛，
    # 直接采用并把 python= 落进清单（2026-09-12 hdhz-nas/OMV7 实踩）
    py = h.get("python", REMOTE_PY)
    cp = run_remote(h, f"{py} --version 2>/dev/null", timeout=30)
    if cp.returncode == 0:
        yield f"{py} 已就绪，跳过安装"
    else:
        cp311 = run_remote(h, "python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)'", timeout=30)
        if cp311.returncode == 0:
            yield "python3 ≥ 3.11 已就绪（Debian 系，无 deadsnakes PPA）——采用 python3"
            h["python"] = "python3"
            try:   # python= 落进清单（按 name 回写；写失败不拦接入）
                hosts = load_hosts()
                for ent in hosts:
                    if ent.get("name") == h.get("name"):
                        ent["python"] = "python3"
                        save_hosts(hosts)
                        break
            except RemoteError:
                pass
            py = "python3"
        else:
            yield from step(f"{_sudo(h, 'apt-get update -qq')} && "
                 f"{_sudo(h, 'apt-get install -y -qq software-properties-common')} && "
                 f"{_sudo(h, 'add-apt-repository -y ppa:deadsnakes/ppa')} && "
                 f"{_sudo(h, f'apt-get install -y {py} {py}-venv')}",
                 f"安装 {py} + venv（deadsnakes PPA）…", timeout=1200)

    # ③ docker（容器运行时环境——缺了就装、组没加就加、最终验证可用）。
    # docker.io 包名两发行版同名；apparmor 一并装：Debian 精简宿主缺
    # apparmor_parser 会让镜像构建的 RUN 步骤容器起不来（AppArmor 内核
    # 特性已启用、docker-default 配置加载失败）——2026-09-13 hdhz-nas 实踩。
    # compose 插件另查（见下）
    cp = run_remote(h, "docker --version 2>/dev/null", timeout=30)
    docker_installed = cp.returncode != 0
    if docker_installed:
        yield from step(f"{_sudo(h, 'apt-get update -qq')} && "
                        f"{_sudo(h, 'DEBIAN_FRONTEND=noninteractive apt-get install -y -qq docker.io apparmor apparmor-utils')}",
             "安装 docker.io + apparmor…", timeout=1200)
    else:
        yield "docker 已安装"
    cp = run_remote(h, "docker info >/dev/null 2>&1 && echo __OK__", timeout=60)
    if "__OK__" not in (cp.stdout or ""):
        yield from step(_sudo(h, "usermod -aG docker $(id -un)"), "加入 docker 组…", timeout=60)
        reset_mux(h)   # 复用中的会话还带旧组——关掉保温连接，验证走新会话
        cp = run_remote(h, "docker info >/dev/null 2>&1 && echo __OK__", timeout=60)
        if "__OK__" not in (cp.stdout or ""):
            yield "  提示：docker 组已加但当前仍不可用——创建容器 agent 前重连（新 ssh 会话即生效）"
        else:
            yield "  docker 可用 ✓"
    else:
        yield "  docker 可用 ✓"
    # 中国网络适配（只在本次新装 docker 时做——不碰既有机器的 docker 配置）：
    # a) registry 镜像加速：docker.io 直连常超时；镜像失败自动回退直连，恒安全
    # b) uv 基础镜像本地化：Dockerfile COPY --from=ghcr.io/astral-sh/uv 在大陆
    #    拉不动——经南大 ghcr 镜像拉取后打本地 tag，构建即命中（2026-09-13
    #    hdhz-nas 实踩；尽力而为，直连可用的机器跳过）
    if docker_installed:
        yield "配置 registry 镜像加速 + uv 镜像本地化…"
        cp = run_remote(h, "[ -f /etc/docker/daemon.json ] && echo EXISTS || echo NEW", timeout=30)
        if "NEW" in (cp.stdout or ""):
            cfg_json = json.dumps({"registry-mirrors": _DOCKER_REG_MIRRORS},
                                  ensure_ascii=False, indent=2)
            cp = run_remote(h, f"echo {shlex.quote(cfg_json)} > /tmp/daemon.json && "
                               f"{_sudo(h, 'mv /tmp/daemon.json /etc/docker/daemon.json')} && "
                               f"{_sudo(h, 'systemctl restart docker')}", timeout=120)
            if cp.returncode != 0:
                yield "  registry 镜像配置失败（不阻塞，可后补）"
            else:
                yield "  registry 镜像已配置（daocloud/1ms）"
        if run_remote(h, "docker image inspect ghcr.io/astral-sh/uv:latest >/dev/null 2>&1", timeout=60).returncode != 0:
            cp = run_remote(h, f"docker pull {_GHCR_UV_MIRROR} >/dev/null 2>&1 && "
                               f"docker tag {_GHCR_UV_MIRROR} ghcr.io/astral-sh/uv:latest",
                            timeout=600)
            if cp.returncode != 0:
                yield "  uv 镜像本地化失败（不阻塞；构建时直连 ghcr 再试）"
            else:
                yield "  uv 基础镜像已本地化（ghcr.io/astral-sh/uv）"
    # compose 插件独立检查：docker 本体装了不等于有 compose（docker.io 不带）——
    # docker 运行时渲染 compose 靠它。包名随发行版而异：Ubuntu 24.04 =
    # docker-compose-v2；Debian 系走清华 docker-ce 镜像装 docker-compose-plugin
    # （docker.com 直连在中国网络握手失败，2026-09-12 hdhz-nas 实踩）
    cp = run_remote(h, "docker compose version >/dev/null 2>&1 && echo __OK__",
                    timeout=60)
    if "__OK__" not in (cp.stdout or ""):
        cp_comp = run_remote(h, "apt-cache show docker-compose-v2 >/dev/null 2>&1 && echo HAS", timeout=60)
        if "HAS" in (cp_comp.stdout or ""):
            yield from step(_sudo(h, "DEBIAN_FRONTEND=noninteractive apt-get install -y -qq docker-compose-v2"),
                            "安装 docker compose 插件…", timeout=1200)
        else:
            # $VERSION_CODENAME 必须留给远端 shell 展开——不要 shlex.quote 整个
            # 行（单引号会封死命令替换）；source 走 sh -c（. 是内建，sudo 直跑
            # 报「找不到命令」）——2026-09-12 hdhz-nas 实踩两连。
            # 架构同样留给远端现取——arch=amd64 硬编码在 arm64 机上会拉进
            # amd64 包（dpkg 架构不符拒装，2026-10-11 hdhz-rpi5 实踩）
            deb_cmd = ("sh -c 'V=$(. /etc/os-release; echo $VERSION_CODENAME); "
                       "echo \"deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] "
                       "https://mirrors.tuna.tsinghua.edu.cn/docker-ce/linux/debian $V stable\" "
                       "> /etc/apt/sources.list.d/docker-ce.list'")
            yield from step(
                f"{_sudo(h, 'install -m 0755 -d /etc/apt/keyrings')} && "
                f"{_sudo(h, 'curl -fsSL https://mirrors.tuna.tsinghua.edu.cn/docker-ce/linux/debian/gpg -o /etc/apt/keyrings/docker.asc')} && "
                f"{_sudo(h, deb_cmd)} && "
                f"{_sudo(h, 'apt-get update -qq')} && "
                f"{_sudo(h, 'DEBIAN_FRONTEND=noninteractive apt-get install -y -qq docker-compose-plugin')}",
                "安装 docker compose 插件（清华 docker-ce 镜像）…", timeout=1800)
    else:
        yield "  docker compose 插件 ✓"

    # ④ linger（ssh 断开会话死 → agent 单元死）。无 systemd 容器机（AutoDL
    # 等，PID1 非 systemd）跳过——systemd 运行时本来不可用；docker 运行时
    # 不需要 linger。
    no_sysd = run_remote(h, "ps -p 1 -o comm= | grep -q systemd",
                         timeout=30).returncode != 0
    if no_sysd:
        yield "无 systemd（容器机）——跳过 linger（systemd 运行时不可用，docker 运行时不受影响）"
    else:
        yield from step(_sudo(h, "loginctl enable-linger $(id -un)"),
                        "开启用户会话常驻（linger）…", timeout=60)
    # ⑤ 低端口对非 root 放开（80/443 直听，host 网络下全队生效；sysctl.d
    # 持久化重启不丢）。不靠 cap_add：--cap-add 只扩大 bounding set，非 root
    # 进程 CapEff 仍为 0（实测无效）——特权端口直接取消（ip_unprivileged_port_start=0）。
    # 容器机无 NET_ADMIN 时 sysctl 必失败——跳过不阻塞（全队端口均 ≥1024 不受影响）。
    cp = run_remote(h, _sudo(h, "sysctl -w net.ipv4.ip_unprivileged_port_start=0"),
                    timeout=60)
    if cp.returncode == 0:
        yield "放开非 root 低端口绑定（ip_unprivileged_port_start=0）✓"
        yield from step(
            _sudo(h, "sh -c \"echo net.ipv4.ip_unprivileged_port_start=0 > "
                     "/etc/sysctl.d/99-unprivileged-ports.conf\""),
            "写入 /etc/sysctl.d 持久化…", timeout=60)
    else:
        yield "低端口放开失败（容器无 NET_ADMIN）——跳过；全队端口均 ≥1024 不受影响"
    yield "推送代码包（xusi/ + docs/ + versions/）…"
    _push_code(h)
    if install_reconcile_host(h):
        yield "开机一次性 reconcile 已启用（本次未启动，现有 agent 不动）"
    else:
        yield "PID1 非 systemd：跳过开机 reconcile（不影响本次接入与 Docker 原生重启）"
    # 补建 etc/xusi.toml（零管理机原本没有——缺省运行时 + 构建期镜像源一并落，
    # 大陆新机的镜像构建 apt/pip 都走清华源；已存在则不动）
    d = h.get("dir", REMOTE_DIR)
    cp = run_remote(h, f"[ -f {d}/etc/xusi.toml ] && echo EXISTS || echo NEW", timeout=30)
    if "NEW" in (cp.stdout or ""):
        cfg_toml = (
            "# 接入时补建（零管理机缺省配置；构建期镜像源为大陆网络适配）\n"
            "[manager]\n"
            'default_runtime = "docker"\n'
            'docker_apt_mirror = "mirrors.tuna.tsinghua.edu.cn"\n'
            'docker_pip_index = "https://mirrors.tuna.tsinghua.edu.cn/pypi/web/simple"\n')
        cp = run_remote(h, f"echo {shlex.quote(cfg_toml)} > /tmp/xusi.toml && "
                           f"mkdir -p {d}/etc && mv /tmp/xusi.toml {d}/etc/xusi.toml && "
                           f"chmod 600 {d}/etc/xusi.toml", timeout=60)
        if cp.returncode != 0:
            yield "  xusi.toml 补建失败（不阻塞）"
        else:
            yield "  已补建 etc/xusi.toml（缺省 docker + 构建期清华镜像源）"
    # 播种密钥池：per-host brains 字段 > 控制端自己的 etc/brains.toml（决议② 全队同份）
    yield "播种密钥池（600）…"
    push_brains(h)
    yield "doctor --mode cli 自检："
    cp = xusi_cmd(h, ["doctor", "--mode", "cli"], timeout=300)
    yield (cp.stdout or "") + (cp.stderr or "")
    if cp.returncode != 0:
        raise RemoteError("远端 doctor 未全过（见输出）")


def push_brains(h: dict) -> None:
    """把控制端密钥池推到远端（600）：per-host brains 字段 > 控制端自己的
    etc/brains.toml（决议② 全队同份）。install 播种同源（同一条实现）——
    轮换 key / 大脑池变更后全队执行：`xusi remote brains --on H`。"""
    d = h.get("dir", REMOTE_DIR)
    seed = h.get("brains") or str(get_config().brains_file)
    scp_to(h, Path(seed).expanduser().resolve(), "/tmp/xusi-brains.toml")
    cp = run_remote(h, f"mkdir -p {d}/etc && mv /tmp/xusi-brains.toml {d}/etc/brains.toml "
                       f"&& chmod 600 {d}/etc/brains.toml", timeout=60)
    if cp.returncode != 0:
        raise RemoteError(f"落盘 brains.toml 失败：{(cp.stderr or cp.stdout).strip()[-200:]}")


def upgrade_host(h: dict) -> None:
    """升级分两种形态（自动检测）：
    - 零管理推 tar 机器（无 .git）→ 重推代码 tar（控制端 repo 即全队事实源）；
    - 收编的存量部署（git checkout）→ git pull origin main——不推 tar，
      避免覆盖它的工作树（本地 docs 等未跟踪文件）与 git 状态。"""
    d = h.get("dir", REMOTE_DIR)
    cp = run_remote(h, f"[ -d {d}/.git ] && echo __XUSI_GIT__", timeout=30)
    if cp.returncode == 0 and "__XUSI_GIT__" in (cp.stdout or ""):
        cp = run_remote(h, f"cd {d} && git pull origin main", timeout=300)
        if cp.returncode != 0:
            raise RemoteError(f"git pull 失败：{(cp.stderr or cp.stdout).strip()[-300:]}")
    else:
        _push_code(h)
    # 两条升级路都收敛开机恢复；只写单元并 enable，绝不启动/重启 agent。
    if not install_reconcile_host(h):
        print("  PID1 非 systemd：跳过开机 reconcile（Docker 原生重启不受影响）")


def _detect_root(h: dict) -> str:
    """探测既有部署根：serve 单元的 WorkingDirectory 优先（停了 serve 的机器
    单元文件仍在），退而查常见路径。找不到 = 空机（走 install）。"""
    cp = run_remote(h, 'systemctl --user cat xusi.service 2>/dev/null '
                       '| grep -m1 "^WorkingDirectory=" | cut -d= -f2-', timeout=30)
    root = (cp.stdout or "").strip()
    if root:
        return root
    for cand in (REMOTE_DIR, "~/xusi"):
        cp = run_remote(h, f"[ -d {cand} ] && echo {cand}", timeout=30)
        if (cp.stdout or "").strip():
            return (cp.stdout or "").strip()
    raise RemoteError("找不到既有 xusi 部署根——空机请用 remote install，"
                      "或手填清单 dir 字段")


def adopt_host(h: dict):
    """收编存量部署（自动化四步，幂等）：探测部署根 → 回写清单 dir/python →
    升级（git pull / 推 tar 自动分派）→ 停+禁 serve（单头原则）→ doctor 验证。

    不触碰 agent：注册表/实例目录原样接管，收编后既有 agent 出现在全队 status。"""
    yield "探测既有部署根…"
    root = _detect_root(h)
    yield f"  部署根：{root}"
    h["dir"] = root
    if not h.get("python"):
        cp = run_remote(h, f"[ -x {root}/.venv/bin/python ] && echo VENV", timeout=30)
        if "VENV" in (cp.stdout or ""):
            h["python"] = ".venv/bin/python"
    # 回写清单（dir 与缺省一致不写；python 与缺省不一致才写——保持清单最小）
    saved = dict(h)
    if saved.get("dir") == REMOTE_DIR:
        saved.pop("dir", None)
    if not saved.get("python") or saved.get("python") == REMOTE_PY:
        saved.pop("python", None)
    try:
        hosts = load_hosts()
        for i, x in enumerate(hosts):
            if x.get("name") == h.get("name"):
                hosts[i] = saved
        save_hosts(hosts)
        yield f"  清单已回写：dir={h.get('dir')} python={h.get('python')}"
    except RemoteError as e:
        yield f"  清单回写失败（可手填）：{e}"
    yield "升级代码…"
    upgrade_host(h)
    yield "停 + 禁 serve（单头原则，幂等）…"
    _stop_serve(h)
    yield "doctor --mode cli 自检："
    cp = xusi_cmd(h, ["doctor", "--mode", "cli"], timeout=300)
    yield (cp.stdout or "") + (cp.stderr or "")
    if cp.returncode != 0:
        raise RemoteError("收编机 doctor 未全过（见输出；刚停 serve 30s 内端口"
                          "TIME_WAIT 误报属预期，稍候重试）")


def _stop_serve(h: dict) -> None:
    """停 + 禁收编机的 xusi.service（单头原则：管理只走控制端）。已停/无单元
    的机器幂等无害。"""
    cp = run_remote(h, "systemctl --user disable --now xusi.service 2>&1 || true",
                    timeout=60)
    if cp.returncode != 0:
        raise RemoteError(f"停 serve 失败：{(cp.stderr or '').strip()[:200]}")


def remote_patch(h: dict, agent_id: str, body: dict, *, apply_restart: bool = False,
                 timeout: int = 180) -> dict:
    """远端改参：inline python 直调 agentops.patch_agent——远端零管理机没有
    serve（PATCH 无 HTTP 通道），与本地 WebUI 同一条实现。body 走 argv 传
    JSON（shlex.quote 双层防护），键由远端 _PATCHABLE 白名单把关
    （brains/name/note/runtime/timezone），不可改字段得到同样的友好 400 文案。"""
    d = h.get("dir", REMOTE_DIR)
    py = h.get("python", REMOTE_PY)
    code = ("import json,sys; from xusi import agentops; "
            f"r = agentops.patch_agent(sys.argv[1], json.loads(sys.argv[2]), "
            f"apply_restart={bool(apply_restart)}); "
            "print(json.dumps(r, ensure_ascii=False))")
    body_json = json.dumps(body, ensure_ascii=False)
    cp = run_remote(h, f"cd {d} && {py} -c {shlex.quote(code)} "
                     f"{shlex.quote(agent_id)} {shlex.quote(body_json)}",
                    timeout=timeout)
    if cp.returncode != 0:
        # 取 stderr 最后一行 = AgentError 的可读文案（截掉 traceback 噪音）
        err = (cp.stderr or cp.stdout or "").strip().splitlines()
        msg = err[-1] if err else "未知错误"
        if msg.startswith("xusi.agentops.AgentError: "):
            msg = msg[len("xusi.agentops.AgentError: "):]
        raise RemoteError(f"远端改参失败：{msg}")
    try:
        return json.loads(cp.stdout)
    except Exception:
        raise RemoteError("远端改参输出不是 JSON（远端版本过旧？先 remote upgrade）")


# ── 远端文件通道（fs-*：远端 `xusi fs-…` 同一份 files.py 实现）─────────


def _fs_json(cp, what: str) -> dict:
    """fs-* JSON 命令的统一收编：rc!=0 取 stderr 末行（CLI 的 `error: <文案>`
    ——AgentError 的可读信息），成功解析 JSON。"""
    if cp.returncode != 0:
        err = (cp.stderr or cp.stdout or "").strip().splitlines()
        msg = err[-1] if err else f"rc={cp.returncode}"
        if msg.startswith("error: "):
            msg = msg[len("error: "):]
        raise RemoteError(f"{what}失败：{msg}")
    try:
        return json.loads(cp.stdout)
    except Exception:
        raise RemoteError(f"{what}输出不是 JSON（远端版本过旧？先 remote upgrade）") from None


def fs_list(h: dict, agent_id: str, path: str = "", *, timeout: int = 120) -> dict:
    """远端列目录（详情页「文件」tab）。"""
    return _fs_json(xusi_cmd(h, ["fs-list", agent_id, "--path", path],
                             timeout=timeout), "远端列目录")


def fs_read(h: dict, agent_id: str, path: str, *, timeout: int = 120) -> dict:
    """远端文本预览（截断/二进制探测都在远端 files.read_text 完成）。"""
    return _fs_json(xusi_cmd(h, ["fs-read", agent_id, "--path", path],
                             timeout=timeout), "远端读文件")


def fs_cat_to_file(h: dict, agent_id: str, path: str, local: Path,
                   *, timeout: int = 600) -> None:
    """远端 raw 下载：`xusi fs-cat` 字节流经 ssh stdout 直落本地文件句柄
    （流式，大文件不吃内存——run_remote 是 text 模式不能用这里）。"""
    d = h.get("dir", REMOTE_DIR)
    py = h.get("python", REMOTE_PY)
    inner = " ".join(shlex.quote(a) for a in ["fs-cat", agent_id, "--path", path])
    kind, opts = resolve_link(h)
    local.parent.mkdir(parents=True, exist_ok=True)
    with local.open("wb") as f:
        try:
            cp = subprocess.run(_build_ssh(h, kind, opts, f"cd {d} && {py} -m xusi {inner}"),
                                stdout=f, stderr=subprocess.PIPE, timeout=timeout)
        except FileNotFoundError:
            raise RemoteError("本机缺少 ssh/sshpass——控制端先 sudo apt-get install sshpass")
        except subprocess.TimeoutExpired:
            invalid_link(h)
            raise RemoteError(f"远端下载超时（{timeout}s）") from None
    if cp.returncode != 0:
        local.unlink(missing_ok=True)   # 半截文件不留
        err = (cp.stderr or b"").decode(errors="replace").strip()[:200]
        raise RemoteError(f"远端下载失败：{err or f'rc={cp.returncode}'}")


def fs_zip_to_file(h: dict, agent_id: str, path: str, local: Path,
                   *, timeout: int = 600) -> None:
    """远端目录 zip：`xusi fs-zip` 字节流直落本地临时文件（同 fs_cat_to_file）。"""
    d = h.get("dir", REMOTE_DIR)
    py = h.get("python", REMOTE_PY)
    inner = " ".join(shlex.quote(a) for a in ["fs-zip", agent_id, "--path", path])
    kind, opts = resolve_link(h)
    local.parent.mkdir(parents=True, exist_ok=True)
    with local.open("wb") as f:
        try:
            cp = subprocess.run(_build_ssh(h, kind, opts, f"cd {d} && {py} -m xusi {inner}"),
                                stdout=f, stderr=subprocess.PIPE, timeout=timeout)
        except FileNotFoundError:
            raise RemoteError("本机缺少 ssh/sshpass——控制端先 sudo apt-get install sshpass")
        except subprocess.TimeoutExpired:
            invalid_link(h)
            raise RemoteError(f"远端打包超时（{timeout}s）") from None
    if cp.returncode != 0:
        local.unlink(missing_ok=True)
        err = (cp.stderr or b"").decode(errors="replace").strip()[:200]
        raise RemoteError(f"远端打包失败：{err or f'rc={cp.returncode}'}")


def fs_put(h: dict, agent_id: str, rel: str, data: bytes, *, overwrite: bool = False,
           timeout: int = 600) -> dict:
    """远端上传：bytes 经 ssh stdin → `xusi fs-put`（远端 files.put_bytes
    落盘——校验/原子写/审计都在远端发生，控制端只搬运）。"""
    d = h.get("dir", REMOTE_DIR)
    py = h.get("python", REMOTE_PY)
    argv = ["fs-put", agent_id, "--path", rel] + (["--overwrite"] if overwrite else [])
    inner = " ".join(shlex.quote(a) for a in argv)
    kind, opts = resolve_link(h)
    try:
        cp = subprocess.run(_build_ssh(h, kind, opts, f"cd {d} && {py} -m xusi {inner}"),
                            input=data, capture_output=True, timeout=timeout)
    except FileNotFoundError:
        raise RemoteError("本机缺少 ssh/sshpass——控制端先 sudo apt-get install sshpass")
    except subprocess.TimeoutExpired:
        invalid_link(h)
        raise RemoteError(f"远端上传超时（{timeout}s）") from None
    return _fs_json(cp, "远端上传")


def fs_write(h: dict, agent_id: str, rel: str, text: str, *, timeout: int = 120) -> dict:
    """远端文本保存：utf-8 经 ssh stdin → `xusi fs-write`（在线编辑的保存腿）。"""
    d = h.get("dir", REMOTE_DIR)
    py = h.get("python", REMOTE_PY)
    inner = " ".join(shlex.quote(a) for a in ["fs-write", agent_id, "--path", rel])
    kind, opts = resolve_link(h)
    try:
        cp = subprocess.run(_build_ssh(h, kind, opts, f"cd {d} && {py} -m xusi {inner}"),
                            input=text.encode("utf-8"), capture_output=True,
                            timeout=timeout)
    except FileNotFoundError:
        raise RemoteError("本机缺少 ssh/sshpass——控制端先 sudo apt-get install sshpass")
    except subprocess.TimeoutExpired:
        invalid_link(h)
        raise RemoteError(f"远端保存超时（{timeout}s）") from None
    return _fs_json(cp, "远端保存")


def fs_mkdir(h: dict, agent_id: str, rel: str, *, timeout: int = 120) -> dict:
    return _fs_json(xusi_cmd(h, ["fs-mkdir", agent_id, "--path", rel],
                             timeout=timeout), "远端建目录")


def fs_move(h: dict, agent_id: str, src: str, dst: str, *, timeout: int = 120) -> dict:
    return _fs_json(xusi_cmd(h, ["fs-move", agent_id, "--from", src, "--to", dst],
                             timeout=timeout), "远端移动")


def fs_delete(h: dict, agent_id: str, rel: str, *, timeout: int = 300) -> dict:
    return _fs_json(xusi_cmd(h, ["fs-delete", agent_id, "--path", rel],
                             timeout=timeout), "远端删除")
