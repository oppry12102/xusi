# 容器运行时（docker）—— agent 的第二种跑法

> **2026-12-04 现行（v2.10.20）**：容器入口 = 镜像 `tini + python3 -m xuseek`；
> xusi 渲染 `working_dir=源码根`、`XUSEEK_HOME=/data`，直接 up `serve`（首启
> 物化世界，幂等）。没有 entrypoint 垫片/launcher/锚点/venv 创建；
> 大脑自己的包走 `pip install --user`（HOME=/data）。本文中 venv/垫片段落为
> 历史记录。
>
> xusi 每个 agent 可选两种运行时：**systemd**（默认，系统进程）与 **docker**
> （容器，host 网络）。两种方式在界面上完全一致，仅多一个「容器/系统」徽章；
> 切换 = **停止 → 改参 → 启动**。本文是容器模式的运维手册（内核侧的镜像设计
> 见 xuseek-v2 的 `DOCKER.md` / `docs/container.md`）。

> **2026-12-13 Windows 原生机**：runtime="docker" 在 Windows 上分派
> `windockerctl.py`（compose + NAT + psutil exec），同 Runtime 协议、同界面。
> 差异速览（详见模块 docstring）：
> - 镜像 `xuseek-win:<version>` = `python:3.13-windowsservercore-ltsc2025`
>   （cfg.win_base_image 可改；官方 python 3.12/3.13/3.14 有 ltsc2025 tag，
>   3.11 没有）+ pip 烘 `uv psutil tzdata`。Dockerfile 由管理面渲染在
>   `instances/.compose/<unit>/`（实例源码目录里的 Dockerfile 是 Debian 的，
>   Windows daemon 构不了）。基底版本 ≠ 宿主版本 → daemon 强制 Hyper-V 隔离。
> - **tzdata 必烘**：Windows 容器无 IANA 时区库，缺了内核解析
>   display_timezone 时会话预检崩溃循环。
> - **根证书库必刷**：镜像根库是旧快照，缺新根时 python 验签报
>   「self-signed certificate in chain」（宿主同证书正常）。构建上下文带
>   宿主快照 `var/docker-payload/roots.sst`（`certutil -generateSSTFromWU`
>   生成）→ COPY + addstore。不要在构建期跑 generateSSTFromWU——docker 29
>   的 RUN 用 powershell 包装（ErrorActionPreference=Stop），certutil 的
>   stderr 即判死。快照过期刷新后 `docker rmi xuseek-win:<版本>` 触发重建。
> - 网络：无 host 模式——NAT 发布段 `cfg.win_docker_ports`（缺省不发布）。
>   语义缺口：内核收信口绑定随 peers.json 自条目地址（环回地址 = 绑容器内
>   环回，NAT 不可达）——发布段只对绑通配的大脑生效；outbox 投信走 bind
>   mount 不经端口，不受影响。彻底解法（绑定提示与对外地址拆开）是上游
>   变更请求，另案。
> - 进程控制（挂起/判冻）：容器里没有 pgrep/kill//proc——exec python +
>   psutil。查找 daemon pid 会匹配到 exec 自身（cmdline 含 -c 源码文本），
>   必须排除 os.getpid()。
> - **shell 必烘**：Windows 容器没有 /bin/sh——内核 run_shell 契约要求部署
>   提供 POSIX shell。镜像 COPY MinGit busybox 变体（`var/docker-payload/
>   mingit-busybox.zip`，华为云镜像直连下载；busybox 的 ash 是 POSIX 兼容
>   且 sed/grep/find 内建分发不占 PATH）并渲染 `XUSEEK_SHELL=C:\tools\mingit\
>   ucrt64\bin\ash.exe`。缺 zip 时镜像照建、run_shell 响亮报错（不静默）。
>   2026-12-13 agent-383e 大脑回证实测 `uname -s` = MINGW(BusyBox/Win32)。
>   带 MinGit 是故意的：实例内核副本出生时有 git 基线（`git diff`/`checkout`
>   回滚锚），没有 git 二进制它就是死锚——大脑敲全路径
>   `C:/tools/mingit/cmd/git.exe`（PATH 不注入：Dockerfile ENV 的 %PATH% 不
>   展开（实测），基底镜像 Config.Env 又无可读 PATH,硬编码 PATH = 耦合基底
>   内部结构；ash 内建 applet 已覆盖常用 POSIX 工具）。
> - **会话健康归内核与智能体，不归管理面**（2026-12-13 复审定案）：reconcile
>   只做期望态拉齐，不做会话健康判定——llm_subcall 沉默 ≠ 停滞（长工具调用
>   动辄 40 分钟无模型调用，最勤奋的场景最像停滞），误杀容器毁掉的计算 ≫
>   漏判的观察成本。载体死活由进程级守护兜住（docker restart / systemd
>   Restart / win supervisor）；真 wedge 走观测上报，归智能体或管理员处置。
>   （曾有的 reconcile stall-bounce 已撤——520386a。）
> - 停止：先落 `data/stop.request`（内核干净停机通道，bind mount 直通）等
>   进程退出，再 compose down——down 的硬停只是超预算兜底。
> - bind mount 属主：容器写的文件宿主属主是 `NT VIRTUAL MACHINE\<vmid>`
>   虚拟 SID（hyperv 隔离）——可写性靠宿主目录继承 ACE（Authenticated
>   Users=M）。实例目录必须留在继承宽松的盘，不能收紧到仅管理面用户。
> - docker CLI 定位：PATH 优先，回部署根 `var/docker-payload/docker/`；
>   daemon 服务须 `-G <管理面用户>` 启动（命名管道授权），git-bash 调 docker
>   传 `/c`、盘符路径参数要 `MSYS_NO_PATHCONV=1`。

## 前置

   新建另过创建地板 ≥ v2.10.45（创建时内核 `xuseek id` / `xuseek peer add root` 写地址簿；
   serve 首启只建目录/最小地址簿/种子）：新 agent 身体恒为纯守护（内核 v2.10.12 起
   观察台移出内核），容器不绑端口、不配 healthcheck——就绪由 xusi 读内核落盘事实
   （账本 serve_ready 行）判定；
   进程死由容器 `restart: unless-stopped` 拉起（容器内无 sd_notify 消费者，
   内核不再自带看门狗）；收信口由 serve 进程内起（读 peers.json 自条目地址））。
   内存帽用容器 cgroup（OOM 是内核信号，容器 restart 是执行器）；不要用宿主
   侧 heuristic 杀进程（memwatch）——越层且无信号。
1. 内核版本：**xuseek-v2 ≥ v2.7.80**（管理面单一内核地板——facts.db 事实账
   时代，上游修复版；容器 entrypoint 由管理面按实例源码路径显式渲染，
   内核不做布局嗅探）。旧内核创建 agent 直接 400；
   存量 agent 先走 `docs/kernel-upgrade.md` 升级。
2. 本机 docker 环境：daemon + compose 插件；**管理面用户要能访问
   `/var/run/docker.sock`**（`sudo usermod -aG docker <管理面用户>` 后**重新
   登录**——组权限在会话启动时固定，只重启 xusi 服务不够）。
   `xusi doctor` 有对应检查；创建/切换时同样前置校验，失败给可行动提示。
3. 网络：仅 **host 网络**（Linux 服务器主路径）——容器直接绑宿主机真实端口，
   与端口段 1:1 分配零差异；大脑自起的服务直连局域网。bridge 备选不在首版。

**进程生命**：容器只保进程死重启（`restart: unless-stopped`）；容器内没有
sd_notify 消费者，「活着却不动」不由内核看门狗处理——要更强加宿主级
healthcheck/autoheal。观察台是部署侧可选件（deploy/console），不参与身体判活。

## 目录布局

```
instances/
├── <agent-id>/                 实例目录（与裸机同一目录语义，迁移原样搬走）
│   ├── config.toml             （容器内 = /data/config.toml）
│   ├── data/  workspace/       （bind mount，容器写入即宿主可见）
│   └── xuseek/                 内核私有副本：运行的代码（entrypoint 直跑）+ build context
│       └── .venv/              可选：存量实例旧环境（launcher 有则直接用）
└── .compose/
    └── xusi-a-<agent-id>/compose.yaml   管理面渲染（容器内不可见）
```

- **compose.yaml 由管理面渲染在实例目录之外**（`instances/.compose/<unit>/`，
  600 权限）——容器只挂载实例根 `/data`（跑的代码就在里面）和本地共享目录
  （见下节），渲染文件不在挂载里，容器内大脑看不到也改不到。
- **容器运行用户 = 管理面用户**（compose 的 `user:` 行，缺省取管理面进程的
  uid + 主组 gid；`[manager].docker_user` 可改）。内核模板默认 root，但 root
  写进 `/data` 的文件宿主属主是 root——管理面（普通用户）就写不了
  facts.db（投信/观察读账直接断）。
  钉成管理面用户后：容器内大脑的能力与 systemd 模式**完全对齐**（同 uid，
  含可改自己那份内核代码），落盘文件属主一致。显式设 `"0:0"` 即恢复
  容器内 root（大脑近似宿主 root——对应隔离讨论的 root 档，谨慎使用）。
- **低端口绑定靠宿主 sysctl，不是 cap_add**：普通用户 bind 1024 以下端口
  会被内核拒绝。试过 compose `cap_add: NET_BIND_SERVICE`——但 Linux 语义上
  `--cap-add` 只扩大 bounding set，非 root 进程 CapEff 仍为 0，实测无效已
  回退。正确做法是取消「特权端口」概念：宿主
  `sysctl net.ipv4.ip_unprivileged_port_start=0`（持久化
  `/etc/sysctl.d/99-unprivileged-ports.conf`；`remote install` ⑤ 缺省铺好，
  `xusi doctor` 有对应体检项）。host 网络下容器内普通用户即可直听 80/443，
  无需任何 capability 或转发规则。
- **spawn 每次重渲染**：路径/镜像 tag 恒与注册表一致；不要手改——手改的内容
  下次 spawn 就被覆盖。
- **镜像 fleet 共享**：`xuseek:<version>`（与实例内容解耦——跑的是实例目录
  自己的 launcher/源码，镜像只是 python/系统工具 + 主依赖）。
  同版本 N 个实例只构建一次，第二个起免构建；升级内核**不重建镜像**。容器是
  可弃的一次性运行时，实例状态全在 bind mount，重建/升级零状态损失。

## 本地共享（share/）

同一台服务器、同一个用户名下的所有容器智能体共用一个目录，互相传大文件不走
邮件、不拷贝——写一次，同机同伴直接读（`xusi/localshare.py`）。

- **宿主**：管理面目录下的 `share/`（`[manager].share_dir` 可改；不入库）。
- **容器**：`/data/share`——与世界根 `/data/workspace` **并排、在它外面**。workspace
  是智能体的私人领域，公共目录不放进去（它遍历、打包、索引自己的世界时不会
  误带别人的东西）。内核的文件工具与 run_shell 对绝对路径无沙箱——**内核零改动**。
- **指南**：每次 spawn 前给实例 `workspace/playbook/` 种一份《本地共享.md》
  （缺则种、有不覆写——playbook 归大脑所有）。谁挂载谁说话：没挂的实例没有它。
- **文件页**（详情页「文件」tab、`fs-*` 命令）：挂了的实例根视图多一个开放根
  `share/`，映射到共享目录本身（只读）——文件页看到的 = agent 看到的；里面的
  符号链接不许出共享目录。没挂的实例没有这个根，直接访问会报「没有挂本地共享」。
- **存量 agent**：下次 spawn（`xusi start/restart`）自动挂上并种指南。
  `end_session(restart=true)` 只重启容器内进程、不重渲染 compose，挂不上。
- **不挂的情形**：实例目录里已有非空的 `share/`（如裸机形态时自建的私有目录）——
  挂载会把它盖住，所以原样留着并在 spawn 时告警；把那里的东西改名或搬走即恢复。
- **宿主视角**：`instances/<id>/share/` 只是个空挂载点——共享内容只在
  `share/` 一份，不在实例目录里。
- 只挂容器形态（runtime=docker）；systemd 形态不挂。

## 创建 / 切换

- 创建：对话框「运行时」选 Docker 容器（或 API `runtime:"docker"`）。
  首次 spawn 时若镜像缺失会**同步构建**（分钟级；构建含内核 selftest 门禁，
  失败即 spawn 失败并带构建输出尾部）——构建在 up 之前完成，不挤占验收窗
  （docker 档 360s）。
- 切换：**停止 → 改参选运行时 → 启动**。运行中切换会被 400 拒绝（新旧载体
  会抢同一端口）；切换时旧载体防御性清理（docker → `compose down` + 清渲染
  目录；镜像 fleet 共享、不按实例删），切换后不自动启动。双向都可切——状态
  全在实例目录，换载体不丢任何东西。
- 切换**零预处理**：systemd 实例由管理面备运行时 venv，docker 实例用镜像的
  系统 python + 主依赖；两种载体都跑实例目录里的同一份源码。存量实例已有的
  `.venv` 会被 launcher 直接复用（不重建、不维护）。

## 语义对齐（与 systemd 模式逐项对照）

| 事项 | systemd | docker |
|---|---|---|
| 崩溃自动拉起 | `Restart=always` | `restart: unless-stopped` |
| 停止 | 瞬态单元回收 | `compose down`（容器回收，镜像保留） |
| 暂停/续跑 | SIGSTOP/SIGCONT 主进程 | **同语义**：exec 进容器只冻 daemon 主进程（不用 `docker pause`——那会连大脑自起的服务一起冻） |
| 日志 | journalctl | `docker logs --tail`（json-file 10m×3 轮转，防写穿磁盘） |
| 优雅停 | TimeoutStopSec=20 | `stop_grace_period: 30s` |
| 运行时环境 | 管理面创建时备实例 venv（主依赖现装） | 镜像带主依赖；部署垫片首启备 `--system-site-packages` venv（继承镜像依赖、可写） |

UI 上的状态徽章/自动重启次数/在线时长/暂停徽章全部走同一份 `process` 字段
形状——前端零差异。两种形态的 `.venv` 都在实例目录（bind mount）：大脑
`pip install` 的包重启/重建不丢；内核 launcher 只选解释器，不建环境。

## 内核升级（容器版）

**`docs/kernel-upgrade.md` 的 playbook 原样可用**：停机 → 解压新版本目录 →
rename → 改注册表 `source_version` → spawn。镜像 tag 随版本（`xuseek:<version>`），
新版本首次 spawn 会同步构建一次（主依赖烘在镜像里）；跑的始终是实例目录的
源码。实例 `.venv` 与版本树同目录、随实例迁移；换 python 基础镜像时若 venv
失效，部署垫片会重建（agent 自装包若丢失由大脑按 playbook 重装）。旧镜像
留盘不碍事，`docker image prune` 统一清理。

## 降级表现与排障

- **docker daemon 挂掉**：docker agent 的状态查询返回 `unknown`（**不是**
  not-found——管理面据此区分「容器不存在」与「查不到」，删除/拉起不误判）；
  卡片显示已停止、日志读取出错文案，全部可读降级，systemd agent 完全无感。
  daemon 恢复后容器 `unless-stopped` 自动回活，reconcile 兜底。
- **构建失败**：输出尾部在错误信息里（含 selftest 失败点）；create 会全量
  回滚，start/reconcile 可重试。构建参数镜像源在 `etc/xusi.toml` 的
  `[manager]` 段（`docker_pip_index` / `docker_apt_mirror` / `docker_extras`）。
- **大陆机器新装 docker 的源坑**：① `docker pull` 基础镜像走 Docker Hub
  慢/不通——这是 daemon 级配置，xusi 代码管不到：`/etc/docker/daemon.json`
  配 `registry-mirrors` 后 `sudo systemctl restart docker`；② apt/pip 源由
  xusi 渲染进构建，缺省即国内镜像（apt 腾讯 / pip 清华），无需任何配置——
  海外机器显式设空串 `docker_apt_mirror = ""`、`docker_pip_index = ""` 关闭；
  ③ **uv 镜像预拉**（ghcr.io 在大陆网络极慢/不通，Dockerfile 的
  `COPY --from=ghcr.io/astral-sh/uv:latest` 会卡死在拉取层——2026-09-20
  实测 45 分钟未完成）：
  `docker pull ghcr.nju.edu.cn/astral-sh/uv:latest && docker tag ghcr.nju.edu.cn/astral-sh/uv:latest ghcr.io/astral-sh/uv:latest`
  ——本地有这个 tag 后构建直接跳过拉取。每台 docker 机器首次构建前预拉一次即可。
- **healthcheck unhealthy ≠ 停止**：host 网络下 healthcheck 打的是宿主机
  回环 `/v1/health`；暂停（SIGSTOP）期间它会失败但只标记 unhealthy，
  不会触发重启。
- **端口冲突**：host 网络 = 宿主机真实端口，与 systemd 同走注册表分配三重
  检验；最坏表现是内核绑不上 → 容器崩溃循环 + 验收超时（错误附日志尾部）。
- **大脑改内核代码**：改的就是自己实例目录里的 `xuseek/xuseek`（legacy
  布局是 `xuseek-v2/xuseek`）——spawn 时管理面把 entrypoint 指到这份
  `xuseek.sh`，重启生效、镜像无关、改坏只影响它自己。
- **容器内 pip 装包**：装进实例自己的 `.venv`（部署垫片首启建好，
  `--system-site-packages` 继承镜像主依赖），`pip list`/`uninstall` 正常；
  重启/容器重建不丢，重建镜像后 agent 自装包仍在实例目录。`HOME` 钉 `/data`：
  pip/uv 缓存落 bind mount（`/data/.cache`），也避开裸 user 起容器时 Docker
  落 `HOME=/` 的坑。
