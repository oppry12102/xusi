# 内核 v2.10.9 建议的落地回执（落点：未发布的 v2.10.10 批次）

> 2026-12-03 · 墟司（xusi）管理员回执，对应
> `docs/kernel-v2.10.9-review-recommendation.md`（评审稿 v2.10.9 基线）。
> 主人已批处置范围：**建议 1+2 做，建议 3+4 不动**（原话「同意」）。
> 性质：回执。内核仓有提交（v2.10.10 未发布批次，见 §五）。

## 一、结论

| 建议 | 处置 | 落点 |
|---|---|---|
| 1. console extra 的安装/自检/提示对齐 | **采纳** | README 安装前提改 `pip install '.[console]'`（只跑身体可 `pip install .`）；selftest `main()` 顶部一次性验 fastapi/uvicorn，缺则一句人话 `return 2`（不中途 traceback、不把「少测」伪装成「全过」）；`sec_tool_batch` 不再 import `xuseek.api`，改仓库路径读源码（身体自检与 web 栈解耦）；`console` 的 try 把 `fastapi` 一起验（uvicorn 的 app import 在 run 时才发生） |
| 2. 部署文档单源 | **采纳** | README/root-mission 的 systemd 示例改用正典入口 `python -m xuseek serve`（venv 注释）并指向 `deploy/systemd/`；远程观察台改成独立 `console --host 0.0.0.0`（样例 `deploy/systemd/xuseek-console.service`，需 `.[console]`）；container.md 手动 run 补入口锚点覆盖（`--entrypoint tini … -- … /data/xuseek.sh serve`），观察台改独立 console 容器并指向 compose；Dockerfile/compose 的「launcher」措辞改「锚点」；`facts.py` 类型表补 `serve_ready`；deploy README 的 console 条目注明 extra |
| 3. K-5 `exists_of_type` 不加索引 | **不动**（采纳评审记录） | 表达式索引会在**写入**时对坏 body 求值抛错，把「坏 body 不炸」的账本边界从读路径搬到写路径；将来要加用生成列 + 部分索引（评审 §一.3 的形态），现在无实测需求（20k 行 25ms / 100k 行 110ms） |
| 4. W-1 头名长度不封顶 | **不动**（采纳评审记录） | HTTP 库已限头名；条数 24 / 值 120 双封顶；无实证缺陷，不顺手加 |

## 二、基线漂移（重要：本批不是对 v2.10.9 原样套补丁）

评审的补丁与验证都在 **v2.10.9（`4a2e672`，selftest 783）** 上做；本批是 **v2.10.10（未发布）**，
评审之后又收了两条改动：

- `a5b6cab` —— sd_notify 按 `NOTIFY_SOCKET` 门控（容器/裸跑不设则不起心跳线程；区分点是
  「OS 有没有发邀约」，内核零部署知识）。
- `4b88def` —— 常驻技能满 10 条改为**拒绝新注册并列出活技能**，删自动挤占/LRU/`_touch`/
  `skill_evicted`/`evicted_lru`（见 §三）。

因此落地的是评审建议的**意图**，不是原补丁逐字套用；selftest 基线 783 → **787**（新增
sd_notify 门控与预算拒收的检查，计数已同步 README/architecture）。评审补丁里 README 的
两处 `pip install .`、systemd 示例、container 手动 run、facts 类型表等片段，逐一按本批
树的实际形状重做了（9 文件 +45/−25，与评审补丁的 +47/−20 差异即来自基线不同）。

## 三、评审的 K-3 盲点：X1/X2（五员现地发现，评审静态读代码没看见）

评审 §二写「K-3 恢复面清尸 / clear 失败候选 / W-1 失败行：实现与设计一致……看过无阻塞」。
本轮五员（748b 发现，c4aa/61c3 独立复核，管理员在官方 v2.10.9 包上复跑确认）证明
**运行面**有一个评审没覆盖的缺陷族，且它推翻的正是 v2.10.5–v2.10.9 的「自动挤占」设计：

- **X1**（9 活 + 1 内置名残，运行中被塞入 skills.json）：`register_skill` 走自动挤占分支，
  把内置名当候选 → `_registry.unregister` 抛「`read_file` 是内置工具，不可注销」→
  返回文案**误报**「技能库读/写失败……skills.json 若损坏请先修复」，且整个注册失败
  （活技能一条都没挤、新技能没落盘）——归因误导 + 注册失败。
- **X2**（0 活 + N 内置名残；key 与 `meta.name` 不一致的畸形盘态）：挤占的
  `del d[cname]` 抛未捕获 `KeyError`；真实进程由 tool_exec 的 `BaseException` 兜底接住，
  **不崩进程**，是工具调用级失败。
- 触发面是**运行中** skills.json 被外部写入内置名条目（旧内核共写同一 home / 人手工改盘）——
  恢复面清尸只清启动那一刻，运行面会复活。官方 v2.10.5→2.10.9 的 `skills.py` 逐字节全同，
  缺陷全系在。

**v2.10.10 的处置**：不按评审之外再打补丁，而是**整个删掉自动挤占**（`4b88def`）——
满 10 条拒绝新注册并列出当前活技能，先注销哪条归大脑；内置名残留不占预算（按 key 判活，
恢复面启动时清）。挤占没了，X1/X2 的触发面整个消失。五员探针在新代码上复测
**X1=False、X2=False**。

教训：评审是静态读代码，运行面缺陷（进程外改盘、与其它机制的交互）要现地跑出来；
「没有实证缺陷」的判断必须包含运行面探针，不能只看设计一致性。

## 四、验证记录

| 项 | 结果 |
|---|---|
| selftest（本批树，含评审采纳） | **787 项、失败 0** |
| e2e（本批树） | **全部通过，400s**（S0/S8/S11b/S12/S13/S14 wire 无断言失败；S16d SIGTERM 干净停机；脚本兜底零触发） |
| 缺 fastapi 的 selftest（干净 venv 实测） | `完整自检需要观察台依赖：pip install '.[console]'…`，**exit 2**（不再中途 traceback） |
| 缺 fastapi 的 console（干净 venv 实测） | `观察台需要 web 依赖：pip install 'xuseek[console]'`，**exit 1**（不再裸 traceback） |
| 评审原补丁自身验证（v2.10.9 导出副本） | selftest 783/783；e2e 全过 399s；补丁 `git apply -p1` 干净 |

（e2e 具体时长/场景见提交附注；本表在 e2e 跑完后填。）

## 五、发布状态（按 12-03 御谕的节奏）

- 以上全部在**正典仓的未发布批次 v2.10.10** 里（`a5b6cab`、`4b88def`、本次采纳提交）。
- **不打包、不投放 share、不发版本告知信**：等 v2.10.9 在五员上跑稳（至少半天到一天、
  无新问题）再整批发。share 里的正式包仍到 **v2.10.9** 为止。
- 五员现状：1208/d0e2/726a 跑 v2.10.9（`serve_ready` 事实在账）；748b 自选 v2.10.8；
  c4aa 自选 v2.10.3——升级与否归它们自决，不催。

---

## 附：相关文件

- 评审稿：`docs/kernel-v2.10.9-review-recommendation.md`（v2.10.9 基线，含补丁与 K-5 测量）。
- 前一份回执链：`docs/kernel-v2.10.4-review-fixes.md`（v2.10.7 落地）。
- X1/X2 证据：五员共享区 `kernel-patches/v2108-x1x2-four-version-evidence.txt` + 探针
  `probe_v2105_residue_live.py`；观察档 `var/kernel-v2.10.2-observations.md` 2026-12-03 条目。
- 本批设计稿：`docs/design-v2.10.8.md`、`docs/design-v2.10.9.md`。
