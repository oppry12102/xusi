# 读者走了，字段跟着走——`abnormal_end` 退役（内核修改建议）

> 状态：**建议（待评审）** · 2026-11-27 · 源头：`proposal-unstated-default-v2.9.57.md` §2.6 的
> 待裁项；依据是代码触点、git 历史与舰队只读核实
> 本文回答三件事：①`abnormal_end` 是什么、为什么现在该删；②删哪几行、随行契约是什么；
> ③哪些取舍是明知的。
> 前提：没表态归一落地。归一不落地，daemon 仍按它路由间隙，本文不成立。
> 标准：简单、解耦、不为安全过度设计、能让 LLM 做就让 LLM 做。

## 0. 一句话结论

`abnormal_end` 是会话结果里的一个布尔，为「daemon 不靠散文认异常终局」而生。自仓库
起点可考，它的读者全在 daemon 里，全是「异常终局走另一条路」的机制；读者每退役一个，
它就轻一分。没表态归一撤掉最后一个：生产里只剩五处写入、零处读取。改法是减法：连
字段带「什么算异常终局」这个定义一起删，结局只住 `stop_reason` 一处。

| # | 待定夺的点 | 裁决 | 依据 |
|---|---|---|---|
| 1 | `abnormal_end` 字段 | **删（减法）** | 生产读者清零（§1.2）；舰队无读者（§1.4） |
| 2 | 「什么算异常终局」的机器定义 | **随之消失** | 机器不再按结局路由；这张表本来就要人守（§1.3） |
| 3 | 旧存档里的 `result.abnormal_end` | **不动** | 存档是历史，照读；新存档不再带 |
| 4 | 与归一的落地次序 | **同一版，紧跟归一** | 不留「字段已无读者」的中间态（§6） |

## 1. 诊断

行号取 `b900613`。

### 1.1 一个为读者而生的字段

| 位置 | 角色 |
|---|---|
| `agent.py:285` | 初值 `abnormal = False` |
| `agent.py:315` | llm_error 分支置 `True` |
| `agent.py:523` | session_crash 分支置 `True` |
| `agent.py:539` | 进结果字典：`"abnormal_end": abnormal` |
| `daemon.py:221` | 预检区崩溃的兜底字典置 `True` |
| `daemon.py:226` | **唯一的生产读者**（`_gap_after`） |
| `selftest.py:3030`、`:4494` | 两条断言 |

它进会话存档的 `result`，不在 `session_end` 行上。

来历：v2.8.72 之前，daemon 靠匹配 `stop_reason` 的文字前缀认异常终局。那次审查认定
措辞一改分类就丢，于是把分类收进 agent 的出口分支、以布尔递给 daemon
（`opening-as-state.md` §六：「abnormal_end 布尔直置（散文分类解耦）」）。它的全部用途
是给 daemon 一个不靠散文的路由信号。

### 1.2 它一生的读者

| 时期 | 读者 | 用途 | 结局 |
|---|---|---|---|
| 仓库起点（v2.7.98）可考起 | daemon 间隙路由 | 异常终局走平间隙 | v2.9.57 改成倍升；没表态归一撤掉 |
| v2.8.75–76 | daemon 交付点闸 | 异常收尾不推进交付点 | v2.8.77 交付点整层退役 |
| v2.9.54–55 | daemon 间隙路由 | 守卫击杀报异常终局 | v2.9.56 随守卫撤回 |

三个读者的共同点：都是「异常终局走另一条路」。前两次机制退役时没有顺手删它，因为
间隙路由还在读。归一之后，再没有下一个了。

### 1.3 定义本身是需要人守的断言

按 `proposal-trivially-true.md` §1 的测试：这个字段陈述的是「这口会话算异常终局」，
一句话要对每一类结局负责。

| 结局 | `stop_reason` | 算不算异常终局 | 为它改过 |
|---|---|---|---|
| llm_error / session_crash | `llm_error: …` / `session_crash: …` | 算 | — |
| 预算墙到顶 | `max_rounds(…)` / `max_context_tokens(…)` | 不算 | — |
| 外部取消 | `cancelled（外部取消）` | 不算 | v2.9.57 提案 §九 专门写了一句订正 |
| 守卫击杀 | `idle_loop_guard（…）` | 先不算，后改成算 | v2.9.54 改成算，v2.9.56 随守卫撤回 |

归一之后机器不再按结局路由，也就不再需要这张表。字段留着，表就还得有人守。

### 1.4 归一之后谁还能看到它

- **观测台**：列表口读 `session_end` 行，页面只用到 `at`、`rounds`、`stop_reason`。详情口
  `/v1/sessions/{id}` 把存档原样返回（管理员 token），人能在原始 JSON 里看见它。
- **大脑**：读的是 `session_end` 行（`facts_since` / `facts_tail`）。这一行从来没有
  这个字段——对大脑来说它不存在。
- **舰队**（2026-11-27 只读核实：在 17 个实例的大脑工作区里按文件名搜标识符，只取
  文件名与计数）：代码与文档类文件提到它的只有 5290 的三份——一份内核备份
  （`daemon.py`、`selftest.py`）和一篇笔记。其余命中是内核备份文件与会话存档副本，
  是数据不是读者。17 个实例在跑的内核副本里，它的出现行数完全一致（`agent.py` 1、
  `daemon.py` 2、`selftest.py` 3）：没有任何实例的本地改动给它加过读者。

## 2. 修法：连字段带定义一起删

新概念 0。

### 2.1 agent.py

```diff
         # 出口纪律：每条 break/except 路径都先定 stop_reason 再断——无初始默认，
         # 漏设即 NameError→session_crash（诚实可见），不会谎报「LLM 声明完成」
-        abnormal = False  # 结构化结局：异常结束 = 大脑未表态（llm_error/session_crash）
 ...
                 stop_reason = f"llm_error: {e}"
-                abnormal = True
 ...
         stop_reason = f"session_crash: {e}"
-        abnormal = True
 ...
     result = {
         "session_id": session_id,
         "stop_reason": stop_reason,
-        # 结构化结局：异常结束 = 大脑未表态（llm_error/session_crash 分支直置，
-        # 不对 prose 做前缀匹配——措辞改了分类不丢；daemon 不按它路由间隙）
-        "abnormal_end": abnormal,
```

出口纪律那段注释留着——它说的是 `stop_reason`，而且从此只说一件事。

### 2.2 daemon.py

```diff
             return {"stop_reason": f"session_crash: {e}",
                     "requested_sleep_seconds": None,
-                    "abnormal_end": True,
                     "rounds": 0}
```

### 2.3 随行契约测试

- **selftest，总数不变（699）**：`:3030` 那条断言由「`abnormal_end` 为真」改成负钉
  「结果里没有并行的结局字段」；`:4494` 去掉一个子句，它把守的崩溃字典仍由
  `stop_reason` 前缀断言。

  ```diff
  -        check("结构化结局 abnormal_end（分类学只住 agent.py 一处；daemon 不按结局路由间隙）",
  -              r_to.get("abnormal_end") is True)
  +        check("结局只住 stop_reason：结果里没有并行的 abnormal_end（daemon 不按结局路由，分类没有机器读者）",
  +              "abnormal_end" not in r_to)
  ...
               r_exit["stop_reason"].startswith("session_crash")
  -              and "sys.exit" in r_exit["stop_reason"]
  -              and r_exit.get("abnormal_end") is True)
  +              and "sys.exit" in r_exit["stop_reason"])
  ```

  负对照不必另跑：现版自己的 `:3030` 断言的正是字段在场，同一份结果上不可能同时
  满足两条。
- **e2e，不加场景**：这次没有进程级行为变化。现有断言（含归一提案的 S12）本来就是
  按 `stop_reason` 前缀写的。

### 2.4 契约注释与现状文档

- 随代码删除的两段注释（`agent.py:285`、`:537-539`）。
- `docs/api.md:45` 只写「单个会话完整记录（messages + result）」，不列字段，不动。
- `opening-as-state.md` §六演化史与各提案里的记述是历史，不动。
- 归一提案 §2.3「『结构化结局分类学只住 agent.py 一处』字面成立」一句，随本文改为
  「结局不再是机器要分类的东西」。

**按几个角度**：

- **简单**：结局的表示从两处收成一处。
- **解耦**：agent 的出口分支只负责一句 `stop_reason`；daemon 只负责「有没有合法的
  sleep」。两边之间不再传递一个分类。
- **每物一窝**：`stop_reason` 是结局的唯一住所，前缀是出口分支自己写的常量。
- **不为安全过度设计**：没有为「将来可能有人要」留字段。
- **让 LLM 做**：上口算不算异常、要不要因此改变做法，是大脑的判断；它读的
  `stop_reason` 带着原因，是那个布尔的超集。

## 3. 实测

本机实跑，2026-11-27。原型 = `b900613` + 归一补丁 + 本文补丁（干净副本，未动仓库
检出）。

| 副本 | selftest | e2e | 结论 |
|---|---|---|---|
| 归一原型（不删字段） | 699 项，失败 0 | 全部通过（313s） | 基线，见归一提案 §4 |
| **归一 + 本文** | **699 项，失败 0** | **全部通过（314s），EXIT=0** | — |

字段确实没了，而且是真进程写出来的：e2e 那一跑落盘 34 份会话存档，含 `abnormal_end`
的为 0。唯一一份 llm_error 收场的存档，`result` 的键是 `context_tokens`、`elapsed_s`、
`ended_at`、`failed_cost_est_cny`、`final_summary`、`max_context_tokens`、
`requested_sleep_seconds`、`restart_requested`、`rounds`、`session_id`、`started_at`、
`stop_reason`、`stop_requested`、`total_cost_cny`、`total_tokens`——结局只剩
`stop_reason`（`llm_error: HTTP 500 …`），`requested_sleep_seconds` 为 `None`。

## 4. 没选的形态

| 形态 | 不选的理由 |
|---|---|
| 留作存档里的观测字段 | 一个无人读的字段带着「结构化结局」的注释，下一个读者会以为它承载着什么——v2.9.57 里的 `flat_gap()` 刚示范过（改了 docstring，没有调用方）；§1.3 那张表也还得有人守 |
| 挪上 `session_end` 行 | 行里已有 `stop_reason`，布尔是它的子集。加账本字段要登记、要定旧账缺字段时的读法，换来的只是「按结构筛」——眼下没有读者需要 |
| 存档里由 `stop_reason` 派生 | 第二种表示还在，定义还在，只是换了个算法 |
| 退役成 tripwire（读到即报错） | 宪法 §六退役纪律的先例都是 agent 可用的通道（工具参数、配置段）。这是存档 JSON 里的一个字段，没有读取口可拦；舰队核实没有 agent 读者（§1.4）——升级通知里一句即可 |

## 5. 取舍（明知的）

1. **存档 `result` 里少一个预计算的布尔。** 旧存档照带、照读，新存档不带。读存档的
   代码本来就要容忍字段缺席——同一目录里混着各版本写的存档。
2. **测试回到匹配 `stop_reason` 前缀。** v2.8.72 反对的是 daemon 的**路由**靠散文——
   分错类会改呼吸节律。测试断言用前缀无害：前缀是出口分支自己写的常量。
3. **「什么算异常终局」不再有机器定义。** 将来观测台要报异常率、或大脑要按结构筛，
   得先把这个定义立起来。那时连读者一起加，定义跟着读者一起受审。
4. **`stop_reason` 成了结局的唯一住所，而它是带自由文本尾巴的字符串**
   （`llm_error: {e}`）。这是现状，本文不改变它，也不为它加结构。

## 6. 范围与验收

- 改动面（相对归一原型）：`agent.py` −6、`daemon.py` −1、`selftest.py` +2/−3；生产
  代码净 −7 行。相对 `b900613`：生产代码 +32/−60，净 −28（归一原型是 −21）；
  13 个文件 +155/−108。
- 落地次序：与归一同一版，紧跟归一。不留「字段已无读者」的中间态。
- 不动：`stop_reason` 的写法与取值；`session_end` 行；会话存档的其余形状；观测台；
  `opening-as-state.md` §六。
- 三条单调箭头：
  1. **机器的语义职责不增**（减：不再定义「异常终局」）✓
  2. **大脑的能力面不减**（大脑读的 `session_end` 行从未带它；`stop_reason` 的信息是
     它的超集）✓
  3. **验证的覆盖不变浅**（selftest 改 1 钉为负钉；e2e 原有断言即按 `stop_reason`
     前缀）✓
- 机制预算制：新机制 0。
- 宪法对账：法律 3「每物一窝、单写路径」——结局只住 `stop_reason`；§六退役纪律——
  见 §4 末行。
- 关联：`proposal-unstated-default-v2.9.57.md`（前提，§2.6）；`proposal-trivially-true.md`
  §1（§1.3 的依据）；`proposal-converge.md` §1（「错位」类旧伤：分类留在了读者走掉的
  地方）；`opening-as-state.md` §六（来历）。

**收敛声明**：「会话结局」的表示自 v2.8.72 起有两处——`stop_reason` 与 `abnormal_end`
——本文收回一处。除非出现需要按结局路由的机器读者，不再给结局加第二个表示。

复现：原型补丁在评审机 `/tmp/xuseek_review_repro/proto_del_abnormal.patch`（临时目录），
能干净应用于 `b900613`。
