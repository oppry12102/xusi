"""Windows 原生（winsvc）Runtime：WSL 管理面经 WMI 托管 Windows 原生 agent。

不依赖任务计划程序——本机非提权上下文注册任务会被拒绝（Access denied），
而 WMI Win32_Process.Create 对当前用户可用（78b9 的原生启动即此路径）。

载体 = WMI 拉起的 powershell launcher（<home>/run-agent.ps1）：
  powershell -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File <launcher>
launcher 设 XUSEEK_HOME/XUSEEK_SHELL/PYTHONUTF8 等环境变量、起
python -m xuseek --home <home> serve、把 stdout/stderr 落到 home/logs、
写 data/winsvc.launcher.pid 与退出码 data/winsvc.exit。
状态以内核自己的事实账 `serve_ready` 行为准（进程活着 = active）；
launcher 活着但内核未落账 = 启动中（inactive，验收循环继续等）。

home/source 在 D:（WSL 视图 /mnt/d）；python/shell 由 [winsvc] 配置提供。
内核零依赖；Windows 侧只需 Python>=3.11 + tzdata + Git Bash。
"""
from __future__ import annotations

import base64
import json
import re
import subprocess
import time
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path, PureWindowsPath
from typing import Any

from . import factsdb
from .config import get_config


class WinsvcError(RuntimeError):
    pass


def _cfg():
    return get_config()


def _ps() -> str:
    return _cfg().winsvc_powershell


def _q(s: Any) -> str:
    return "'" + str(s).replace("'", "''") + "'"


def _run_ps(script: str, timeout: float = 30) -> str:
    """执行 PowerShell（WSL interop，绝对路径；输出强制 UTF-8）。

    优先经 pythonw（GUI 子系统）转发，并用 CREATE_NO_WINDOW 起 powershell，
    避免 WSL interop 为控制台程序弹出窗口；pythonw 不可用时回退直接调用。
    """
    full = "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; " + script
    pyw = _pythonw()
    if pyw:
        try:
            ps_win = _ps_win()
        except WinsvcError:
            ps_win = None
        if ps_win:
            b64 = base64.b64encode(full.encode("utf-8")).decode("ascii")
            cmd = [pyw, "-c", _PS_RUNNER, ps_win, b64, str(float(timeout))]
            try:
                p = subprocess.run(cmd, capture_output=True, text=True,
                                   encoding="utf-8", errors="replace",
                                   timeout=timeout + 15)
            except subprocess.TimeoutExpired as e:
                raise WinsvcError(
                    f"PowerShell 超时（{timeout}s）：{script[:120]}") from e
            except OSError:
                pyw = None            # pythonw 起不来：回退直接调用
            else:
                err = p.stderr or ""
                if "TimeoutExpired: Command" in err:
                    raise WinsvcError(
                        f"PowerShell 超时（{timeout}s）：{script[:120]}")
                if p.returncode != 0:
                    raise WinsvcError(
                        f"PowerShell 失败 rc={p.returncode}: "
                        f"{(p.stderr or p.stdout).strip()[:800]}")
                return p.stdout
    cmd = [
        _ps(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
        "-Command", full,
    ]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout)
    except FileNotFoundError as e:
        raise WinsvcError(
            f"PowerShell 不可达：{_ps()}（WSL interop 未启用或路径不对？）") from e
    except subprocess.TimeoutExpired as e:
        raise WinsvcError(f"PowerShell 超时（{timeout}s）：{script[:120]}") from e
    if p.returncode != 0:
        raise WinsvcError(
            f"PowerShell 失败 rc={p.returncode}: "
            f"{(p.stderr or p.stdout).strip()[:800]}")
    return p.stdout


def _win_path(p: str | Path) -> str:
    s = str(p)
    if re.match(r"^[A-Za-z]:[\\/]", s):
        return s
    for exe in ("/usr/bin/wslpath", "wslpath"):
        try:
            out = subprocess.run([exe, "-w", s], capture_output=True,
                                 text=True, timeout=10)
            if out.returncode == 0 and out.stdout.strip():
                return out.stdout.strip()
        except OSError:
            continue
    raise WinsvcError(f"无法转换 Windows 路径：{s}（需要 wslpath）")


def _wsl_path(p: str | Path) -> str:
    """Windows 路径 → WSL 路径（wslpath -u）。"""
    s = str(p)
    if s.startswith("/"):
        return s
    for exe in ("/usr/bin/wslpath", "wslpath"):
        try:
            out = subprocess.run([exe, "-u", s], capture_output=True,
                                 text=True, timeout=10)
            if out.returncode == 0 and out.stdout.strip():
                return out.stdout.strip()
        except OSError:
            continue
    raise WinsvcError(f"无法转换 WSL 路径：{s}（需要 wslpath）")


def _home_for_unit(unit: str) -> Path:
    aid = unit.removeprefix("xusi-a-")
    return _cfg().instance_home(aid, "winsvc")


def _fact_pid(home: Path) -> int | None:
    try:
        rows = factsdb.tail(home, "serve_ready", 1)
        if not rows:
            return None
        row = rows[-1]
        pid = row.get("pid")
        if pid is None and isinstance(row.get("body"), str):
            pid = (json.loads(row["body"]) or {}).get("pid")
        return int(pid) if pid else None
    except Exception:
        return None


def _fact_at_epoch(home: Path, type_: str) -> float:
    """账本某类型最后一行的时刻（epoch 秒）；没有就 0。"""
    try:
        rows = factsdb.tail(home, type_, 1)
        if not rows:
            return 0.0
        at = str(rows[-1].get("at") or "")
        if not at:
            return 0.0
        return datetime.fromisoformat(at.replace("Z", "+00:00")).timestamp()
    except Exception:
        return 0.0


def _ledger_kernel_pid(home: Path) -> int | None:
    """账本里的内核 pid——但要过**出生时间**这一关。

    Windows 会回收 pid：内核退出后，它的号可能被别的进程顶上去。账本里
    "pid 还活着"不等于"还是我们的内核"——曾因此让 start 静默不拉起
    （管理面以为内核活着，其实那具身体早走了）。
    判据：进程的出生时刻 ≤ serve_ready 那行的时刻（内核先出生、再落账）。
    """
    pid = _fact_pid(home)
    if not pid:
        return None
    try:
        alive, born = _pid_info_py(pid)
    except Exception:
        # 探不动就退回「活着就算活着」（旧行为）——不因探测失败误判成死
        return pid if _pid_alive(pid) else None
    if not alive:
        return None
    if born and born > 0:
        at = _fact_at_epoch(home, "serve_ready")
        if at and born > at + 5:      # 出生比落账还晚 → 是被回收后顶上的别的进程
            return None
    return pid


@lru_cache(maxsize=1)
def _pythonw() -> str | None:
    """Windows venv 的 pythonw.exe（GUI 子系统；interop 调用不会分配控制台窗口）。"""
    p = PureWindowsPath(_cfg().winsvc_python)
    if p.name.lower() != "python.exe":
        return None
    try:
        wsl = _wsl_path(str(p.with_name("pythonw.exe")))
    except WinsvcError:
        return None
    return wsl if Path(wsl).is_file() else None


@lru_cache(maxsize=1)
def _ps_win() -> str:
    """PowerShell 的 Windows 路径（pythonw 转发时需要）。"""
    return _win_path(_ps())


_PS_RUNNER = (
    "import base64,subprocess,sys; "
    "ps=sys.argv[1]; "
    "code=base64.b64decode(sys.argv[2]).decode('utf-8','replace'); "
    "p=subprocess.run([ps,'-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass','-Command',code],"
    "stdout=subprocess.PIPE,stderr=subprocess.PIPE,creationflags=0x08000000,"
    "timeout=float(sys.argv[3])); "
    "sys.stdout.buffer.write(p.stdout); sys.stdout.buffer.flush(); "
    "sys.stderr.buffer.write(p.stderr); sys.stderr.buffer.flush(); "
    "raise SystemExit(p.returncode)"
)


_PID_ALIVE_SCRIPT = (
    # 输出 "<活着 0|1> <出生时刻 epoch 秒>"。
    # **判活不能只看 OpenProcess 成功**：Windows 里「已退出但句柄未释放」的
    # 进程，OpenProcess(pid) 照样成功——曾因此把已死的内核判成活着，管理面
    # 于是跳过拉起（agent 再也起不来）。真判据 = GetExitCodeProcess 的退出码
    # 是 STILL_ACTIVE(259)。
    # 出生时刻用来分辨「pid 被系统回收后给了别的进程」。
    # ctypes 原型必须声明：HANDLE 是 64 位（默认 int 会截断 → 访问违例）。
    "import ctypes,sys\n"
    "k=ctypes.WinDLL('kernel32',use_last_error=True)\n"
    "k.OpenProcess.restype=ctypes.c_void_p\n"
    "k.OpenProcess.argtypes=[ctypes.c_uint32,ctypes.c_int,ctypes.c_uint32]\n"
    "k.GetExitCodeProcess.restype=ctypes.c_int\n"
    "k.GetExitCodeProcess.argtypes=[ctypes.c_void_p,ctypes.POINTER(ctypes.c_uint32)]\n"
    "k.GetProcessTimes.restype=ctypes.c_int\n"
    "k.GetProcessTimes.argtypes=[ctypes.c_void_p,ctypes.c_void_p,ctypes.c_void_p,"
    "ctypes.c_void_p,ctypes.c_void_p]\n"
    "k.CloseHandle.argtypes=[ctypes.c_void_p]\n"
    "F=ctypes.c_ulonglong\n"
    "h=k.OpenProcess(0x1400,0,int(sys.argv[1]))\n"
    "if h:\n"
    "    ec=ctypes.c_uint32(0)\n"
    "    okc=k.GetExitCodeProcess(h,ctypes.byref(ec))\n"
    "    alive=bool(okc) and ec.value==259\n"
    "    born=0.0\n"
    "    if alive:\n"
    "        ct,et,kt,ut=F(),F(),F(),F()\n"
    "        okt=k.GetProcessTimes(h,ctypes.byref(ct),ctypes.byref(et),ctypes.byref(kt),ctypes.byref(ut))\n"
    "        born=((ct.value-116444736000000000)/10000000.0) if okt else 0.0\n"
    "    print('%d %.3f'%(1 if alive else 0, born))\n"
    "    k.CloseHandle(h)\n"
    "else:\n"
    "    print('1 0.0' if ctypes.get_last_error()==5 else '0 0.0')\n"
)


def _pid_info_py(pid: int) -> tuple[bool, float]:
    """(活着吗, 出生时刻 epoch 秒)——无窗口探活（pythonw + OpenProcess）。"""
    pyw = _pythonw()
    if not pyw:
        raise WinsvcError("pythonw.exe 不可用")
    p = subprocess.run(
        [pyw, "-c", _PID_ALIVE_SCRIPT, str(int(pid))],
        capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=10)
    if p.returncode != 0:
        raise WinsvcError(f"pythonw rc={p.returncode}: {p.stderr.strip()[:200]}")
    parts = p.stdout.strip().split()
    alive = bool(parts) and parts[0] == "1"
    born = 0.0
    if len(parts) > 1:
        try:
            born = float(parts[1])
        except ValueError:
            born = 0.0
    return alive, born


def _pid_alive_py(pid: int) -> bool:
    return _pid_info_py(pid)[0]


def _pid_alive(pid: int) -> bool:
    """无窗口探活：优先 pythonw + OpenProcess；失败才回退 PowerShell。

    PowerShell 经 WSL interop 会分配控制台窗口，管理面 15s 轮询时频繁闪窗。
    """
    try:
        return _pid_alive_py(pid)
    except Exception:
        pass
    try:
        out = _run_ps(
            f"$p=Get-Process -Id {int(pid)} -ErrorAction SilentlyContinue; "
            "if($p){'1'}else{'0'}", timeout=10).strip()
        return out == "1"
    except Exception:
        return False


def _pid_born_at(pid: int) -> float:
    """进程出生时刻（epoch 秒）；问不到就 0（不知道）。"""
    try:
        return _pid_info_py(pid)[1]
    except Exception:
        return 0.0


def _launcher_pid(home: Path) -> int | None:
    try:
        return int((home / "data" / "winsvc.launcher.pid").read_text(
            encoding="utf-8", errors="replace").strip())
    except (OSError, ValueError):
        return None


def _launcher_alive(home: Path) -> bool:
    pid = _launcher_pid(home)
    return bool(pid and _pid_alive(pid))


def _launcher_pids(home: Path) -> list[int]:
    """全部 launcher powershell（含重复拉起的孤儿）——只认 `-File "<run-agent.ps1>"`。

    不能只按路径 Contains：查询自身的命令行里也含路径，会把自己当 launcher 杀。
    """
    try:
        win_launcher = _win_path(home / "run-agent.ps1")
    except WinsvcError:
        return []
    needle = f'-File "{win_launcher}"'
    script = (
        f"$n={_q(needle)}; "
        "Get-CimInstance Win32_Process -Filter \"Name='powershell.exe'\" | "
        "Where-Object { $_.ProcessId -ne $PID -and $_.CommandLine -and "
        "$_.CommandLine.Contains($n) } | "
        "Select-Object -ExpandProperty ProcessId"
    )
    try:
        out = _run_ps(script, timeout=20).strip()
        return [int(x) for x in out.split() if x.strip().isdigit()]
    except Exception:
        return []


def _exit_code(home: Path) -> int | None:
    try:
        return int((home / "data" / "winsvc.exit").read_text(
            encoding="utf-8", errors="replace").strip())
    except (OSError, ValueError):
        return None


def _auto_restarts(home: Path) -> int:
    try:
        lines = (home / "logs" / "launcher.log").read_text(
            encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return 0
    return sum(1 for line in lines if "restart in " in line)


def _find_kernel_pids(home: Path) -> list[int]:
    """按命令行找全部内核 python（--home <home> ... serve）——含 supervisor/body。"""
    try:
        win_home = _win_path(home)
    except WinsvcError:
        return []
    script = (
        f"$h={_q(win_home)}; "
        "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
        "Where-Object { $_.CommandLine -and $_.CommandLine.Contains($h) -and "
        "$_.CommandLine.Contains('xuseek') -and $_.CommandLine.Contains('serve') } | "
        "Select-Object -ExpandProperty ProcessId"
    )
    try:
        out = _run_ps(script, timeout=20).strip()
        return [int(x) for x in out.split() if x.strip().isdigit()]
    except Exception:
        return []


def _find_kernel_pid(home: Path) -> int | None:
    pids = _find_kernel_pids(home)
    return pids[0] if pids else None


def _kernel_pid(home: Path) -> int | None:
    """活着的内核进程 pid（账本 pid 过出生时间关；再按命令行兜底找）。"""
    pid = _ledger_kernel_pid(home)
    if pid:
        return pid
    pid = _find_kernel_pid(home)
    return pid if pid and _pid_alive(pid) else None


def _write_launcher(home: Path, source_dir: Path) -> Path:
    """生成每次启动自足的 launcher（不依赖内核 deploy/windows 脚本）。"""
    cfg = _cfg()
    win_home = _win_path(home)
    win_source = _win_path(source_dir)
    # 互斥体名在 f-string 外算：表达式里带反斜杠要 Python ≥3.12（PEP 701），
    # 3.11 宿主机（hdhz-nas）import 即炸——值提到外面，两版都能跑。
    _mutex_name = _q("Local\\xusi-winsvc-" + home.name)
    content = (
        "$ErrorActionPreference = 'Stop'\n"
        f"$instanceHome = {_q(win_home)}\n"
        f"$sourceRoot = {_q(win_source)}\n"
        f"$pyExe = {_q(cfg.winsvc_python)}\n"
        f"$shellExe = {_q(cfg.winsvc_shell)}\n"
        "$env:XUSEEK_HOME = $instanceHome\n"
        "$env:XUSEEK_SHELL = $shellExe\n"
        "$env:PYTHONUTF8 = '1'\n"
        "$env:PYTHONIOENCODING = 'utf-8'\n"
        "$venvScripts = Split-Path -Parent $pyExe\n"
        "$env:PATH = $venvScripts + ';' + $env:PATH\n"
        "$logDir = Join-Path $instanceHome 'logs'\n"
        "$dataDir = Join-Path $instanceHome 'data'\n"
        "New-Item -ItemType Directory -Force -Path $logDir,$dataDir | Out-Null\n"
        f"$mutex = New-Object System.Threading.Mutex($false, "
        f"{_mutex_name})\n"
        "$got = $false\n"
        "try { $got = $mutex.WaitOne(0) } catch { $got = $true }\n"
        "if (-not $got) { exit 0 }\n"
        "Set-Content -Path (Join-Path $dataDir 'winsvc.launcher.pid') "
        "-Value $PID -Encoding ASCII\n"
        "Set-Location $sourceRoot\n"
        "$arg = '-m xuseek --home \"' + $instanceHome + '\" serve'\n"
        "$stopFlag = Join-Path $dataDir 'winsvc.stop'\n"
        "$outLog = Join-Path $logDir 'stdout.log'\n"
        "$errLog = Join-Path $logDir 'stderr.log'\n"
        "$launcherLog = Join-Path $logDir 'launcher.log'\n"
        "$delay = 1\n"
        "try {\n"
        "  while ($true) {\n"
        "    if (Test-Path -LiteralPath $stopFlag) {\n"
        "      Remove-Item -LiteralPath $stopFlag -Force -ErrorAction SilentlyContinue\n"
        "      exit 0\n"
        "    }\n"
        "    if (Test-Path -LiteralPath $outLog) { Move-Item -LiteralPath $outLog "
        "-Destination ($outLog + '.prev') -Force -ErrorAction SilentlyContinue }\n"
        "    if (Test-Path -LiteralPath $errLog) { Move-Item -LiteralPath $errLog "
        "-Destination ($errLog + '.prev') -Force -ErrorAction SilentlyContinue }\n"
        "    $startedAt = Get-Date\n"
        "    $p = Start-Process -FilePath $pyExe -ArgumentList $arg "
        "-WorkingDirectory $sourceRoot -RedirectStandardOutput $outLog "
        "-RedirectStandardError $errLog -WindowStyle Hidden -PassThru\n"
        "    $p.WaitForExit()\n"
        "    $code = 0\n"
        "    if ($null -ne $p.ExitCode) { $code = [int]$p.ExitCode }\n"
        "    $ran = [int](((Get-Date) - $startedAt).TotalSeconds)\n"
        "    Set-Content -Path (Join-Path $dataDir 'winsvc.exit') -Value $code -Encoding ASCII\n"
        "    Add-Content -Path $launcherLog -Value "
        "\"$(Get-Date -Format o) kernel exit=$code ran=${ran}s\"\n"
        "    if (Test-Path -LiteralPath $stopFlag) {\n"
        "      Remove-Item -LiteralPath $stopFlag -Force -ErrorAction SilentlyContinue\n"
        "      exit 0\n"
        "    }\n"
        "    if ($code -eq 78) {\n"
        "      Add-Content -Path $launcherLog -Value "
        "\"$(Get-Date -Format o) config error 78; no restart\"\n"
        "      exit 0\n"
        "    }\n"
        "    if ($ran -gt 60) { $delay = 1 }\n"
        "    else { $delay = [Math]::Min($delay * 2, 60) }\n"
        "    Add-Content -Path $launcherLog -Value "
        "\"$(Get-Date -Format o) restart in ${delay}s\"\n"
        "    Start-Sleep -Seconds $delay\n"
        "  }\n"
        "} catch {\n"
        "  $_ | Out-String | Add-Content -Path $launcherLog\n"
        "  Set-Content -Path (Join-Path $dataDir 'winsvc.exit') -Value 1 -Encoding ASCII\n"
        "  exit 1\n"
        "}\n"
    )
    path = home / "run-agent.ps1"
    path.write_text(content, encoding="utf-8")
    return path


def unit_state(unit: str) -> str:
    home = _home_for_unit(unit)
    if not home.exists():
        return "not-found"
    # 便宜的判活：账本 pid + 出生时间把关（不查命令行——那要 WMI，会闪窗）
    if _ledger_kernel_pid(home):
        return "active"
    # 事实账还没落（启动中）或内核已死；launcher 活着只是「还没起完/正在重启」
    return "inactive"


def unit_brief(unit: str) -> dict[str, Any]:
    home = _home_for_unit(unit)
    st = unit_state(unit)
    pid = _fact_pid(home) if st == "active" else None
    lp = _launcher_pid(home)
    since = None
    try:
        since = datetime.fromtimestamp(
            (home / "data" / "winsvc.launcher.pid").stat().st_mtime,
            timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except OSError:
        pass
    return {
        "active": st,
        "sub": "kernel" if pid else ("launcher" if lp and _pid_alive(lp) else ""),
        "main_pid": pid or (lp if lp and _pid_alive(lp) else None),
        "auto_restarts": _auto_restarts(home),
        "last_exit_status": _exit_code(home),
        "active_since": since,
    }


def unit_load_state(unit: str) -> str:
    return "loaded" if _home_for_unit(unit).exists() else "not-found"


def spawn_agent(unit: str, source_dir: str, home: str, *, version: str = "") -> None:
    """WMI 拉起 launcher（已在跑则幂等返回）。"""
    home_p = Path(home)
    source_p = Path(source_dir)
    if not (home_p / "config.toml").is_file():
        raise WinsvcError(f"实例缺少 config.toml：{home_p}")
    if not (source_p / "xuseek" / "__init__.py").is_file():
        raise WinsvcError(f"源码副本缺少 xuseek/__init__.py：{source_p}")
    # start 是明确意图：清掉上一轮 stop 的抑制标志，允许 launcher 继续拉起
    try:
        (home_p / "data").mkdir(parents=True, exist_ok=True)
        (home_p / "data" / "winsvc.stop").unlink()
    except OSError:
        pass
    if _kernel_pid(home_p) or _launcher_alive(home_p):
        return
    launcher = _write_launcher(home_p, source_p)
    win_launcher = _win_path(launcher)
    win_source = _win_path(source_p)
    cmdline = (
        'powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden '
        f'-File "{win_launcher}"'
    )
    script = (
        "$si=$null; try { $si=New-CimInstance -ClassName Win32_ProcessStartup "
        "-ClientOnly -Property @{ShowWindow=[uint16]0} } catch {}; "
        f"$a=@{{CommandLine={_q(cmdline)}; CurrentDirectory={_q(win_source)}}}; "
        "if($si){$a.ProcessStartupInformation=$si}; "
        "$r=Invoke-CimMethod -ClassName Win32_Process -MethodName Create "
        "-Arguments $a; "
        "if($r.ReturnValue -ne 0){ throw ('WMI Create failed: ' + $r.ReturnValue) }; "
        "$r.ProcessId"
    )
    try:
        _run_ps(script, timeout=60)
    except WinsvcError:
        raise
    except Exception as e:
        raise WinsvcError(f"WMI 拉起失败：{e}") from e


def _ctrl_break(pid: int) -> None:
    """给 agent 的 python 进程所在控制台发 CTRL_BREAK（内核 SIGBREAK → 干净停）。"""
    script = (
        "Add-Type -TypeDefinition 'using System; using System.Runtime.InteropServices; "
        "public static class XusiK { "
        "[DllImport(\"kernel32.dll\", SetLastError=true)] public static extern bool FreeConsole(); "
        "[DllImport(\"kernel32.dll\", SetLastError=true)] public static extern bool AttachConsole(uint p); "
        "[DllImport(\"kernel32.dll\", SetLastError=true)] public static extern bool GenerateConsoleCtrlEvent(uint e, uint g); "
        "}' ; "
        "[XusiK]::FreeConsole() | Out-Null; "
        f"if(-not [XusiK]::AttachConsole({int(pid)})){{ throw 'AttachConsole failed' }}; "
        "if(-not [XusiK]::GenerateConsoleCtrlEvent(1,0))"
        "{ throw 'GenerateConsoleCtrlEvent failed' }; "
        "Start-Sleep -Milliseconds 800; [XusiK]::FreeConsole() | Out-Null"
    )
    _run_ps(script, timeout=15)


def _force_kill(pid: int) -> None:
    # exit 0：目标在查询与 kill 之间刚好消失时 Stop-Process 可能返回非 0，不算失败
    _run_ps(f"Stop-Process -Id {int(pid)} -Force -ErrorAction SilentlyContinue; exit 0",
            timeout=15)


def _safe_kill(pid: int) -> None:
    try:
        _force_kill(pid)
    except Exception:
        pass


def stop(unit: str) -> None:
    home = _home_for_unit(unit)
    data = home / "data"
    stop_flag: Path | None = None
    try:
        data.mkdir(parents=True, exist_ok=True)
        stop_flag = data / "winsvc.stop"
        stop_flag.write_text("stop\n", encoding="utf-8")   # launcher 见旗不再拉起
    except OSError:
        stop_flag = None
    try:
        # 内核停机旗 data/stop.request：与 SIGTERM 等价的干净停机通道，不依赖
        # 控制台（WSL 起的 Windows 进程没有控制台，CTRL_BREAK 投不进去）。
        # 内核 1s 一拍看见即消费（删旗）→ 落 daemon_stop 事实 → 退出 0。
        (data / "stop.request").write_text("stop\n", encoding="utf-8")
    except OSError:
        pass
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        pids = set(_find_kernel_pids(home))
        fact = _fact_pid(home)
        if fact:
            pids.add(fact)
        alive = [p for p in pids if _pid_alive(p)]
        if alive:
            # 停机旗通道：内核自己干净退场（先给它几秒，别急着杀）
            for _ in range(15):
                if not any(_pid_alive(p) for p in alive):
                    break
                time.sleep(0.2)
            if not any(_pid_alive(p) for p in alive):
                continue
            for p in alive:
                try:
                    _ctrl_break(p)          # 有控制台：SIGBREAK 干净停
                except Exception:
                    _safe_kill(p)
            for _ in range(15):
                if not any(_pid_alive(p) for p in alive):
                    break
                time.sleep(0.2)
            for p in alive:
                if _pid_alive(p):
                    _safe_kill(p)
            continue
        if not _launcher_alive(home):
            break
        time.sleep(0.2)                      # launcher 在重启间隙：等它看见旗
    for p in _find_kernel_pids(home):
        if _pid_alive(p):
            _safe_kill(p)
    launcher_pids = set(_launcher_pids(home))
    lp = _launcher_pid(home)
    if lp:
        launcher_pids.add(lp)
    for lp in launcher_pids:
        if _pid_alive(lp):
            _safe_kill(lp)
    for _ in range(10):
        if not any(_pid_alive(p) for p in launcher_pids):
            break
        time.sleep(0.3)
    if stop_flag is not None:
        try:
            stop_flag.unlink()
        except OSError:
            pass
    try:
        (home / "data" / "winsvc.launcher.pid").unlink()
    except OSError:
        pass


def restart(unit: str) -> None:
    home = _home_for_unit(unit)
    stop(unit)
    time.sleep(0.5)
    spawn_agent(unit, str(home / "xuseek"), str(home))


def main_stopped(unit: str) -> bool:
    return unit_state(unit) != "active"


def _nt_op(pid: int, op: str) -> None:
    script = (
        "Add-Type -TypeDefinition 'using System; using System.Runtime.InteropServices; "
        "public static class XusiN { "
        "[DllImport(\"kernel32.dll\", SetLastError=true)] public static extern IntPtr OpenProcess(uint a, bool b, uint p); "
        "[DllImport(\"kernel32.dll\", SetLastError=true)] public static extern bool CloseHandle(IntPtr h); "
        "[DllImport(\"ntdll.dll\")] public static extern int NtSuspendProcess(IntPtr h); "
        "[DllImport(\"ntdll.dll\")] public static extern int NtResumeProcess(IntPtr h); "
        "}' ; "
        f"$h=[XusiN]::OpenProcess(0x1F0FFF,$false,{int(pid)}); "
        "if($h -eq [IntPtr]::Zero){ throw 'OpenProcess failed' }; "
        f"[XusiN]::{op}($h) | Out-Null; [XusiN]::CloseHandle($h) | Out-Null"
    )
    _run_ps(script, timeout=15)


def kill_signal(unit: str, sig: str) -> None:
    s = (sig or "").upper()
    if s in ("SIGTERM", "TERM", "SIGKILL", "KILL"):
        stop(unit)
        return
    pid = _kernel_pid(_home_for_unit(unit))
    if not pid:
        raise WinsvcError("找不到 agent 主进程 PID（serve_ready 事实缺失）")
    if s in ("SIGSTOP", "STOP"):
        _nt_op(pid, "NtSuspendProcess")
    elif s in ("SIGCONT", "CONT"):
        _nt_op(pid, "NtResumeProcess")
    else:
        raise WinsvcError(f"不支持的信号：{sig}")


def reset_failed(unit: str) -> None:
    return None


def journal_tail(unit: str, n: int = 200) -> str:
    home = _home_for_unit(unit)
    logdir = home / "logs"
    chunks: list[str] = []
    for name in ("launcher.log", "task.log", "stderr.log", "stdout.log",
                 "stderr.log.prev", "stdout.log.prev"):
        p = logdir / name
        try:
            lines = p.read_text(encoding="utf-8", errors="replace").splitlines()[-n:]
        except OSError:
            continue
        if lines:
            chunks.append(f"--- {name} ---\n" + "\n".join(lines))
    return "\n".join(chunks)[-20000:]


def cleanup(unit: str) -> None:
    """删 agent 收尾：停进程、清 launcher 状态文件（home 随后由调用方挪 trash）。

    home 已经不在（删除流程里先挪走 home、再收尾）时**不要再碰它**——
    stop() 会 mkdir data/ 并落停机旗，把一个本该消失的实例目录又造回来。
    """
    home = _home_for_unit(unit)
    if not home.exists():
        return
    try:
        stop(unit)
    except Exception:
        pass
    for name in ("winsvc.launcher.pid", "winsvc.exit", "winsvc.stop"):
        try:
            (home / "data" / name).unlink()
        except OSError:
            pass
