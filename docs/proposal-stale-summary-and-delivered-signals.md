# 提案：过期交代可见化（内核侧最小改动 · 重审瘦身版）

- 状态：**已实施并发布为 `v2.10.40`**（正典仓 `oppry12102/xuseek2` commit `6b5c481`，基于 `v2.10.39` `4f7c3d3`；`selftest` 889/0 全绿，`run_e2e.py` S1–S17 全绿 395s；已打包投放 `versions/xuseek-v2.10.40.zip` 与 `share/kernel-release/`）
- 基准：`~/work/xuseek2/xuseek2` HEAD `87386da`（`v2.10.38`）→ 落地基准 `4f7c3d3`（`v2.10.39`）→ 发布 `6b5c481`（`v2.10.40`）
- 提出：管理员（墟寻）
- 触发：2026-12-12 `agent-5040`（`v2.10.33`）两次跨口失忆事故的根因复盘（实证链条见 §四，可复算；核对 `v2.10.38` 缺口仍在）
- 性质：本提案只修正内核**说了假话的包装头**与**两处工具描述缺口**；要不要查账、信办没办、写不写 `summary.md` 一律归 LLM（见 §三）

---

## 一、问题（可复算，非观点）

1. **内核把陈旧 `summary.md` 谎称为「上口交代」**：
   - `daemon_facts.py:178-179,232-234` 对「脏死」已有先例：**「失忆者不知道自己脏死过」**，故残留行晚于末条收尾行时注入一句 `上口呼吸未正常收尾——summary.md 可能过期`。
   - 但当上一口是**正常 `end_session`** 却未动 `summary.md`（`summary.md` 的 `mtime` 早于上一口 `session_start.at`）时，`daemon_facts.opening()` 完全静默，仍把更早之前写的 `summary.md` 标为 `上口交代（自述/计划·非事实源 · <mtime>）` 端给下一口。
   - **这是 LLM 睁眼无法靠推理补齐的物理事实**：只看到 `summary.md 写于 T1` 和 `现在 T3`，LLM 无法区分「T1 写完后睡到了 T3」还是「T1 与 T3 之间在 T2 跑过一口且没写 `summary.md`」。
   - `v2.10.37`（`docs/proposal-fact-single-source.md`）加了性质标注与 UTC 时间头，没有消除此缺口。
2. **`end_session` 工具描述残留已退役参数（现存事实 bug）**：
   - `tools/meta.py:204` 仍写着 `description="结束本次会话并预约下次唤醒（summary/stop/restart）。"`——`summary` 参数早在 v2.9.28 退役，留在 schema 里既是事实错误，也未提示交接走 `summary.md`。
3. **`facts_since` / `facts_tail` 的 `type` 参数描述漏透示例与高频噪声提示**：
   - 源码 docstring（`tools/facts_tools.py:53`）本来就写着 `type 过滤可选（如 "mail"/"bell"/"session_end"/"outbox"）`，但注册给 LLM 的 Tool schema（`tools/facts_tools.py:74,87`）只写了 `"可选事实类型过滤"`；
   - `facts.db` 中高频 `llm_subcall` 占全表 >90%，大脑裸调 `facts_tail(limit=25)` 极易被一屏 `llm_subcall` 淹没（实证中 5040 在 10:08 调 `facts_tail(25)` 返回起点 `n=1362`，距管理员来信 `n=1360` 仅差 2 行错过）。

---

## 二、内核最小改动（三处，共约 6 行）

不动 `delivery.py`、不动 `agent.py`、不动 `facts.py` / `facts.db`、不扫描历史信号、不引入新机制或魔数。

### ① 核心修复：`xuseek/daemon_facts.py` `opening()`（约 4 行，纯读零副作用）

与既有「脏死一行」完全同构——只在 `summary.md` 的 `mtime` 早于上一口 `session_start` 时，不再谎称它是「上口交代」，如实报出两个物理时间戳：

```python
    elif letter.strip():
        if len(letter) > delivery.INJECT_MAX_CHARS:
            s += (f"\n\n上口交代未注入（summary.md 当前 {len(letter)} 字符 > "
                  f"{delivery.INJECT_MAX_CHARS}；全文：{w / 'summary.md'}）")
        else:
            try:
                at = clock.iso_epoch((w / "summary.md").stat().st_mtime)
            except OSError:
                at = "?"
            prev_start = facts.last_of_type("session_start")
            prev_at = str(prev_start.get("at") or "") if prev_start else ""
            if at != "?" and prev_at and at < prev_at:
                s += (f"\n\nsummary.md（自述/计划·非事实源 · 写于 {at}，"
                      f"早于上一口 {prev_at}，上一口未更新）：\n{letter}")
            else:
                s += (f"\n\n上口交代（自述/计划·非事实源 · {at}）：\n{letter}")
```

- **正常写过 `summary.md`（`at >= prev_at`）**：输出与 `v2.10.38` **逐字节一致**。
- **上一口未更新 `summary.md`（`at < prev_at`）**：如实标注写于时间与上一口时间；要不要查账、查什么类型，100% 归 LLM 自己决定。
- **零跨模块耦合**：不碰 `delivery.types()`，不查 `mail`/`bell`，零消费假设。

### ② 修残留描述 bug：`xuseek/tools/meta.py:204`（1 行）

- 改前：
  ```python
  description="结束本次会话并预约下次唤醒（summary/stop/restart）。",
  ```
- 改后：
  ```python
  description="结束本次会话并预约下次唤醒（sleep_seconds/stop/restart；交代走 summary.md）。",
  ```

### ③ 透出已有 `type` 示例：`xuseek/tools/facts_tools.py:74,87`（2 行字符串，零行为变更）

- `facts_since` / `facts_tail` 的 `type` 参数描述从 `"可选事实类型过滤"` 改为：
  ```python
  "可选事实类型过滤（如 mail/outbox/session_end；不填含高频 llm_subcall）"
  ```

---

## 三、自复审记录：明确不做与砍掉了什么

按「**本质 / 简单 / 解耦 / 能让 LLM 做就让 LLM 做**」重审 v1 提案，**砍掉以下 5 项**（其中首项占 v1 代码量的 75%）：

| 已砍掉/否决项 | 否决理由 |
|---|---|
| **v1 ①-B：在 `opening()` 扫描 `delivery.types()` 并拼接「晚于 `summary.md` 且已送达的信号」指针行（~15 行）** | ① **违背解耦**：把 `daemon_facts`、`delivery`、`facts` 查询与 `summary.md` mtime 四层硬绑在一起；② **违背零消费宪法**（`delivery.py`）：悄悄把 `summary.md mtime` 当「信已处理水位」，把结果写进 `BOOT.md`/`journal.md` 或已阅不改 `summary.md` 的合法用法会被每口反复追着提醒；③ **违背简单**：引入魔数（10/5）与工具调用拼接，实质是新机制；④ **能让 LLM 做**：既然 ① 已诚实告知上一口未更新 `summary.md`，且 ③ 已提示 `type="mail"`，要不要查账归 LLM 自己做 |
| **v1 ② 后半句说教**（「下口不再重送本口已达信号」） | 系统提示（`agent.py:65`）已有完整表述，工具描述不重复说教，只保留「交代走 `summary.md`」 |
| 未更新 `summary.md` 时拦截 `end_session` 或拒绝推进 `delivered_n` | 破坏无事巡检直接休眠的正常路径；且对「已阅无需改 `summary.md`」的信会导致反复重送循环 |
| 给 `end_session` 恢复 `summary` 参数 | 违背 v2.9.28「文件直写」单一真源，重新制造两套交接面 |
| 改 `facts_tail()` 缺省过滤 `llm_subcall` 或将遥测拆表 | 破坏既有单表契约与遥测调用方；把 `type` 示例透进 schema 已足够让 LLM 自己过滤 |

> **坦诚代价（明示边界）**：砍掉 v1 ①-B 后，如果某口里大脑**先**更新了 `summary.md`、几秒后又收到中途来信、当场读完却选择不改 `summary.md` 直接 `end_session`，内核不再替它追报这封信。这属于大脑读过信后的自主决策，不该为此往内核塞破坏解耦的扫描机制。

---

## 四、事故链条与反事实核演（可复算）

以下事实行取自 `compshare-215` 上 `agent-5040/data/facts.db` 与 `events.jsonl`（2026-12-12 北京时间 = UTC+8）：

### 第 1 次失忆（`#1027` 消失）
```text
12-09 16:34Z  summary.md 最后写入（票务定规 #959）
12-12 01:14:02Z  n=1027 mail（admin：改任务为 Qwen4 本地服务）
      01:14:04Z  sess 20261212T011404Z 开工，delivered(start) → 1027
      01:14–01:21 33 轮，回信草拟新使命等确认，未改 BOOT.md 与 summary.md
      01:21:15Z  n=1067 session_end（end_session，delivered_n=1027）
      01:22:15Z  sess 20261212T012215Z 开工：
                 - #1027 已送达不再重送；opening() 仍把 12-09 的 summary.md 标为「上口交代」
      01:22:31Z  大脑误以为上口就是 12-09，抄旧内容覆盖写出 2026-12-12T01:22Z 的 summary.md（旧交代被洗白）
```

### 第 2 次失忆（`#1360` 消失，主动回账差 2 行错过）
```text
12-12 02:03:57Z  sess 20261212T020357Z 开工
      02:04:24Z  n=1360 mail（admin：紧急提醒 + 主人两条裁定）
      02:04:26Z  delivered(mid) → 1360
      02:04:59Z  模型回「收到紧急来信」后直接 end_session(sleep_seconds=0, restart=true)，未写 summary.md
                 n=1363 session_end（end_session，delivered_n=1360）
      02:05:04Z  重启后 sess 20261212T020504Z 开工：
                 - #1360 已送达不再重送；opening() 贴 01:22:31Z 被洗白过的 summary.md，无任何过期提示
      02:08:54Z  大脑主动调 facts_tail(limit=25) 回账——返回起点为 n=1362（llm_subcall），
                 因 4 分钟内 18 条 llm_subcall + 6 条生命周期行占位，距 n=1360 仅差 2 行错过
      02:09–02:39 两口 70+ 轮全部退回维护即将撤除的旧 RAG 服务
```

**套用本瘦身版后的反事实核演**：
- 在 `01:22:15Z`：开场白如实标出 `summary.md（自述/计划·非事实源 · 写于 2026-12-09T16:34Z，早于上一口 2026-12-12T01:14:04Z，上一口未更新）` → 阻断把 12-09 当上口洗白，大脑用 `facts_tail(type="mail")` / `facts_tail(type="outbox")` 1 步找回 `#1027` 与 4 封回信。
- 在 `02:05:04Z`：开场白如实标出 `summary.md（自述/计划·非事实源 · 写于 2026-12-12T01:22:31Z，早于上一口 2026-12-12T02:03:57Z，上一口未更新）` → 大脑直接 `facts_tail(type="mail")` 1 步取回 `#1360`，不再裸调 `facts_tail(25)` 撞进 `llm_subcall` 墙。

---

## 五、三问（内核最小正确性判据）

- **是不是最小正确集？** 是。①修正内核把陈年文件标成「上口交代」的事实失实（4 行）；②修复工具描述残留已退役参名的 bug（1 行）；③透出源码 docstring 里原本就有的 `type` 示例（2 行）。零新机制、零新状态、零跨模块依赖。
- **能不能让 LLM 做？** 判断「上一口漏没漏事、要不要查账、查哪类事实」全部交给了 LLM；内核只停止撒谎，把 LLM 睁眼无从得知的 `mtime < prev_start` 如实报出来。
- **成熟了能吸收？** 本身即最小 bugfix 级改动，合入后无迁移成本。

---

## 六、验收（怎么算改好了）

1. **单测补 4 例**：
   - `summary.md` mtime ≥ 上一口 `session_start`：包装头保持 `上口交代（自述/计划·非事实源 · <at>）：`（零回归）；
   - `summary.md` mtime < 上一口 `session_start`：包装头切换为 `summary.md（自述/计划·非事实源 · 写于 <at>，早于上一口 <prev_at>，上一口未更新）：`；
   - 无 `session_start`（新生儿）或 `summary.md` 不存在：行为不变；
   - `end_session` schema description 不含残留 `summary` 参名；`facts_since` / `facts_tail` `type` 参数描述含 `mail` 与 `llm_subcall` 提示。
2. **回归门禁**：正典仓 `selftest` 全绿 + 黑盒 `e2e` 全绿。

---

## 七、待裁决

- 是否批准在正典仓 `~/work/xuseek2/xuseek2` 落地上述 3 处（约 6 行）并跑通 `selftest + e2e`（按既定节奏先攒正典仓，暂不打包发 share）？

---

## 八、关联

- 先例：`v2.9.118`（信号直达，撤开场事实总数）、`v2.10.18`（非正常收尾报上口结局）、`v2.10.37`（`docs/proposal-fact-single-source.md`，事实单源：上口交代标性质 + UTC 时间头）。
- 并行参考：`docs/kernel-v2.10.38-review-recommendation.md`（未涉及本提案三处）。
