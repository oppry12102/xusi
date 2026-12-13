"""Windows 原生 supervisor 循环——winctl 运行时的进程载体（内核 ≥ 2.10 接口专用）。

用法：`<python> win_supervisor.py <run.json 路径>`（由 winctl.spawn_agent 以
CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP 分离拉起，脱离管理面进程独立存活）。

职责全部是对既有语义的搬运，无发明（接口正本 docs/kernel-os-interface.md）：
- 崩溃拉起：内核退出 5s 后重拉（≈ systemd Restart=always / RestartSec=5）；
- 退出码契约：78 = 永久配置错误 → supervisor 随之退出不重拉（systemd
  RestartPreventExitStatus=78 同语义，配置修好由管理员/管理面手工 start）；
- 优雅停：winctl 写 agent.stop 旗 → 本循环代内核落 data/stop.request（内核
  不依赖控制台的停机通道，§4.1b）→ 预算内等退（内核无自有停机死线——预算
  归 OS，对标 systemd TimeoutStopSec=20）→ 超预算杀进程树；
- 呼吸面看门狗：deploy/healthcheck/session-watchdog.py 同配方（事实账：
  末条 session_start 晚于 session_end/crash = 会话中；本会话最新 llm_subcall
  作活动量），停滞超阈杀内核 → 循环重拉起死回生。睡眠/驻留不判；管理面
  暂停（agent.suspended 旗在）不判——冻结的进程本来就不动；
- 日志：内核 stdout/stderr 与 supervisor 自己的行统一追加 agent.out。

退出码：0 = 收到停机旗/正常收尾；非 0 = 异常退出（winctl 不重启 supervisor，
只报状态——supervisor 崩溃由管理面 start/reconcile 拉起）。
"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

# ── 与 winctl.py 的文件约定保持一致 ──────────────────────────────────
_PID_FILE = "agent.pid"
_KPID_FILE = "agent.kpid"
_LOG_FILE = "agent.out"
_SUSP_FILE = "agent.suspended"
_STOP_FILE = "agent.stop"
_EXIT_FILE = "agent.exit.json"

_RESTART_GAP_S = 5      # 内核退出 → 重拉间隔（≈ RestartSec=5）
_STOP_BUDGET_S = 25     # 停机预算（内核等轮边界落盘；TimeoutStopSec=20 同档）
_STALL_POLL_S = 60      # 看门狗巡检间隔（阈值秒级精度足够；省 sqlite 常开）
_STOP_POLL_S = 0.5      # 停机旗轮询拍


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


class _Sup:
    def __init__(self, runfile: Path) -> None:
        self.run = json.loads(runfile.read_text(encoding="utf-8"))
        self.home = Path(self.run["home"])
        self.data = self.home / "data"
        self.logf = self.data / _LOG_FILE
        self.kpidf = self.data / _KPID_FILE
        self.exitf = self.data / _EXIT_FILE

    def log(self, msg: str) -> None:
        try:
            with self.logf.open("a", encoding="utf-8") as f:
                f.write(f"[supervisor {_now()}] {msg}\n")
        except OSError:
            pass

    # ── 看门狗（session-watchdog.py 配方的内联版；只读事实账，坏账不判）──
    def _stalled(self) -> tuple[bool, str]:
        thr = float(self.run.get("stall_s") or 0)
        if thr <= 0 or not (self.home / "data" / "facts.db").is_file():
            return False, ""
        if (self.data / _SUSP_FILE).exists():
            return False, ""          # 管理面冻结窗/暂停——不判
        try:
            uri = (self.home / "data" / "facts.db").resolve().as_uri() + "?mode=ro"
            conn = sqlite3.connect(uri, uri=True, timeout=5)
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
            if age <= thr:
                return False, ""
            return True, f"会话活动停滞 {age:.0f}s > {thr:.0f}s（活动源=账本 llm_subcall）"
        except Exception:
            return False, ""          # 账本读不出/时刻坏——不判（可盲不可乱）

    def _stop_flag(self) -> bool:
        return (self.data / _STOP_FILE).exists()

    def _kernel_cmd(self) -> list[str]:
        py = self.run.get("python") or sys.executable
        return [py, "-m", "xuseek", "--home", str(self.home), "serve"]

    def _kernel_env(self) -> dict:
        env = dict(os.environ)
        env.setdefault("PYTHONUTF8", "1")
        env["XUSEEK_HOME"] = str(self.home)
        shell = self.run.get("shell") or ""
        if shell:
            env["XUSEEK_SHELL"] = shell       # Windows run_shell 必需（内核不退回 cmd.exe）
        url = self.run.get("uv_index_url") or ""
        if url:
            env.setdefault("UV_INDEX_URL", url)
            env.setdefault("PIP_INDEX_URL", url)
        return env

    def _kill_tree(self, pid: int) -> None:
        try:
            import psutil
        except ImportError:
            os.kill(pid, 9)               # 兜底：至少杀主进程
            return
        try:
            p = psutil.Process(pid)
            for c in p.children(recursive=True):
                try:
                    c.kill()
                except psutil.Error:
                    pass
            try:
                p.kill()
            except psutil.Error:
                pass
        except psutil.Error:
            pass

    def run_loop(self) -> int:
        src = Path(self.run["source_dir"])
        self.log(f"supervisor 起：source={src} home={self.home} "
                 f"python={self.run.get('python')}" +
                 ("" if self.run.get("shell") else "（未找到 Git Bash——run_shell 将不可用）"))
        last_stall_probe = 0.0
        while True:
            if self._stop_flag():
                break
            # 日志轮转（OS 侧职责）：>16MB 转 .old 保留一代——内核 stdout/stderr
            # 与 supervisor 行都追加在 agent.out，长跑不轮转会无限增长
            try:
                if self.logf.is_file() and self.logf.stat().st_size > 16 * 1024 * 1024:
                    old = self.logf.with_name(_LOG_FILE + ".old")
                    if old.exists():
                        old.unlink()
                    self.logf.rename(old)
                    self.log("agent.out >16MB——已轮转为 .old")
            except OSError:
                pass
            # 拉起内核（正典入口：python -m xuseek --home <实例根> serve，cwd=源码根）
            logf = None
            proc = None
            try:
                logf = self.logf.open("a", encoding="utf-8")
                logf.write(f"\n[supervisor {_now()}] 拉起内核 serve\n")
                proc = subprocess.Popen(
                    self._kernel_cmd(), cwd=str(src), env=self._kernel_env(),
                    stdout=logf, stderr=subprocess.STDOUT,
                    creationflags=subprocess.CREATE_NO_WINDOW)
            except Exception as e:
                if logf:
                    logf.close()
                self.log(f"内核拉起失败：{e}——{_RESTART_GAP_S}s 后重试")
                self._write_exit(-1, f"spawn_error: {e}")
                time.sleep(_RESTART_GAP_S)
                continue
            self.kpidf.write_text(str(proc.pid), encoding="utf-8")
            try:
                code = self._monitor(proc, logf)
            finally:
                try:
                    self.kpidf.unlink(missing_ok=True)
                except OSError:
                    pass
                if logf:
                    logf.close()
            self._write_exit(code, "")
            if code == 78:
                # 永久配置错误（缺 config/无可用脑）——不空转重启（78 契约）
                self.log("内核退出 78（永久配置错误）——supervisor 退出，"
                         "修好配置后请经管理面 start")
                break
            if self._stop_flag():
                self.log(f"内核退出 {code}——停机旗在，不重拉")
                break
            self.log(f"内核退出 {code}——{_RESTART_GAP_S}s 后重拉")
            time.sleep(_RESTART_GAP_S)
        # 收尾：停机旗已消费；冻结标记作废（新身体未冻结）
        try:
            (self.data / _STOP_FILE).unlink(missing_ok=True)
        except OSError:
            pass
        try:
            (self.data / _SUSP_FILE).unlink(missing_ok=True)
        except OSError:
            pass
        self.log("supervisor 退")
        return 0

    def _monitor(self, proc, logf) -> int:
        """盯内核：停机旗 → 优雅停；看门狗停滞 → 杀树重拉；返回退出码。"""
        stop_requested = False
        last_stall_probe = 0.0
        while True:
            rc = proc.poll()
            if rc is not None:
                return rc
            if not stop_requested and self._stop_flag():
                stop_requested = True
                # 代内核落停机旗（接口正本 §4.1b：不依赖控制台的停机通道）
                try:
                    (self.data / "stop.request").write_text("", encoding="utf-8")
                except OSError:
                    pass
                self.log("停机旗收到——已落 data/stop.request，等内核轮边界收尾"
                         f"（预算 {_STOP_BUDGET_S}s，超预算强杀树）")
                deadline = time.monotonic() + _STOP_BUDGET_S
                while time.monotonic() < deadline:
                    if proc.poll() is not None:
                        return proc.poll()
                    time.sleep(_STOP_POLL_S)
                self.log(f"停机预算 {_STOP_BUDGET_S}s 用尽内核未退——强杀树"
                         "（下口呼吸按 breath_residue 事实交代）")
                self._kill_tree(proc.pid)
                try:
                    proc.wait(timeout=10)
                except Exception:
                    pass
                return proc.poll() if proc.poll() is not None else -9
            # 呼吸面看门狗（会话中停摆；睡眠/驻留/冻结不判）
            now = time.monotonic()
            if now - last_stall_probe >= _STALL_POLL_S:
                last_stall_probe = now
                stalled, why = self._stalled()
                if stalled:
                    self.log(f"看门狗：{why}——杀内核，循环重拉")
                    self._kill_tree(proc.pid)
                    try:
                        proc.wait(timeout=10)
                    except Exception:
                        pass
                    return proc.poll() if proc.poll() is not None else -9
            time.sleep(_STOP_POLL_S)

    def _write_exit(self, code: int, note: str) -> None:
        try:
            self.exitf.write_text(json.dumps(
                {"code": code, "at": _now(), **({"note": note} if note else {})},
                ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass


def main() -> int:
    if len(sys.argv) < 2:
        print("用法: win_supervisor.py <agent.run.json>", file=sys.stderr)
        return 2
    try:
        sup = _Sup(Path(sys.argv[1]))
    except Exception as e:
        print(f"run 参数读不了：{e}", file=sys.stderr)
        return 2
    try:
        return sup.run_loop()
    except KeyboardInterrupt:
        return 0
    except Exception as e:
        sup.log(f"supervisor 异常退出：{type(e).__name__}: {e}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
