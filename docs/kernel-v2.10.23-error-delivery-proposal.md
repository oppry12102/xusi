# 内核 v2.10.23 建议稿：错误直达

> 2026-12-04 · 基于 v2.10.22 树 · 性质：建议（**已按 A/A 方案落 v2.10.23**）
> 原则：**错误发生时，先找能行动的人。LLM 在场就原样交给 LLM；LLM 不在场才由
> 机器做最小存续动作；协议/安全/数据边界由机器拒绝，但不解释、不猜意图。**

## 〇、总判断

上一批已经把「读不出 ≠ 不存在」「HTTP 状态不替对方解释」「echo 阈值」「未知工具
猜意图」「错误体被吞」收口。本轮不是再加恢复逻辑，而是继续**删机器自己的默认与
猜测**，把错误事实直接送到 LLM 或对端。

判断表：

| 错误位置 | LLM 能收到吗 | 机器应该做什么 |
|---|---|---|
| 工具调用内部（edit_file/http_get/技能） | 能 | 原样返回错误；不修、不猜、不写 |
| 工具结果过大/无法回传 | 能 | 无损落盘 + 指针 + 原始错误 |
| LLM 调用失败 / 会话崩溃 | 不能 | 停/退避；下一口把事实交还 |
| 对端 HTTP（收信口/发信） | 对端在等响应 | 按协议回状态；同时把原始事实交给发信方 LLM |
| 身份/钥匙/安全/数据完整 | 不能或不该继续 | 拒绝/失败；绝不静默换默认 |
| 传输瞬时错误（票失效） | LLM 不掌握票 | 可做一次确定性重试；两次尝试都记事实 |

## 一、具体修改

### A. `inbox.key` 读失败：不换钥匙，不冒充绑定失败

**现状。** `xuseek/inbox_server.py` 的 `load_or_create_key()` 对任何 `OSError`
都 `pass`，然后自签新钥匙；`build_server()` 里的钥匙读取错误还会被
`_maybe_start_inbox()` 统一当成「端口绑不上」，写 `inbox_bind_failed`。

**问题。**
- 钥匙是身份/凭据：读失败应报错，不能静默轮换；换钥匙会让旧同伴全部 403。
- 钥匙错误与端口占用是两种病，不能都叫「绑不上」。

**改动。**
- `load_or_create_key()`：
  - `FileNotFoundError` → 自签（新生）；
  - 空内容 → 明确错误（不自签）；
  - 其他 `OSError` → 抛 `InboxKeyError(path, error)`；不写文件、不轮换。
- `build_server()`：钥匙/账本准备与端口绑定分阶段；错误带 `stage`。
- `_maybe_start_inbox()`：
  - 钥匙错误 → 事实 `inbox_key_error`（path/error），不写 `inbox_bind_failed`；
  - 端口错误 → 仍 `inbox_bind_failed`；
  - 降级继续、supervisor 重试，但**不自动换钥匙**。
- `GET /` 自述仍不暴露钥匙。

**测试。** 把 `inbox.key` 换成目录/打桩读错误：断言没有新钥匙、`inbox_key_error`
有实际错误、没有 `inbox_bind_failed`。

### B. `config.my_id()`：读失败/形状错不装「没有号」

**现状。** `xuseek/config.py` 的 `my_id()` 只捕获 `OSError` 与
`json.JSONDecodeError`；文件是合法 JSON 数组时 `d.get` 抛 `AttributeError`，
读不出时返回空串。空串会被预检/投信/自述解释成「还没有身份号」。

**改动。**
- 增加内部 `_identity()` → `(my_id, error)`：
  - `FileNotFoundError`：`("", "")`（新生，没有号不是错误）；
  - 其他 `OSError` / JSON 解析错误 / 非对象：`("", "地址簿读不出：...")`。
- `my_id()` 保留字符串读口（兼容），但新增 `identity_error()` 供预检、开场白、
  收信口自述、`mail_send` 使用。
- `_preflight`/`_inbox_outage` 类状态行：地址簿读坏时显示「地址簿读不出」，
  不再显示「还没有身份号」。
- `mail_send._my_id()`：读坏时不要静默省略 `X-Peer-Id`；把 `identity_error`
  带进发送回执。

**测试。**
- `peers.json` 为 `[]`：预检/自述报形状错误，不抛 `AttributeError`；
- 读权限错误：返回错误，不假装空号；
- 文件不存在：仍按「还没有号」处理（不是错误）。

### C. `edit_file`：非 UTF-8 不做 lossy 重写

**现状。** `xuseek/tools/files.py` 的 `edit_file` 用
`read_text(errors="replace")` 读，改完 `write_text` 全量写回；文件里的非法字节
会被替换成 `U+FFFD`，LLM 只改一个字符串却永久改坏其它字节。

**改动。**
- `edit_file` 用严格 UTF-8 解码；解码失败返回：
  `{"ok": False, "error": "文件不是 UTF-8，未编辑；二进制请用 run_python"}`
- 不做自动备份/自动修复；文件原样不动。
- `read_file` 的 `replace` 保持只读，不在此改。

**测试。** 写入含 `b"\xb4\xa5"` 的文件，调用 `edit_file`，断言返回错误且文件字节
逐字节不变。

### D. HTML 抽取失败：不装成 text 成功

**现状。** `xuseek/tools/net.py` 的 `_html_to_text()` 解析异常时直接 `return html`；
`http_get(format="text")` 会把它当纯文本成功返回，没有 `extract_note`。

**改动。**
- `_html_to_text()` 返回 `(text, extract_error)`。
- 解析失败：`format="text"` 的结果保留原始 HTML，但带
  `"extract_error": "..."; "extract_note": "文本抽取失败，body 是原始 HTML；需要原文用 format=raw"`。
- 不自动重试、不自动换 parser；LLM 自己决定 raw/其他方式。

**测试。** 打桩 parser 抛异常，断言 `format=text` 的 `extract_error` 存在且 body
仍是原始 HTML，不静默。

### E. 技能加载失败：把“少了哪条”送到 LLM

**现状。** `xuseek/tools/skills.py` 的 `load_persisted_skills()` 跳过坏 schema/
签名不匹配的技能，只 print stderr；LLM 不查 `list_skills.errors` 就不知道自己的
技能少了。

**改动。**
- 每个加载失败落一行事实 `skill_load_error(name, error)`；
- 开场白加一行「N 个技能未加载，list_skills 看原因」（N=最近尚未清掉的加载失败；
  无失败不出现）；
- 不自动修 schema、不自动删技能文件。

**测试。** 放一个坏 schema 技能，启动/恢复后断言事实与开场白都有该技能名；
正常技能不误报。

### F. `mail_send` 的 404：只认对端明示，不再猜 `alts`

**现状。** 首投 404 后，机器按 `peer_inbox`（对端回执明示）或目录条目的
`alts`（目录元数据）自动改投一次，返回 `rerouted_from/to`。

**问题。** `peer_inbox` 是对方 404 回执里的明示协议字段，属于传输/地址修正；
`alts` 是目录元数据，可能过时/不是收信口，机器拿它改投属于猜目的地。

**建议。**
- **保留** `peer_inbox` 明示改投一次（协议字段；限同 host、路径为根/`/inbox`，不跨 host）；
- **移除** `alts` 自动改投；
- 返回 `attempts`（每次地址/状态）与 `peer_inbox`/`alts` 原始事实；
  无明示 `peer_inbox` 时原样交还 404 + `alts`，由 LLM 决定。
- 401/403 换票重投保留为机械传输；带 `ticket_refreshed/first_status`。

**测试。** 404 无 `peer_inbox` 但有 `alts`：不再自动改投，回执带 `alts` 与首投
404；有 `peer_inbox`：只改投一次并记录两次尝试。

### G. `load_tools` 未知工具：给可用名单

**现状。** `xuseek/tools/meta.py` 的 `load_tools` 对未知名字只回
`{"error": "未知工具：X"}`，而 `tool_exec` 已经给 `available` 名单。

**改动。** 未知工具回执附 `available: sorted(tools.names())`；不猜它想加载哪个。

**测试。** 未知名字返回 `available`，含 `run_shell/write_file/list_skills`。

### H. 开场白错误：保留原始 `stop_reason`，不给 240 字截断当全文

**现状。** `daemon_facts.opening()` 只给 `stop_reason` 前 240 字；完整
`error_body` 在 `llm_subcall` 账本行，但没有行号指针。

**改动（建议，可与 E 合并）**：
- 上口结局仍原样报 `stop_reason`（不截 240 字；用工具结果落盘/指针处理超长）；
- 附最近 `llm_subcall` 行号（若有），让 LLM 用 `facts_since` 取 `error_body`。

## 二、保留的边界

以下不属于“错误直达”范围，继续由机器做：

- LLM 调用失败/会话崩溃后的停与退避（没有 LLM 可问）；
- 路径安全、单写者锁、TLS pin、收信口鉴权、schema/签名校验；
- `letter/1` 四态账、收到/拒收的协议状态码；
- 票失效换票重投（机械传输，记录两次）；
- 工具超时/杀进程组、HTTP 重定向、上下文墙。

## 三、版本与验证

- 目标版本：**v2.10.23 候选**；
- 行为变化：钥匙读错不再换钥；地址簿读错可见；edit_file 不 lossy 写；HTML
  抽取失败可见；技能加载失败可见；404 不再用 alts 猜目的地；未知 load_tools
  给名单。
- 无数据迁移；旧实例可直接运行。
- 只入 `xusi/versions/`，不推 share、不催五员升级、不重启管理面。
- 闸门：selftest + e2e 全绿，更新 README/架构计数。

## 四、需要你先定的两点

1. **钥匙读失败**：按建议让收信口降级 + `inbox_key_error`，还是直接让启动失败
   （没有收信口就不呼吸）？
2. **404 `alts`**：按建议只认 `peer_inbox`、保留 `alts` 作为事实，还是连
   `peer_inbox` 也交回 LLM、让 `send_mail` 彻底不自动改投？

> **2026-12-04 处置**：按 A/A 落地。钥匙错误降级 + `inbox_key_error`；
> 404 只认同 host 的精确 `peer_inbox`（同机多实例端口可不同），`alts` 只作事实。

我的倾向：钥匙错误降级但响亮（身体继续，耳坏可见）；404 只认 `peer_inbox`，
`alts` 作为事实交还。
