# 建议：BOOT 核心记忆化与预算（v2.9.67）

日期：2026-11-29
状态：**已实施**（2026-11-29，随 v2.9.68 一并落地，v2.9.67 未单独发版；selftest 616/616，e2e 298s）
实施出入（随 xmem 全删同步调整）：预算提示的"进 playbook/xmem"改为"进 playbook/目录文件"；
BOOT 写法一节落在改名后的 `playbook/记忆分层.md`（原 `xmem-记忆分层.md` 键删除）；"骨架"提法
按主人令全面退役，BOOT 就叫 BOOT（稳定自述+索引）。
范围：`agent.py` 的 BOOT 注入提示 + `playbook/xmem-记忆分层.md`；不改 BOOT 所有权、不改 32K 硬上限、不自动压缩/摘要、不新增写入工具。
原则：本质、简单、解耦、不过度设计、充分相信 LLM。

---

## 0. 一句话

**BOOT 不是百科，是智能体的核心记忆和目录页。** 目标 ≤150 行 / ≤8K 字符；系统提示只加一句预算，超 8K 时 BOOT 头部显示尺寸事实；细节进 `summary.md`、`playbook/`、`xmem`，删不删由 LLM 自己决定。

---

## 1. 现状

### 1.1 BOOT 是怎么产生的

- `agent.py` **不生成** BOOT；
- `_boot_section()` 每次会话读取 `workspace/BOOT.md` 并注入；
- 文件不存在时 `_xinchu_section()` 注入“BOOT 还没有”+ `playbook/初心.md`，提示 LLM 自己建；
- LLM 用 `write_file` / `edit_file` / `run_shell` 写，没有专用 BOOT 工具；
- 机器不校验、不格式化、不改写；超过 `_BOOT_HARD_CHARS = 32_000` 只大声截断注入，文件不动。

### 1.2 当前尺寸

本地 14 个实例：

- 平均 **4,985 字符**；
- 最大 **15,420 字符**（agent-5c49）；
- 超过 8K 的：2/14（5c49、4fd4）。

每轮固定部分（空 BOOT 时）：

| 部分 | 字符 | 占比 |
|---|---:|---:|
| `_SYSTEM` | 948 | ~8% |
| 核心工具 JSON（14 件） | 5,831 | ~50% |
| BOOT（本地平均） | 4,985 | ~42% |

**BOOT 是当前最大的可变固定税，但它是 LLM 自己的记忆。**

### 1.3 缓存实测结论

曾评估“把 BOOT 从 system 移到 input”：

- fad0-power：current 第二口 cached 8,976 / proposed 8,976；
- fad0-economy：current 9,430 / proposed 9,852；
- 两者 token 序列顺序相同，只是角色边界不同；主流前缀缓存没有实质收益。

**结论：不迁移 BOOT；当前“时间末尾、BOOT 在 system”已是最优前缀缓存布局。**

---

## 2. 业界做法（摘要）

| 来源 | 控制方式 | 对 BOOT 的启示 |
|---|---|---|
| Claude Code / CLAUDE.md | 每个文件建议 <200 行；目录层级加载；path-scoped rules；`@import` 不减少上下文 | BOOT 是根文件，不是全库；长内容外置 |
| OpenAI Codex / AGENTS.md | 根文件约 100 行目录；全局→项目→子目录逐层合并；`project_doc_max_bytes` 默认 32KiB，达上限停止追加；“一个大而全 AGENTS.md”是失败模式 | BOOT 做目录；细节链接/外置；32K 只作硬保险 |
| Cursor Rules | always-apply 建议 ≤30 行；规则文件 <500 行；删除测试；用范围规则避免全局噪声 | 铁律少而硬；规则要有生命周期 |
| Cline Memory Bank | 拆 projectbrief / activeContext / progress / systemPatterns / techContext；activeContext 最常更新；更新后新对话 | BOOT=稳定自述；summary=activeContext；progress/案件进 xmem/playbook |
| Letta / MemGPT | core memory 块有字符上限、agent 自编辑；archival memory 可检索；memory pressure 信号 | 超预算给可见信号，不强制截断 |
| Anthropic Context Engineering | context rot；just-in-time retrieval；compaction、structured note-taking、subagent | BOOT 只留索引；playbook/xmem 按需取 |

参考链接见文末。

---

## 3. 目标形态

### 3.1 分层

| 层 | 归属 | 内容 | 注入 |
|---|---|---|---|
| 系统提示 | 内核 | 身份/世界/安全/end_session/账本指针/工具指针/时间 | 每轮 |
| `BOOT.md` | LLM | 岗位/铁律/每口流程/索引/当前焦点 | 每口全文 |
| `summary.md` | LLM | 上口交代/当前焦点/待办/水位 | 开场注入 |
| `playbook/` | LLM | 经验/配方/领域文档 | 按需读 |
| `xmem` | LLM | 可检索知识/状态/引用 | 按需读 |
| `facts.db` | 机器 | 事件/信/铃/会话索引 | 按需读 |

### 3.2 BOOT 五段

```markdown
# BOOT

## 我是谁 / 岗位
（稳定；≤1 屏）

## 铁律
（≤10 条；长期有效；一条一句）

## 每口流程
（稳定；≤1 屏）

## 索引
（playbook / xmem / summary / 服务位置；只放指针，不复制内容）

## 当前焦点
（≤1 屏；优先放 summary.md，不在 BOOT 里累积案件）
```

**BOOT 禁入**：

- 案件叙事、日志、历史版本；
- 凭据/端口/通道值；
- 临时待办、下一步清单（→ summary）；
- 长事故复盘（→ playbook/xmem）；
- 系统契约（→ 系统提示）。

### 3.3 预算

- 建议 **≤150 行 / ≤8K 字符**；
- 当前 12/14 在 8K 内；5c49、4fd4 超；
- 8K 是编辑器/写作目标，不是硬限制；
- 32K 硬截断保留，仅防物理失控。

---

## 4. 具体改动

### 4.1 系统提示只加一句预算

现有：

```text
BOOT.md 是你的自述（岗位/流程/状态），每口注入，不要抄本卡。
```

改为：

```text
BOOT.md 是你的自述（岗位/流程/状态），每口注入；保持小（≤8K），不要抄本卡，细节进 playbook/xmem。
```

增加约 25 字符/轮；这是唯一新增的固定税，换来写 BOOT 时始终可见的预算。

### 4.2 超 8K 时 BOOT 头部显示尺寸事实

```python
_BOOT_SOFT_CHARS = 8_000

head = f"【你的自述文件 {path}】（快照，会话开始时注入；文件此刻可能已被你更新）\n"
if len(content) > _BOOT_SOFT_CHARS:
    head += (f"（当前 {len(content)} 字符；建议 ≤8K；"
             "超预算先拆：案件/细节进 playbook/xmem，焦点进 summary）\n")
```

- 不超过 8K：零噪声；
- 超过：每口显示一次事实，不拒绝、不截断、不改文件；
- 32K 硬截断逻辑不变。

### 4.3 只更新现有 seed，不新增文件

在现有 `playbook/xmem-记忆分层.md` 追加一节：

```markdown
## BOOT 写法（建议 ≤8K / ≤150 行）

只放五段：我是谁/岗位、铁律（≤10）、每口流程、索引指针、当前焦点（≤1屏）。

不放：案件叙事、日志、凭据值、长历史、临时待办、系统契约。

- 当前焦点/待办/水位 → summary.md
- 案件/复盘/长文 → playbook/ 或 xmem
- 收尾前 `wc -c BOOT.md`；超 8K 先拆再 end_session
- 删除测试：删了它，下口会犯错吗？不会就删
- 三个月后还会被精确引用吗？不会就不进 BOOT
```

**不新增 `BOOT-模板.md` / `BOOT-维护.md`**：现有 xmem 分层文档已经是单一源，多两份文档是重复维护。

### 4.4 不做写入工具特判

不修改 `write_file` / `edit_file` 去识别 BOOT 路径：

- 会让通用文件工具耦合 BOOT 概念；
- `run_shell` 仍可绕过，提醒不完整；
- 系统提示 + 超 8K 头部事实已覆盖写前/写后两个时刻。

### 4.5 测试

- `_boot_section`：>8K 含尺寸/建议；≤8K 不含提示；
- `_SYSTEM`：含“保持小（≤8K）”预算句；
- seed：`xmem-记忆分层.md` 含 BOOT 五段/8K/删除测试；
- selftest 计数 692 → 694，`README`/`docs/architecture.md` 同步；
- e2e 无行为变化。

---

## 5. 明确不做的

| 方案 | 不做的理由 |
|---|---|
| 自动摘要/压缩 BOOT | 机器替 LLM 叙事，会丢语义；Cline 的 Auto Compact 压的是对话历史，不是 Memory Bank |
| 降低 32K 硬上限 | 会静默丢记忆；Codex 的 32KiB 也会静默停止追加，xuseek 的“大声截断”更好 |
| 新增 `write_boot` 工具 | 多一个 schema/固定税，LLM 仍可用 write_file/run_shell 绕过 |
| 修改 write_file/edit_file 特判 BOOT | 通用文件工具耦合 BOOT；shell 绕过 |
| 把 BOOT 从 system 移到 input | 实测前缀缓存无收益；token 序列一样，只换角色边界 |
| 每口都提醒“BOOT 太大” | 固定税又回来了；只在超 8K 时提示 |
| `@import`/多文件拼接 | Claude 文档明确导入不减少上下文；xuseek 用 playbook/xmem 按需读更干净 |
| 每犯一次错就加一条铁律 | Cursor/AGENTS.md 共同的“规则棘轮”反模式；用删除测试/生命周期 |

---

## 6. 验收

- BOOT 仍每口全文注入；32K 硬截断不变；
- 8K 软预算只在超限时出现；
- 不自动修改 BOOT；不新增文件/工具/配置；
- 观察指标：BOOT 中位数、>8K 实例数、平均 BOOT 字符；目标 >80% 实例 ≤8K；
- selftest/e2e 双绿。

---

## 7. 参考

- Claude Code 记忆文档：<https://code.claude.com/docs/en/claude-md>
- OpenAI Codex: Custom instructions with AGENTS.md：<https://learn.chatgpt.com/docs/agent-configuration/agents-md?site_locale=en>
- AGENTS.md as a table of contents：<https://github.com/agentpatterns-ai/website/blob/main/instructions/agents-md-as-table-of-contents.md>
- Instruction files & altitude：<https://learn.agentpatterns.ai/harness-engineering/instruction-files-and-altitude/>
- Cursor Rules best practices：<https://www.morphllm.com/cursor-rules-best-practices>
- Cline Memory Bank：<https://docs.cline.bot/best-practices/memory-bank>
- Letta / MemGPT memory patterns：<https://github.com/NirDiamant/Agent_Memory_Techniques/blob/b7f7240eb4d4510f3b45300a89126858a474b31d/all_techniques/26_letta_memgpt_patterns/README.md>
- Anthropic: Effective context engineering for AI agents：<https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents>
