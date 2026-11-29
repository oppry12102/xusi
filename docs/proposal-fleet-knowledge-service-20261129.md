# 全舰队共享知识服务（建议稿）

日期：2026-11-29  
状态：**建议稿，未实施**  
范围：跨智能体知识沉淀、检索、链接、校正；不涉及事实账（facts）、会话存档、BOOT/summary 的现有职责。  
原则：本质、简单、解耦、不过度设计、充分相信 LLM、能让 LLM 做就让 LLM 做；默认记忆仍是 workspace 文件树。

---

## 0. 一句话

amem 已从内核整体删除；本建议不再复用其代码，而是建设**全舰队共享知识服务**：  
内核只暴露 `remember` / `recall` 两个接口；写请求异步入队，由一个馆长智能体批量整理、链接、校正；读请求由确定性服务直接检索，不经过 LLM。  
**文件是真相，索引可替换；不依赖 amem。**

---

## 1. 现状与问题

### 1.1 实测数据（本机 10 个实例，2026-10-05 至 11-28）

| 项 | 数据 |
|---|---:|
| `agentic_memory` 成功调用 | **811 次** |
| `add` | 590 次（73%） |
| `search` | 201 次（25%） |
| `info/get/delete/compact` | 20 次（2%） |
| 近 7 天调用 | 75 次（42 add / 32 search） |
| amem 数据目录 | 11 个，约 **25.3MB** |
| 失败 | 4 次 300s 超时、2 次 JSON 错误 |

调用集中在股票模拟舰队 9 个岗位（622 次，77%）和 4dd8 根服务（189 次，23%）。

### 1.2 关键现象

- **写多读少**：590 add / 201 search，约 3:1。
- **少数岗位真读**：4dd8（91 写/91 读）、d5f0（156/48）、4fd4（52/17）、04f6（47/11）。
- **多数岗位只写不读**：280e（128/6）、5290（57/6）、185b（17/3）、8c22（13/0）。
- **写入有 LLM 成本**：550 次 add 走 LLM 分析，出现过 300s 超时；这不是“免费记事本”。
- **知识是孤岛**：每个实例一个本地库；跨智能体不积累、不互链、不互相校正。
- **没有权威与版本**：谁说的、何时有效、谁有权改、矛盾时听谁的，都没有机制。

### 1.3 为什么 amem 用不起来（已从内核删除）

A-MEM 的强项是**单库内**的原子笔记、链接和演化，适合单个 agent 的长对话记忆。  
但它没有解决“全舰队知识”的三个问题：

1. **积累**：各写各的，知识不汇总；
2. **联系**：链接只在本库内，跨岗位的经验不互链；
3. **校正**：没有来源、权威、有效期、矛盾裁决和版本审计。

所以直接把 amem 暴露成 HTTP 接口，只是把“单机小库”变成“中央大库”，仍然不是一个可校正的公共知识层。

---

## 2. 目标与非目标

### 2.1 目标

- 全舰队共享一个知识层：任何一个智能体写入的知识，其他智能体可检索。
- 知识可积累、可链接、可校正：原始观察不丢，断言可失效，主题页可重写。
- 内核接口极简：智能体只知道“记住”和“查一下”，不知道 amem/HTTP/数据库。
- 写不阻塞呼吸；读不依赖 LLM；服务故障可降级。
- 默认记忆仍是 workspace 文件树；共享知识服务是“公共经验库”，不是新的状态库。

### 2.2 非目标

- 不做自动对话抓取、自动总结、自动替智能体决定“什么值得记”。
- 不替代 facts 事实账、sessions 存档、BOOT、summary。
- 不强制迁移现有 amem 25MB 数据。
- 不第一版上图数据库、本体、复杂 RBAC、多馆长议会。
- 不把共享知识服务做成第二个 xmem；xmem 仍按观察期单独处理。

---

## 3. 核心设计：两平面、三层

### 3.1 两平面

```text
智能体
  │  remember(text, scope, tags, evidence)
  │  recall(query, scope, k)
  ▼
内核（只做传输与降级，不认识 amem）
  │  HTTP；地址/鉴权对智能体不可见
  ▼
知识服务（确定性，常驻，无 LLM）
  ├─ 追加 raw
  ├─ 检索 raw/claims/topics
  └─ 写队列
        │
        │ 异步
        ▼
馆长智能体（LLM，后台）
  ├─ 抽取 claim / 实体 / 关系
  ├─ 去重、合并、链接、发现矛盾
  ├─ 维护 topic 页
  └─ 写 revision，不删除历史
```

**馆长不在同步读路径上。**  
普通 `recall` 由服务直接查索引，不经过 LLM；只有需要综合知识时，读馆长预先生成的 topic 页。调用方自己的 LLM 拿到证据后自己推理。

### 3.2 三层知识

| 层 | 内容 | 维护者 | 作用 |
|---|---|---|---|
| L0 `raw/` | 智能体原始观察，带 agent、时间、证据、scope | 服务只追加 | 永不丢失的事实底稿 |
| L1 `claims/` | 原子断言：实体、关系、结论、置信度、有效期 | 馆长抽取/校正 | 可链接、可矛盾、可失效 |
| L2 `topics/` | 按领域综合的 topic 页 | 馆长定期综合 | 当前最佳理解，供检索/阅读 |

对应业界 **raw → cleaned → curated**（Bronze/Silver/Gold）分层：  
原始层只追加；清洗层做抽取、去重、链接；主题层做综合与版本化。每一层都保留来源，越往上越可信，但都可以回到下层证据。

---

## 4. 内核接口

只保留两个工具，名字不出现 amem / HTTP：

```text
remember(text, scope="fleet", tags=[], evidence="")
  -> {"id": "...", "queued": true}

recall(query, scope="fleet", k=5)
  -> {"items": [
       {"kind": "raw|claim|topic",
        "text": "...",
        "source": "agent-id",
        "confidence": 0.0-1.0,
        "status": "active|disputed|superseded|contradicted",
        "valid_from": "...",
        "links": [...]}
     ]}
```

### 4.1 写入语义

- `remember` 立即返回；服务持久化 raw 后入队，不等馆长。
- 服务不可用：内核写本地 outbox，下一口重试；不阻塞呼吸。
- 自动带 `agent_id`、session、时间；agent 不能伪造身份。
- 不自动抓取对话；写什么由智能体自己决定。
- 凭据/密钥不得写入；服务做简单拒绝/隔离，不做重型 DLP。

### 4.2 读取语义

- `recall` 同步但短超时；服务不可用明确报错，不静默返回空。
- 混合检索：全文 + 向量，可选 1 跳链接扩展；第一版不上图数据库。
- 返回证据与状态，不返回“中央大脑的结论”；调用方自己的 LLM 综合。
- `topic` 页是馆长预生成的高层综合，用于“这个领域现在怎么看”的问题。

### 4.3 为什么不让所有读都走馆长

- 全舰队读请求若都进一个 LLM，会变成单点瓶颈和成本中心；
- 读的推理本来就可以由调用方 LLM 完成；
- 馆长的价值在“写入后的整理/校正”，不在“每次查询都答一遍”；
- 预生成 topic 页已经能覆盖大部分“综合知识”需求。

---

## 5. 数据布局与存储

第一版不引入图数据库，文件就是真相，索引可重建：

```text
knowledge/
  raw/YYYY-MM-DD/<id>.md       # 原始观察，只追加
  claims/<domain>.jsonl         # 原子断言 + 状态 + 证据 + 链接
  topics/<domain>/<slug>.md     # 综合主题页，带版本/来源
  revisions.jsonl               # 追加式审计：谁、何时、改了什么、为什么
  index.sqlite                  # FTS5 + 可选向量，随时可重建
```

- raw 文件带 frontmatter：`id / agent / scope / tags / evidence / created_at`。
- claims 用追加式 JSONL；状态变化写新行，不原地改旧行。
- topics 用 Markdown，便于人和智能体直接读；版本历史进 Git 或 revisions。
- index 是派生数据，删了可重建；需要向量检索时用独立索引，不依赖 amem。

---

## 6. 馆长：批量整理与多层次校正

### 6.1 批处理，不逐条

馆长按队列阈值/时间窗批量处理：

1. 取一批新 raw；
2. 混合检索相关 claims/topics；
3. LLM 输出操作：
   - `ADD`：新断言；
   - `SUPPORT`：支持已有断言；
   - `CONTRADICT`：与已有断言矛盾；
   - `SUPERSEDE`：新证据使旧断言失效；
   - `REFINE`：细化/限定旧断言；
   - `MERGE`：合并重复；
   - `NOOP`：不值得入库。
4. 机械层校验 schema、来源、权限，追加 revision；
5. 更新 topic 页；高争议标 `disputed`，不自动裁决。

批量处理避免“每次 add 跑 LLM”的写入成本和超时。

### 6.2 三层校正

- **证据校正**：新 raw 推翻旧 claim；
- **断言校正**：claim 之间支持、矛盾、细化；
- **综合校正**：topic 页定期重写，旧版本保留。

### 6.3 不删除，只失效

所有修改都是追加 revision：  
`active → disputed / superseded / contradicted`；旧内容保留，可追溯。  
这借鉴 Zep/Graphiti 的 bi-temporal 做法：事实有效时间与记录时间分开，矛盾时失效旧边，不删除历史。

### 6.4 权威与范围

- 每个写入带 `agent_id` / `scope`（fleet/private）。
- 每个 topic 有 owner（领域馆长/指定智能体）；高争议不自动 canonical。
- 第一版不做复杂 RBAC；只做身份、范围、来源、审计。
- 共享知识库可能放大泄露面；凭据禁入，敏感内容走 private scope。

---

## 7. 故障与降级

| 故障 | 行为 |
|---|---|
| 知识服务不可用 | 写进本地 outbox，后台重试；读明确报错；智能体本地文件照常工作 |
| 馆长不可用 | raw 仍可写、可搜；topic 页变旧并标记 stale；队列保留 |
| 馆长处理慢 | 写立即 ack；队列积压可见；不阻塞任何呼吸 |
| 索引损坏 | 从 raw/claims 重建；真相不丢 |
| 单服务瓶颈 | 第一版接受；后续按领域拆分馆长/服务，接口不变 |

---

## 8. 与已删除的 amem 的关系

2026-11-29 起 amem 已从内核整体删除：`packs/amem`、`seed_amem`、配置入口与内核文档都已移除。

- 本建议不依赖 amem 的代码、数据库或 skill；文件是真相，索引可重建。
- 旧实例 workspace 里的 amem 副本与 `data/amem` 数据不代删，归智能体自己处置。
- 旧 25MB 数据不自动迁移；新服务从第一条 `remember` 开始积累。
- 历史 amem 的原子笔记/链接思想可以借鉴，但不作为运行时依赖。

---

## 9. 为什么符合原则

| 原则 | 设计选择 |
|---|---|
| 本质 | 知识不是聊天记录，是 raw → claim → topic 的校正链 |
| 简单 | 两个工具、三层模型、一个服务、一个馆长；起步不用图数据库 |
| 解耦 | 内核传输 / 服务存储检索 / 馆长判断；索引可替换 |
| 不过度设计 | 文件 + SQLite FTS/向量；不做本体、多馆长、每查询 LLM |
| 信任 LLM | 智能体决定写什么；馆长决定链接/合并；读者 LLM 做综合 |
| 目录即记忆 | 文件是真相，索引可重建；共享知识库本质是共享目录 |

---

## 10. 分阶段落地

### 阶段 0：共享 raw + recall（最小闭环）

- 服务：追加 raw + FTS/向量检索；无馆长。
- 内核：`remember` / `recall`；写队列 + outbox；读短超时。
- 试点：股票舰队 + 4dd8（历史 amem 调用集中度 77%，仅作试点选择依据）。
- 验证：写进去、读回来、跨 agent 可见；先不追求“智能整理”。

### 阶段 1：馆长批处理

- 馆长异步消费队列：抽取 claim、去重、链接、topic 页。
- 使用经济档做抽取，强档做主题综合；批量，不逐条。
- 验证：重复率、链接命中、topic 可读性、队列延迟。

### 阶段 2：校正与争议

- `SUPERSEDE / CONTRADICT / REFINE`、revision、scope、owner。
- 高争议不自动裁决；读结果带 `disputed` 状态。
- 验证：矛盾发现率、校正可追溯性、误合并率。

### 阶段 3：规模化

- 多领域馆长、远程服务、图索引（可选）、访问控制增强。
- 只有阶段 0–2 有真实数据后才做。

---

## 11. 成功判据与停止条件

只看现有事件/服务日志，不新增重型机制：

- `recall` 是否被真实调用，返回结果是否被后续会话引用；
- 写入→读取比是否从 3:1 下降；
- 重复/合并率、争议率、topic 页复用率；
- 队列延迟、服务可用性、写入失败/超时；
- 智能体是否愿意继续写（观察 4 周）。

停止条件：  
4 周后若 `recall` 仍几乎无人用、知识只写不读、topic 页无人引用，则停止扩建，保留 raw 文件，不继续加馆长/图数据库。

---

## 12. 待裁决

1. 服务宿主：独立进程放哪台机；是否与馆长同宿主。
2. 试点范围：股票舰队 + 4dd8，还是先 4dd8 + d5f0 两个高读取岗位。
3. 默认 scope：`fleet` 还是 `team`；private 的边界。
4. 旧 amem 数据：不迁移是默认；如需保留，由各智能体自己处置。
5. 馆长身份：哪个智能体；是否只做后台整理、不对外收信。

---

## 13. 参考

- [A-MEM: Agentic Memory for LLM Agents](https://arxiv.org/abs/2502.12110)
- [COLLABMEM: Collaborative Memory Operations in Multi-Agent LLM Systems](https://aclanthology.org/2026.emnlp-main.1194.pdf)
- [Collaborative Memory: Multi-User Memory Sharing with Dynamic Access Control](https://arxiv.org/abs/2505.18279)
- [Mem0: Building Production-Ready AI Agents with Scalable Long-Term Memory](https://arxiv.org/abs/2504.19413)
- [Zep: A Temporal Knowledge Graph Architecture for Agent Memory](https://arxiv.org/abs/2501.13956)
- [GraphRAG: From Local to Global](https://arxiv.org/abs/2404.16130)
- [HippoRAG: Neurobiologically Inspired Long-Term Memory](https://arxiv.org/abs/2405.14831)
- [MemGPT: Towards LLMs as Operating Systems](https://arxiv.org/abs/2310.08560)
- [Sleep-time Compute](https://arxiv.org/abs/2504.13171)
- [Generative Agents](https://arxiv.org/abs/2304.03442)
- [LLM-based Multi-Agent Blackboard System](https://arxiv.org/abs/2510.01285)
- [Databricks Medallion Architecture](https://docs.databricks.com/gcp/en/lakehouse-architecture/deployment-guide/delta-lake#medallion)
