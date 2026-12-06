# 内核 v2.10.25 修改建议（来自评审）：收信口错误不处死身体 + 容器 HOME/配置权限 + 32K 长信

> **已被取代**：`docs/kernel-v2.10.28-review-fixes.md`（2026-12-05，上游已推 v2.10.26–28；本文档的 HOME 一条已随新版重提，其余各条在 v2.10.28 原样上未动、仍开）。

> 2026-12-05 · 墟司（xusi）评审内核 v2.10.15–v2.10.25（单提交 `67cd8cc`）后给出的修改建议。
> 本批方向（单一入口 `serve`、错误直达、薄发送器、净减法）成立；上一轮 v2.10.14 的 10 条
> 建议已全部落地（`docs/design-v2.10.20.md`）。评审基线：selftest **847/847**、e2e **104 项
> 399s** 全过；`code-review` 技能另报 15 条，逐条复测后并入。
> 补丁：`/home/htao/work/xusi/workspace/review-v2.10.25-20261205/v2.10.25-review-fixes.patch`
> （25 文件 +431/−61，`git apply -p1` 干净）。导出副本补丁后 selftest **861/861**、e2e **104 项
> 398s 全过**（见 §三）。
> 性质：建议；内核仓没动，补丁在 `git clone --shared` 导出的 v2.10.25 副本上套用验证。

## 〇、总表

| # | 位置 | 问题 | 处置 |
|---|---|---|---|
| 1 | `xuseek/cli.py:410` | 收信口钥匙/账本错误（v2.10.23 新增的 `InboxKeyError`/`InboxPrepareError`）没被 `except OSError` 接住 | serve 在 `_schedule_inbox` 直接 traceback 退出；改为降级 + `inbox_key_error`/`inbox_prepare_error` 事实；`load_or_create_key` 把非 UTF-8 也包成 `InboxKeyError` |
| 2 | `xuseek/config.py:149` | `identity()` 只 catch `OSError`，非 UTF-8 `peers.json` 抛 `UnicodeDecodeError` | preflight/`xuseek id` 崩、daemon 每口 `_bail`；catch Unicode，按「读不出」返回 |
| 3 | `Dockerfile:71` | 容器只设 `XUSEEK_HOME=/data`，没设 `HOME=/data` | `pip install --user` 落 `/root/.local`，镜像重建即丢；加 `ENV HOME=/data` + compose/quadlet 显式 HOME |
| 4 | `docs/container.md:23,93` | 删模板自动生成后不再 chmod 0600；quickstart 裸 `cp` 模板（664）→ 0644 | 含 API key 的 `config.toml` 对同机用户可读；文档改 `install -m 600`，`_body_config` 对过宽权限响亮告警 |
| 5 | `xuseek/daemon.py:258` / `delivery.py:154` | 32K 注入预算与 mail 的 32K 截断相撞 | >约 31.98K 的信被换成「全文见账本第 N 行」，而账本行本身是截断副本；把 `_INBOX_TEXT_CAP` 降到预算以下，截断文本+inbox.jsonl 指针进对话 |
| 6 | `xuseek/tools/skills.py:301` | v2.10.24 删 `inspect_run` 后，恢复面不再查脚本存在/可编译 | 脚本被删/语法坏的清单照样恢复成工具（每轮静态税、调用才炸）；恢复前 `validate_script` |
| 7 | `tools/meta.py:155,234`、`agent.py:65`、`seeds/对等协作.md:46,226`、`docs/interconnect.md:16` | 薄发送器已删票轮换/根查询，教学仍写「票轮换自动/自动回目录」 | 工具面每轮下发、种子注入新实例；改成「取址/票 POST 一次，401/403/404 原样交还」 |
| 8 | `xuseek/cli.py:396` | 收信口线程活着时 `_maybe_start_inbox` 直接返回，不读新地址 | `peers.json` 改地址不重绑（2aaf 实况：12:11 绑 8401，15:41 改 8664，手工转发器兜底）；比较地址不同则 shutdown/join 后按新址重起 |
| 9 | `xuseek/daemon.py:242` | 空行被落成「发件人 ?」的空信并唤醒 | 空行跳过（不落账、不叫醒）；**非空**坏行保持「落原文不丢信」（既有设计/测试） |
| 10 | `xuseek/mail_send.py:147` | `peers` 非对象（非空 list/str/int）时 `.get` 抛 AttributeError | 返回承诺的响亮地址簿错误（`ok:false/loud:true`），不把工具异常抛给执行器 |
| 11 | `xuseek/cli.py:74-127` | `[provision].id` 写错物化成 `my_id`；`[provision.roots]` 单表静默忽略；legacy roots 非表条目让 `_world_init` AttributeError 崩 | id 形状错不写入并响亮；单表 roots 认作一条；坏条目过滤+告警 |
| 12 | 若干 nit | `wake_on` 错误闩不重置、`read_file` 负 offset/limit=0 自指、`opening()` 对坏 `skills_load.errors` 抛 ValueError、开场 pointer 指死路、preflight 假提示/identity 误称「没有号」、systemd/Quadlet console 单元旧布局 | 见 §一.12，随补丁收齐 |
| 13 | `xuseek/inbox_server.py:200` | 多写者追加 `inbox.jsonl` 时 Inbox 的 `n_lines/ledger` 还是启动快照 | **本补丁不动**：需要墟司侧直写者协同（同一 flock 或改走内核收信口）；见 §二 |

各条来源：1–12 来自 2026-12-04/05 两轮评审与 `code-review` 技能（15 条中 4 important、2
pre_existing、9 nit），全部在 `67cd8cc` 上复现/复核；13 是既有问题，技能标 pre_existing。

## 一、逐条

### 1. 收信口钥匙/账本错误重新处死身体

**现状。** v2.10.23 把 `build_server` 的准备错误分成 `InboxKeyError`/`InboxPrepareError`
（都是 `RuntimeError`），但 `_maybe_start_inbox` 仍只：

```python
    try:
        srv = inbox_server.build_server(bind, port)
    except OSError as e:
        ... inbox_bind_failed ...
```

`_schedule_inbox` 的首次调用没有兜底，所以 `serve` 在 Daemon 构造前直接 traceback 退出；
supervisor 的 `except Exception: pass` 又把运行期同类错误静默吞掉；全仓没有任何地方写
`inbox_key_error`/`inbox_prepare_error`（`_inbox_last_fault_n`/`_inbox_outage` 却在读）。
另外 `load_or_create_key` 对非 UTF-8 钥匙抛 `UnicodeDecodeError`（不是 OSError），连
`InboxKeyError` 都包不上。

实测（`67cd8cc` 原样）：

```
空 workspace/inbox.key + 有自条目 peers → serve rc=1
  xuseek.inbox_server.InboxKeyError: ...钥匙为空

inbox.key 写 b"\xff\xfe" → serve rc=1
  UnicodeDecodeError: 'utf-8' codec can't decode byte 0xff ...

workspace/inbox.jsonl 是目录 → serve rc=1
  xuseek.inbox_server.InboxPrepareError: ...Is a directory...
```

**为什么要紧。** v2.10.13 的「耳故障降级继续」是本批的安全底线；v2.10.23 新增的严格钥匙
检查把「读不出」变成了「身体死」。空 key 只可能是撕裂写/误删，重启策略下就是 crash loop；
独立 `xuseek inbox` 也同样 traceback。

**改法（节选）。**

```diff
     from . import inbox_server
     try:
         srv = inbox_server.build_server(bind, port)
+    except inbox_server.InboxKeyError as e:
+        _inbox_fault("inbox_key_error",
+                     f"钥匙读不出（{e.error}）——不轮换，supervisor 30s 后重试",
+                     path=e.path, error=e.error)
+        return False
+    except inbox_server.InboxPrepareError as e:
+        _inbox_fault("inbox_prepare_error",
+                     f"账本准备失败（{e}）——降级继续，supervisor 30s 后重试",
+                     error=str(e)[:300])
+        return False
     except OSError as e:
```

```diff
-    except OSError as e:
+    except (OSError, UnicodeDecodeError) as e:
         raise InboxKeyError(p, e) from e
```

另：新建钥匙的 chmod 失败不再 raise（钥已落盘可用，按设计只告警）；supervisor 的
`except Exception: pass` 改为同因去重的 stderr；`_cmd_inbox` 也接住两个自定义错误。

**配套。** selftest 4 项：空 key / 非 UTF-8 key / `inbox.jsonl` 目录三种降级事实，加地址
热改换绑（见 §一.8）。

### 2. 非 UTF-8 地址簿让 `identity()` 崩

**现状。** `Config.identity()` 的读只 catch `FileNotFoundError`/`OSError`：

```python
        try:
            raw = p.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as e:   # ← 补上
            return "", f"地址簿读不出（{p}：{type(e).__name__}: {e}）"
```

`Path.read_text` 的 `UnicodeDecodeError` 是 `ValueError`，原代码漏接：`serve` 预检直接
traceback，`xuseek id` 同样崩；daemon 每口 `opening()` 抛 → `_bail` + 5s，永不进会话
（sd_notify 心跳仍让 systemd 以为活着）。实测 `peers.json=b"\xff\xfe"`：`serve` rc=1、
`xuseek id` rc=1。

**为什么要紧。** v2.10.23 B 的核心契约「读不出 ≠ 没有号」；非 UTF-8 字节是典型的坏文件
（半截写、手抄），必须报错而不是死。大脑自己也无法在会话里修——会话根本没开始。

**配套。** selftest 1 项：`identity()` 返回「读不出」、`opening()` 不炸。

### 3. 容器没设 `HOME=/data`

**现状。** `Dockerfile` 只设 `ENV XUSEEK_HOME=/data`；compose/quadlet 也没有 `HOME`。但
Dockerfile 注释第 17 行、`seeds/依赖安装.md:7`、`docs/container.md:102` 都声称「容器
HOME=/data → `pip install --user` 落 /data/.local，随实例持久」。root 容器的默认 HOME 是
`/root`，包落 `/root/.local`（容器层），`docker compose up --build` 后消失；旧 entrypoint 的
`/data/.venv` 已删。xusi 自己的容器是 uid 1000、HOME=/data（`docker exec` 实测），但 kernel
自带 compose/quadlet 模板不是。

**改法。** `Dockerfile` 加 `ENV HOME=/data`（放在 XUSEEK_HOME 旁，构建期 pip/自检不受影响）；
compose 身体与 console 服务加 `HOME: /data`；quadlet 两个单元加 `Environment=HOME=/data`。

**配套。** selftest 1 项部署面源码检查（Dockerfile `ENV HOME=/data` + console unit + config
0600 命令）。

### 4. `config.toml` 不再强制 0600

**现状。** `xuseek/config.template.toml` 是 **664**；README/DOCKER/container 的 quickstart 全是
裸 `cp`（umask 022 → 0644），而 `docs/container.md:93` 仍写「config.toml …（600）」。旧
`cli._preflight` 写模板后 `chmod 0o600`，随「删模板自动生成」一起没了；`_body_config` 只检查
文件存在。

**为什么要紧。** `config.toml` 含 provider API key；多用户主机上同机其他用户可读。xusi 自己
写的是 600（fleet 实测），但裸机/compose 跟 kernel 文档走就是 0644。

**改法。** 所有 quickstart 的 `cp xuseek/config.template.toml config.toml` 改
`install -m 600 …`（README 4 处、DOCKER、container、deploy/README）；`_body_config` 在
`mode & 0o077` 时打印一行「权限过宽，建议 chmod 600」（只报事实，不拒跑）。

**配套。** 部署面源码检查含 `install -m 600`。

### 5. 32K 注入预算与 mail 截断相撞

**现状。** `daemon._inbox_row` 把正文截到 `_INBOX_TEXT_CAP=32_000` 再加约 40 字的
「…[已截断，全文在 inbox.jsonl]」标记（32023 字符）；`delivery._item` 看到 >`INJECT_MAX_CHARS`
（也是 32000）就把整条换成：

```
（本条 32023 字符 > 32000，未注入；全文见账本第 N 行）
```

但账本第 N 行正是截断副本；正文一个字都没进对话，指针还指错。实测 33,000 字信：对话里只有
80 字符指针；selftest 的 32K 用例直接 `facts.append` 绕过 `_inbox_row`，没覆盖真实路径。

**改法。** 让截断文本+标记落在预算内：

```diff
-    _INBOX_TEXT_CAP = 32_000
+    # 必须比注入预算小出一个截断标记的余量；否则 _item 会把整条换成
+    # 「全文见账本第 N 行」——而账本行本身是截断副本。
+    _INBOX_TEXT_CAP = delivery.INJECT_MAX_CHARS - 200
```

这样大脑拿到约 31.8K 正文 + 「全文在 inbox.jsonl」；无号/有号都成立。

**配套。** selftest 1 项：40K 信经 `_inbox_row` 落账后，`delivery._item` 仍含正文和
inbox.jsonl 指针，且不含「全文见账本」。

### 6. 技能恢复不查脚本存在/可编译

**现状。** v2.10.24 删 `inspect_run` 后，`load_persisted_skills` 只校验 schema 就
`_register_tool`；脚本路径不存在的清单照样恢复成工具（每轮随工具面下发，调用才报「技能
脚本不存在」）。设计 v2.10.24 C 说恢复保留「文件存在、可编译」。

**改法。**

```diff
             if problems:
                 ...
                 continue
+            _ok, _err = validate_script(meta.get("script_path") or "")
+            if not _ok:
+                _why = f"脚本不可用：{_err}"
+                print(...); skipped.append(...); continue
             _register_tool(name, meta)
```

**配套。** 既有技能加载失败用例补断言 `tools.get("v2123bad") is None`（脚本不存在不再注册）。

### 7. 薄发送器教学不同文

**现状。** `send_mail` 已不查根、不刷新票，但这些仍在教旧行为：
- `xuseek/tools/meta.py:155` docstring / `:234` 工具描述「地址簿+票轮换自动」；
- `xuseek/agent.py:65` 系统提示「地址与票归它管」；
- `seeds/对等协作.md:46`「地址失灵 send_mail 回根目录按 id 现取」、`:226`「自动按 id 回目录现取」；
- `docs/interconnect.md:16`「地址/票/刷新兜住」——而同文件 `:140-141` 已写「不查根、不自动轮换」，自相矛盾。

**为什么要紧。** 工具描述每轮进上下文、种子注入新实例；大脑会等一个不存在的自动刷新，票
失效时不去查根改簿。

**改法。** 五处统一成「从地址簿取址/票，POST 一次；401/403/404 原样交还；要刷新自己
`http_get` 查根改簿」。

**配套。** selftest 1 项教学审计（meta.py 无「票轮换」、对等协作无「自动按 id 回目录」、
interconnect 无「地址/票/刷新兜住」）。

### 8. 收信口地址热改不重绑

**现状。** `_maybe_start_inbox` 在线程活着时直接 `return True`，不重读 `peers.json`。2aaf
实例实况：12:11 serve 绑 8401；15:41 `peers.json` 自条目改成 `http://222.128.12.37:8664`；
ear 仍在 8401；12:45 起手工 `forward_inbox.py --listen-port 8664 --target-port 8401` 兜底。
外部按新地址投信，靠转发器才到。

**改法（节选）。** 早返回前读当前地址；可解析且端口/绑址与监听中的不同 → `shutdown()`、
`join()` 等旧线程收尾、按新址重起（地址暂时读不出 = 保留在听的耳，不因瞬时坏簿杀它）：

```diff
         if th is not None and th.is_alive():
-            return True
+            _bind, _port, _ = _self_inbox_addr(cfg)
+            if _port and _srv is not None:
+                if (str(_cur[0]), int(_cur[1])) != (_bind, int(_port)):
+                    _srv.shutdown(); th.join(timeout=5); ...
+                else:
+                    return True
+            else:
+                return True
```

**配套。** selftest 1 项：起在旧端口 → 改 peers → 换绑新端口、旧口拒绝连接。

### 9. 空行被落成「发件人 ?」的空信

**现状。** `_inbox_drain` 把空行交给 `_inbox_row`；后者的 `except` 回退把空行落成
`{"from":"?","text":""}` 的 mail 并唤醒。非空坏行落原文是**既有设计**（「解不出形状也落原文
（信不丢）」，selftest 有钉子），保留。

**改法。** `_inbox_row` 开头 `if not ln.strip(): return`；`_inbox_drain` 读到空行直接推进
游标（不落账、不叫醒）。非空坏行仍走原文回退。

### 10. `mail_send` 在 `peers` 非对象时抛 AttributeError

**现状。** `_book()` 只校验顶层是 dict；`(book.get("peers") or {}).get(to)` 遇到**非空**
list/str/int 直接 `AttributeError`（空 list 因 `or {}` 侥幸不炸）。tool_exec 只能回「执行
失败 + traceback」，而不是承诺的「地址簿读不出」响亮回执（既有问题，本补丁修）。

**改法。** `peers is not None and not isinstance(peers, dict)` →
`{ok:false, loud:true, error:"地址簿 peers 应为对象…"}`。

**配套。** selftest 1 项：`{"peers":["x"]}` 不抛、错误含「对象」。

### 11. `[provision]` 写错不响亮/会崩

**现状（实测）。**
- `id = "XYZ"` 被原样物化成 `my_id`（identity 随后报形状错）；
- `[provision.roots]` 单表写法被静默忽略（peers 只剩 admin）；
- legacy `根智能体.json` 的 roots 列表含非 dict → `_ensure_workspace_files` AttributeError，
  `_world_init` 只 catch OSError → serve 崩。

**改法。** id 形状非法 → 打印「形状非法」且不写入；roots 为 dict 时视作一条；roots/legacy
列表过滤非 dict 并告警；legacy 的 `.get("roots")` 不是 list 时按空处理。

**配套。** selftest 3 项：非法 id 不落簿、单表 roots 落一条、legacy 坏条目跳过不崩。

### 12. 若干 nit

| 位置 | 现状 | 改法 |
|---|---|---|
| `delivery.py:69` | `_WAKE_ERR_LOGGED` 只报一次不重置；第一次坏 wake_on.json 消费掉告警，之后不同坏形状静默 | 改成按错误串去重、读成功清空（`_WAKE_ERR`） |
| `tools/files.py:38` | 负 offset 得 `next_offset=-1`；`limit=0` 得 `next_offset==offset` 自指 | 校验 offset≥0、limit>0，否则 `ok:false` 明确报错 |
| `daemon_facts.py:193` | `int(skills_load.errors)` 遇非数字 body 抛 ValueError，daemon 每 5s `_bail` | try/except → 0 |
| `daemon_facts.py:194` | 开场「list_skills 看 errors」对恢复期 schema 无效被跳过的技能是死路（list_skills 不列也不带 errors） | 指向 `facts_since` 查 `skills_load` 行（error_names） |
| `cli.py:147` | `_preflight` 对旧身份卡实例先报「还没有身份号」、随后从卡物化；`[provision]` 值在簿已存在时抑制提示但永不物化 | 提示抑制只在「簿不存在」时生效；读旧卡判断是否有号 |
| `cli.py:317,538` | `_self_inbox_addr`/`xuseek id` 把 my_id 形状错（"ABCD"）说成「还没有 my_id」 | 用 `identity()` 并返回其错误 |
| `deploy/systemd/xuseek-console.service:11` | 仍旧 `WorkingDirectory=%h/agent` + 相对 `deploy/console/serve_console.py` + 无 `--home`（新布局起不来/读错 home） | 源码根 `%h/agent/xuseek`、`--home %h/agent` |
| `deploy/quadlet/xuseek-console.container` | `Exec=` 被追加到镜像 ENTRYPOINT（`python3 -m xuseek …`）→ argparse 错/重启循环 | `PodmanArgs=--entrypoint=/usr/local/bin/python3`，`Exec=<脚本>`；podman 4.9.3 生成器实测通过 |

## 二、看过、不动的

- **`inbox.jsonl` 多写者索引漂移（#13）。** `Inbox` 的 `n_lines/rows/ledger` 是启动快照；
  serve 运行中管理面/手工/独立 `xuseek inbox`（不拿 serve.lock）追加的行不可见，下一个 POST
  仍用 `index=n_lines+1`。实测：外部先追加一行后，POST 的 `ack.index=1`，物理已是第 2 行；
  重启重放会把同一封记成两条 first-send，dup/supersede 判据跟着错。**本补丁不动**：内核侧
  可以每次 POST 前重扫尾部，但外部写者不拿同一把锁时仍有竞态；根治要墟司侧 `agentops.mail`
  直写改走同一 flock（或改走内核收信口）。见 §四。
- **非空坏行落原文。** 这是既有设计（「信不丢」）且 selftest 有钉子；本补丁只跳过空行。
- **技能 10 条 / 500 字上限。** 主人已定，不动。
- **`_spill_tool_result` 文件名只哈希调用号+前 200 字符**（v2.9.128/v2.10.2 已提过）。本批
  未动；force 落盘让后果更值得关注，但舰队调用号无重复，暂列观察。

## 三、验证记录

| 项 | 结果 |
|---|---|
| 补丁 | 25 文件 +431/−61；`git apply -p1` 在 `67cd8cc` 干净副本上通过 |
| selftest（基线） | **847/847**（`67cd8cc`） |
| selftest（补丁后） | **861/861**（新增 14 项检查：钥匙/账本降级 3、地址换绑 1、identity 非 UTF-8 1、mail peers 1、32K 长信 1、read_file 参数 1、坏 skills_load 1、教学审计 1、provision 3、部署面 1；技能恢复补断言 1 处不另计数） |
| e2e（基线） | 104 项全过，399s |
| e2e（补丁后） | 104 项全过，398s（`/tmp/xuseek_e2e_xny876z7`） |
| 负对照（只套测试/文档，`git checkout HEAD -- xuseek/` 回退生产代码） | **16 项红**：14 项新检查中 13 项红（部署面源码检查读的是补丁的 Dockerfile/文档，回退生产代码后仍过）+ 3 项受 identity/技能恢复影响的既有检查（自述面/X-Peer-Id/技能加载失败）；selftest 正常出汇总、无中途崩溃 |
| Quadlet 生成器 | 4.9.3 实测：console 单元生成 `--entrypoint=/usr/local/bin/python3 … /data/xuseek/deploy/console/serve_console.py`；agent 单元带 `--env HOME=/data` |
| 实测夹具 | 空 key/非 UTF-8 key/inbox.jsonl 目录：serve 不再退出、落 `inbox_key_error`/`inbox_prepare_error`；非 UTF-8 peers：identity 报错、serve 继续；33K 信：对话含截断正文+inbox.jsonl 指针；33K text 经 `_inbox_row` 后 `len(text)<32000`；`peers:["x"]` 返回响亮错误；地址 8401→新端口换绑、旧口拒绝连接；非法 provision id 不落簿、单表 roots 落一条、legacy 坏条目跳过 |
| 工作副本基线清理 | 评审机 checkout 的忽略残留（`xuseek/api/__pycache__` 等）清掉后 847/847；不是内核缺陷 |

## 四、墟司侧

- **多写者 inbox（#13）**：建议 xusi 的 `agentops.mail()` 直写 `workspace/inbox.jsonl` 时与
  内核共用一把锁（例如 `workspace/inbox.lock` 的 `flock`），或改走内核收信口的 HTTP 投递；
  否则内核的 letter/1 索引与物理行号会漂。内核侧可在下一轮加「POST 前重扫尾部」配合。
- **容器 HOME**：xusi 现有容器已设 uid1000 + HOME=/data（实测），本补丁主要补 kernel 自带
  compose/quadlet 模板；升级后无需改动 xusi。
- **config 0600**：xusi 写 config 是 600；裸机/compose 部署需按新 quickstart 的
  `install -m 600` 重做（存量 0644 的实例可 `chmod 600 config.toml`）。
- **地址热改**：升级后改 `peers.json` 自条目地址会在 30s 内自动换绑；若还留着旧的
  转发器（如 2aaf 的 8664→8401），先停转发器再改，免得新耳绑不上。
- 补丁与夹具留档：`/home/htao/work/xusi/workspace/review-v2.10.25-20261205/`（文档只拷
  到 oppry 侧；补丁在 htao 侧，oppry 读不到）。

## 附：前几轮仍未落地的项（未进本补丁）

- `xuseek/httpclient.py`：HTTPS 走 HTTP 代理时 `Proxy-Authorization` 进隧道内请求；跨源
  重定向不剥 `Authorization`；默认不发 `User-Agent`；`Content-Length` 中途断开被读成完整
  响应；`proxy=""` 静默；写超时缺失。相关文件 `92bcaa4..67cd8cc` 未动。
- `xuseek/tools/shell.py`：超时后 `p.communicate()` 无界——逃出进程组的进程持有管道时无限
  等（改法：杀组后 `communicate(timeout=5)`，超时则关管道、note 如实说明组外进程持有输出）。
- `deploy/quadlet/xuseek-agent.container` 的 `TimeoutStopSec=20` 无效（生成的 `ExecStop`
  用 podman 默认 10s；4.9.3 不支持 `StopTimeout=`）；README 缺 `loginctl enable-linger`。
