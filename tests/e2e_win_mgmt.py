#!/usr/bin/env python3
"""xusi Windows 原生管理面 e2e 冒烟（管理面层；内核层见 e2e-win/kernel/deploy/windows/smoke_test.py）。

把一次完整 agent 生命周期在原生 Windows 上走一遍，任何一步失败即退出 1：

  环境检查 → create(runtime=win) → 验收（serve_ready 事实）→ 投信落账
  → pause（树挂起）→ resume → restart → stop（零残留）
  → start → 孤儿自愈（硬杀 supervisor → reconcile 拉回）→ stop → delete

用法：在 xusi 根目录（D:\\work\\xusi）下：
    .venv/Scripts/python.exe tests/e2e_win_mgmt.py
前置：psutil + tzdata 已装进管理面 venv、Git Bash 在（run_shell 用）；
etc/brains.toml 无可用脑时脚本临时注入一条占位脑（收尾时移除）——生命周期
验证不需要真 key（内核 preflight 只查非空）。
"""
from __future__ import annotations

import argparse
import os
import sys
import time
import tomllib
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from xusi import agentops, factsdb, versions, winctl   # noqa: E402
from xusi.config import get_config                             # noqa: E402

_STAMP = datetime.now(timezone.utc).strftime("%H%M%S")
_NAME = f"e2e-win-{_STAMP}"
_MISSION = "Windows 原生管理面 e2e 冒烟（临时实例，跑完即删）"

_results: list[tuple[str, bool, str]] = []


def step(label: str, ok: bool, detail: str = "") -> None:
    _results.append((label, ok, detail))
    print(f"  [{'OK' if ok else 'FAIL'}] {label}" + (f" —— {detail}" if detail else ""),
          flush=True)


def _summary() -> int:
    n_fail = sum(1 for _, ok, _ in _results if not ok)
    print(f"\n结论：{'全部通过 ✓（%d 步）' % len(_results) if not n_fail else f'{len(_results) - n_fail}/{len(_results)} 通过 ✗'}")
    return 0 if not n_fail else 1


def _ensure_dummy_brain() -> tuple[bool, str]:
    """密钥池无可用脑时注入一条占位脑（返回 (注入了, 条目名)）。已有可用脑则不动。"""
    cfg = get_config()
    f = cfg.brains_file
    if f.exists():
        try:
            d = tomllib.loads(f.read_text(encoding="utf-8"))
        except Exception:
            d = {}
        # [brains.<名>] 在 tomllib 里是嵌套表：顶层键 = brains，子键 = 条目名
        usable = {n: sp for n, sp in (d.get("brains") or {}).items()
                  if isinstance(sp, dict) and sp.get("api_key")}
        if usable:
            # 有真实池时优先自托管/免费脑（零边际成本），别拿按量付费脑跑冒烟
            for n, sp in usable.items():
                if sp.get("cost_class") == "self" or sp.get("group") == "free":
                    return False, str(n)
            return False, str(next(iter(usable)))
    block = (
        '# e2e 冒烟占位脑（脚本注入；真实使用请整文件替换为正式密钥池）\n'
        '[brains.e2e-dummy]\n'
        'tier = "economy"\n'
        'api_key = "sk-e2e-placeholder-not-real"\n'
        'base_url = "https://api.deepseek.com"\n'
        'model = "deepseek-chat"\n'
        'context_window = 65536\n'
        'timeout = 600\n')
    f.parent.mkdir(parents=True, exist_ok=True)
    global _injected_original
    if f.exists():
        _injected_original = (f, f.read_text(encoding="utf-8"))
        f.write_text(_injected_original[1].rstrip("\n") + "\n\n" + block,
                     encoding="utf-8")
    else:
        f.write_text(block, encoding="utf-8")
    return True, "e2e-dummy"


_injected_original: tuple[Path, str] | None = None


def _restore_brains_file() -> None:
    """收尾：脚本注入过占位脑 → 恢复密钥池原样（自己注入的自己撤）。"""
    if _injected_original is not None:
        f, text = _injected_original
        f.write_text(text, encoding="utf-8")


def _kernel_count() -> int:
    import psutil
    n = 0
    for p in psutil.process_iter(["cmdline"]):
        args = p.info["cmdline"] or []
        if any(args[i] == "-m" and i + 1 < len(args) and args[i + 1] == "xuseek"
               for i in range(len(args))):
            n += 1
    return n


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.parse_args()
    if os.name != "nt":
        print("本脚本只在 Windows 原生环境跑（win 运行时）")
        return 2

    print(f"xusi win 运行时 e2e 冒烟（root={ROOT}）")
    cfg = get_config()

    # 0) 环境
    import importlib.util
    step("psutil 可用", importlib.util.find_spec("psutil") is not None)
    step("tzdata 可用", importlib.util.find_spec("tzdata") is not None)
    sh = ""
    try:
        sh = winctl.resolve_shell()
    except Exception:
        pass
    step("POSIX shell（Git Bash）", bool(sh), sh or "没找到——run_shell 将不可用")
    vs = versions.list_versions()
    newest = vs[0]["version"] if vs else ""
    step("版本仓库非空且最新版过接口基线", bool(newest) and
         versions.at_least(newest, versions.CREATE_FLOOR),
         f"最新 {newest or '（空）'}")

    injected, brain = _ensure_dummy_brain()
    step("密钥池可用", True, f"{brain}" + ("（脚本注入占位）" if injected else ""))

    aid = ""
    try:
        # 1) create + 验收
        rec = agentops.create_agent(_NAME, _MISSION, [brain], runtime="win",
                                    note="e2e-win 冒烟")
        aid = rec["id"]
        unit = f"xusi-a-{aid}"
        home = cfg.instance_home(aid)
        step("create（win 运行时）", True,
             f"{aid} 源 {rec['source_version']}")
        rows = factsdb.tail(home, "serve_ready", 1)
        step("验收 = serve_ready 事实行", bool(rows),
             str(rows[-1].get("at")) if rows else "（无行）")
        step("进程载体 active", winctl.unit_state(unit) == "active")

        # 2) 投信落账
        agentops.mail(aid, "e2e 冒烟投信")
        time.sleep(1)
        mails = factsdb.tail(home, "mail", 5)
        step("投信落 facts.db mail 行", len(mails) >= 1, f"{len(mails)} 行")

        # 3) pause / resume
        agentops.pause(aid)
        time.sleep(1)
        step("pause = 树挂起（main_stopped）", winctl.main_stopped(unit) is True)
        agentops.resume(aid)
        time.sleep(1)
        step("resume 解冻", winctl.main_stopped(unit) is False)

        # 4) restart
        agentops.restart(aid)
        step("restart 验收", winctl.unit_state(unit) == "active")

        # 5) stop = 零内核残留 → start
        agentops.stop(aid)
        time.sleep(1)
        step("stop 后零内核进程", _kernel_count() == 0, f"残留 {_kernel_count()}")
        agentops.start(aid)
        step("start 重新拉起", winctl.unit_state(unit) == "active")

        # 7) 孤儿自愈：硬杀 supervisor → reconcile 收尸 + 拉回
        import psutil
        sup_pid = winctl._read_pid(unit)
        psutil.Process(sup_pid).kill()
        time.sleep(1.5)
        rep = [r for r in agentops.reconcile() if r.get("id") == aid]
        step("孤儿自愈（reconcile respawn）",
             bool(rep) and rep[0].get("action") == "respawned" and not rep[0].get("error"),
             str(rep[0]) if rep else "（无报告行）")

        # 8) 收尾
        agentops.stop(aid)
        agentops.delete(aid)
        step("delete（home 进 .trash）", not home.exists())
    except Exception as e:
        step(f"异常中断：{type(e).__name__}: {e}", False)
        if aid:   # 尽力清理，不留期望态 running 的僵尸
            try:
                agentops.stop(aid)
                agentops.delete(aid)
            except Exception:
                pass
    finally:
        _restore_brains_file()
    return _summary()


if __name__ == "__main__":
    raise SystemExit(main())
