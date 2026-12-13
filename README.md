# 墟司（xusi）—— xuseek 智能体管理面

> 一个自洽目录，管理多个墟寻（xuseek-v2）自主体：创建/启停/暂停/删除。
> **xusi 与 agent 之间只有一条写通道：管理邮箱**——投信/收信（内核 v2.7.79 起
> 信箱即事实账：mail/outbox 都是 data/facts.db 的行）；只读观察收窄为两条
> （详情页事件流/会话 banner：GET /v1/events·status，token 缺失自动签发；
> 会话索引读事实账 session_end 行）。
> **彻底本地化管理**：互联由 xuseek 内核自己完成（根智能体 + `[[roots]]` 出生
> 交割，见内核 `docs/interconnect.md`）——xusi 不参与、不设公告板。
> agent 的对外呈现（观察台、自建服务）也是 agent 自家业务，xusi 不参与。


## 全原生 Windows 部署（win 运行时）

> 与 winsvc（WSL 管理面经 WMI 跨界托管 Windows agent）互补：win 形态是
> **管理面本身原生跑在 Windows**——不经 WSL、不经 /mnt/d、不经 systemd/容器。

- **载体**：每 agent 一个分离式 supervisor 循环（`xusi/winctl.py` +
  `xusi/win_supervisor.py`，CREATE_NO_WINDOW 脱离管理面存活；内核退出 5s 自动
  重拉 ≈ Restart=always；退出码 78 = 配置错误不空转）。暂停/备份冻结窗 =
  psutil 进程树挂起；优雅停 = `data/stop.request` 停机旗（不依赖控制台）→
  预算外杀树；看门狗 = supervisor 每 60s 巡检事实账（session-watchdog 配方）。
- **前置三件**（doctor 会查）：venv（Python ≥3.11）+ `pip install psutil tzdata`；
  Git for Windows（XUSEEK_SHELL 落点）；内核解释器缺省 = 管理面 venv python
  （`[manager] win_python` 可指定）。
- **常驻自启**：`python -m xusi install` 在 Windows 上注册任务计划 `xusi`
  （登录自启 serve，动作体 win-serve.ps1）；serve 启动 reconcile 按注册表期望态
  拉齐 agent——重启自愈链闭环。`xusi uninstall` 移除。
- **创建**：`python -m xusi create --runtime win ...`（Windows 上 default_runtime
  缺省即 win）。`remote`（远端 fan-out）依赖 POSIX ssh/sshpass，全原生形态不支持。

## 三分钟上手

管理面作为 systemd 用户服务常驻（`xusi.service`，开机自启）：

```bash
python3 -m xusi install      # 建 venv → 写 etc/xusi.toml → 启 systemd 服务 → 打印 admin token
systemctl --user status xusi # 管理面状态
python3 -m xusi status       # agent 一览
python3 -m xusi doctor       # 环境自检
```

打开 `http://<服务器IP>:8601/?mtoken=<admin token>` ——URL 带 token 打开即认证
（存本浏览器、地址栏参数自动清除），之后直接开 `http://<服务器IP>:8601/` 即可。
认证后点「＋ 新建 agent」。

外部接入方式见 [`docs/api.md`](docs/api.md)（也在线提供：`GET /api/docs.md`）。
小型实验任务的现成 mission 见 [`docs/mission-examples.md`](docs/mission-examples.md)。

## 凭证设计（两档）

管理面凭证两档，登录方式完全相同（Bearer / `?mtoken=`），仅权限不同：

- **admin token** = `etc/xusi.toml` 的 `[admin].secret`，由 `xusi install` /
  `xusi init` 生成。通吃所有 `/api/*` 端点。
- **智能体专属 token** = 注册表记录的 `access_token` 字段，按需签发（创建
  不自动发）：admin 在改参对话框「专属密钥」栏生成/重置/吊销，或 CLI
  `xusi patch <id> --access-token regen|clear`。属地受限——只能访问绑定的
  那一个 agent：状态/日志/会话/事件、启停/暂停/重启、投信收信、文件管理、
  观测台直连；创建/改参/删除/接入或遥控服务器一律 403，访问别的
  agent 一律 404（与不存在同形，防探测）。专属 token 视角下 roots 里的
  根 token 打码（`·已打码·`），防根凭证二次泄露。重置使旧 token 立即
  失效；删除 agent 记录即 token 消亡。API 响应永不回 token 明文
  （仅签发当次 `access_token_issued` 例外）。

agent 侧的凭证（自建服务、根目录等）全部由 agent 自己管理，xusi 不签不发不撤不碰
——那是 xuseek 自家业务。唯一例外：**根目录凭据**（缺省引路星，`etc/xusi.toml`
的 `[[default_roots]]`）——创建时写进出生 config 的 `[provision.roots]`，内核首启
物化进 agent 的地址簿；xusi 只是把它写进出生配置的信使。

**xusi 只写 config.toml，不往 agent 的 workspace/ 写任何文件**（2026-12-02）：使命
`[provision].mission`、身份号 `[provision].id`、根 `[provision.roots]` 三样全走
内核已有的首启物化（初心.md / 地址簿 peers.json——身份号与根都在地址簿，不另写
身份文件）。新建 agent 身体恒为
**纯守护**（内核 v2.10.12 起观察台移出内核）——事件流、守护状态、会话、Boot、
邮箱由 xusi 直接读 agent 的落盘文件呈现。

**xusi 不再签发、不再撤销任何其它 agent 侧的 token。**

## 互联（xuseek 自家业务）

互联由 xuseek 内核自己完成：根智能体提供目录服务，实例间两两直连，
协议见内核 `docs/interconnect.md`。xusi 只做一件与互联有关的事——**创建时把管理员
给的根地址与 token 抄进出生 config 的 `[[roots]]` 段**（WebUI「新建 agent」对话框
可选）。缺省根写在 `etc/xusi.toml` 的 `[[default_roots]]`
（模板见 `etc/xusi.toml.example`）——创建对话框自动预填、可删改。此后互联的
一切（目录、登记、token 轮换、断线恢复）都与 xusi 无关；存量 agent 要接入互联，
投信把根地址与 token 发给它让它自己加段。

## 架构

```
                    ┌──────────────── 外部（局域网/互联网）────────────────┐
                    │      浏览器 WebUI（xusi 管理页，:8601）               │
                    └───────────────────────┬───────────────────────────────┘
                                            │ :8601（xusi）
                    ┌───────────────────────▼───────────────────────────────┐
                    │  墟司 xusi（xusi.service, Restart=always）             │
                    │  /api/* 管理 · 注册表 etc/agents.json                 │
                    │  密钥池 etc/brains.toml（仅创建时渲染一次）              │
                    │  admin token etc/xusi.toml [admin].secret             │
                    └──────┬─────────────┬────────┬──────────────────────────┘
                     systemd-run 单元  管理邮箱  只读观察（详情页）
                     Restart=always  mailbox ⇄  只读 data/ 落盘文件
                                      outbox    （事件/状态/会话/Boot）
                    ┌──────▼─────────────▼────────▼──────────────────────────┐
                    │  xuseek-v2 agent ×N：instances/<id>/（目录即自主体）   │
                    │  systemd 单元 xusi-a-<id>；对外呈现（观察台/服务）归    │
                    │  agent 自治，xusi 不参与                              │
                    └────────────────────────────────────────────────────────┘
```

**与 agent 之间只有一条写通道——管理邮箱**，绝不 import xuseek 代码、绝不调
xuseek CLI、绝不反代、绝不改写 config.toml（创建时渲染一次
出生配置，此后归 agent 自治；**唯一例外**：改参接口按密钥池手术式重渲染
`[brain]`+`[brains.*]` 段，下次呼吸生效，其余段绝不触碰）；只读观察两条
HTTP GET（/v1/events、/v1/status——详情页事件流/工具统计/会话 banner，
token 缺失自动签发），会话索引与 Boot 自述读磁盘：

- **投信**：追加 `<home>/data/mailbox.jsonl`（sender=admin，与内核 post() 同语义，
  双写 mailbox_log.jsonl 保历史；daemon 5s 轮询唤醒）；
- **收信**：读 `<home>/data/outbox.jsonl`（内核 send_mail 工具写，sender=brain；
  只读展示，无后台处理）。

systemd 进程与信号（spawn/stop/SIGSTOP/SIGCONT/journalctl）是宿主职责，不算通信。

## 目录

```
xusi/
├── xusi/                管理面源码（Python 3.12，stdlib + fastapi/uvicorn）
│   ├── api/             路由（agent_routes / files_routes / meta_routes / auth / models）
│   ├── agentops.py      agent 全生命周期 + 投信/收信（邮箱写通道）+ 只读观察与会话
│   ├── systemdctl.py    systemd 用户单元封装（spawn 注入 PyPI 镜像 env）
│   ├── winsvcctl.py     Windows 原生载体（WSL interop + WMI 拉起 launcher）
│   ├── manager.py       管理面自身状态（doctor 的 manager_running）
│   ├── runtime_contract.py  Runtime 四后端契约（测试单源）
│   ├── registry.py      注册表（agent 簿记 + 期望态）etc/agents.json（600）
│   ├── brains.py        密钥池 → 创建时渲染一次 agent config.toml（厂段 models=[...] 展开为每模型一个平级条目）
│   ├── ports.py         端口三重检验（注册表∪内核监听∪bind试探）
│   ├── authtok.py       管理面凭证两档（verify → rec：admin 通吃 / 智能体专属属地受限）
│   └── webui/           单文件管理页
├── etc/
│   ├── xusi.toml        监听/端口段/版本仓库路径 + [admin].secret（admin token）
│   ├── brains.toml      主密钥池（管理员维护；600，模板见 brains.toml.example；
│   │                     一家多模型写 models=[...]，展开为平级大脑（不分级））
│   ├── agents.json      注册表（agent 簿记 + 期望态 + 创建快照）
│   └── audit.jsonl      管理操作审计
├── instances/<id>/      每个 agent 一个 home（config.toml, data/, workspace/；
│                        选了版本的 agent 还有私有源码副本 xuseek-v2/；
│                        winsvc 的 home 在 D:\work\xusi\instances\agent-<id>）
├── instances/.trash/    删除后的遗留（管理员自行清理）
├── versions/            xuseek-v2 版本仓库（不入 git；管理员投放 zip，约定见 docs/versions.md）
└── docs/                api.md（管理面 API 文档）· windows-runtime.md（Windows 原生载体）
                          · mission-examples.md（实验任务）
```

## 运维要点

- **掉线保护**：① 进程载体 `Restart=always` / 容器 `unless-stopped`——崩溃/
  误杀自动拉起；② 管理面启动时 reconcile——机器重启后按注册表期望态
  （running/stopped/paused）拉齐；③ **挂死判定归 OS**（内核 ≥ 2.10.0）——
  systemd 单元带 `WatchdogSec` + daemon `sd_notify` 心跳（线程级挂死会重启）；
  docker 载体只保进程死重启（容器内无 sd_notify 消费者）。winsvc launcher
  自带重启循环（非 78 退出，2s 起退避到 60s；`data/winsvc.stop` 抑制），
  xusi reconcile 兜底。旧内核没有这层。
- **多运行时**：每个 agent 可跑 systemd 直跑（默认）、docker 容器（host 网络，
  需本机 docker 环境）、bare（容器直跑裸进程）或 winsvc（Windows 原生，WSL
  管理面经 WMI 托管），界面一致、仅多「容器/系统/Windows」徽章。
  systemd/docker/bare 的**切换 = 停止 → 改参 → 启动**（状态全在实例目录——
  含源码，只换进程载体）；容器镜像 fleet 共享（`xuseek:<version>`）且与实例
  内容解耦，升级内核不重建镜像。winsvc v1 只支持创建/同载体改参，不支持跨
  载体切换；前置、目录布局与排障见 `docs/windows-runtime.md`。
- **创建地板**：新建只认 xuseek ≥ 2.10.20（`serve` 首启物化；出生供给经
  config `[provision]` 由内核物化 + 身体纯守护 + 信/铃由内核送达）——更低
  版本一律拒绝；升级目标仍用旧地板 ≥ 2.7.80。
- **起号查重**：id 由 xusi 起（`agent-<4-hex>`，即目录名 / 容器名），起号前先查
  本机注册表 + 根目录（引路星）在册号；根目录问不到就不起号。
- **暂停** = SIGSTOP 冻结大脑（它自起的后台服务继续跑；容器模式同语义——
  exec 进容器只冻 daemon 主进程）；停止/重启一律优雅停，轮边界把会话落盘后再退。
- **改参边界**：管理面可改簿记（name/note）、运行时（runtime——须停止态，
  切换后不自动启动）、时区与大脑成员/默认（brains——手术式重渲染 config.toml
  的 [brain]+[brains.*] 段，**下次呼吸生效、不重启**；其余段逐字节保留）。
  mission / 预算在创建后归 **agent 自治**——投信让它自己改 config.toml
  （内核每口呼吸热重载；改前建议自行留底）。
- **密钥轮换**：改 `etc/brains.toml` → 对 agent 做一次 PATCH（改 brains 或任意
  字段触发重渲染）→ 下次呼吸生效。卡片上点大脑 chip 可直接切换默认。
- **池序按成本类自动排**（`cost_class` 字段，管理面元数据，内核不认这个键）：
  池序 = 主脑（第一条）+ 换腿次序（其余）——**create / patch 都由 xusi 自动排**
  （`brains.order_by_cost`，稳定排序、类内保持管理员给的相对序）：
  `agg` 聚合网关 → `self` 自托管（占我方/共享机容量）→ `month` 月卡/套餐（额度内，沉没）
  → `paid` 按量/付费（真钱）。换腿次序按成本类排，否则主脑一挂就会**先烧付费腿**
  再轮到月卡/免费腿（绕开"免费先用、其次月卡、最后付费"的次序）。
  主脑（第一条）不作自托管腿（自托管是我们的共享机，有占比闸）；**未声明
  `cost_class` 的条目按最贵处理并大声告警**（没声明就是没声明，不猜，也不把未知当便宜）。
- **两个聚合网关**（2026-12-12 起 fad0 三入口、c150 单入口）：
  - `fad0/auto`：尽力服务的托底入口，瀑布流（成本线 v1：`quota_class` 五类排序，
    免费先用→月卡→付费、付费用完为止、daily 安全线 50 + 例行 900/保留 100、
    自托管占比 20%、点名 provider/model 钉死 / 裸模型名同族任选允许切换）。
  - `fad0/pro`、`fad0/flash`（2026-12-12 主人令新增）：两个**质量档**，各用**独立的
    token key**，只能调本档（越权 403）；档内固定顺序换腿，**档内全灭 503 不降级**。
    pro = bigmodel/glm-5.4 → z.ai/glm-5.4 → minimax/MiniMax-M4 → kimi/k3.1-pro →
    qwen-ai/qwen4-max（不设配额；pro 的腿不进 auto，auto 不消耗 pro 额度）；
    flash = 两家 glm-5.3-flash、MiniMax-M3.1-Flash、4355/qwen3.8-27b、1917/Qwen4-35B
    （与 auto 共用这五条腿）。现役 `fad0/auto` 钥匙是全能的，也可显式调 `pro`/`flash`。
  - `c150/auto`：互备网关，**只有 auto**（不同步 pro/flash；`c150/power` + `c150/economy` 已取消）。
  - **建号注意**：xusi 在同成本类里把 `*/auto` 入口排第一，脑单一旦带 `fad0/auto`，
    主脑就是 auto——「pro 主脑 + auto 兜底」排不出来；要用质量档就只给
    `fad0/pro`（或 `fad0/pro,fad0/flash`）。
- **付费腿只留在 fad0 里当兜底**：DeepSeek 只作为 fad0 注册表里的付费兜底腿，
  **我方池不再放 DeepSeek 直连腿**（2026-12-11 取消 `deepseek/deepseek-flash`、
  `deepseek/deepseek-v4-pro`）——理由不是省事，是**闸**：付费日闸（¥10/日）只在 fad0
  里，直连付费腿不经它 ⇒ 那点真钱不在任何闸内。要 DeepSeek 就经 fad0（`auto` 的瀑布
  末位兜底），不走直连。
- **池键不许有影子腿**：`provider` 必须是**真正提供该模型的那家**（票主）。
  **经网关点名别人的模型不建腿**——那键名与实际承力腿不同名，是影子
  （如 `fad0/glm-5.3-flash`：承力其实是 z.ai/bigmodel 的 glm-5.3-flash）。
  要那个模型就用**直连腿**（`bigmodel/glm-5.3-flash` 等）；聚合腿只提供它**自己的**
  入口（`fad0/auto`、`fad0/pro`、`fad0/flash`、`c150/auto`）。2026-12-11 按此取消 `fad0/glm-5.3-flash`，
  持有者（215 四员 + ea9c）改挂直连腿。
- **选择面分组 `group`**（管理面元数据，内核不认、不渲染）：`free` 免费（自托管＋云免费档）
  / `pro` pro 档 / `flash` flash 档 / `agg` 聚合。创建对话框按此分四列
  （此前按名字前缀嗅探，在 provider/model 命名下已失效）；CLI 另有
  `--brains-group free|pro|flash|agg` 整组选。
- **xuseek-v2 版本仓库**：管理员把版本源码打包投放 `versions/xuseek-v2-<版本号>.zip`
  （打包方法见 `docs/versions.md`；**整个 versions/ 目录不入 git**——zip 含私有源码）。
  versions/ 是源码**唯一事实源**：新建 agent **一律**从版本仓库解压成实例私有副本
  （`instances/<id>/xuseek/`；内核零第三方依赖，不建 .venv；实例间互不影响，
  实例目录自洽**可单独迁移**，删除时随 home 进 .trash），实际版本记入注册表、
  创建后不可改。新建地板 **2.10.20**（serve 首启物化）。创建时给副本
  留一次 **git 基线提交**（改坏可 `git diff` / `git checkout` 回滚；之后历史归 agent）。
  仓库为空时无法创建 agent（doctor 会 FAIL 提醒投放）。
- **删除**：必须先显式停止（运行/暂停态拒绝删除，防误删）→ 注册表除名 →
  目录移入 `instances/.trash/`（遗留数据由管理员自行 rm）。
- **WebUI 渲染纪律**：agent 的一切输出（会话总结/事件字段/来信）都是不可信内容——
  详情页全量 `esc()` 转义后才进 DOM，新增展示字段不得例外（agent 可写自己的
  data/，不转义就是 agent → 管理员浏览器的存储型 XSS 通道）。
- **admin token 轮换**：`xusi init --rotate` 或改 `etc/xusi.toml` 的 `[admin].secret` →
  `systemctl --user restart xusi`，浏览器重新登录一次。
- **专属 token 吊销**：改参对话框「吊销」按钮，或 `xusi patch <id> --access-token clear`
  （管理面免重启，旧 token 下一次请求即 401）。

## 与 xuseek-v2 的关系

- **xuseek-v2**：agent 的源码与运行时（`--home` 挂接 `instances/<id>`，目录即自主体）。
  xusi 只在创建时渲染一次 `config.toml`（出生配置：mission/brains/api_key/budgets +
  可选 [[roots]] 根智能体段 + 可选的附加配置自由 TOML），此后该文件、该目录里的
  任何东西都归 agent 自己。三个例外：① 改参按密钥池
  手术式重渲染 `[brain]`+`[brains.*]` 段（下次呼吸生效，agent 在这两段的手改
  会被覆盖）；② 详情页只读观察在 `data/webui_tokens.json` 缺失时自动补签一枚
  `xusi-observe` token（merge 不覆盖）；③ 投信追加 `data/mailbox*.jsonl`。
