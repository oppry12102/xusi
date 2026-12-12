# 提案：过期交代可见化与已达信号指针（内核侧最小改动）

- 状态：**提案，未实施**（等裁决；本文件不含任何已落地改动）
- 基准：`~/work/xuseek2/xuseek2` HEAD `87386da`（`v2.10.38`）
- 提出：管理员（墟寻）
- 触发：2026-12-12 `agent-5040`（`v2.10.33`）两次跨口失忆事故的根因复盘（实证链条见 §四，可复算；核对 `v2.10.38` 缺口仍在）
- 性质：本提案只谈内核**怎么报出物理事实**；信办没办、写不写 `summary.md` 一律归大脑（见 §三）

---

## 一、问题（可复算，非观点）

1. **「送达即永久消费」与「是否写入交接」解耦，失忆窗口零可见性**：
   - 现行送达契约（`delivery.py`、`agent.py:424,662`）：只要模型回过话并调用 `end_session`，`session_end.delivered_n` 永久推进，本口送达的信号（`mail`/`bell`/自注册唤醒行）**永不再重送**。
   - 只要大脑在收到信的那一口里因合理原因未更新 `summary.md`（例如等主人确认后再改文件、或紧急 `end_session(restart=true)` 先停再说），下一口就彻底失去该信号的入口。
2. **正常收口但未更新 `summary.md` 时，开场白隐瞒「过期」事实**：
   - `daemon_facts.py:178-179,232-234` 对「脏死」已有先例：**「失忆者不知道自己脏死过」**，故残留行晚于末条收尾行时注入一句 `上口呼吸未正常收尾——summary.md 可能过期`。
   - 但当上一口是**正常 `end_session`** 却根本没动 `summary.md`（`summary.md` 的 `mtime` 早于上一口 `session_start.at`，或早于上一口已送达信号的 `at`）时，`daemon_facts.opening()` 完全静默，仍把陈旧的 `summary.md` 标为 `上口交代（自述/计划·非事实源 · <mtime>）` 端给下一口。
   - `v2.10.37`（`docs/proposal-fact-single-source.md`）加了性质标注与 UTC 时间头，**没有消除此缺口**：一来未明示 `mtime < 上口 session_start`，二来若旧交代刚被洗白为当日时间（见 §四第 2 次失忆），仅看时间戳根本看不出上一口漏写。
3. **`facts_tail()` 缺省混排高频 `llm_subcall`，大脑主动回账也容易擦肩而过**：
   - `facts.db` 单表按 `n` 线性递增，每轮 `llm_subcall` 占全表行数 >90%。
   - `tools/facts_tools.py:74,87` 的 `type` 参数描述仅写 `"可选事实类型过滤"`，未点明高频 `llm_subcall` 占位与常用类型示例；实证中 5040 在 10:08 主动调 `facts_tail(limit=25)`，返回起点为 `n=1362`，与管理员来信 `n=1360` **仅差 2 行**错过。
4. **`end_session` 工具描述残留已退役参数（现存文档 bug）**：
   - `tools/meta.py:204` 仍写着 `description="结束本次会话并预约下次唤醒（summary/stop/restart）。"`——`summary` 参数早在 v2.9.28 已退役，既误导模型以为交接在 `end_session` 里，也未提示「未写 `summary.md` 即结束/重启将不再重送本口信号」。

---

## 二、内核最小改动（三处，共约 20 行）

不动 `delivery.py` 送达语义、不动 `agent.py` 主循环、不动 `facts.py` / `facts.db` 表结构、不增新工具与新配置项。

### ① 核心修复：`xuseek/daemon_facts.py` `opening()`（约 16 行，纯读零副作用）

在 `opening()` 里补齐与「脏死一行」完全同构的两个机械物理事实：

1. **事实 A（标注 `summary.md` 早于上一口）**：
   - 读 `prev_start = facts.last_of_type("session_start")`（`opening()` 在新会话记 `session_start` 之前执行，取到的即上一口起点）。
   - 若 `summary.md` 存在且 `summary_at < prev_start["at"]`，把原包装头：
     ```text
     上口交代（自述/计划·非事实源 · {summary_at}）：
     ```
     如实改为：
     ```text
     上口交代（自述/计划·非事实源 · 写于 {summary_at}，早于上一口 {prev_start_at}，上一口未更新）：
     ```
   - 若 `summary_at >= prev_start_at`（正常更新过），输出与现行 `v2.10.38` **逐字节一致**。

2. **事实 B（附 1 行「晚于 `summary.md` 且已送达」的信号指针，不重送正文）**：
   - 仅当 `summary.md` 存在且 `end = facts.last_of_type("session_end")` 含整数 `delivered_n > 0` 时执行；
   - 对 `delivery.types()`（`mail`/`bell`/自注册唤醒行，同权无特权）逐类读 `facts.since(0, type=t, limit=10, tail=True)`（走既有 `idx_facts_type` 索引，毫秒级，零改 `facts.py`），筛出满足 **`n <= delivered_n` 且 `at > summary_at`** 的行；
   - 按 `n` 升序排列，仅在命中非空时附 **1 行指针**（最多列最近 5 条，超出标总数）：
     ```text
     晚于 summary.md 且已送达的信号（不重送）：mail #1360（2026-12-12T02:04:24Z）——回看请用 facts_since(n=1359, type="mail")
     ```

#### 参考实现草稿（`daemon_facts.py:194-235` 局部）

```python
    summary_at = ""
    if not _summary_err and letter.strip():
        try:
            summary_at = clock.iso_epoch((w / "summary.md").stat().st_mtime)
        except OSError:
            summary_at = ""
        prev_start = facts.last_of_type("session_start")
        prev_start_at = str(prev_start.get("at") or "") if prev_start else ""
        if len(letter) > delivery.INJECT_MAX_CHARS:
            s += (f"\n\n上口交代未注入（summary.md 当前 {len(letter)} 字符 > "
                  f"{delivery.INJECT_MAX_CHARS}；全文：{w / 'summary.md'}）")
        elif summary_at and prev_start_at and summary_at < prev_start_at:
            s += (f"\n\n上口交代（自述/计划·非事实源 · 写于 {summary_at}，"
                  f"早于上一口 {prev_start_at}，上一口未更新）：\n{letter}")
        else:
            s += (f"\n\n上口交代（自述/计划·非事实源 · {summary_at or '?'}）：\n{letter}")
    ...
    # 晚于 summary.md 且已送达的信号指针（只给行号，不重送正文；查账失败不炸开场）
    _dn = end.get("delivered_n") if end else None
    if summary_at and isinstance(_dn, int) and _dn > 0:
        try:
            _after: list[dict] = []
            for _t in delivery.types():
                for _r in facts.since(0, type=_t, limit=10, tail=True) or []:
                    if int(_r.get("n") or 0) <= _dn and str(_r.get("at") or "") > summary_at:
                        _after.append(_r)
            if _after:
                _after.sort(key=lambda r: int(r.get("n") or 0))
                _shown = _after[-5:]
                _items = "、".join(
                    f"{r['type']} #{r['n']}（{r.get('at', '?')}）" for r in _shown
                )
                _more = f"（共 {len(_after)} 条，仅列最近 5 条）" if len(_after) > 5 else ""
                _n0 = max(0, int(_shown[0]["n"]) - 1)
                _types = {r["type"] for r in _shown}
                _hint = (f'facts_since(n={_n0}, type="{next(iter(_types))}")'
                         if len(_types) == 1 else f"facts_since(n={_n0}, type=...)")
                s += f"\n\n晚于 summary.md 且已送达的信号（不重送）{_more}：{_items}——回看请用 {_hint}"
        except Exception:
            pass
```

#### 六类边界场景校验

| 场景 | 判据 `n <= delivered_n and at > summary_at` | 开场白表现 |
|---|---|---|
| 1. 收到信未写 `summary.md` 即正常 `end_session`（5040 09:14→09:22） | 命中 `#1027` | 标题标「早于上一口，未更新」+ 附 `mail #1027` 指针 |
| 2. 收到中途信未写 `summary.md` 即 `end_session(restart=true)`（5040 10:04→10:05） | 命中 `#1360` | 标题标「早于上一口，未更新」+ 附 `mail #1360` 指针 |
| 3. 先写了 `summary.md`，尾轮又收到中途信后直接收口 | 命中该尾轮信 | 标题正常 + 仍附该晚到信指针（不会因先写过文件漏报） |
| 4. 休眠中刚到新信、尚未送达（`n > delivered_n`） | **不命中** | 由 `delivery.take()` 正常送达全文，无重复 |
| 5. 正常处理来信并更新 `summary.md`（`at <= summary_at`） | **不命中** | 与 `v2.10.38` 逐字节一致，零噪声 |
| 6. 无事巡检醒来、无新信、未动 `summary.md` 直接回睡 | **不命中** | 仅标题如实标写于时间，无多余信号行 |

### ② 清掉工具描述残留 bug：`xuseek/tools/meta.py:204`（1 行）

- 改前：
  ```python
  description="结束本次会话并预约下次唤醒（summary/stop/restart）。",
  ```
- 改后：
  ```python
  description="结束本次会话并预约下次唤醒（sleep_seconds/stop/restart；跨口交接须先写 workspace/summary.md，下口不再重送本口已达信号）。",
  ```

### ③ 补清账本读工具 `type` 提示：`xuseek/tools/facts_tools.py:74,87`（2 行字符串，零行为变更）

- `facts_since` / `facts_tail` 的 `type` 参数描述从 `"可选事实类型过滤"` 改为：
  ```python
  "可选事实类型过滤（如 mail/outbox/session_end；不填会包含高频 llm_subcall）"
  ```

---

## 三、内核明确不做与交付前自复审（砍掉了什么）

按「本质 / 简单 / 解耦 / 能让 LLM 做就让 LLM 做」自审后，**主动砍掉 4 个更重的备选**：

| 已否决备选 | 否决理由 |
|---|---|
| 未更新 `summary.md` 时拦截 `end_session` 或拒绝推进 `delivered_n` | 破坏无事巡检直接休眠的正常路径；且对「已阅无需改 `summary.md`」的信会导致反复重送死循环。机器不替大脑判「该不该写交接」 |
| 给 `end_session` 恢复 `summary` 参数 | 违背 v2.9.28「文件直写」单一真源，重新制造两套交接面 |
| 在开场白里重注入未落 `summary.md` 的信件正文 | 破坏「每条信号只送一次」原则；长期不改 `summary.md` 的实例会每口上下文膨胀。只给 1 行行号指针（上限 5 条），回不回看由 LLM 自己定 |
| 改 `facts_tail()` 缺省过滤 `llm_subcall` 或把遥测拆表 | 破坏既有单表契约与遥测调用方；开场白直接给指针 + 描述点明 `type` 过滤已够用，不必动查询语义与表结构 |

---

## 四、事故链条（可复算，用于验证本提案是否打在点上）

以下事实行全部取自 `compshare-215` 上 `agent-5040/data/facts.db` 与 `events.jsonl`（2026-12-12 北京时间 = UTC+8）：

### 第 1 次失忆（`#1027` 消失）
```text
12-09 16:34Z  summary.md 最后写入（票务定规 #959）
12-12 01:14:02Z  n=1027 mail（admin：改任务为 Qwen4 本地服务）
      01:14:04Z  sess 20261212T011404Z 开工，delivered(start) → 1027
      01:14–01:21 33 轮，回信草拟新使命等确认，未改 BOOT.md 与 summary.md
      01:21:15Z  n=1067 session_end（end_session，delivered_n=1027）
      01:22:15Z  sess 20261212T012215Z 开工：
                 - #1027 已消费不再重送
                 - opening() 原样贴 12-09 的 summary.md，无过期提示、无 #1027 指针
      01:22:31Z  大脑以为上口就是 12-09，抄旧内容覆盖写出 2026-12-12T01:22Z 的 summary.md（旧交代被洗白）
```

### 第 2 次失忆（`#1360` 消失，主动回账差 2 行错过）
```text
12-12 02:03:57Z  sess 20261212T020357Z 开工
      02:04:24Z  n=1360 mail（admin：紧急提醒 + 主人两条裁定）
      02:04:26Z  delivered(mid) → 1360
      02:04:59Z  模型回「收到紧急来信」后直接 end_session(sleep_seconds=0, restart=true)，未写 summary.md
                 n=1363 session_end（end_session，delivered_n=1360）
      02:05:04Z  重启后 sess 20261212T020504Z 开工：
                 - #1360 已消费不再重送
                 - opening() 贴 01:22:31Z 被洗白过的 summary.md，零提示
      02:08:54Z  大脑主动调 facts_tail(limit=25) 回账——返回起点为 n=1362（llm_subcall），
                 因 4 分钟内 18 条 llm_subcall + 6 条生命周期行占位，距 n=1360 仅差 2 行错过
      02:09–02:39 两口 70+ 轮全部退回维护即将撤除的旧 RAG 服务
```

**套用本提案后的反事实核演**：
- 在 `01:22:15Z`：`opening()` 标出「写于 `2026-12-09T16:34Z`，早于上一口 `2026-12-12T01:14:04Z`，上一口未更新」并附 `mail #1027` 指针 → 阻断把 12-09 洗白为今天。
- 在 `02:05:04Z`：`opening()` 标出「写于 `2026-12-12T01:22:31Z`，早于上一口 `2026-12-12T02:03:57Z`，上一口未更新」并附 `mail #1360` 指针 → 无需盲调 `facts_tail(25)`，直接 `facts_since(n=1359, type="mail")` 取回全文。

---

## 五、三问（内核最小正确性判据）

- **是不是最小正确集？** 是。①与既有脏死提示同构，补齐「已送达却无交代」这一实证盲区；②修复已退役参数留在工具描述里的事实错误；③仅补 1 句参数说明。零新机制、零新状态、零新接口。
- **能不能让 LLM 做？** 已经把全部决策留给 LLM——内核只报 `mtime < prev_start` 与晚于 `summary.md` 的已达信号行号，回不回看、办不办、改不改 `summary.md` 全由 LLM 决定；没有这行物理事实，LLM 睁眼根本无从得知漏过信。
- **成熟了能吸收？** 本身即最小 bugfix 级改动，合入后无需额外迁移或配套技能。

---

## 六、验收（怎么算改好了）

1. **单测补 6 例**（`tests/test_daemon_facts.py` 或现有开场测试）：精确覆盖 §二表格中全部 6 类场景（含「先写 `summary.md` 后到中途信」「多条超 5 条截断显示总数」「`summary.md` 不存在时不报错不刷屏」「`facts.db` 读异常不炸开场」）。
2. **工具描述检查**：`end_session` schema description 不再出现残留 `summary` 参名；`facts_tail`/`facts_since` `type` 描述含 `llm_subcall` 提示。
3. **回归门禁**：正典仓 `selftest` 全绿 + 黑盒 `e2e` 全绿（核对现有断言是否依赖旧开场白精确字符串）。

---

## 七、待裁决

1. **指针覆盖范围**：按 `delivery.types()`（`mail` + `bell` + 自注册唤醒，保持信号同权、上限 5 条仅 1 行，**推荐**），还是仅列 `mail`（更安静，但漏掉自注册/门铃）？
2. **展示上限**：最近 5 条（1 行）是否合适？
3. **发布节奏**：批准后是否在正典仓 `~/work/xuseek2/xuseek2` 实施、跑通 `selftest + e2e` 后先攒正典仓（按既定节奏暂不打包发 share）？

---

## 八、关联

- 先例：`v2.9.118`（信号直达，撤开场事实总数）、`v2.10.18`（非正常收尾报上口结局）、`v2.10.37`（`docs/proposal-fact-single-source.md`，事实单源：上口交代标性质 + UTC 时间头）。
- 并行参考：`docs/kernel-v2.10.38-review-recommendation.md`（未涉及本提案三处）。
