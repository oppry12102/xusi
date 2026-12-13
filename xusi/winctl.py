"""win 运行时操控：Windows 原生进程载体（不经 WSL、不经 systemd、不经容器）。

接口基线：内核 ≥ versions.KERNEL_IFACE_FLOOR（接口正本 docs/kernel-os-interface.md，
v2.10.32 批次）——新接口内核身体零 web 栈：
- 正典入口 `python -m xuseek --home <实例根> serve`（cwd=源码根；无 --host/--port，
  端口故事归 peers.json 自条目的收信口）；无 xuseek.sh、无入口 shim；
- 启动验收 = facts.db 的 serve_ready 事实行（wait_health 走它，不走端口监听）；
- 优雅停 = data/stop.request 停机旗（不依赖控制台，§4.1b）→ 预算外杀树；
- 退出码契约 78 = 永久配置错误，supervisor 不空转重启。

进程载体 = 分离式 supervisor 循环（win_supervisor.py，CREATE_NO_WINDOW |
CREATE_NEW_PROCESS_GROUP 脱离管理面存活，内核退出 5s 自动重拉 ≈ Restart=always），
暂停/恢复/备份冻结窗 = 进程树挂起/恢复（psutil NtSuspend/NtResume）。

Runtime 协议与 systemdctl/dockerctl/barectl 形状对齐（spawn/unit_state/unit_brief/
unit_load_state/stop/restart/main_stopped/kill_signal/reset_failed/manager_running/
journal_tail）。per-unit 状态文件都在 `<home>/data/`（实例自洽，随 home 迁移）：
agent.pid（supervisor pid）/ agent.run.json（spawn 参数）/ agent.out（日志）/
agent.kpid（内核 pid）/ agent.suspended（冻结标记）/ agent.stop（停机旗）/
agent.exit.json（内核最近一次退出码）。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:                      # Windows 运行时的进程树原语；POSIX 上缺失不炸 import
    import psutil
except ImportError:       # spawn 时明确报错（见 _check_psutil）
    psutil = None

from .config import get_config
from .systemdctl import DEFAULT_UV_INDEX_URL

_RESTART_GAP_S = 5        # 与 supervisor 循环同源（进程退出 → 拉起间隔）

_PID_FILE = "agent.pid"
_RUN_FILE = "agent.run.json"
_LOG_FILE = "agent.out"
_KPID_FILE = "agent.kpid"
_SUSP_FILE = "agent.suspended"
_STOP_FILE = "agent.stop"
_EXIT_FILE = "agent.exit.json"

# Git Bash 常见落点（kernel run_shell 需要 POSIX shell；内核不退回 cmd.exe）
_BASH_CANDIDATES = (
    r"C:\Program Files\Git\bin\bash.exe",
    r"C:\Program Files (x86)\Git\bin\bash.exe",
    r"C:\Program Files\Git\usr\bin\bash.exe",
)


class WinError(RuntimeError):
    pass


def _check_psutil() -> None:
    if psutil is None:
        raise WinError("psutil 未安装——win 运行时用它做进程树挂起/恢复/强杀"
                       "（管理面 venv 里 `pip install psutil`）")


def ensure_ready() -> None:
    """win 载体前置校验（patch 切换运行时/doctor 用）：psutil、解释器、
    POSIX shell 三件齐才许切/建——失败给可行动提示，零副作用。"""
    _check_psutil()
    resolve_python()
    shell = resolve_shell()
    if not shell:
        raise WinError("没找到 POSIX shell（Git Bash）——agent run_shell 不可用；"
                       "安装 Git for Windows，或在 etc/xusi.toml [manager] 配 "
                       "win_shell 指向 bash.exe")


def _paths(unit: str) -> dict[str, Path]:
    """unit（xusi-a-<agent_id>）→ 状态文件表。home = instances/<id>/。"""
    agent_id = unit[7:] if unit.startswith("xusi-a-") else unit
    data = get_config().instance_home(agent_id) / "data"
    return {name: data / fname for name, fname in (
        ("pid", _PID_FILE), ("run", _RUN_FILE), ("log", _LOG_FILE),
        ("kpid", _KPID_FILE), ("susp", _SUSP_FILE), ("stop", _STOP_FILE),
        ("exit", _EXIT_FILE))}


def _read_pid(unit: str) -> int | None:
    try:
        pid = int(_paths(unit)["pid"].read_text().strip())
    except Exception:
        return None
    return pid or None


def _proc_is(pid: int, needle: str) -> bool:
    """进程存活且 cmdline 含 needle（防 pid 复用误判——win_supervisor / xuseek）。"""
    if psutil is None:
        return False
    try:
        p = psutil.Process(pid)
        return needle in " ".join(p.cmdline()).lower()
    except psutil.Error:
        return False
    except Exception:
        return False


def _sup_alive(pid: int | None) -> bool:
    return bool(pid) and _proc_is(pid, "win_supervisor")


def _kernel_pid(unit: str) -> int | None:
    try:
        return int(_paths(unit)["kpid"].read_text().strip()) or None
    except Exception:
        return None


def _kernel_alive(unit: str) -> bool:
    pid = _kernel_pid(unit)
    return bool(pid) and _proc_is(pid, "-m xuseek")


# ── 环境解析 ─────────────────────────────────────────────────────────

def resolve_shell() -> str:
    """XUSEEK_SHELL 落点：配置 win_shell 优先，否则探测 Git Bash 常见路径。
    空串 = 没找到（serve 能起，run_shell 会报 shell 启动失败——doctor 提醒装）。"""
    cfg = get_config()
    s = (cfg.win_shell or "").strip()
    if s and Path(s).is_file():
        return str(Path(s).resolve())
    if s:
        raise WinError(f"配置的 win_shell 不存在：{s}")
    for c in _BASH_CANDIDATES:
        if Path(c).is_file():
            return c
    # PATH 里碰运气（scoop/自定义安装）——但排除 Windows 目录：
    # C:\Windows\System32\bash.exe 是 WSL 启动器，选它 = run_shell 静默
    # 跑进 WSL 环境（本机 WSL 已卸载，该文件仍可能随可选功能残留）
    w = shutil.which("bash")
    if w and "\\windows\\" not in w.lower():
        return w
    return ""


def resolve_python() -> str:
    """内核解释器：配置 win_python 优先，缺省 = 管理面自己的 venv python
    （内核零第三方依赖，只要求 ≥3.11 + tzdata——与同一 venv 兼容）。"""
    cfg = get_config()
    p = (cfg.win_python or "").strip()
    if p:
        if not Path(p).is_file():
            raise WinError(f"配置的 win_python 不存在：{p}")
        return p
    return sys.executable


# ── spawn / 生命周期 ─────────────────────────────────────────────────

def spawn_agent(unit: str, source_dir: str, home: str, *,
                version: str = "") -> None:
    """分离拉起 supervisor 循环（内核由 supervisor 拉起并看护）。

    version：随 _spawn_unit 传入（镜像 tag 语义对齐）；创建地板
    （versions.CREATE_FLOOR）已在 create 闸住——能走到这里的内核都是
    新接口（serve 无 --host/--port、serve_ready 事实验收、stop.request 停机）。
    与 winsvcctl（WSL 管理面经 WMI 跨界托管 Windows agent）互补：win 形态
    是管理面本身原生跑在 Windows——不经 WSL、不经 /mnt/d。
    """
    if os.name != "nt":
        raise WinError("win 运行时只在 Windows 原生环境可用（POSIX 请用 systemd/bare/docker）")
    ensure_ready()
    if unit_state(unit) == "active":
        raise WinError(f"单元 {unit} 已在运行")
    kpid = _kernel_pid(unit)
    if kpid and _kernel_alive(unit):
        # 上一具 supervisor 崩溃留下的孤儿内核：还持着 serve.lock（同 home
        # 单写者互斥），不收尸的话新内核会撞锁重启循环——先杀树再拉
        _kill_tree(kpid)
        time.sleep(1)
    shell = resolve_shell()          # 找不到也放行——serve 可起，run_shell 报错
    py = resolve_python()
    pf = _paths(unit)
    data = pf["pid"].parent
    data.mkdir(parents=True, exist_ok=True)
    # 残留清理：stop 旗/冻结标记是上一具身体的（内核自身也会开机清 stop.request）
    for k in ("stop", "susp", "exit"):
        try:
            pf[k].unlink(missing_ok=True)
        except OSError:
            pass
    pf["run"].write_text(json.dumps(
        {"source_dir": source_dir, "home": home,
         "version": str(version or ""), "python": py, "shell": shell,
         "stall_s": get_config().win_stall_s,
         "uv_index_url": os.environ.get("XUSI_UV_INDEX_URL", DEFAULT_UV_INDEX_URL)},
        ensure_ascii=False), encoding="utf-8")
    sup = Path(__file__).resolve().parent / "win_supervisor.py"
    logf = pf["log"].open("a", encoding="utf-8")
    try:
        proc = subprocess.Popen(
            [sys.executable, str(sup), str(pf["run"])],
            cwd=str(get_config().root), stdout=logf, stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP,
            close_fds=True)
    finally:
        logf.close()
    pf["pid"].write_text(str(proc.pid), encoding="utf-8")


def unit_state(unit: str) -> str:
    """active / inactive / not-found（supervisor pidfile + psutil 身份核验）。"""
    pid = _read_pid(unit)
    if pid is None:
        return "not-found"
    return "active" if _sup_alive(pid) else "inactive"


def unit_brief(unit: str) -> dict[str, Any]:
    """单元摘要（字段形状对齐 systemdctl：active/sub/main_pid/auto_restarts/
    last_exit_status/active_since）。main_pid = 内核 pid（冻结/树操作的对象）；
    last_exit_status = 内核最近一次退出码（agent.exit.json）。"""
    try:
        pid = _read_pid(unit)
        state = unit_state(unit)
        active_since = None
        pf = _paths(unit)
        if pf["pid"].exists():
            active_since = datetime.fromtimestamp(
                pf["pid"].stat().st_mtime, tz=timezone.utc).isoformat()
        try:
            exit_info = json.loads(pf["exit"].read_text(encoding="utf-8"))
            last_exit = exit_info.get("code")
        except Exception:
            last_exit = None
        return {"active": state, "sub": "", "main_pid": _kernel_pid(unit),
                "auto_restarts": 0, "last_exit_status": last_exit,
                "active_since": active_since}
    except Exception as e:
        return {"active": "not-found", "sub": "", "main_pid": None,
                "auto_restarts": 0, "last_exit_status": None,
                "active_since": None, "error": str(e)}


def unit_load_state(unit: str) -> str:
    return "loaded" if _paths(unit)["pid"].exists() else "not-found"


def stop(unit: str) -> None:
    """优雅停：停机旗双落（agent.stop 给 supervisor、data/stop.request 给内核）
    → 预算内等 supervisor 退 → 超预算强杀树与 supervisor → 清状态文件。
    supervisor 已死而内核还在（孤儿内核——supervisor 崩溃残留）→ 直接杀树。
    已消失（not-found）视为成功——stop 语义本就幂等。"""
    pf = _paths(unit)
    pid = _read_pid(unit)
    if pid is None:
        _cleanup(unit)
        return
    try:
        pf["stop"].write_text("", encoding="utf-8")
    except OSError as e:
        raise WinError(f"停机旗写不进（{pf['stop']}）：{e}") from e
    kpid = _kernel_pid(unit)
    if kpid and _kernel_alive(unit):
        try:
            (pf["kpid"].parent / "stop.request").write_text("", encoding="utf-8")
        except OSError:
            pass          # supervisor 会代落；两条通道互为兜底
    deadline = time.monotonic() + _RESTART_GAP_S + 25 + 10   # 预算 25s + 重拉间隔 + 余量
    while time.monotonic() < deadline:
        if not _sup_alive(pid):
            break
        time.sleep(0.5)
    if _sup_alive(pid):
        # supervisor 卡死（罕见）：强杀内核树与 supervisor
        if kpid:
            _kill_tree(kpid)
        try:
            psutil.Process(pid).kill()
        except Exception:
            pass
        time.sleep(1)
    elif kpid and _kernel_alive(unit):
        # 孤儿内核（supervisor 已死，无人重拉也无人停它）：直接杀树收尾
        _kill_tree(kpid)
        time.sleep(1)
    _cleanup(unit)


def restart(unit: str) -> None:
    """stop + 按 spawn 参数重放（agent.run.json 缺失 → 报错走 stop → start）。"""
    pf = _paths(unit)
    if not pf["run"].exists():
        raise WinError("无 spawn 参数（agent.run.json 缺失）——请 stop 后手动 start")
    params = json.loads(pf["run"].read_text(encoding="utf-8"))
    stop(unit)
    spawn_agent(unit, params["source_dir"], params["home"],
                version=str(params.get("version") or ""))


def _cleanup(unit: str) -> None:
    pf = _paths(unit)
    for k in ("pid", "kpid", "susp", "stop"):
        try:
            pf[k].unlink(missing_ok=True)
        except OSError:
            pass    # exit.json 保留——unit_brief 的 last_exit_status 口径


# ── 暂停/恢复（进程树挂起；SIGSTOP/SIGCONT 语义的 Windows 对译） ─────

def _tree(pid: int) -> list:
    try:
        p = psutil.Process(pid)
    except psutil.Error:
        return []
    return [p] + p.children(recursive=True)


def _kill_tree(pid: int) -> None:
    """杀整棵进程树（内核 + 它起的 run_shell 子进程；从叶子往上收）。"""
    procs = _tree(pid)
    for p in reversed(procs):
        try:
            p.kill()
        except psutil.Error:
            pass
    psutil.wait_procs(procs, timeout=10)


def main_stopped(unit: str) -> bool:
    """主进程是否冻结（暂停/备份冻结窗判据）。冻结标记 = agent.suspended——
    只在挂起成功后写入、恢复时删除，管理面崩溃后残留标记与真实冻结态一致
    （reconcile 的 sigcont-rescue 据此解救）。"""
    if not _paths(unit)["susp"].exists():
        return False
    kpid = _kernel_pid(unit)
    return bool(kpid) and _proc_is(kpid, "-m xuseek")


def kill_signal(unit: str, sig: str) -> None:
    """SIGSTOP → 进程树挂起 + 冻结标记；SIGCONT → 恢复 + 清标记。
    挂起从父到子（防父进程在窗口期再拉新子），恢复从子到父。"""
    _check_psutil()
    kpid = _kernel_pid(unit)
    if not kpid or not _proc_is(kpid, "-m xuseek"):
        raise WinError(f"单元 {unit} 内核进程不在（pid={kpid}）")
    if sig == "SIGSTOP":
        procs = _tree(kpid)
        for p in procs:
            try:
                p.suspend()
            except psutil.Error:
                pass
        try:
            _paths(unit)["susp"].write_text("", encoding="utf-8")
        except OSError as e:
            # 标记写失败 = 冻结态不可见——立刻恢复，避免出现「冻了但管理面
            # 不知道」（备份窗会按标记决定解冻，假冻会顶真冻）
            for p in reversed(procs):
                try:
                    p.resume()
                except psutil.Error:
                    pass
            raise WinError(f"冻结标记写不进（{e}）——已回滚挂起") from e
    elif sig == "SIGCONT":
        for p in reversed(_tree(kpid)):
            try:
                p.resume()
            except psutil.Error:
                pass
        try:
            _paths(unit)["susp"].unlink(missing_ok=True)
        except OSError:
            pass
    else:
        raise WinError(f"win 运行时不支持信号 {sig}（只认 SIGSTOP/SIGCONT；"
                       f"优雅停走 stop() 的停机旗通道）")


def reset_failed(unit: str) -> None:
    try:
        _paths(unit)["exit"].unlink(missing_ok=True)
    except OSError:
        pass


def manager_running() -> bool:
    return True   # win 无独立管理器——恒可用（对齐 bare）


def journal_tail(unit: str, n: int = 200) -> str:
    """日志尾部（从文件尾读 ≤256KB 再取行——agent.out 无轮转会长得很大，
    整文件读入 = 内存尖峰）。"""
    try:
        with _paths(unit)["log"].open("rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 262144))
            chunk = f.read().decode("utf-8", errors="replace")
    except Exception:
        return ""
    lines = chunk.splitlines()
    return "\n".join(lines[-n:])
