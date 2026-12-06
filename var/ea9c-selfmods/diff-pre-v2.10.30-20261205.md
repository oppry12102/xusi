# ea9c 自改留档（升级到 v2.10.30 前 · 2026-12-05 23:51 京）

## 背景
- ea9c 实例盘上版本：2.9.130（agents.json 写 2.9.128——已自主升级过两次）
- 自改主线：记忆交接加固（G1/G2/G4 + summary_changed 判据），与 mission「研究 agent 的记忆」直接相关
- 11 处文件与仓库 v2.9.130 包不同

## git log（实例内核副本）
```
0d24749 v2.9.130 G1 判据升级：上一口 summary_changed（G2）优先，mtime 只回退旧行；selftest 779 + handoff 校准依据（68 交接触发 0/68）
87aa590 v2.9.129 记忆交接加固：G1 summary 未写提示 + G2 注入快照 + G4 存档原子写
ce326aa baseline v2.9.128（xusi 创建时的内核副本）
```

## 自改文件清单
```
```

## 完整 git diff（baseline v2.9.128 → HEAD 2.9.130 + 自改）
```diff
diff --git a/README.md b/README.md
index 5a355f9..cb09527 100644
--- a/README.md
+++ b/README.md
@@ -35,7 +35,7 @@ vim config.toml
 
 首次运行时 `xuseek.sh` 会自动在本目录建 `.venv` 并装依赖（唯一前提：python ≥ 3.11 + 首次联网）。装依赖优先用 uv——快一个量级；探测不到自动回落 pip，无 uv 的机器行为不变。
 
-自检（无网络，767 项契约测试）：
+自检（无网络，779 项契约测试）：
 
 ```bash
 ./xuseek.sh selftest
diff --git a/docs/architecture.md b/docs/architecture.md
index 53423af..39ef1e8 100644
--- a/docs/architecture.md
+++ b/docs/architecture.md
@@ -159,7 +159,7 @@ xuseek/
 | 大脑 | 池接口（Responses item 列表→(产出 items,usage,status,id)，status 为 wire 原值） | `FailoverBrain` 唯一类（持配置名单，spec 即脑零构建；`_shot` 单发缝=Responses 协议） | `[brains.*]` 任意多家 |
 | 工具 | `Tool`（name/schema/fn/timeout） | 本地预置 + **LLM 自创技能**（同一注册表，同权） | 启动时 importlib + skills.json |
 | 记忆 | 文件（无专用模块） | `workspace/BOOT.md`（大脑写，机器注入快照）+ 大脑自建的一切 | workspace/ |
-| 事实账 | `append/since/last_of_type/counts_since/max_n` | **机器事实与全部消息的唯一落点**（v2.7.63；v2.7.68 换 SQLite WAL）：mail/bell/session_end/worker_*/freeze_gap/breath_residue/… 每行一条，行号=rowid 只增不减（多进程并发写安全、硬断电安全）。v2.7.72 账本边界收口：每次调用开库（删库不分裂）、坏 body 单点兜底（raw 事实可见，读路径不炸）。v2.9.118 唤醒=送达：session_end 行带 `delivered_n`（送达位置——行号 ≤ 它的信号都已进过对话；只有大脑自己收工的口记收尾值）；行从不被消费，facts_since 随时再读历史 | data/facts.db |
+| 事实账 | `append/since/last_of_type/counts_since/max_n` | **机器事实与全部消息的唯一落点**（v2.7.63；v2.7.68 换 SQLite WAL）：mail/bell/session_end/worker_*/freeze_gap/breath_residue/… 每行一条，行号=rowid 只增不减（多进程并发写安全、硬断电安全）。v2.7.72 账本边界收口：每次调用开库（删库不分裂）、坏 body 单点兜底（raw 事实可见，读路径不炸）。v2.9.118 唤醒=送达：session_end 行带 `delivered_n`（送达位置——行号 ≤ 它的信号都已进过对话；只有大脑自己收工的口记收尾值）；行从不被消费，facts_since 随时再读历史；v2.9.129 起带注入面摘要（boot_sha1/summary_sha1/summary_changed/kernel_version——只记指纹与尺寸，不重复全文；v2.9.130 起 G1 直接从上一口 summary_changed 判「有没有新交代」，mtime 只回退旧行） | data/facts.db |
 | 信箱 | `post/send` + `outbox_history` | 入信正文单写（观测台/CLI 投递 → 账本 mail 行 = 唯一内容源 + 唯一存储）；外发：send_mail → 账本 outbox 行。送达 = delivery 模块（v2.9.118）：还没送到的信让 daemon 提前醒，正文**原样进对话**——睡着：开场白最前面给；开着会话：下一轮工具结果后追加一条；每封只给一次。三层分际：送达位置管送到哪（内核记，一个数）、账本管是什么（唯一正文）、todo 管办到哪（大脑）；没办完机器不催——继续的急迫归大脑的 sleep_seconds | data/facts.db |
 | 门铃 | `ring` | 铃即账本 bell 行（便签在行内）。便签与信同一条送达路（v2.9.118）：还没送到的铃提前唤醒、原样进对话，会话中途到的下一轮就给；「有没送到的就醒」单一规则——只有停机驻留不响应（stop=true 的显式语义，攒着的铃唤醒后一并送达） | data/facts.db |
 | 服务守护（壳看门狗） | 启动壳 `wait` 服务进程，死即按铃（任何死法，带真实退出码） | 大脑侧的 ctl 壳协议（playbook/常驻服务.md）：幂等 start / stop 先摘 pidfile 静音 / 铃带 rc；**机器无「服务」概念**——判活的眼睛是壳这个兄弟进程，机器只呼吸听铃 | data/<svc>.pid、data/<svc>.out、data/facts.db |
@@ -358,7 +358,7 @@ home/
 ## 11. 自检
 
 ```bash
-xuseek selftest    # 767 项，全程无网络；所有落盘在临时 home，不碰真实实例
+xuseek selftest    # 779 项，全程无网络；所有落盘在临时 home，不碰真实实例
 ```
 
 覆盖：config/clock、多大脑配置（env: 引用、temperature=default）、FailoverBrain（粘滞兜底语义、
diff --git a/docs/opening-as-state.md b/docs/opening-as-state.md
index 0412bc9..6daf2d5 100644
--- a/docs/opening-as-state.md
+++ b/docs/opening-as-state.md
@@ -179,6 +179,8 @@ facts.db 对 LLM 完全隐形；data 目录的其余部分只在种子**点名**
 
 | v2.9.50 | 零机制纪律：睡眠基线 = 入睡时刻账尾，中途到达的行收尾后不追醒（空转呼吸退役，时效归大脑的 sleep_seconds）——实测大脑收尾把水位记成账尾，中途到的信被越过（见 §一之二） |
 | v2.9.118 | **唤醒 = 送达**（2026-12-02，主人令「不管是不是管理员信，有积压的信也应该处理」）：信/铃/自注册唤醒行由内核原样送进对话，恰好一次——睡着叫醒开场给、开着会话下一轮给；送达位置 = 收尾行 `delivered_n`（善终才记收尾值；没善终的口重给并退避）；睡眠基线、驻留锚、「中途到达不追醒」、开场白的「事实 N」全部退役；新增 delivery 模块（一个数、一个函数、两处调用） |
+| v2.9.129 | **交接静默丢项可见化（G1）+ 注入面快照（G2）+ 存档原子写（G4）**：上一口正常 end_session 但 summary.md 整段没动时，开场多一行机器提示（判据：summary mtime 早于再上一条 session_end 收尾时刻 = 上一口开工的下界；异常收尾/空口不提示）；session_end 行摊入 boot_sha1/summary_sha1/summary_changed/kernel_version（只记指纹与尺寸，不重复全文）；会话存档 tmp+os.replace 原子落位（写盘中途死掉不留半截 JSON）。研究依据见 workspace/notes/kernel-gaps.md |
+| v2.9.130 | **G1 优先用真相层（G2）而不是 mtime**：上一口收尾行带 `summary_changed`（同口注入版 vs 落盘版 sha1，精确到内容）时直接照它判——False 才提示，True 不提示；mtime 下界法只作旧行回退。修掉 mtime 法的三种漏报：写回同文（mtime 新但没新交代）、mtime 分辨率、两口之间外部改动。selftest +2（G2 优先的两个方向） |
 
 灰度实测（2026-09-25）：新实例第二口呼吸开场含 3 行状态块，agent 按
 `facts_since(5)` 提示直读增量事实，全程零路径探测——「内核给状态、
diff --git a/pyproject.toml b/pyproject.toml
index 31b9a8d..f9762b2 100644
--- a/pyproject.toml
+++ b/pyproject.toml
@@ -4,7 +4,7 @@ build-backend = "setuptools.build_meta"
 
 [project]
 name = "xuseek"
-version = "2.9.128"
+version = "2.9.130"
 description = "墟寻 —— LLM 完全自主的长期驻留探索体：给一个使命和大脑 key，它就开始自动干活"
 readme = "README.md"
 requires-python = ">=3.11"
diff --git a/tests/selftest.py b/tests/selftest.py
index 980e57b..2ebb232 100644
--- a/tests/selftest.py
+++ b/tests/selftest.py
@@ -3792,6 +3792,76 @@ temperature = "default"
               "final_summary" in _j2.loads((cfg.data_dir / "sessions"
                                             / f"{result['session_id']}.json")
                                            .read_text(encoding="utf-8"))["result"])
+
+        # —— 注入面快照（v2.9.129 G2）：这一口看到的是哪版 BOOT/summary ——
+        # 只记指纹/尺寸/内核版本；sha1 按实际注入正文算（超硬墙尾部没进上下文）
+        import hashlib as _hl_snap
+        _boot_snap = "# 快照自检 BOOT\n状态：测试中。\n"
+        _sum_snap = "上口做到 P1；P2 未结（快照自检）。"
+        (cfg.workspace_dir / "BOOT.md").write_text(_boot_snap, encoding="utf-8")
+        (cfg.workspace_dir / "summary.md").write_text(_sum_snap, encoding="utf-8")
+        _snap = agent._injected_snapshot("开场\n\n上口交代（x）：\n" + _sum_snap)
+        check("注入快照（G2）：BOOT/summary 的 sha1、字符数、内核版本（不存全文）",
+              _snap["boot_sha1"] == _hl_snap.sha1(_boot_snap.encode()).hexdigest()
+              and _snap["summary_sha1"] == _hl_snap.sha1(_sum_snap.encode()).hexdigest()
+              and _snap["injected_chars"] == len(_boot_snap) + len(_sum_snap)
+              and _snap["summary_injected"] is True
+              and _snap["kernel_version"] == _x.__version__)
+        _snap_cli = agent._injected_snapshot("开始你的新一次呼吸。")
+        check("注入快照（G2）：开场白没带 summary 段（CLI）→ summary_injected=False、不计入",
+              _snap_cli["summary_injected"] is False and _snap_cli["summary_sha1"] is None
+              and _snap_cli["summary_chars"] == 0
+              and _snap_cli["boot_sha1"] == _snap["boot_sha1"])
+        from xuseek import daemon_facts as _df_snap
+        _r_snap = agent.run_session(brain=MockBrain("snap", [
+            {"role": "assistant", "content": "done",
+             "tool_calls": [_tc(1, "end_session", '{"sleep_seconds": 60}')]}]
+        ), max_rounds=3, opening=_df_snap.opening())
+        _row_snap = AG.facts.last_of_type("session_end")
+        check("session_end 行摊入注入摘要（G2）：sha1/版本/本口没动 summary → changed=False，行仍小",
+              _row_snap["session_id"] == _r_snap["session_id"]
+              and _row_snap["boot_sha1"] == _snap["boot_sha1"]
+              and _row_snap["summary_sha1"] == _snap["summary_sha1"]
+              and _row_snap["kernel_version"] == _x.__version__
+              and _row_snap["summary_changed"] is False
+              and len(_j2.dumps(_row_snap, ensure_ascii=False)) < 900)
+
+        # —— 会话存档原子写（v2.9.129 G4）：写 tmp 中途失败不留半截、旧档保留 ——
+        import contextlib as _cl_g4
+        import io as _io_g4
+        _sid_g4 = "20261204T000000Z"
+        _p_g4 = agent.session_path(_sid_g4)
+        _p_g4.parent.mkdir(parents=True, exist_ok=True)
+        _p_g4.write_text('{"messages": [], "result": {"old": true}}', encoding="utf-8")
+        _wt_bak = Path.write_text
+
+        def _wt_g4(self, data, *a, **k):
+            if str(self).endswith(".json.tmp"):
+                raise OSError("磁盘满（自检注入）")
+            return _wt_bak(self, data, *a, **k)
+
+        _res_g4 = {"session_id": _sid_g4, "stop_reason": "end_session（自检）",
+                   "rounds": 1, "context_tokens": None, "max_context_tokens": 0,
+                   "requested_sleep_seconds": 60, "stop_requested": False,
+                   "delivered_n": 0}
+        _err_g4 = _io_g4.StringIO()
+        Path.write_text = _wt_g4
+        try:
+            with _cl_g4.redirect_stderr(_err_g4):
+                agent._persist_session(_sid_g4, [], _res_g4)
+        finally:
+            Path.write_text = _wt_bak
+        check("会话存档原子写（G4）：写 tmp 中途失败 → 旧档原样、无半截 tmp、stderr 可见",
+              _p_g4.read_text(encoding="utf-8") == '{"messages": [], "result": {"old": true}}'
+              and not _p_g4.with_suffix(".json.tmp").exists()
+              and "会话存档写盘失败" in _err_g4.getvalue())
+        agent._persist_session(_sid_g4, [{"role": "user", "content": "原子写"}], _res_g4)
+        check("会话存档原子写（G4）：正常收口 tmp+os.replace 落位、读得回",
+              (agent.read_session(_sid_g4) or {}).get("messages")
+              == [{"role": "user", "content": "原子写"}]
+              and not _p_g4.with_suffix(".json.tmp").exists())
+        _p_g4.unlink()
+
         r_par = agent.run_session(brain=MockBrain("par", [
             {"role": "assistant", "content": "并行写两个文件",
              "tool_calls": [_tc(1, "write_file", '{"path": "P1.md", "content": "a"}'),
@@ -4952,6 +5022,57 @@ temperature = "default"
         facts.append("session_end", session_id="after-dirty", rounds=1)
         check("脏死标注自清（新收尾行覆判：残留不再晚于收尾）",
               "未正常收尾" not in _dfacts.opening())
+
+        # —— G1（v2.9.129）：上一口正常收口但 summary 没动过 → 下一口开场提示 ——
+        # 判据下界是「再上一条 session_end」（上一口开工必在它收尾之后）；mtime
+        # 早于它 = 上一口整段没写交代。异常收尾/空口不提示（残留行已覆盖前者）。
+        from datetime import datetime as _dt_g1
+        _sp_g1 = _gcL().workspace_dir / "summary.md"
+
+        def _two_ends_g1(stop="end_session（自检）", rounds=2):
+            _a = facts.append("session_end", session_id="g1-prev", stop_reason=stop,
+                              rounds=rounds)
+            _b = facts.append("session_end", session_id="g1-last", stop_reason=stop,
+                              rounds=rounds)
+            return _a, _b
+
+        _n1 = _two_ends_g1()[0]
+        _prev_ts = _dt_g1.fromisoformat(_n1["at"].replace("Z", "+00:00")).timestamp()
+        _sp_g1.write_text("G1 旧槽：P1 已做一半。", encoding="utf-8")
+        os.utime(_sp_g1, (_prev_ts - 60, _prev_ts - 60))
+        _op_g1 = _dfacts.opening()
+        check("G1 提示：上一口正常收口、summary mtime 早于上一口开工 → 开场标「可能没写交代」",
+              "上一口可能没写交代" in _op_g1 and "G1 旧槽" in _op_g1)
+        os.utime(_sp_g1, (_prev_ts + 1, _prev_ts + 1))   # 上一口开工后写过
+        check("G1 提示：summary 在上一口期间写过（mtime 晚于再上一口收尾）→ 不提示",
+              "上一口可能没写交代" not in _dfacts.opening())
+        # G2（v2.9.129+）收尾行自带 summary_changed：同口注入版 vs 落盘版 sha1，
+        # 精确到内容，不受 mtime 分辨率/写回同文/两口之间外部改动影响 → 优先。
+        facts.append("session_end", session_id="g1-g2-nochange",
+                     stop_reason="end_session（自检）", rounds=2,
+                     summary_injected=True, summary_changed=False)
+        os.utime(_sp_g1, (_prev_ts + 60, _prev_ts + 60))  # mtime 新，mtime 法会漏
+        check("G1 提示（G2 优先）：summary_changed=False（mtime 再新也算没写）→ 提示",
+              "上一口可能没写交代" in _dfacts.opening())
+        facts.append("session_end", session_id="g1-g2-changed",
+                     stop_reason="end_session（自检）", rounds=2,
+                     summary_injected=True, summary_changed=True)
+        os.utime(_sp_g1, (_prev_ts - 60, _prev_ts - 60))  # mtime 旧，mtime 法会误报
+        check("G1 提示（G2 优先）：summary_changed=True（mtime 再旧也不报）→ 不提示",
+              "上一口可能没写交代" not in _dfacts.opening())
+        facts.append("session_end", session_id="g1-crash", stop_reason="llm_error: x",
+                     rounds=2)
+        os.utime(_sp_g1, (_prev_ts - 60, _prev_ts - 60))
+        check("G1 提示：上一口异常收尾（非 end_session）→ 不报 G1（残留行另有告警）",
+              "上一口可能没写交代" not in _dfacts.opening())
+        facts.append("session_end", session_id="g1-empty", stop_reason="end_session（自检）",
+                     rounds=0)
+        check("G1 提示：上一口 rounds=0（空口不要求写交代）→ 不提示",
+              "上一口可能没写交代" not in _dfacts.opening())
+        _sp_g1.unlink()
+        _two_ends_g1()
+        check("G1 提示：summary.md 不存在 → 不提示（没有旧槽可被误当上口交代）",
+              "上一口可能没写交代" not in _dfacts.opening())
         # 完工自报：工人完工/死亡 → wrapper 自报按铃带退出码（壳协议同款通道、验尸有据）
         rw = _rs("exit 7", detach=True, output_file="logs/w3.log")
         _wn = []
diff --git a/xuseek/__init__.py b/xuseek/__init__.py
index 60f03ba..24aa2c6 100644
--- a/xuseek/__init__.py
+++ b/xuseek/__init__.py
@@ -3,7 +3,7 @@
 给一个使命（mission）和至少一个大脑的 API key，它就开始自动干活：
 大循环呼吸、自己写工具（技能）、自主管理记忆；要对外服务，它自己写脚本自己起。
 """
-_FALLBACK_VERSION = "2.9.128"  # 兜底字面量（pyproject 与 metadata 都不可用时）：
+_FALLBACK_VERSION = "2.9.130"  # 兜底字面量（pyproject 与 metadata 都不可用时）：
 #                            # 发版改 pyproject 时顺带跟改此处（同步由 selftest 守着，漂移即报警）
 
 
diff --git a/xuseek/agent.py b/xuseek/agent.py
index e254ae2..ce4fdbe 100644
--- a/xuseek/agent.py
+++ b/xuseek/agent.py
@@ -22,13 +22,14 @@
 import hashlib
 import importlib
 import json
+import os
 import re
 import sys
 import time
 from pathlib import Path
 from typing import Callable
 
-from . import delivery, facts, llm, tool_exec, tools, usage as usage_mod
+from . import daemon_facts, delivery, facts, llm, tool_exec, tools, usage as usage_mod
 from .clock import iso, local
 from .config import get_config
 from .tools.skills import load_persisted_skills
@@ -132,6 +133,47 @@ def _build_system() -> str:
     )
 
 
+def _snap_snapshot(path: Path, hard_chars: int) -> dict:
+    """注入快照摘要：进上下文的正文的字符数 + sha1（不存全文）。
+
+    sha1 按**实际注入**的正文算：超硬墙的尾部没进上下文，不参与指纹——
+    否则两个只差尾部的版本会被记成同一版；截断后的正文与注入面一致。
+    读不到（不存在/无权限）= chars 0、sha1 None（不拿空文件冒充一版）。
+    """
+    try:
+        text = path.read_text(encoding="utf-8", errors="replace")
+    except OSError:
+        return {"chars": 0, "sha1": None}
+    body = text[:hard_chars]
+    return {"chars": len(body),
+            "sha1": hashlib.sha1(body.encode("utf-8")).hexdigest()}
+
+
+def _injected_snapshot(opening: str) -> dict:
+    """本口开头注入的快照清单（G2）：哪一版 BOOT/summary 进了上下文。
+
+    只记指纹/尺寸/内核版本——回答「这一口看到的是哪版注入」不必打开整份
+    会话 JSON，`session_end` 行也够小（不重复全文）。summary 是否真进了
+    开场白按注入标记判断：CLI/自定义开场白不带 summary 段，就记
+    summary_injected=False（版本号对不上却没人看）。
+    """
+    from . import __version__
+    cfg = get_config()
+    boot = _snap_snapshot(cfg.workspace_dir / "BOOT.md", _BOOT_HARD_CHARS)
+    summ = _snap_snapshot(cfg.workspace_dir / "summary.md", _SUMMARY_HARD_CHARS)
+    injected = "上口交代（" in opening  # daemon_facts.opening() 的唯一标记
+    summ_chars = summ["chars"] if injected else 0
+    return {
+        "boot_chars": boot["chars"],
+        "boot_sha1": boot["sha1"],
+        "summary_chars": summ_chars,
+        "summary_sha1": summ["sha1"] if injected else None,
+        "summary_injected": injected,
+        "injected_chars": boot["chars"] + summ_chars,
+        "kernel_version": __version__,
+    }
+
+
 _TOOL_MSG_MAX_BYTES = 1_000_000  # 工具消息 runaway 保底（字节）。真实上限在工具层且 LLM 可见：
                                  # shell 的 max_output_chars（封顶 200K 字符）、net 的 max_bytes、
                                  # files 的分页——这里只防技能失控产出超大结果，不架空工具层承诺。
@@ -140,6 +182,7 @@ _TOOL_SPILL_PREVIEW_BYTES = 2_048  # 回传预览（按字节，避免截断中
 _EVENT_PREVIEW_CHARS = 200
 _BOOT_SOFT_CHARS = 8_000    # BOOT.md 超过：头部报尺寸+建议（软预算，不截断）
 _BOOT_HARD_CHARS = 32_000   # BOOT.md 超过：大声截断注入（唯一的硬墙，文件不动）
+_SUMMARY_HARD_CHARS = daemon_facts._SUMMARY_HARD_CHARS  # 注入截断与快照指纹同一常数
 
 
 def _snip(s: str, n: int = _EVENT_PREVIEW_CHARS) -> str:
@@ -245,6 +288,8 @@ def run_session(
     messages = [{"role": "system", "content": _build_system()},
                 {"role": "user", "content": (sig + "\n\n" if sig else "")
                  + opening + f"\n\n本口会话号：{session_id}"}]
+    # 注入面快照（G2）：在消息拼好后、会话跑起来前取——这一口看到的就是这一版
+    injected = _injected_snapshot(opening)
     brain = brain or llm.make_brain_pool()
     started_at = now
 
@@ -475,6 +520,9 @@ def run_session(
         # 积压比一口的容量大时，这样才推得动（旧口径按结局记开工位置，每口重读同一
         # 段开头，后面的信永远送不到）。
         "delivered_n": pos_acked,
+        # 注入面快照（G2）：只记指纹/尺寸/内核版本（不记全文；全文在两份文件与
+        # 会话存档的 system/user 消息里）。session_end 行摊进摘要字段。
+        "injected": injected,
         "ended_by_brain": ended_by_brain,   # 大脑自己 end_session 收工（没善终的口：退避 + 重给）
         # 自重启意图（v2.9.38）：只随本口结果即时消费（daemon 在同一迭代内行动），
         # 不进 session_end 行、不 resume——进程此刻健康，死了壳也会拉起，
@@ -508,17 +556,35 @@ def _persist_session(session_id: str, messages: list[dict], result: dict) -> Non
     delivered_n = 送达位置——信/铃送到哪了归内核记（delivery 模块），办没办
     归大脑。唤醒 = 送达，权威表述见 delivery 模块 docstring。
     两段写各自兜底：存档写不进只丢存档，索引写不进只丢恢复位点——都是
-    stderr 可见的失败。"""
+    stderr 可见的失败。存档走 tmp + os.replace（原子）：进程写盘中途死掉
+    不会留下半截 JSON（存档是全文真相）；session_end 摊入注入面摘要（G2，
+    只记指纹/尺寸，不重复全文）。"""
     p = session_path(session_id)
+    tmp = p.with_suffix(".json.tmp")
     try:
         p.parent.mkdir(parents=True, exist_ok=True)
-        p.write_text(
+        tmp.write_text(
             json.dumps({"messages": messages, "result": result}, ensure_ascii=False, indent=2),
             encoding="utf-8")
+        os.replace(tmp, p)   # 原子落位：写盘中途死掉不留半截 JSON（存档是全文真相）
     except Exception as e:
         # 存档写不进：会话记录只能丢（机器无他处可存）；stderr 是最后的出口
+        try:
+            tmp.unlink(missing_ok=True)   # 半截 tmp 不留在 sessions/ 里冒充存档
+        except OSError:
+            pass
         print(f"[agent] 会话存档写盘失败（{session_id}: {type(e).__name__}: {e}）",
               file=sys.stderr)
+    # 收口时的注入面（G2）：summary 落盘版 + 本口注入版有没有变（按注入正文比，
+    # 超墙尾部不计——与注入面同口径）。下一口的 summary_sha1 与这里的
+    # summary_sha1_end 不同 = 两口之间有外部改动；相同且上一口正常收口 =
+    # 上一口没写交代（G1 的直接判据，历史行没有时回退下界法）。
+    inj = dict(result.get("injected") or {})
+    if inj.get("summary_sha1"):
+        _end = _snap_snapshot(get_config().workspace_dir / "summary.md",
+                              _SUMMARY_HARD_CHARS)
+        inj["summary_sha1_end"] = _end["sha1"]
+        inj["summary_changed"] = _end["sha1"] != inj["summary_sha1"]
     try:
         facts.append("session_end",
                      session_id=result["session_id"],
@@ -528,6 +594,8 @@ def _persist_session(session_id: str, messages: list[dict], result: dict) -> Non
                      max_context_tokens=result["max_context_tokens"],
                      requested_sleep_seconds=result["requested_sleep_seconds"],
                      stop_requested=result["stop_requested"],
+                     # 注入面摘要（G2）：指纹/尺寸/内核版本——不重复全文，行仍小
+                     **inj,
                      # 送达位置（v2.9.118）：只有是整数才落——大脑自己收工的口记收尾值
                      **({"delivered_n": result["delivered_n"]}
                         if isinstance(result.get("delivered_n"), int) else {}))
diff --git a/xuseek/daemon_facts.py b/xuseek/daemon_facts.py
index 07d1eb9..c8eaacf 100644
--- a/xuseek/daemon_facts.py
+++ b/xuseek/daemon_facts.py
@@ -12,6 +12,7 @@ import json
 import math
 import sys
 import time
+from datetime import datetime
 
 from . import facts
 from .config import get_config
@@ -129,6 +130,54 @@ _SUMMARY_HARD_CHARS = 8_192  # summary.md 注入大声墙（照 agent._BOOT_HARD
                              # 先例：响亮截断，文件不动——原文化石永远在盘上）
 
 
+def _summary_untouched_hint(w) -> str:
+    """上一口正常收口但 summary.md 没动过的提示（G1；纯读，"" = 无事）。
+
+    判据优先级（v2.9.130）：
+    1. 上一口收尾行自带 G2 的 `summary_changed`（本口注入版 vs 收口落盘版的
+       sha1，同口精确）：False ⇒ 上一口没留下新交代。不受 mtime 分辨率、
+       「写回同文」或两口之间外部改动影响（三者都只会让 mtime 法漏报）。
+    2. 旧行没有该字段 → 回退 mtime 下界法：再上一条收尾（prev）是上一口开工
+       的下界——上一口开工必在 prev 收尾之后。summary.md 的 mtime 仍早于
+       prev 收尾时刻 ⇒ 上一口整段没碰过 summary，下一口会把更早的旧槽当
+       「上口交代」注入。（用 prev 而非 last：last 收尾时大脑刚写完 summary，
+       拿它当界必然假阳性。）
+    只在上一口正常 end_session 且真跑过（rounds>0）时提示：异常收尾已有呼吸
+    残留一行；空口不要求写交代。summary.md 不存在时不提示（没有旧槽可被误当
+    上口交代）。"""
+    ends = facts.since(0, type="session_end", limit=2)
+    if len(ends) < 2:
+        return ""
+    prev, last = ends[0], ends[1]
+    if not str(last.get("stop_reason", "")).startswith("end_session"):
+        return ""
+    try:
+        rounds = int(last.get("rounds") or 0)
+    except (TypeError, ValueError):
+        rounds = 0
+    if rounds <= 0:
+        return ""
+    try:
+        smtime = (w / "summary.md").stat().st_mtime
+    except OSError:
+        return ""
+    changed = last.get("summary_changed")
+    if last.get("summary_injected") is not False and isinstance(changed, bool):
+        if changed:
+            return ""
+        return ("\n\n（本机提示：上一口的收尾记录（G2）显示 summary.md 从开场到"
+                "收口没有变化——上一口可能没写交代。）")
+    try:
+        prev_at = datetime.fromisoformat(
+            str(prev.get("at", "")).replace("Z", "+00:00")).timestamp()
+    except ValueError:
+        return ""
+    if smtime >= prev_at:
+        return ""
+    return ("\n\n（本机提示：summary.md 的 mtime 早于上一口开工（上一口开工晚于"
+            f"再上一口收尾 {prev.get('at', '?')}）——上一口可能没写交代。）")
+
+
 def opening() -> str:
     """开场白 = 索引一行 + 两段纯读拼装（纯读函数零副作用）。
     索引行只报 summary 真路径。**不报事实总数**（v2.9.118 撤：那个数看着就是
@@ -142,7 +191,9 @@ def opening() -> str:
     workspace/data/ 同名，实例里真有大脑把交代写丢进后者（ddb4 实测）。
     脏死一行（收件人失能判据，同信注入）：残留行晚于最近收尾行 = 上口没活到
     收口，信可能是上上口的——标注保质期，失忆者不知道自己脏死过。
-    不指存档路径：存档只在收口时写，没活到收口的那口在存档里不存在——只报这个事实。"""
+    不指存档路径：存档只在收口时写，没活到收口的那口在存档里不存在——只报这个事实。
+    交接一行（G1，v2.9.129）：上一口正常 end_session 但 summary.md 整段没动过
+    → 标「可能没写交代」（判据见 _summary_untouched_hint）；异常收尾不重复报。"""
     w = get_config().workspace_dir
     s = f"summary: {w / 'summary.md'} (写给下一口；覆盖写=新顶旧)"
     try:
@@ -165,4 +216,5 @@ def opening() -> str:
     if res and (end is None or res.get("n", 0) > end.get("n", 0)):
         s += (f"\n\n上口呼吸未正常收尾（残留 {res.get('age_s', '?')}s）"
               "——summary.md 可能过期；没活到收口的那口不落存档。")
+    s += _summary_untouched_hint(w)
     return s
```

## 工作树是否干净
```
On branch master
nothing to commit, working tree clean
```
