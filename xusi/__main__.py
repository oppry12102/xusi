"""墟司 CLI：

    python -m xusi serve                 # 前台跑管理面（调试用；常驻走 install）
    python -m xusi install               # 建 venv → 装 systemd 用户服务 → 启动
    python -m xusi init                  # 首次安装 / 轮换 admin token（写 [admin].secret）
    python -m xusi uninstall             # 停止并移除管理面服务（不动 agent 数据）
    python -m xusi status                # 全部 agent 一览
    python -m xusi reconcile             # 按注册表期望态执行一次拉齐（远端开机单元同用）
    python -m xusi doctor                # 环境自检
    python -m xusi create|delete         # agent 增删（进程内直调 agentops，免 HTTP）
    python -m xusi patch                 # 改参（brains/name/note/runtime/timezone/--access-token）
    python -m xusi start|stop|pause|resume|restart
    python -m xusi mail|mailbox          # 投信/收信（与 agent 的唯一写通道）
    python -m xusi check-brains          # 实测密钥池各大脑连通性（/models + 最小 responses）
    python -m xusi fs-list|fs-read|fs-cat|fs-zip|fs-put|fs-mkdir|fs-write|fs-move|fs-delete
                                          # 文件通道：upload/ 可写 · workspace/ 只读

CRUD 直调 agentops 是为了「远端零管理」：CLI-only 机器没有 serve 进程，
CLI 与 serve 同一条实现（跨进程并发由 registry.file_lock 互斥）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import secrets
import subprocess
import sys
import time
from pathlib import Path

from . import __version__, barectl, manager, winctl
from .config import ROOT, get_config

DEPS = ["fastapi>=0.110", "uvicorn[standard]>=0.27", "httpx[socks]>=0.27",
        "python-multipart>=0.0.9"]


def _ensure_venv() -> Path:
    """管理面自己的 .venv（与 xuseek 源码的 .venv 互不依赖）。"""
    venv = ROOT / ".venv"
    # venv 布局分平台：POSIX = bin/python；Windows = Scripts/python.exe
    # （全原生 Windows 部署在 Windows 上直接 install——布局判错会对
    # 正在运行中的解释器重建 venv，Windows 上 = 自锁 Permission denied）
    py = (venv / "Scripts" / "python.exe") if os.name == "nt" else (venv / "bin" / "python")
    if not py.exists():
        print(f"==> 创建虚拟环境 {venv}")
        subprocess.run([sys.executable, "-m", "venv", str(venv)], check=True)
        subprocess.run([str(py.with_name("pip.exe" if os.name == "nt" else "pip")),
                        "install", "--quiet",
                        "--disable-pip-version-check", *DEPS], check=True)
    # 依赖指纹 top-up（2026-09-22 实案：DEPS 加 python-multipart 后老机器 venv
    # 永远补不上——远端 serve 一起动就崩 RuntimeError）：DEPS 变了才补装一次。
    # 失败软着陆：serve 才依赖 fastapi 系，纯 CLI 运维（status/patch/升级）不
    # 该被网络问题拖死——响亮警告 + 不写标记，下回再试。
    marker = venv / "xusi-deps.txt"
    want = hashlib.sha256("\n".join(DEPS).encode()).hexdigest()
    have = marker.read_text(encoding="utf-8").strip() if marker.exists() else ""
    if have != want:
        try:
            subprocess.run([str(py.with_name("pip.exe" if os.name == "nt" else "pip")),
                            "install", "--quiet",
                            "--disable-pip-version-check", *DEPS], check=True)
            marker.write_text(want, encoding="utf-8")
        except (subprocess.CalledProcessError, OSError) as e:
            print(f"warning: 管理面依赖 top-up 失败（serve 可能起不来；CLI 不受影响）：{e}",
                  file=sys.stderr)
    # 依赖只装在 venv 里：若本进程不在 venv（系统 python 直接 `python -m xusi install`），
    # 重建 venv 后重进 venv 再执行——后续 cmd_install 会 import httpx 等第三方库。
    # 注意 venv 的 python 是指向系统 python 的符号链接，不能用 resolve() 比对。
    _in_venv = (Path(sys.prefix) == venv.resolve() if os.name != "nt"
                else str(Path(sys.prefix)).lower() == str(venv.resolve()).lower())
    if not _in_venv:
        os.execv(str(py), [str(py), "-m", "xusi", *sys.argv[1:]])
    return py


# ── install ──────────────────────────────────────────────────────────

UNIT_TEMPLATE = """\
# 由 `python -m xusi install` 生成
[Unit]
Description=墟司 xusi —— xuseek 智能体管理面
After=network-online.target

[Service]
WorkingDirectory={root}
ExecStart={py} -m xusi serve
Restart=always
RestartSec=3
TimeoutStopSec=15

[Install]
WantedBy=default.target
"""

RECONCILE_UNIT_TEMPLATE = """\
# 由 `python -m xusi install-reconcile` 生成（仅远端 CLI-only 机器）
[Unit]
Description=墟司 xusi —— 开机执行一次 agent 期望态拉齐
After=network-online.target

[Service]
Type=oneshot
WorkingDirectory={root}
ExecStart={py} -m xusi reconcile
TimeoutStartSec=0

[Install]
WantedBy=default.target
"""


def _install_xusi_toml() -> None:
    """若 etc/xusi.toml 不存在，从 example 拷一份落盘——这是新机器安装的最小引导。

    Phase 1.2 起 etc/xusi.toml 已 gitignored；空 install 仍是健全的（load_config 全
    用默认值），但常见情形（改 port / 加源路径）需要从模板起手，所以 install 给一份。
    """
    from . import config as _cfg_mod
    cfg = _cfg_mod.get_config()
    toml = cfg.root / "etc" / "xusi.toml"
    if toml.exists():
        return
    example = cfg.root / "etc" / "xusi.toml.example"
    if example.exists():
        import shutil as _sh
        _sh.copy(example, toml)
        print(f"==> 已从模板创建 etc/xusi.toml（按需改 port / 源路径等）")


def cmd_install(args) -> int:
    py = _ensure_venv()
    # xuseek 源码唯一事实源 = versions/ 里的 zip 包：新建 agent 一律从版本仓库
    # 解压成实例私有副本。
    from . import versions as _versions
    cfg = get_config()
    _install_xusi_toml()
    vs = _versions.list_versions()
    if vs:
        print(f"==> 版本仓库就位：{cfg.versions_dir}（{len(vs)} 个版本包："
              + "、".join(v['version'] for v in vs) + "）——新建 agent 将取最新版作实例私有副本")
    else:
        print(f"==> 版本仓库为空：{cfg.versions_dir}——请投放 xuseek-<版本号>.zip"
              f"（见 docs/versions.md），否则无法创建 agent")
    # 密钥池起手：etc/brains.toml 不存在时从模板复制（空 key，600）——clone 后的第一步引导
    cfg = get_config()
    if not cfg.brains_file.exists():
        example = cfg.etc_dir / "brains.toml.example"
        if example.exists():
            import shutil as _sh
            _sh.copy(example, cfg.brains_file)
            cfg.brains_file.chmod(0o600)
            print("==> 已从模板创建 etc/brains.toml（空 key）——请填入至少一家 api_key 后再建 agent")
    if os.name == "nt":
        _install_windows_task(py)
    else:
        unit_dir = Path.home() / ".config" / "systemd" / "user"
        unit_dir.mkdir(parents=True, exist_ok=True)
        unit = unit_dir / "xusi.service"
        unit.write_text(UNIT_TEMPLATE.format(root=ROOT, py=py), encoding="utf-8")
        subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
        subprocess.run(["systemctl", "--user", "enable", "--now", "xusi.service"], check=True)

    # 首次安装：生成 [admin].secret（管理面 admin token）。已存在则不动
    # （重跑 install 不轮换）。
    if not cfg.admin_secret:
        secret = secrets.token_urlsafe(32)
        toml_path = cfg.root / "etc" / "xusi.toml"
        from . import authtok
        authtok.write_secret(toml_path, secret)
        cfg.admin_secret = secret
        print("\n════════════════════════════════════════════════════")
        print(f"  管理面 admin token（仅显示一次，请保存）：\n")
        print(f"    {secret}\n")
        print(f"  WebUI:  http://127.0.0.1:{cfg.port}/")
        print("════════════════════════════════════════════════════")
    if os.name != "nt":
        subprocess.run(["systemctl", "--user", "status", "xusi.service",
                        "--no-pager", "-l"], check=False)
    return 0


def _install_windows_task(py: str) -> None:
    """Windows 全原生：管理面自启 = 任务计划（登录时跑 serve，隐藏窗口）。

    - 生成 <ROOT>/win-serve.ps1（cd 到根目录 + 起 serve，日志落 win-serve.log）
    - schtasks /sc onlogon 注册任务 xusi（/f 同名覆盖）；serve 启动 reconcile
      按注册表期望态拉齐 agent——重启自愈链闭环
    - 卸载：`xusi uninstall`（schtasks /delete）
    - ONLOGON 注册通常要管理员权限；失败打印可手工执行的命令
    """
    ps1 = ROOT / "win-serve.ps1"
    python_exe = str(Path(py).resolve())
    log_path = ROOT / "win-serve.log"
    # 动作体 = pythonw（venv 的 GUI 子系统解释器；venv 重定向器真身同为
    # pythonw）——整条链无控制台，任务计划不再开任何窗口（原先 powershell
    # + -WindowStyle Hidden 在 Windows Terminal 为默认终端时藏不住窗口）。
    # 日志由 cmd_serve 进程内自写 win-serve.log。旧动作体 ps1 退役删除。
    pyw = Path(py).with_name("pythonw.exe")
    if not pyw.is_file():
        pyw = Path(py)          # 极老 venv 无 pythonw：退回控制台解释器
    # schtasks 不支持工作目录（默认 System32）——`-m xusi` 会找不到包。
    # 改跑绝对路径的 win-serve.pyw 启动脚本：脚本所在目录自动进 sys.path，
    # 且脚本内显式 chdir 到 ROOT（日志/相对路径落点稳定）。
    pyw_launcher = ROOT / "win-serve.pyw"
    pyw_launcher.write_text(
        "# 由 `xusi install` 生成——任务计划 xusi 的动作体（pythonw 无窗口）\n"
        "import os\n"
        "import sys\n"
        "ROOT = os.path.dirname(os.path.abspath(__file__))\n"
        "os.chdir(ROOT)\n"
        "sys.path.insert(0, ROOT)\n"
        "sys.argv = [\"xusi\", \"serve\"]\n"
        "from xusi.__main__ import main\n"
        "raise SystemExit(main())\n",
        encoding="utf-8")
    tr = f'"{pyw}" "{pyw_launcher}"'
    legacy_ps1 = ROOT / "win-serve.ps1"
    if legacy_ps1.exists():
        legacy_ps1.unlink()
    # schtasks 输出 = 系统 ANSI 代码页（zh-CN = GBK）——PYTHONUTF8 下 text=True
    # 按 UTF-8 解码会炸读线程；显式 mbcs + replace。
    def _schtasks(*args: str, elevate: bool = False) -> tuple[int, str]:
        if not elevate:
            r = subprocess.run(["schtasks", *args], capture_output=True,
                               text=True, encoding="mbcs", errors="replace")
            return r.returncode, (r.stderr or r.stdout or "")
        # 非提权上下文建 ONLOGON 任务会被拒——生成 ps1 脚本文件（引号在
        # 文件里，不经命令行转义两层），Start-Process -Verb RunAs -Wait
        # 提权执行（本机 UAC 静默提权=无弹窗；他机弹一次 UAC）；退出码经
        # 临时文件带回（Start-Process 本身不回传子进程 exit code）。
        script = ROOT / "win-elevate-schtasks.ps1"
        rc_file = ROOT / "win-schtasks-rc.txt"
        # /TR 值用 PowerShell 单引号包裹（内层双引号原样通过；
        # cmd/list2cmdline 的 \\" 转义过不了 cmd 二次解析——实测），
        # Start-Process -Verb RunAs -Wait 提权执行（本机 UAC 静默提权
        # =无弹窗；他机弹一次 UAC）；退出码经临时文件带回（Start-Process
        # 本身不回传子进程 exit code）。
        argline = " ".join(
            a if (" " not in a and '"' not in a)
            else "'" + a.replace("'", "''") + "'" for a in args)
        script.write_text(
            "schtasks " + argline + "\n"
            "$LASTEXITCODE | Set-Content -Path '" + str(rc_file) +
            "' -Encoding utf8\n",
            encoding="utf-8-sig")   # BOM：Windows PowerShell 5.1 才按 UTF-8 读
        subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "Start-Process powershell -Verb RunAs -Wait -ArgumentList "
             "'-NoProfile -ExecutionPolicy Bypass -File \"" + str(script) + "\"'"],
            capture_output=True, text=True, encoding="mbcs", errors="replace")
        script.unlink(missing_ok=True)
        try:
            rc = int(rc_file.read_text(encoding="utf-8-sig").strip() or "1")
            rc_file.unlink(missing_ok=True)
        except (OSError, ValueError):
            rc = 1
        return rc, ""

    rc, out = _schtasks("/Create", "/F", "/TN", "xusi",
                        "/SC", "ONLOGON", "/TR", tr)
    if rc != 0 and "拒绝访问" in out or rc != 0 and "Access is denied" in out:
        rc, out = _schtasks("/Create", "/F", "/TN", "xusi",
                            "/SC", "ONLOGON", "/TR", tr, elevate=True)
    if rc == 0:
        print(f"==> 已注册任务计划 xusi（登录自启 serve；动作体 {pyw_launcher.name}，无窗口）")
        rrc, _ = _schtasks("/Run", "/TN", "xusi")
        if rrc != 0:
            rrc, _ = _schtasks("/Run", "/TN", "xusi", elevate=True)
        print("==> 已启动 xusi 服务任务（web 默认 http://127.0.0.1:"
              f"{cfg.port}/）" if rrc == 0 else
              "==> 任务已注册；本次未立即启动（下次登录自启，或手工 "
              f"`schtasks /Run /TN xusi`）——web 端口 {cfg.port}")
    else:
        err = (out or "").strip().splitlines()
        print(f"警告：任务计划注册失败（{(err[-1] if err else rc)}）"
              "——可手工执行：\n"
              f'  schtasks /Create /F /TN xusi /SC ONLOGON /TR "{tr}"\n'
              "（或先不装自启，手工 `python -m xusi serve` 也可用）")


def cmd_uninstall(_args) -> int:
    if os.name == "nt":
        subprocess.run(["schtasks", "/End", "/TN", "xusi"],
                       capture_output=True, text=True)
        subprocess.run(["schtasks", "/Delete", "/F", "/TN", "xusi"],
                       capture_output=True, text=True)
        print("已停止并移除任务计划 xusi（agent 的实例目录与注册表保留，"
              "agent supervisor 不动）")
        return 0
    subprocess.run(["systemctl", "--user", "disable", "--now", "xusi.service"],
                   check=False)
    unit = Path.home() / ".config" / "systemd" / "user" / "xusi.service"
    if unit.exists():
        unit.unlink()
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=False)
    print("已停止并移除 xusi.service（agent 的实例目录与注册表保留，agent 单元不动）")
    return 0


def _install_reconcile_unit() -> Path:
    """远端 CLI-only 机器的开机一次性拉齐；只 enable，绝不启动本单元。"""
    unit_dir = Path.home() / ".config" / "systemd" / "user"
    unit_dir.mkdir(parents=True, exist_ok=True)
    unit = unit_dir / "xusi-reconcile.service"
    unit.write_text(RECONCILE_UNIT_TEMPLATE.format(root=ROOT, py=sys.executable),
                    encoding="utf-8")
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "--user", "enable", "xusi-reconcile.service"], check=True)
    return unit


def cmd_install_reconcile(_args) -> int:
    unit = _install_reconcile_unit()
    print(f"已启用 {unit.name}（仅开机/显式启动时执行一次；本次未启动）")
    return 0


def cmd_reconcile(_args) -> int:
    """执行一次现有期望态拉齐；完整报告逐员给出，任何失败都非零返回。"""
    from . import agentops
    report = agentops.reconcile()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 1 if any(r.get("error") for r in report) else 0


# ── serve ────────────────────────────────────────────────────────────

def cmd_serve(args) -> int:
    import uvicorn
    cfg = get_config()
    host = args.host or cfg.host
    port = int(args.port or cfg.port)
    # 无窗口形态（任务计划直起 pythonw——GUI 子系统，整条链永不开控制台）：
    # stdout/stderr 是 None，print 与 uvicorn 日志全部静默。接住它们落到
    # win-serve.log（句柄挂模块级防 GC 关闭；uvicorn 的 logging 在 run 时
    # 才建 handler，此处先行替换即被拾取）。
    global _serve_log_file
    if sys.stdout is None or sys.stderr is None:
        _logp = ROOT / "win-serve.log"
        try:
            if _logp.exists() and _logp.stat().st_size > 16 * 1024 * 1024:
                _old = _logp.with_name("win-serve.log.old")
                if _old.exists():
                    _old.unlink()
                _logp.rename(_old)
        except OSError:
            pass
        logf = _logp.open("a", buffering=1, encoding="utf-8", errors="replace")
        _serve_log_file = logf
        sys.stdout = logf
        sys.stderr = logf
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} 墟司 v{__version__} "
          f"管理面 → http://{host}:{port}  （WebUI: / ）")
    uvicorn.run("xusi.api:app", host=host, port=port, log_level=args.log_level)


_serve_log_file = None


# ── init（写 / 轮换 admin token）───────────────────────────────────────

def cmd_init(args) -> int:
    """首次安装 / 轮换 admin token（写 etc/xusi.toml 的 [admin].secret）。"""
    cfg = get_config()
    toml_path = cfg.root / "etc" / "xusi.toml"
    if cfg.admin_secret and not getattr(args, "rotate", False):
        print(f"[admin].secret 已存在：{cfg.admin_secret[:8]}..."
              "（如要轮换，加 --rotate）")
        return 0
    secret = getattr(args, "secret", None) or secrets.token_urlsafe(32)
    from . import authtok
    if not authtok.write_secret(toml_path, secret):
        print(f"error: 无法写 {toml_path}", file=sys.stderr)
        return 1
    print(f"[admin].secret 已写入 {toml_path}")
    print(f"admin token: {secret}")
    return 0


# ── status / doctor ──────────────────────────────────────────────────

def cmd_check_brains(args) -> int:
    """实测密钥池每一条目连通性：GET /models（模型在册）+ 最小 Responses 调用（内核同款 wire）。
    纯标准库——CLI-only 远端机器直跑（「先测再加」固化成命令；
    remote check-brains 走通用 fan-out 同一份实现）。"""
    from . import brains as _brains
    pool = _brains.pool_specs()
    if not pool:
        print("密钥池为空（etc/brains.toml 无 brains 段）", file=sys.stderr)
        return 2
    ok = True
    for name, spec in pool.items():
        if not (spec.get("api_key") and spec.get("base_url") and spec.get("model")):
            print(f"  ·  {name}: 缺 api_key/base_url/model，跳过")
            continue
        rep = _brains.probe_brain(spec)
        good = rep["probe_status"] == 200 and not rep["errors"]
        ok = ok and good
        lat = f"{rep['probe_latency']}s" if rep["probe_status"] else "—"
        print(f"  [{'✓' if good else '✗'}] {name:22} /models"
              f"{'在册' if rep['models_listed'] else '未列出'}  responses "
              f"{rep['probe_status'] or '—'} {lat}  {rep['reply'][:40]!r}")
        if rep.get("models_note"):
            print(f"       {rep['models_note']}")
        for e in rep["errors"]:
            print(f"       {e}")
    print("结论：" + ("全部通过 ✓" if ok else "存在未通过项 ✗"))
    return 0 if ok else 1

def cmd_status(args) -> int:
    from . import agentops
    rows = agentops.list_status()
    if getattr(args, "json", False):
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0
    if not rows:
        print("(注册表中还没有 agent —— 在 WebUI 或 POST /api/agents 创建)")
        return 0
    for r in rows:
        proc = r.get("process", {})
        rt = {"docker": "容器", "bare": "直跑", "winsvc": "WSL→Win", "win": "Win原生"}.get(r.get("runtime"), "系统")
        print(f"{r['id']:28} {rt}:{proc.get('active', '?'):9} "
              f"期望:{r['desired_state']:8} {r['name']}")
    return 0


def _brains_cfg_audit() -> list[str]:
    """doctor 检查项：brains.toml 格式/字段 + 每个 agent 的 config.toml 与池对账。

    返回问题列表（空 = 全清）。口径与 2026-09-12 全队体检一致：池条目名是
    用户别名（kimi/minimax），model 字段才是真模型串——名≠model 合法；点号
    段名必须逐段引号（未引号会解析成嵌套表 = 缺 model）。"""
    import tomllib
    from . import registry
    out: list[str] = []
    try:
        data = tomllib.loads((ROOT / "etc/brains.toml").read_text(encoding="utf-8"))
    except Exception as e:
        return [f"brains.toml 解析失败：{e}"]
    entries = data.get("brains")
    if not isinstance(entries, dict):
        return [f"brains 段形状异常：{type(entries)}"]
    pool: dict[str, dict] = {}
    for name, ent in entries.items():
        if not isinstance(ent, dict):
            out.append(f"池条目 {name!r} 不是表")
            continue
        if "model" not in ent:
            out.append(f"池条目 {name!r} 缺 model——疑似点号段名未逐段引号（解析成嵌套表）或字段残缺")
            continue
        if not ent.get("api_key"):
            out.append(f"池条目 {name!r} 缺 api_key")
        if not ent.get("base_url"):
            out.append(f"池条目 {name!r} 缺 base_url")
        pool[name] = ent
    for a in registry.list_agents():
        aid = a["id"]
        cfg_path = ROOT / "instances" / aid / "config.toml"
        if not cfg_path.is_file():
            out.append(f"{aid} config.toml 不存在")
            continue
        try:
            cfg = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
        except Exception as e:
            out.append(f"{aid} config.toml 解析失败：{e}")
            continue
        brain = cfg.get("brain")
        default = brain.get("default") if isinstance(brain, dict) else None
        if not default:
            out.append(f"{aid} [brain].default 缺失")
            continue
        sections = cfg.get("brains") or {}
        for k, v in sections.items():
            if not isinstance(v, dict) or "model" not in v:
                out.append(f"{aid} brains 段 {k!r} 疑似未逐段引号/残缺")
        good = {k: v for k, v in sections.items() if isinstance(v, dict) and "model" in v}
        if default not in good:
            out.append(f"{aid} default {default!r} 不在 [brains.*] 段里")
        for name, ent in good.items():
            if name not in pool:
                out.append(f"{aid} 的 {name!r} 不在本机密钥池")
                continue
            if ent.get("api_key") != pool[name].get("api_key"):
                out.append(f"{aid} {name!r} api_key 与池不一致（池已轮换？对 agent 做任意 PATCH 触发重渲染）")
            if ent.get("base_url") != pool[name].get("base_url"):
                out.append(f"{aid} {name!r} base_url 与池不一致")
            if ent.get("model") != pool[name].get("model"):
                out.append(f"{aid} {name!r} model 与池不一致")
        reg = a.get("brains") or []
        if not isinstance(reg, list):
            out.append(f"{aid} 注册表快照 brains 形状异常：{type(reg)}")
            reg = []
        if reg and reg[0] != default:
            out.append(f"{aid} 注册表快照首脑 {reg[0]!r} ≠ config default {default!r}")
        for b in reg:
            if b not in pool:
                out.append(f"{aid} 注册表快照含池外大脑 {b!r}")
    return out


def cmd_doctor(args) -> int:
    from . import brains, ports, systemdctl, versions
    cfg = get_config()
    ok = True

    def check(label: str, good: bool, detail: str = "") -> None:
        nonlocal ok
        print(f"  [{'OK' if good else 'FAIL'}] {label}" + (f" —— {detail}" if detail else ""))
        if not good:
            ok = False

    print(f"墟司 doctor（v{__version__}，root={ROOT}）")
    if os.name == "nt":
        # 全原生 Windows：生命周期走 win 运行时（winctl supervisor），systemd 无关
        print("  [INFO] Windows 全原生部署——agent 生命周期走 win 运行时"
              "（winctl supervisor + stop.request 停机 + psutil 树挂起）")
        import importlib.util
        import psutil as _psmod
        step_ok = importlib.util.find_spec("psutil") is not None
        check("psutil 可用（win 运行时进程树原语）", step_ok,
              f"v{_psmod.__version__}" if step_ok else "缺失——venv 里 `pip install psutil`")
        step_ok = importlib.util.find_spec("tzdata") is not None
        check("tzdata 可用（内核 zoneinfo 显示时区）", step_ok,
              "已装" if step_ok else "缺失——`pip install tzdata`（否则显示时区报 ZoneInfoNotFoundError）")
        try:
            _sh = winctl.resolve_shell()
            check("POSIX shell（win_shell / Git Bash）", bool(_sh),
                  _sh or "没找到 Git Bash——装 Git for Windows，或 [manager] 配 win_shell")
        except Exception as _e:
            check("POSIX shell（win_shell / Git Bash）", False, str(_e))
        try:
            check("内核解释器（win_python / venv python）", True, winctl.resolve_python())
        except Exception as _e:
            check("内核解释器（win_python / venv python）", False, str(_e))
    else:
        check("systemd 用户会话", subprocess.run(
            ["systemctl", "--user", "is-system-running"], capture_output=True).returncode in (0, 1))
    # xuseek 源码唯一事实源 = versions/ 里的 zip（新建 agent 取最新版作实例
    # 私有副本）；仓库为空则无法创建 agent，算 FAIL。
    vs = versions.list_versions()
    check("版本仓库非空（xuseek 源码事实源）", bool(vs),
          "" if vs else f"{cfg.versions_dir} 为空——请投放 xuseek-<版本号>.zip（docs/versions.md）")
    if vs:
        print(f"  [INFO] 版本仓库 {cfg.versions_dir}：{len(vs)} 个版本包"
              f"（{'、'.join(v['version'] for v in vs)}）——新建 agent 取最新版")
    pool = brains.pool_summary()
    check("密钥池至少一家可用", any(b["has_key"] for b in pool),
          f"{len(pool)} 家：{', '.join(b['name'] + ('(有key)' if b['has_key'] else '(缺key)') for b in pool)}")
    # 大脑池 × 出生配置对账：格式/点号引号坑/键漂移/孤儿大脑/快照漂移
    issues = _brains_cfg_audit()
    check("大脑池与出生配置对账", not issues,
          f"{len(issues)} 处" if issues else f"{len(pool)} 家 × 出生配置全一致")
    for line in issues:
        print(f"         {line}")
    # 池条目未标价提醒（不 FAIL）：内核成本观测会对无价条目按缺省价计「假账」
    # ——2026-09-13 全队补价后加的口径守卫（自托管脑显式标 0 不在此列）
    for name, spec in brains.pool_specs().items():
        if "price_prompt" not in spec or "price_completion" not in spec:
            print(f"  [WARN] 池条目 {name} 未标价（成本观测将按内核缺省价计——"
                  f"请补 price_prompt/price_completion）")
    # 管理面端口自检用主机级三态（不再有 agent 端口分配层）——旧写法把
    # port_free(cfg.port) 恒 False 当判据，install 前跑 doctor 必误报。改用 ports 的
    # 主机级三态检验：空闲、或在跑本服务都算过，其余按状态给可行动的提示。
    mgr_running = manager.manager_running()
    state = ports.port_host_state(cfg.port)
    if state == "free":
        check("管理面端口空闲或已由本服务监听", True)
    elif state == "listening":
        # 内核有监听但 systemd 看不到单元：多半是本服务没带 XDG_RUNTIME_DIR
        # 启动（unit_state 全 not-found），也可能是别的进程抢了端口
        check("管理面端口空闲或已由本服务监听", mgr_running,
              "" if mgr_running else
              f"端口 {cfg.port} 已被监听但本服务单元不可见——xusi 若在运行，"
              f"确认以 XDG_RUNTIME_DIR 启动（否则 systemd --user 看不到单元）；"
              f"否则为其它进程占用")
    else:
        check("管理面端口空闲或已由本服务监听", False,
              f"端口 {cfg.port} 无监听但 bind 被拒——可能刚停止（TIME_WAIT 窗口），稍候重试")
    if os.name != "nt":
        try:
            unpriv = Path("/proc/sys/net/ipv4/ip_unprivileged_port_start").read_text().strip()
        except OSError:
            unpriv = ""
        check("非 root 可绑低端口（ip_unprivileged_port_start=0）", unpriv == "0",
              "" if unpriv == "0" else
              (f"当前值 {unpriv or '?'}——80/443 直听会被拒："
               f"`sudo sysctl -w net.ipv4.ip_unprivileged_port_start=0` 并落 "
               f"/etc/sysctl.d/99-unprivileged-ports.conf（remote install 已缺省铺好）"))
    if getattr(args, "mode", "serve") == "cli":
        print("  [INFO] CLI 模式：跳过管理面 token 检查（CLI 直调不鉴权 HTTP）")
    else:
        check("管理面 token 已初始化", bool(get_config().admin_secret),
              "" if get_config().admin_secret else
              "[admin].secret 缺失——`xusi init` 生成，或在 etc/xusi.toml 手填")
    droots = get_config().default_roots
    if droots:
        print(f"  [INFO] 缺省根智能体：{len(droots)} 个（创建对话框预填："
              + "、".join(r["address"] for r in droots) + "）")
    from . import agentops, registry
    n_units = 0
    for _a in registry.list_agents():
        try:
            if agentops.runtime_state(_a) == "active":
                n_units += 1
        except Exception:
            pass
    print(f"  [INFO] 运行中的 agent：{n_units} 个")
    # 双运行时：docker 是可选路径——缺省运行时是 docker 时才算 FAIL；
    # 否则只报 INFO（含 docker agent 计数与可行动提示），systemd agent 不受影响
    from . import dockerctl
    d_ok, d_hint = dockerctl.docker_available()
    n_doc = len([a for a in registry.list_agents() if a.get("runtime") == "docker"])
    if cfg.default_runtime == "docker":
        check("Docker 运行时可用（daemon + compose 插件）", d_ok,
              "" if d_ok else d_hint or "docker 不可用")
    elif d_ok:
        print(f"  [INFO] Docker 运行时可用" + (f"（容器 agent {n_doc} 个）" if n_doc else ""))
    else:
        print(f"  [INFO] Docker 运行时不可用：{d_hint or '未知原因'}"
              + (f"（已有容器 agent {n_doc} 个——修复后它们才能拉起）" if n_doc else
                 "（不影响 systemd 运行时；要建容器 agent 先修复）"))
    print("结论：" + ("全部通过 ✓" if ok else "存在未通过项 ✗"))
    return 0 if ok else 1


# ── agent CRUD（进程内直调 agentops——与 serve 同一条实现；跨进程并发由
#    registry.file_lock 互斥；CLI-only 机器没有 serve 也能全功能管理）────────


def _cli_agent_error(e: Exception) -> int:
    print(f"error: {e}", file=sys.stderr)
    return 2


def _arg_text(val: str) -> str:
    """@file → 读文件内容（mission/extra_config 这类长文本）；否则原样返回。"""
    if val.startswith("@"):
        return Path(val[1:]).expanduser().read_text(encoding="utf-8")
    return val


def _parse_roots(items: list[str]) -> list[dict]:
    roots = []
    for it in items:
        parts = it.split()
        if len(parts) != 2:
            raise ValueError(f"--roots 需成对 'ADDRESS TOKEN'：{it!r}")
        roots.append({"address": parts[0], "token": parts[1]})
    return roots


def _brains_group_list(group: str) -> tuple[list[str], str]:
    """--brains-group ⇒ 该档位组的池条目（按池序）。返回 (条目, 错误文案)。

    组名不认识 ⇒ 错误文案（非空）；组在池里没条目 ⇒ 错误文案（非空）。"""
    from . import brains as _brains
    try:
        names = _brains.group_members(str(group or ""))
    except ValueError as e:
        return [], str(e)
    if not names:
        return [], f"脑分组 {group!r} 在池里没有条目"
    return names, ""


def cmd_create(args) -> int:
    from . import agentops
    from . import dockerctl, systemdctl, winsvcctl
    if getattr(args, "spec", None):
        body = json.loads(Path(args.spec).expanduser().read_text(encoding="utf-8"))
        # API body 同构翻译：API 字段 brains ↔ agentops 参数 brain_list
        if "brains" in body:
            body["brain_list"] = body.pop("brains")
        # 防御（2026-09-22 实案：旧管理面 serve 在内存里还发退役字段，远端新
        # create_agent 直接 TypeError）：spec 可能来自旧管理面/手写文件，含退役
        # 或笔误键——按 create_agent 签名白名单过滤，不认的键大声提醒后忽略，
        # 别让一个退役字段炸掉整个创建。
        import inspect as _inspect
        _ok = _inspect.signature(agentops.create_agent).parameters
        _dropped = [k for k in body if k not in _ok]
        if _dropped:
            print(f"warning: spec 里有 create_agent 不认的键，已忽略："
                  f"{', '.join(sorted(_dropped))}", file=sys.stderr)
        body = {k: v for k, v in body.items() if k in _ok}
    else:
        brain_list = [b for b in args.brains.split(",") if b.strip()]
        if args.brains_group:
            if brain_list:
                print("error: --brains 与 --brains-group 二选一", file=sys.stderr)
                return 2
            brain_list, err = _brains_group_list(args.brains_group)
            if err:
                print(f"error: {err}", file=sys.stderr)
                return 2
        body = {
            "name": args.name,
            "mission": _arg_text(args.mission),
            "brain_list": brain_list,
            "budgets": json.loads(args.budgets) if args.budgets else None,
            "note": args.note or "",
            "source_version": args.source_version or "",
            "roots": (_parse_roots(args.roots) if args.roots != ["-"] else [])
                     if args.roots else None,
            "extra_config": _arg_text(args.extra_config) if args.extra_config else "",
            "runtime": args.runtime or "",
            "timezone": args.timezone or "",
            "agent_id": getattr(args, "id", "") or "",
        }
    try:
        r = agentops.create_agent(**body)
    except (agentops.AgentError, ValueError, TypeError, OSError) as e:
        return _cli_agent_error(e)
    except (systemdctl.SystemdError, dockerctl.DockerError, barectl.BareError,
            winsvcctl.WinsvcError, winctl.WinError) as e:
        # 创建含首启拉起：docker/systemd/winsvc 载体故障打印诊断而非 traceback
        return _cli_agent_error(e)
    if getattr(args, "json", False):
        print(json.dumps(r, ensure_ascii=False, indent=2))
        return 0
    print(f"  created       : {r['id']}")
    print(f"  name          : {r['name']}")
    print(f"  runtime       : {r['runtime']}")
    print(f"  source        : {r.get('source_version', '')}")
    print(f"  roots         : {len(r.get('roots') or [])} 个（出生供给 [provision]，内核首启物化）")
    return 0


def cmd_agent_op(args) -> int:
    from . import agentops
    from .dockerctl import DockerError
    from .systemdctl import SystemdError
    from .winsvcctl import WinsvcError
    from .winctl import WinError
    fn = {"start": agentops.start, "stop": agentops.stop, "pause": agentops.pause,
          "resume": agentops.resume, "restart": agentops.restart}[args.op]
    try:
        r = fn(args.agent_id)
    except (agentops.AgentError, SystemdError, DockerError, WinsvcError, WinError) as e:
        # 载体故障（docker daemon 未起/镜像失败等）也要打印诊断而非 traceback
        return _cli_agent_error(e)
    print(f"  {args.op} ok: {r['id']} 期望态={r.get('desired_state', '')}")
    return 0


def cmd_delete(args) -> int:
    from . import agentops
    try:
        r = agentops.delete(args.agent_id)
    except agentops.AgentError as e:
        return _cli_agent_error(e)
    print(f"  deleted: {r.get('id', args.agent_id)}（home 进 .trash）")
    return 0


def cmd_patch(args) -> int:
    """改参（与 serve 的 PATCH 同一条 agentops.patch_agent 实现——CLI-only
    远端机器也能直调）。可改字段 = 簿记层（name/note）+ 大脑（brains，下次
    呼吸生效）+ 运行时（须停止态）+ 专属 token（--access-token regen/clear）。"""
    from . import agentops
    from .dockerctl import DockerError
    from .systemdctl import SystemdError
    from .winsvcctl import WinsvcError
    from .winctl import WinError
    changes: dict = {}
    if args.name is not None:
        changes["name"] = args.name
    if args.note is not None:
        changes["note"] = args.note
    if args.brains is not None and getattr(args, "brains_group", None):
        print("error: --brains 与 --brains-group 二选一", file=sys.stderr)
        return 2
    if getattr(args, "brains_group", None):
        _grp, _err = _brains_group_list(args.brains_group)
        if _err:
            print(f"error: {_err}", file=sys.stderr)
            return 2
        changes["brains"] = _grp
    elif args.brains is not None:
        changes["brains"] = [b.strip() for b in args.brains.split(",") if b.strip()]
    if args.runtime:
        changes["runtime"] = args.runtime
    if args.timezone is not None:
        changes["timezone"] = args.timezone
    if getattr(args, "access_token", None):
        changes["access_token"] = args.access_token
    if not changes:
        print("error: 至少给一个可改字段（--brains/--name/--note/--runtime/--timezone/--access-token）",
              file=sys.stderr)
        return 2
    try:
        r = agentops.patch_agent(args.agent_id, changes)
    except (agentops.AgentError, SystemdError, DockerError, WinsvcError, WinError) as e:
        # 切 runtime 要查/停旧载体（unit_state/stop）：载体故障打印诊断而非 traceback
        return _cli_agent_error(e)
    if getattr(args, "json", False):
        print(json.dumps(r, ensure_ascii=False, indent=2))
        return 0
    print(f"  patched: {r['id']}")
    if r.get("access_token_issued"):
        print(f"  专属 token（仅显示一次）: {r['access_token_issued']}")
    if "brains" in changes:
        eff = f"（{r['brains_effective']}）" if r.get("brains_effective") else ""
        print(f"  brains : {' → '.join(r.get('brains', []))}{eff}")
    return 0


def cmd_upgrade(args) -> int:
    """升级 agent 内核副本（自改检查 → 停 → 换副本 → 起）。"""
    from . import agentops
    from .dockerctl import DockerError
    from .systemdctl import SystemdError
    from .winsvcctl import WinsvcError
    from .winctl import WinError
    try:
        r = agentops.upgrade_kernel(args.agent_id, version=args.version or "",
                                    force=bool(args.force))
    except (agentops.AgentError, SystemdError, DockerError, WinsvcError, WinError) as e:
        return _cli_agent_error(e)
    if not r.get("upgraded"):
        print(f"  未升级：{r['id']}（{r.get('from')} → {r.get('to')}）")
        print(f"  {r.get('note', '')}")
        for ln in r.get("diff") or []:
            print(f"    {ln}")
        return 1
    tag = f"，已重启" if r.get("restarted") else "（原为停止态，未拉起）"
    print(f"  upgraded: {r['id']}  {r.get('from') or '？'} → {r.get('to')}{tag}")
    return 0


def cmd_mail(args) -> int:
    from . import agentops
    try:
        r = agentops.mail(args.agent_id, args.text)
    except agentops.AgentError as e:
        return _cli_agent_error(e)
    print(f"  已投信 {r['id']}（{r['at']}）")
    return 0


def cmd_mailbox(args) -> int:
    from . import agentops
    try:
        r = agentops.mailbox(args.agent_id, limit=args.limit, box=args.box)
    except agentops.AgentError as e:
        return _cli_agent_error(e)
    msgs = r["messages"]
    if getattr(args, "json", False):
        print(json.dumps(r, ensure_ascii=False, indent=2))
        return 0
    if not msgs:
        print("(邮箱为空)")
        return 0
    for m in msgs:
        print(f"[{m.get('at', '?')}] {m.get('sender')}: {m.get('text')}")
    return 0


def cmd_sessions(args) -> int:
    """会话索引：读事实账 session_end 行尾部 N 条（agent 停机也能看）。
    带 session_id 位置参数 = 单口呼吸完整总结（读存档 result 段）。
    JSON 输出固定（remote 透传解析用）。"""
    from . import agentops
    try:
        if getattr(args, "session_id", None):
            r = agentops.session_detail(args.agent_id, args.session_id)
        else:
            r = agentops.sessions(args.agent_id, limit=args.limit)
    except agentops.AgentError as e:
        return _cli_agent_error(e)
    print(json.dumps(r, ensure_ascii=False, indent=2))
    return 0


def cmd_events(args) -> int:
    """事件流一次性快照（与 serve 的观察通道同一条 agentops.observe 实现——
    CLI-only 机器也能看）。固定 JSON 输出（remote 透传解析用）。"""
    from . import agentops
    try:
        rows = agentops.observe(args.agent_id, "events", args.limit)
    except agentops.AgentError as e:
        return _cli_agent_error(e)
    print(json.dumps({"id": args.agent_id, "events": rows}, ensure_ascii=False, indent=2))
    return 0


def cmd_boot(args) -> int:
    """读磁盘 workspace/BOOT.md 自述全文（agent 停机也能看）。固定 JSON 输出。"""
    from . import agentops
    try:
        r = agentops.boot(args.agent_id)
    except agentops.AgentError as e:
        return _cli_agent_error(e)
    print(json.dumps(r, ensure_ascii=False, indent=2))
    return 0


# ── fs 文件通道（upload/ 可写 · workspace/ 只读；实现与校验在 files.py，
#    serve 的 /api/agents/{id}/fs* 与本 CLI 同一份——远端零管理机经 ssh
#    执行这里，校验发生在远端本机）────────────────────────────────────


def _fs_call(fn, *argv, **kw):
    """fs-* 共用外壳：AgentError → 可读 stderr + rc2，成功固定 JSON。"""
    from . import agentops
    try:
        r = fn(*argv, **kw)
    except agentops.AgentError as e:
        return _cli_agent_error(e)
    print(json.dumps(r, ensure_ascii=False))
    return 0


def cmd_fs_list(args) -> int:
    from . import files
    return _fs_call(files.list_dir, args.agent_id, args.path)


def cmd_fs_read(args) -> int:
    from . import files
    return _fs_call(files.read_text, args.agent_id, args.path)


def cmd_fs_cat(args) -> int:
    """raw 字节流到 stdout（二进制安全——控制端用 stdout=文件句柄接收）。"""
    import shutil as _sh
    from . import agentops, files
    try:
        info = files.open_raw(args.agent_id, args.path)
        with info["path"].open("rb") as f:
            _sh.copyfileobj(f, sys.stdout.buffer)
        sys.stdout.buffer.flush()
    except agentops.AgentError as e:
        return _cli_agent_error(e)
    return 0


def cmd_fs_zip(args) -> int:
    """目录 zip 字节流到 stdout（临时目录用毕即删）。"""
    import shutil as _sh
    from . import agentops, files
    try:
        arc, tmpdir = files.zip_dir(args.agent_id, args.path)
        try:
            with arc.open("rb") as f:
                _sh.copyfileobj(f, sys.stdout.buffer)
            sys.stdout.buffer.flush()
        finally:
            _sh.rmtree(tmpdir, ignore_errors=True)
    except agentops.AgentError as e:
        return _cli_agent_error(e)
    return 0


def cmd_fs_put(args) -> int:
    """stdin（二进制安全）→ 上传到 upload/ 下指定路径（含文件名）。"""
    from . import files
    data = sys.stdin.buffer.read()
    return _fs_call(files.put_bytes, args.agent_id, args.path, data,
                    overwrite=args.overwrite)


def cmd_fs_mkdir(args) -> int:
    from . import files
    return _fs_call(files.mkdir, args.agent_id, args.path)


def cmd_fs_write(args) -> int:
    """stdin（utf-8 文本）→ 新建/保存 upload/ 下的文本文件。"""
    from . import files
    try:
        text = sys.stdin.buffer.read().decode("utf-8")
    except UnicodeDecodeError as e:
        print(f"error: stdin 不是合法 utf-8：{e}", file=sys.stderr)
        return 2
    return _fs_call(files.write_text, args.agent_id, args.path, text)


def cmd_fs_move(args) -> int:
    from . import files
    return _fs_call(files.move, args.agent_id, args.from_path, args.to)


def cmd_fs_delete(args) -> int:
    from . import files
    return _fs_call(files.delete, args.agent_id, args.path)


# ── remote（控制端 fan-out：远端 xusi 批量管理，纯 ssh/scp）─────────────


def _remote_one(h: dict, fn) -> int:
    from . import remote
    try:
        cp = fn(h)
    except remote.RemoteError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    if cp.stdout:
        print(cp.stdout, end="" if cp.stdout.endswith("\n") else "\n")
    if cp.returncode != 0:
        if cp.stderr:
            print(cp.stderr, file=sys.stderr, end="")
        return 2
    return 0


def _remote_status(hosts: list[dict], json_out: bool) -> int:
    from . import remote
    results = remote.fan_out(remote.remote_status, hosts)
    rc = 0
    if json_out:
        merged: list[dict] = []
        for res in results:
            if "error" in res:
                merged.append({"host": res["host"], "error": res["error"]})
                rc = 2
            else:
                merged += [{"host": res["host"], **row} for row in res.get("rows", [])]
        print(json.dumps(merged, ensure_ascii=False, indent=2))
        return rc
    w = max((len(h.get("name", "")) for h in hosts), default=10) + 2
    for res in results:
        if "error" in res:
            print(f"  {res['host']:<{w}} ERROR {res['error']}")
            rc = 2
            continue
        rows = res.get("rows", [])
        if not rows:
            print(f"  {res['host']:<{w}} (没有 agent)")
            continue
        for r in rows:
            proc = r.get("process", {})
            rt = {"docker": "容器", "bare": "直跑", "winsvc": "WSL→Win", "win": "Win原生"}.get(r.get("runtime"), "系统")
            # v2.10.x 起 port 字段已废——不再读（2026-12-06 主人令：新内核 port 不需要了）
            print(f"  {res['host']:<{w}} {r['id']:22} "
                  f"{rt}:{proc.get('active', '?'):9} 期望:{r['desired_state']:8} {r['name']}")
    return rc


def _remote_doctor(hosts: list[dict]) -> int:
    from . import remote

    def one(h: dict) -> dict:
        cp = remote.xusi_cmd(h, ["doctor", "--mode", "cli"], timeout=120)
        return {"host": h.get("name", ""), "rc": cp.returncode,
                "out": (cp.stdout or "") + (cp.stderr or "")}

    rc = 0
    for res in remote.fan_out(one, hosts):
        print(f"== {res['host']} ==")
        for line in res["out"].splitlines():
            print(f"  {line}")
        if res["rc"] != 0:
            rc = 2
    return rc


def _remote_install(h: dict) -> int:
    from . import remote
    try:
        for line in remote.install_host(h):
            print(f"  {line}")
    except remote.RemoteError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    print(f"  完成：{h['name']} 已接入——无常驻管理面、零端口；开机一次性 reconcile 已配置"
          f"（无 systemd 的宿主除外），{h.get('dir', '~/work/xusi')} 自洽目录")
    return 0


def _remote_adopt(h: dict) -> int:
    from . import remote
    try:
        for line in remote.adopt_host(h):
            print(f"  {line}")
    except remote.RemoteError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    print(f"  完成：{h['name']} 已收编——serve 已停（单头原则），既有 agent 已接管")
    return 0


def _remote_upgrade(h: dict) -> int:
    from . import remote
    try:
        remote.upgrade_host(h)
    except remote.RemoteError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    print(f"  已升级：{h['name']}（git checkout 走 pull / 零管理机走推 tar）")
    return 0


def _remote_brains(h: dict) -> int:
    from . import remote
    try:
        remote.push_brains(h)
    except remote.RemoteError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    print(f"  已推送密钥池：{h['name']}（{h.get('dir', '~/work/xusi')}/etc/brains.toml，600）")
    return 0


class _UsageError(Exception):
    pass


_REMOTE_HELP = """\
usage: xusi remote <cmd> [--on NAME] [参数...]

远端 xusi 批量管理（控制端 fan-out，纯 ssh/scp；清单 etc/hosts.toml）：
  status    [--on NAME] [--json]        全队 agent 一览
  doctor    [--on NAME]                 全队环境自检（CLI 模式）
  reconcile --on NAME                   在指定机器按注册表期望态执行一次拉齐
  check-brains --on NAME                全队密钥池连通性体检（/models + 最小 responses）
  brains    --on NAME                   推送控制端密钥池到远端（轮换 key / 池变更后）
  create    --on NAME <本地 create 参数>  在指定机器创建 agent（@file/--spec 自动上传）
  patch     --on NAME <agent-id> [--brains a,b] [--name X] [--note Y]
            [--runtime systemd|docker|bare|winsvc]
            改参（brains 切换 / 簿记 / 运行时，同本地 patch）
  start|stop|pause|resume|restart|delete --on NAME <agent-id>
  mail      --on NAME <agent-id> <text>  投信（与 agent 的唯一写通道）
  mailbox   --on NAME <agent-id> [--limit N] [--box outbox|inbox]
  install   --on NAME                   新机接入：python3.12 + linger + 推代码 + 播种 brains
  adopt     --on NAME                   收编存量部署：升级 → 停 serve → 接管既有 agent
  upgrade   --on NAME                   重推代码 tar / git pull（管理面升级 / 内核版本发布）
  upgrade-agent --on NAME <agent-id> [--version X] [--force]
                                        升级远端 agent 内核副本（自改检查→停→换→起）
"""


def _remote_main(argv: list[str]) -> int:
    """remote 子命令手工分发——argparse 的 REMAINDER 与嵌套 subparsers 是死结
    （透传的 --name 等选项会被顶回父解析器报 unrecognized），所以这里不用
    argparse：固定形状 `xusi remote <cmd> [--on NAME] [flag] [rest...]`，
    flag 从 rest 里手工提取，其余原样透传远端。"""
    from types import SimpleNamespace
    if not argv or argv[0] in ("-h", "--help"):
        print(_REMOTE_HELP, end="")
        return 0 if argv else 2
    rcmd = argv[0]
    rest = list(argv[1:])

    def take(flag: str, default: str | None = None, required: bool = False) -> str | None:
        nonlocal rest
        if flag not in rest:
            if required:
                print(f"error: remote {rcmd} 需要 {flag}\n", file=sys.stderr)
                print(_REMOTE_HELP, file=sys.stderr, end="")
                raise _UsageError
            return default
        i = rest.index(flag)
        rest.pop(i)
        if i >= len(rest):
            print(f"error: {flag} 缺值\n", file=sys.stderr)
            print(_REMOTE_HELP, file=sys.stderr, end="")
            raise _UsageError
        return rest.pop(i)

    try:
        need_on = rcmd not in ("status", "doctor")
        host = take("--on", required=need_on)
        json_out = False
        if rcmd == "status" and "--json" in rest:
            rest.remove("--json")
            json_out = True
    except _UsageError:
        return 2

    return cmd_remote(SimpleNamespace(rfn=rcmd, host=host, rest=rest,
                                      json=json_out))


def cmd_remote(args) -> int:
    from . import remote
    if os.name == "nt":
        # 远端 fan-out = 系统 ssh + sshpass（POSIX 件）——全原生 Windows 暂不支持
        print("error: 远端 fan-out（remote）依赖 POSIX ssh/sshpass，"
              "Windows 原生环境暂不支持（请在 WSL/POSIX 管理面上用）", file=sys.stderr)
        return 2
    rfn = args.rfn
    try:
        if rfn in ("status", "doctor"):
            hosts = [remote.find_host(args.host)] if getattr(args, "host", None) \
                else remote.load_hosts()
        else:
            hosts = [remote.find_host(args.host)]
    except remote.RemoteError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    if rfn == "status":
        return _remote_status(hosts, json_out=bool(getattr(args, "json", False)))
    if rfn == "doctor":
        return _remote_doctor(hosts)
    if rfn == "install":
        return _remote_install(hosts[0])
    if rfn == "adopt":
        return _remote_adopt(hosts[0])
    if rfn == "upgrade":
        return _remote_upgrade(hosts[0])
    if rfn == "upgrade-agent":
        return _remote_one(hosts[0], lambda h: remote.xusi_cmd(h, ["upgrade"] + list(args.rest),
                                                               timeout=900))
    if rfn == "brains":
        return _remote_brains(hosts[0])
    if rfn == "create":
        return _remote_one(hosts[0], lambda h: remote.remote_create(h, list(args.rest),
                                                                    timeout=900))
    if rfn == "reconcile":
        # 每员最多 60s 串行就绪窗；不能用通用 300s 截断多员恢复。
        return _remote_one(hosts[0], lambda h: remote.remote_agent_op(h, rfn, list(args.rest),
                                                                     timeout=1900))
    return _remote_one(hosts[0], lambda h: remote.remote_agent_op(h, rfn, list(args.rest)))


def main() -> int:
    if os.name == "nt":
        # Windows 控制台缺省 GBK——管理面输出是 UTF-8 中文/符号，统一
        # reconfigure（坏字符替换，不让打印炸整个命令）
        for stream in (sys.stdout, sys.stderr):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass
    # remote 走手工分发（REMAINDER 透传与 argparse 不兼容）；先于 parse_args 拦截
    if len(sys.argv) > 1 and sys.argv[1] == "remote":
        return _remote_main(sys.argv[2:])
    p = argparse.ArgumentParser(prog="xusi", description="墟司 —— xuseek 智能体管理面")
    p.add_argument("--version", action="version", version=f"xusi {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("serve", help="前台运行管理面（常驻请用 install）")
    s.add_argument("--host", default=None)
    s.add_argument("--port", type=int, default=None)
    s.add_argument("--log-level", default="info")
    s.set_defaults(fn=cmd_serve)

    sub.add_parser("install", help="安装 systemd 用户服务并启动").set_defaults(fn=cmd_install)
    sub.add_parser("install-reconcile",
                   help="远端 CLI-only：启用开机一次性 reconcile（本次不启动）"
                   ).set_defaults(fn=cmd_install_reconcile)
    sub.add_parser("uninstall", help="停止并移除管理面服务").set_defaults(fn=cmd_uninstall)

    st_ = sub.add_parser("status", help="agent 一览")
    st_.add_argument("--json", action="store_true", help="JSON 输出（remote 汇总用）")
    st_.set_defaults(fn=cmd_status)
    sub.add_parser("reconcile", help="按注册表期望态执行一次拉齐（JSON 报告）"
                   ).set_defaults(fn=cmd_reconcile)

    d_ = sub.add_parser("doctor", help="环境自检")
    d_.add_argument("--mode", choices=("serve", "cli"), default="serve",
                    help="cli：跳过管理面 token 检查（远端零管理机器）")
    d_.set_defaults(fn=cmd_doctor)

    cb_ = sub.add_parser("check-brains", help="实测密钥池各大脑连通性（/models + 最小 responses）")
    cb_.set_defaults(fn=cmd_check_brains)

    c_ = sub.add_parser("create", help="创建并启动 agent（进程内直调 agentops）")
    c_.add_argument("--json", action="store_true", help="输出注册记录 JSON（remote 解析用）")
    c_.add_argument("--spec", default=None,
                    help="整体 JSON 文件（与 POST /api/agents 的 body 同构）")
    c_.add_argument("--name", default="")
    c_.add_argument("--mission", default="", help="mission 文本；@file 读文件")
    c_.add_argument("--brains", default="", help="逗号分隔，首个为默认大脑")
    c_.add_argument("--brains-group", default="",
                     help="按档位整组选脑：free(免费) / pro(pro 档) / flash(flash 档) / agg(聚合)；"
                          "与 --brains 二选一。整组选时池序仍由 xusi 按成本类排")
    c_.add_argument("--runtime", default="", help="systemd / docker / bare / winsvc / win（缺省取配置默认——Windows 上缺省 win）")
    c_.add_argument("--budgets", default=None, help="JSON 字符串")
    c_.add_argument("--note", default=None)
    c_.add_argument("--source-version", default=None)
    c_.add_argument("--roots", action="append", default=None,
                    help="'ADDRESS TOKEN' 成对，可重复；不给 = 缺省根（etc/xusi.toml "
                         "[[default_roots]]，引路星）；'-' = 不接根")
    c_.add_argument("--extra-config", default=None, help="自由 TOML；@file 读文件")
    c_.add_argument("--timezone", default="",
                    help="IANA 时区名（如 Asia/Shanghai）；缺省 = xusi 宿主系统时区")
    c_.add_argument("--id", dest="id", default="",
                    help="显式指定 agent id（agent-<4-hex> 或裸 4-hex，小写）——"
                         "重建保号场景用；缺省摇号；撞号即拒")
    c_.set_defaults(fn=cmd_create)


    for op in ("start", "stop", "pause", "resume", "restart"):
        op_ = sub.add_parser(op, help=f"{op} agent")
        op_.add_argument("agent_id")
        op_.set_defaults(fn=cmd_agent_op, op=op)

    up_ = sub.add_parser("upgrade", help="升级 agent 内核副本（自改检查→停→换→起）")
    up_.add_argument("agent_id")
    up_.add_argument("--version", default="", help="目标版本（缺省=仓库最新）")
    up_.add_argument("--force", action="store_true",
                     help="副本与仓库同版本包有差异（本地自改）时仍升级（自改丢失）")
    up_.set_defaults(fn=cmd_upgrade)

    dl_ = sub.add_parser("delete", help="删除 agent（须先停止；home 进 .trash）")
    dl_.add_argument("agent_id")
    dl_.set_defaults(fn=cmd_delete)

    pt_ = sub.add_parser("patch", help="改参 agent（brains/name/note/runtime/timezone/access-token）")
    pt_.add_argument("agent_id")
    pt_.add_argument("--json", action="store_true", help="输出 JSON（remote 解析用）")
    pt_.add_argument("--name", default=None)
    pt_.add_argument("--note", default=None)
    pt_.add_argument("--brains-group", default=None,
                     help="按档位整组选脑：free / pro / flash / agg；与 --brains 二选一")
    pt_.add_argument("--brains", default=None,
                     help="逗号分隔（池条目名 = provider/model；段名已作废，响亮拒绝）。"
                          "顺序由 xusi 按成本类自动排（聚合→自托管→月卡→付费）："
                          "第一条 = 主脑，其余 = 换腿次序——换腿先烧付费腿就等于绕过成本次序")
    pt_.add_argument("--runtime", default=None,
                     choices=("systemd", "docker", "bare", "winsvc", "win"))
    pt_.add_argument("--timezone", default=None,
                     help="IANA 时区名（如 Asia/Shanghai）——改展示时区，下次呼吸生效")
    pt_.add_argument("--access-token", default=None, choices=("regen", "clear"),
                    help="专属 token：regen=签发/重置（打印一次），clear=吊销")
    pt_.set_defaults(fn=cmd_patch)

    ml_ = sub.add_parser("mail", help="给 agent 投信（与 agent 的唯一写通道）")
    ml_.add_argument("agent_id")
    ml_.add_argument("text")
    ml_.set_defaults(fn=cmd_mail)

    mb_ = sub.add_parser("mailbox", help="读 agent 邮箱")
    mb_.add_argument("agent_id")
    mb_.add_argument("--json", action="store_true", help="输出 messages JSON（remote 解析用）")
    mb_.add_argument("--limit", type=int, default=50)
    mb_.add_argument("--box", choices=("outbox", "inbox"), default="outbox",
                     help="outbox=来信 / inbox=投信历史")
    mb_.set_defaults(fn=cmd_mailbox)

    ss_ = sub.add_parser("sessions", help="读 agent 会话索引（事实账 session_end 行；带 session_id = 单口完整总结）")
    ss_.add_argument("agent_id")
    ss_.add_argument("session_id", nargs="?", default="", help="可选：单口呼吸 id → 读存档 result 段")
    ss_.add_argument("--limit", type=int, default=30)
    ss_.set_defaults(fn=cmd_sessions)


    ev_ = sub.add_parser("events", help="事件流一次性快照（只读观察，内存环形缓冲）")
    ev_.add_argument("agent_id")
    ev_.add_argument("--limit", type=int, default=80)
    ev_.set_defaults(fn=cmd_events)

    bt_ = sub.add_parser("boot", help="读磁盘 workspace/BOOT.md 自述全文")
    bt_.add_argument("agent_id")
    bt_.set_defaults(fn=cmd_boot)

    # fs 文件通道（upload/ 可写 · workspace/ 只读；远端中转用，本机亦可直用）
    fsl_ = sub.add_parser("fs-list", help="列目录（实例开放区：upload/workspace）")
    fsl_.add_argument("agent_id")
    fsl_.add_argument("--path", default="", help="相对路径（空 = 根视图）")
    fsl_.set_defaults(fn=cmd_fs_list)

    fsr_ = sub.add_parser("fs-read", help="读文件文本预览（JSON：截断/二进制探测）")
    fsr_.add_argument("agent_id")
    fsr_.add_argument("--path", required=True)
    fsr_.set_defaults(fn=cmd_fs_read)

    fsc_ = sub.add_parser("fs-cat", help="读文件 raw 字节到 stdout（二进制安全）")
    fsc_.add_argument("agent_id")
    fsc_.add_argument("--path", required=True)
    fsc_.set_defaults(fn=cmd_fs_cat)

    fsz_ = sub.add_parser("fs-zip", help="目录打 zip 字节到 stdout")
    fsz_.add_argument("agent_id")
    fsz_.add_argument("--path", required=True)
    fsz_.set_defaults(fn=cmd_fs_zip)

    fsp_ = sub.add_parser("fs-put", help="stdin 内容上传到 upload/ 下（二进制安全）")
    fsp_.add_argument("agent_id")
    fsp_.add_argument("--path", required=True, help="目标完整相对路径（upload/…/文件名）")
    fsp_.add_argument("--overwrite", action="store_true")
    fsp_.set_defaults(fn=cmd_fs_put)

    fsmk_ = sub.add_parser("fs-mkdir", help="新建目录（只收 upload/ 路径）")
    fsmk_.add_argument("agent_id")
    fsmk_.add_argument("--path", required=True)
    fsmk_.set_defaults(fn=cmd_fs_mkdir)

    fsmw_ = sub.add_parser("fs-write", help="stdin utf-8 文本 → 新建/保存 upload/ 文件")
    fsmw_.add_argument("agent_id")
    fsmw_.add_argument("--path", required=True)
    fsmw_.set_defaults(fn=cmd_fs_write)

    fsmv_ = sub.add_parser("fs-move", help="重命名/移动（只在 upload/ 内）")
    fsmv_.add_argument("agent_id")
    fsmv_.add_argument("--from", dest="from_path", required=True)
    fsmv_.add_argument("--to", dest="to", required=True)
    fsmv_.set_defaults(fn=cmd_fs_move)

    fsd_ = sub.add_parser("fs-delete", help="软删（挪 etc/.trash/fs/，误删可捞回）")
    fsd_.add_argument("agent_id")
    fsd_.add_argument("--path", required=True)
    fsd_.set_defaults(fn=cmd_fs_delete)

    # remote 只在此登记 help 条目；实际解析在 main() 入口拦截 → _remote_main
    # 手工分发（argparse 的 REMAINDER 与嵌套 subparsers 是死结，见 _remote_main）
    sub.add_parser("remote", help="多机 fan-out（控制端：远端 xusi 批量管理，纯 ssh/scp）") \
       .set_defaults(fn=lambda _args: 2)

    init_ = sub.add_parser("init", help="生成 / 轮换 [admin].secret（管理面 admin token）")
    init_.add_argument("--secret", dest="secret", default=None,
                       help="指定 secret；缺省 = 本机生成新的")
    init_.add_argument("--rotate", action="store_true",
                       help="已有 secret 时强制轮换（重新生成）")
    init_.set_defaults(fn=cmd_init)

    args = p.parse_args()
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
