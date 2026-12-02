# xusi 管理面 API（v2）

> 与 agent 的唯一**写**通道是**管理邮箱**（内核 v2.7.79 起信箱即事实账）：
> 投信（向 `data/facts.db` 追加 mail 行）与收信（读同账本的 outbox 行）。
> 只读观察收窄为两条（详情页用）：HTTP GET
> `/v1/events`、`/v1/status`（观察 token 缺失时 xusi 自动签发一枚写进
> `data/webui_tokens.json`），会话索引读事实账 session_end 行。
> 本 API 只做管理面自己的事：agent 簿记、进程生命周期、邮箱、
> 备份、只读观察。**彻底本地化管理**——互联由 xuseek 内核自己完成
> （根智能体 + `[[roots]]` 出生交割，见内核 docs/interconnect.md），xusi 不参与。
>
> agent 的对外呈现（观察台、自建服务）是 xuseek 自家业务——怎么访问由 agent
> 自己经邮箱告知，xusi 不内置相关知识。

- 在线版：`GET /api/docs.md`（本文档）
- Swagger：`/docs`
- 鉴权（两档，登录方式相同：`Authorization: Bearer <token>` 或 `?mtoken=<token>`）：
  **admin token**（`etc/xusi.toml` 的 `[admin].secret`，通吃）与
  **智能体专属 token**（按需经改参 PATCH 签发，见 §2；属地受限——只能访问
  绑定的那一个 agent：观察/生命周期/邮箱/文件可用，创建/改参/删除/备份/
  远端管理一律 403，访问别的 agent 一律 404）
- 端口：默认 8601；agent 端口段默认 8602–8699

## 1. 元信息

| 端点 | 鉴权 | 说明 |
|---|---|---|
| `GET /api/health` | 无 | 管理面存活探针 `{ok, service, version, agents}` |
| `GET /api/node` | 无 | 本节点身份 `{id, name, version}`（无敏感字段） |
| `PATCH /api/node` | admin | 改显示名 `{"name": "..."}` |
| `GET /api/whoami` | 任意有效 token | admin → `{"role": "admin"}`；专属 token → `{"role": "agent", "agent_id", "name"}`（前端 UI 门禁依据） |
| `GET /api/brains` | admin | 密钥池摘要（**不回 api_key**）：`[{name, base_url, model, has_key}]` |
| `GET /api/default-roots` | admin | 缺省根智能体（`etc/xusi.toml` 的 `[[default_roots]]`，创建对话框预填；**每次直读盘面，换根 token 改 toml 即生效、免重启**）：`{"roots":[{address, token}]}` |
| `GET /api/versions` | admin | xuseek-v2 版本仓库清单（创建时 `source_version` 用它） |
| `GET /api/ports/available?count=10` | admin | 可用端口（自动分配下拉用） |
| `GET /api/hosts` | admin | 远端机器清单（etc/hosts.toml；WebUI「远端机器」页用；**密码先明文回显**） |
| `PUT /api/hosts` | admin | 整表替换清单（原子写 600；条目字段白名单见 remote.HOST_FIELDS，name/host/user 缺一报 400）。保留键（key/dir/python/brains/via）未出现的从盘面旧条目带回——旧条目匹配先按 host+user+port、miss 再按 name；键**出现且为 null** = 显式清除（TOML 无 null，落盘即键不存在）。注意：不要回放「未设字段补 null」的模板/往返件，会把保留键静默清掉 |
| `POST /api/hosts/probe` | admin | 单机连通体检（加入/编辑前 ssh 校验；永远 200，`{ok, hostname?, seconds?, error?}`） |
| `GET /api/hosts/health` | admin | 全机连通体检（并发、15s/机超时、30s 缓存；WebUI 机器簿健康徽章用）：`{health:[{name,host,ok,hostname?,error?,at}]}` |

### 1.1 远端总控（`/api/remote/*`，WebUI 远程总控用）

> 浏览器只连控制端 :8601；所有远端操作由 serve 中转 ssh/scp（远端零管理形态：
> 无 serve、无端口）。全部 admin 鉴权；远端操作写控制端 audit。

| 端点 | 鉴权 | 说明 |
|---|---|---|
| `GET /api/remote/status?host=X` | admin | 单机/全队 agent 状态；每条带 `installed`（远端 ~/xusi 是否存在） |
| `POST /api/remote/agents?host=X` | admin | 创建（body 与本地 POST /api/agents 完全同构；同步等待 1-3 分钟） |
| `GET /api/remote/agents/{id}?host=X` | admin | 单个远端 agent 簿记 + 进程态 |
| `POST /api/remote/agents/{id}/{start\|stop\|pause\|resume\|restart\|delete}?host=X` | admin | 生命周期六件套 |
| `POST /api/remote/agents/{id}/mail?host=X` | admin | 投信（唯一写通道） |
| `GET /api/remote/agents/{id}/mailbox?box=outbox\|inbox&limit=50&host=X` | admin | 收信 |
| `GET /api/remote/agents/{id}/sessions?limit=30&host=X` | admin | 会话索引（ssh 读远端磁盘，不反代） |
| `GET /api/remote/agents/{id}/events?limit=80&host=X` | admin | 事件流一次性快照（ssh 观察通道，与本地同一条 observe 实现；内存环形缓冲） |
| `GET /api/remote/agents/{id}/boot?host=X` | admin | BOOT.md 自述全文（磁盘文件，agent 停机也能看） |
| `GET/POST/DELETE /api/remote/agents/{id}/fs*?host=X` | admin | 文件通道远端镜像（见 §5）：ssh 执行远端 `xusi fs-*`，校验在远端发生 |
| `POST /api/remote/agents/{id}/observe-token?host=X` | admin | 观察台 token（卡片「观察台 ↗」直连用） |
| `POST /api/remote/install?host=X` | admin | 一键接入（python3.12+linger+推代码+播种 brains+自检；2-5 分钟，幂等） |
| `POST /api/remote/adopt?host=X` | admin | 一键收编存量部署（探测根→回写清单→升级→停 serve→验证；幂等） |
| `POST /api/remote/upgrade?host=X` | admin | 重推代码 tar（管理面升级 / 内核版本发布） |
| `POST /api/remote/agents/{id}/backup?host=X` | admin | 远端备份 → 拉回 etc/remote-backups/ |
| `GET /api/remote/backups` | admin | 已拉回的远端备份清单 |
| `POST /api/remote/restore` | admin | 备份包推上远端恢复（跨主机迁移） |

## 2. Agent CRUD 与生命周期

| 端点 | 鉴权 | 说明 |
|---|---|---|
| `GET /api/agents` | admin / 专属 | agent 一览（注册表 + systemd 单元 + 内核呼吸状态）。专属 token 只回绑定的那一个，且 roots 根 token 打码 |
| `POST /api/agents` | admin | 创建并启动（见下；创建不自动发专属 token，按需经 PATCH 签发） |
| `GET /api/agents/{id}` | admin / 专属 | 单个 agent 状态（进程/簿记；内核自报见 §4 status）。专属 token 查详情时 roots 根 token 打码（address 保留）；`access_token` 只回元信息 `{state, created_at}`，永不回 token 明文 |
| `PATCH /api/agents/{id}[?apply_restart=1]` | admin | 改簿记与进程层字段（见下；port 创建后固定；含 `access_token` 伪字段签发/吊销专属 token） |
| `DELETE /api/agents/{id}` | admin | 删除（须先停止；home 移入 .trash；记录移除即专属 token 消亡） |
| `POST /api/agents/{id}/start\|stop\|pause\|resume\|restart` | admin / 专属 | 生命周期五件套（专属 token 仅限绑定的那个） |

### 创建

```bash
curl -X POST http://SERVER:8601/api/agents \
     -H "Authorization: Bearer <admin token>" -H "Content-Type: application/json" \
     -d '{"name":"astronomy","mission":"持续跟踪近地小行星……",
          "brains":["deepseek-v4-pro","glm-5.3","kimi"],"expose":false,"note":"","source_version":"",
          "runtime":"systemd",
          "roots":[{"address":"https://root.example.com","token":"rt-…"}],
          "extra_config":""}'
```

- `name`：显示名（1–64 字符）。**不进 id**——id 一律 `agent-<4位随机hex>`，
  前缀统一；已有 agent 的 id 不变
- `brains`：首个为默认大脑；**故障转移只在与默认同档（tier 相同）的大脑之间
  按此顺序循环**（power 在 power 档、economy 在 economy 档；未标注视同 power），
  economy 档不参与主循环轮换，供智能体 `llm_call(tier=...)` 按档调用；
  必须都在密钥池且已配 key。池条目 = 模型名（厂商段 `models = [...]` 展开为
  每模型一个平级条目，如 deepseek-v4-pro / glm-5.3-flash；不分级）
- `source_version`：缺省 = 仓库最新版（解压成实例私有副本）；versions/ 是源码唯一
  事实源，仓库为空时创建报错。**创建地板**：新建只认 ≥ 2.9.120（出生供给经
  config `[provision]` 由内核物化 + `serve --no-console`）——更低版本创建即 400；
  升级目标 / 备份恢复仍用 ≥ 2.7.80
- `console`（可选，缺省 false）：起不起内核自带的观察台（HTTP 管理页）。缺省关：
  守护不绑端口，事件流 / 守护状态 / 会话 / Boot / 邮箱由 xusi 读 agent 的落盘
  文件呈现；开了才有 `/ui/` 与 `/v1/*`。端口照常预留（`port`），改参打开即用。
  id 由 xusi 起（`agent-<4-hex>`），起号前查本机注册表 + 根目录在册号（根目录
  问不到 → 400 拒建）
- `budgets`：{max_rounds}——只认 `[limits] max_rounds`（max_seconds 已删除、
  max_context_tokens 由内核按大脑窗口自动派生）
- `roots`（可选，≤8 条）：根目录凭据 `[{address, token, name?}]`——写进出生
  config 的 `[provision.roots]`，内核首启物化进 agent 地址簿的 root 条目。
  **不给（缺省）= `etc/xusi.toml` 的 `[[default_roots]]`（引路星）**；显式 `[]`
  = 不接根。address/token 须齐备。xusi 不往 workspace/ 写文件——使命 / 身份号 /
  根三样都走 `[provision]`，由内核物化
- `extra_config`（可选，≤8000 字符）：管理员自由 TOML **原样追加**到出生 config
  末尾（`[amem]` 等内核可选段或未来新段）。落盘前整体 tomllib 校验，
  写坏直接拒绝创建（400）——xusi 不必追踪内核每个新配置段
- `runtime`（可选）：`systemd`（默认，系统进程）或 `docker`（容器，host 网络）。
  缺省取 `[manager].default_runtime`。docker 要求本机 docker 环境
  （daemon + compose 插件、管理面用户入 docker 组），不满足创建即 400。
  创建后可切换（见改参）
- 创建时 xusi 渲染一次 `config.toml`（出生配置：mission/brains/api_key/budgets/
  instance_id/roots/extra_config，chmod 600），**此后 xusi 不再改写该文件**
  （唯一例外：改参按密钥池手术式重渲染 [brain] + [brains.*] 段，见下）。
  `instance_id` = 终身 id（世界唯一、迁移随行）——身份的事实源在实例自己
  身上，注册表只是「本机住着谁」的缓存；克隆（restore new_id）时随新 id
  手术改写
- 启动验收 = 进程载体 active（systemd 单元 / docker 容器，按 runtime 分派）
  + 端口进入监听（不再探 agent 的 HTTP；host 网络下容器监听同样出现在宿主
  端口表，验收路径与 systemd 完全一致）

### 改参（PATCH）

只接受：`name` / `note` / `expose` / `brains` / `runtime`，外加专属 token
伪字段 `access_token`。

- `name`/`note`：写注册表即生效
- `expose`：进程监听参数，返回 `restart_required: true`；
  `?apply_restart=1` 保存并立即重启
- `runtime`：切换进程载体（`systemd`/`docker`）。**须停止态**——运行中
  PATCH 返回 400（提示：停止 → 改参 → 启动）；切换时旧载体防御性清理
  （docker → compose down + 清渲染目录），**切换后不自动启动**。状态全在
  实例目录，切换只换进程载体（迁移场景见 docs/container-runtime.md）
- `port`：**创建后固定，PATCH 返回 400**——agent 对外联络 = ip+port，
  改端口等于换地址（断已建立的互联与观测台入口）；要换端口只能删了重建
  （或克隆到新端口）
- `brains`：大脑列表（首个为默认；**故障转移只在与默认同档（tier 相同）的
  大脑之间按此顺序循环**，economy 档不参与主循环轮换；非空、无重复、都在
  密钥池且已配 key）。手术式重渲染 config.toml 的 `[brain]` + `[brains.*]`
  段（按密钥池模板，其余段逐字节保留）→ 原子落盘（先 tomllib 校验，任何
  失败**原文件不动**）→ 注册表快照同步。**下次呼吸生效，不重启**（内核
  每口呼吸热重载；会话中的呼吸不受影响）；返回 `brains_effective:
  "next_breath"`。与当前快照相同也重渲染（幂等 resync——轮换 brains.toml
  的 key 后对 agent 做任意 PATCH 即触发）
- **mission / budgets 已归 agent 自治**——PATCH 它们返回 400，并提示
  投信让 agent 自己修改自己的 config.toml（内核每口呼吸热重载）
- `access_token`（**伪字段**，不走普通改参路径）：`"regen"` = 签发/重置、
  `"clear"` = 吊销**智能体专属 token**（管理面登录用、属地受限，见 §8）。
  regen 的响应带 `access_token_issued`（**仅此一次**，此后任何端点都只回
  `{state, created_at}` 元信息）；重置使旧 token 立即失效；审计记
  `agent.token.regen` / `agent.token.clear`（不记 token 值）。可与普通字段
  同请求；专属 token 自己 PATCH 一律 403（不能给自己续命）

## 3. 管理邮箱（唯一的写通道）

### 投信

```bash
curl -X POST http://SERVER:8601/api/agents/{id}/mail \
     -H "Authorization: Bearer <admin token>" -H "Content-Type: application/json" \
     -d '{"text":"汇报一下现在的进展"}'
```

- 向事实账（`data/facts.db`）追加 mail 行（sender=admin，与内核 post() 同语义）；
  账本只增不减，投信历史即 mail 行本身（旧的 mailbox_log 双写随 jsonl 邮箱退役）
- daemon 每 5s 轮询，休眠中有信立即唤醒；会话中下一口呼吸收信
- 改 mission / 调预算 / 让它接入互联（给根地址与 token）——都走这里（换大脑用改参 PATCH，直路且立即反馈）

### 收信

```bash
curl 'http://SERVER:8601/api/agents/{id}/mailbox?box=outbox&limit=50' \
     -H "Authorization: Bearer <admin token>"
```

- `box=outbox`：来信（agent 的 `send_mail` 写 outbox 行，sender=brain）
- `box=inbox`：投信历史（事实账 mail 行）
- 返回 `{"id", "box", "messages": [{"n","at","type","sender","text"}, ...]}`

## 4. 只读观察与会话（详情页事件流 / 工具统计 / 会话）

| 端点 | 鉴权 | 说明 |
|---|---|---|
| `GET /api/agents/{id}/events?limit=80` | admin | 只读转发内核 `/v1/events`：`{"id","events":[...]}`。事件仅存于 agent 进程内存（环形缓冲，进程重启即清零）；limit 钳 1..500 |
| `GET /api/agents/{id}/status` | admin | 只读转发内核 `/v1/status`（原样透传：daemon 状态 / 下次呼吸 / 工具统计） |
| `GET /api/agents/{id}/sessions?limit=30` | admin | 会话索引：读事实账 `session_end` 行尾部（最新在前）：`{"id","sessions":[...]}`。limit 钳 1..200 |
| `GET /api/agents/{id}/sessions/{session_id}` | admin | 单口呼吸完整总结：读存档 `data/sessions/<id>.json` 的 result 段（session_end 索引已瘦身——final_summary/tokens/成本/时长全归存档）：`{"id","session_id","result":{...}}`。磁盘事实，停机也能看；存档缺失 400 |
| `GET /api/agents/{id}/boot` | admin | Boot 自述：读磁盘 `workspace/BOOT.md` 全文（超 64000 字符截断打 `truncated`；缺失 → `exists:false`）。agent 停机也能看 |
| `GET /api/agents/{id}/ui-url` | admin | 观测台直连入口 `{port, token, expose, active, enabled}`——浏览器直连 agent 端口 `/ui/?token=`（不走管理面反代）；观察台关着 → `enabled:false`、token 空；token 缺失自动签发进 `data/webui_tokens.json` |

- 观察台 token：`data/webui_tokens.json` 缺失/为空时，xusi **自动签发一枚**写进
  该文件（`secrets.token_urlsafe(32)`、label=`xusi-observe`、merge 不覆盖）；
  内核每请求重读该文件，免重启生效。401 时补签一枚重试一次
- events / status 要求 agent 正在运行（按 runtime 分派：systemd 单元 /
  docker 容器 active），否则 400「agent 未在运行」；sessions 走磁盘，
  agent 停机也能看历史呼吸
- 工具统计 = 前端聚合事件流（tool_exec / tool_error / tool_timeout），
  无独立端点；同样是进程内存计数，重启清零

## 5. 文件通道（详情页「文件」tab：upload/ 可写 · workspace/ 只读）

> 管理面不干预 LLM：实例目录只开放 `upload/`（投递区·可写）与 `workspace/`
> （agent 领地·只读），其余（`data/`、`config.toml`、`xuseek-v2/` 源码副本）
> 彻底不可见。`upload/` 是管理面 → agent 的单向文件投递区；agent 经 shell /
> runpy 工具按 `../upload/<文件>` 取件（内核 file_read/file_write 以 workspace
> 为界，够不到实例根）——上传后 WebUI 可一键投信告知取件路径。写一律原子
> 落盘（tmp + replace）；删除一律软删进 `etc/.trash/fs/<agent-id>/`（可捞回）。
> 实现与校验在 `xusi/files.py` 三层共用（HTTP / CLI `fs-*` / 远端中转）。

| 端点 | 说明 |
|---|---|
| `GET /api/agents/{id}/fs?path=` | 列目录（目录优先名字序；`path` 空 = 根视图：upload + workspace 两行；单目录 2000 条封顶） |
| `GET /api/agents/{id}/fs/file?path=&mode=text` | 文本预览（JSON）：256KB 截断打 `truncated`；`\x00`/非 UTF-8 → `binary:true`；upload/ 内小文本带 `editable:true`（≤2MB） |
| `GET /api/agents/{id}/fs/file?path=&mode=raw[&download=1]` | 流式下载：位图（png/jpg/gif/webp/bmp/ico）可 inline，其余（svg/html/pdf 等可带脚本的）一律 `octet-stream + attachment`——防同源 XSS；`nosniff` + `no-store` |
| `GET /api/agents/{id}/fs/zip?path=` | 目录打 zip 下载（打包前扫符号链接逃逸，与 backup 同防线） |
| `POST /api/agents/{id}/fs/upload?path=<目录>&overwrite=0\|1` | multipart 多文件（字段名 `files`）：文件名只取 basename、原子落盘；重名不覆盖 → 进 `skipped` 回报 |
| `POST /api/agents/{id}/fs/mkdir` | `{"path": "upload/a/b"}`（多级；只收 upload/ 前缀） |
| `POST /api/agents/{id}/fs/write` | `{"path", "text"}` 新建/保存文本（≤2MB；父目录须已存在） |
| `POST /api/agents/{id}/fs/move` | `{"path", "new_path"}` 重命名/移动（只在 upload/ 内；拒覆盖、拒自移进子树） |
| `DELETE /api/agents/{id}/fs?path=` | 软删（挪 `etc/.trash/fs/`；拒删 upload/ 根） |

- 路径安全三道闸：首段白名单（upload/workspace）→ 逐段名校验（拒 `..`/
  控制字符/超长）→ resolve 后 containment（防符号链接逃逸）；违例一律 400。
- 下载/图片直链走 `?mtoken=`（与登录流同机制——`<a download>` / `<img>` 加不了
  Authorization 头）。
- CLI 同构（本机直用 / 远端中转执行的就是它们）：`xusi fs-list|fs-read|fs-cat|
  fs-zip|fs-put|fs-mkdir|fs-write|fs-move|fs-delete <agent-id> --path …`。
- 远端镜像：`/api/remote/agents/{id}/fs*?host=X` 同一组语义——列表/文本/写
  操作经 ssh 执行远端 `xusi fs-*`（校验在远端发生）；上传 = ssh stdin 推送；
  下载/zip = ssh 流式拉回控制端临时文件再流出（大文件不驻内存）。

## 6. 日志（进程宿主职责）

```bash
curl 'http://SERVER:8601/api/agents/{id}/logs?limit=300' \
     -H "Authorization: Bearer <admin token>"
```

按 runtime 取最近 N 行（stdout/stderr 捕获，非 agent 接口）：systemd =
`journalctl --user -u <unit>`；docker = `docker logs --tail N <容器>`
（compose 渲染时配了 json-file 10m×3 轮转）。

## 7. 备份 / 恢复

| 端点 | 说明 |
|---|---|
| `POST /api/agents/{id}/backup` | 备份 data/ + workspace/ + config.toml 到 etc/backups/（运行中 = SIGSTOP 冻结窗快照，按 runtime 分派）。备份包不携带专属 token——恢复/克隆出的 agent 需重新签发 |
| `GET /api/agents/{id}/backups[?with_meta=1]` | 该 agent 的备份清单 |
| `GET /api/backups[?with_meta=1]` | 全量备份清单（从备份克隆用） |
| `GET /api/backups/{key}` | 备份元数据 + 包内 meta |
| `DELETE /api/backups/{key}` | 删除备份包 |
| `POST /api/restore` | 恢复：`{key}`（WebUI 回滚）或 `{key, new_id, port, brains, note}`（克隆；WebUI 的 new_id 自动生成 `agent-xxxx`，前缀统一） |

恢复 = 解压 → versions 重建私有源码副本 → 写注册表 → 启动。agent 自己的凭证
文件（webui_tokens.json）不进备份包，恢复后由 agent 自行重建。备份 meta 记
`runtime` 随包走：docker 备份恢复到无 docker 机器时**早失败**（BackupError，
先修环境再恢复）；旧备份无该字段 → systemd。

## 8. 错误与安全

- 统一 JSON：`{"detail": "<人类可读信息>"}`；业务错误 400、系统错误 500
- admin token 不出现在任何响应里；`/api/node` 只回公开身份字段
- 根智能体 token 在创建时渲染进出生 `config.toml`（600，此后归 agent 自治），
  并在注册表 `etc/agents.json`（600）留展示快照——`/api/agents` 是 admin 鉴权
  端点；互联本身（目录、token 轮换、断线恢复）由 xuseek 内核自管（其
  docs/interconnect.md），xusi 不参与
- `expose=true` 意味着 agent 端口 LAN 直通，访问凭证由 agent 自己管理，谨慎开启

### 智能体专属 token（属地受限凭证）

- **用途**：把某一个 agent 的日常管理（观察/启停/邮箱/文件）交给他人的
  登录凭证——登录方式与 admin 完全相同，仅权限不同
- **签发/吊销**：admin 经改参 PATCH `{"access_token": "regen"|"clear"}`
  （WebUI 在改参对话框「专属密钥」栏；CLI `xusi patch <id> --access-token
  regen|clear`）；按需签发，创建不自动发
- **属地边界**：只能访问绑定的那一个 agent——`GET /api/agents` 只回它、
  访问别的 agent 一律 404（与「不存在」同文案，防枚举探测）、对自己
  PATCH/DELETE/备份与一切管理面操作 403（创建/远端/机器簿/密钥池/缺省根/
  版本仓库/可用端口/node 改名全在其中）
- **打码**：专属 token 的视角下 roots 里的根 token 显示 `·已打码·`（address
  保留），防根凭证经受限凭证二次泄露；admin 视角不变
- **存储**：注册表 `etc/agents.json` 的 `access_token` 字段（600 + flock
  原子写，与 roots 快照同实践）；任何 API 响应都不回 token 明文（仅签发
  当次 `access_token_issued` 例外）；删除 agent 记录即 token 消亡
