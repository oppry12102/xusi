# 存量 agent 内核升级实战（admin playbook）

> **2026-12-04 现行（v2.10.20）**：升级 = 换实例内 `xuseek/` 源码副本 → 重启
> serve（首启幂等补目录/最小地址簿/种子）。没有 `.venv` 平移/自愈、没有 launcher
> 执行位、没有 init 前置步；部署适配器只执行 serve。
> 本文中 venv/launcher 段落为历史记录。
>
> 沉淀自 2026-08-28 三连升级实验（v2.5.2 → v2.5.3 → v2.5.4 → v2.5.5：
> agent-0e50 两轮升级 + 4 个一次性验证 agent 建删全流程）。
> API 层「source_version 创建后不可改」约束的是**创建流程**；存量升级是目录级
> 操作，本文是标准做法。
> **当前目标版本：v2.8.70（2026-09-27 内核侧发布，开场白一行化 + 投递层退役版）**。
> 升级流程同 §1；语义变化见 §5 末节（v2.7.79 起）——**注意：管理面（xusi）与
> 内核须同批升级**（xusi v2.6.0 起投信/收信/会话索引全部走 facts.db，
> 旧 jsonl 通道已退役：旧内核 + 新 xusi 或新内核 + 旧 xusi 的邮箱会静默
> 断开）。升级顺序：先升管理面（本仓代码），再按 §7 批量升 agent。
> v2.7.80 = v2.7.79 的上游修复版（selftest 计数 off-by-one + entrypoint
> watch 双布局定位，见 docs/kernel-v279-upstream-feedback.md）；v2.7.79 的
> 临时修补包已从 versions/ 移除，本机存量若还在 v2.7.79 请按本文升到 v2.7.80。

## 升级通知信必含项（2026-12-21 主人令）

内核升级时 `workspace/playbook/` 种子**不会自动覆盖**（归大脑所有）；旧种子可能在
升级后与新内核冲突（实案 02bb：旧 `发信.md` 教已删除的 `send_mail` 工具，它改用了
`python3 -m xuseek mail`——那是入信口，写 `mail(from=admin)`，回信变成「管理员去信」）。
因此**每封自主升级通知信都必须包含「检查并更新种子」这一段**：

- 说明新内核 `xuseek/seeds/` 教学已更新、旧 playbook 不会自动覆盖；
- 要求智能体自主对照 `$XUSEEK_HOME/xuseek/xuseek/seeds/`（容器内 `/data/xuseek/xuseek/seeds/`）
  与 `workspace/playbook/`，对过时的旧种子用新种子覆盖/更新（有自有补充则合并保留；
  `邮箱收发.md`/`微信聊天渠道.md`/`计划任务.md` 属 `deploy/seedpacks/`，不在 xuseek/seeds，勿误删）；
- 提示常见坑：v2.10.52 起内核工具只剩 `run_shell`/`end_session`，发信只用
  `python3 -m xuseek send "…"`；`xuseek mail` 是入信口（写 `mail(from=admin)`），不是发信口；
- 要求更新后用正确发信口回一封简短回执（更新了哪些文件/已一致）。

## 0. 前置条件（顺序重要）

1. **git pull 管理面**到 `ca56645` 及之后——老代码把未标注脑分到 "premium" 档，
   与内核 v2.5.5 的 "power" 档不一致（只影响混合标注池的预算推导）。
2. **versions/ 放入内核新包**：`xuseek-v<版本>.zip`（统称 xuseek，前缀永久不变）（打包方法见
   [versions.md](versions.md)；包内根目录或唯一一级子目录两种布局都认）。
3. **etc/brains.toml 补齐每脑数据**：`tier`（power/economy）、`context_window`、
   economy 脑加 `note`（如"免费（自托管）"）。内核 v2.5.5 的**同档循环与按脑
   预检吃的就是这些数据**——不补则升级无收益（窗口未声明 = 不预检；tier 未
   标注全视同 power；行为与旧版相同，无害但白升）。

## 1. 升级操作（单 agent，停机约 1 分钟）

```bash
export XDG_RUNTIME_DIR=/run/user/$(id -u)   # 坑②：systemctl --user 必需
cd <xusi 目录>
python3.12 - <<'EOF'        # 坑⑧：裸 python3 在 Ubuntu 22.04 远端是 3.10，
                            #   无 tomllib（xusi 需 ≥3.11）——用 deadsnakes 3.12
import sys, shutil
sys.path.insert(0, ".")
from xusi import registry, agentops, versions
from xusi.config import get_config

AID, NEW = "agent-XXXX", "v2.7.4"          # ← 只改这两处
agent = registry.get_agent(AID)
OLD = agent["source_version"]
home = get_config().instance_home(AID)

# 0) 载体操作前通知（管理面对 agent 的承诺——2026-09-11 d093 无声灭审计定案后补）：
#    升级/重启对大脑就是「无声灭」（服务全灭、无预警）——投信让它事后归因
#    「断窗是管理面操作，无需排查」，会话中收到还能在停的宽限期里优雅收尾。
agentops.mail(AID, f"【管理面】内核升级 {OLD} → {NEW} 即将开始：载体会停止重建，"
                   f"你的常驻服务将短暂断窗，重建后自行恢复——此断窗为管理面操作，无需排查。")
agentops.stop(AID)                          # 1) 优雅停（agentops.stop：冻结进程先
                                            #    SIGCONT 解救再停，不裸调 systemdctl；
                                            #    desired_state 落 stopped，中途死不
                                            #    谎报，reconcile 不从半迁移目录乱拉）
src, tmp = versions.kernel_dir(home), home / "xuseek.new"   # 坑⑨：src 必须走
                                            # kernel_dir（兼容旧名 xuseek-v2 的存量
                                            # 实例——东京实案：直接用 SRC_DIR_NAME 时
                                            # rename 报 FileNotFoundError，卡在半迁移）
bak = home / f"{versions.SRC_DIR_NAME}.old-{OLD}"
for d in (tmp, bak):
    if d.exists(): shutil.rmtree(d)
versions.extract(NEW, tmp)                  # 2) 官方解压器（坑①：勿用裸 unzip）
_venv = src / ".venv"
if _venv.is_dir() and not _venv.is_symlink():
    shutil.move(str(_venv), str(tmp / ".venv"))   #   .venv 平移免重建（坑④）——v2.7.38 起两种
                                                  #   运行时都是实例目录里的真目录，平移通用；
                                                  #   软链 = v2.7.37 及更早的兼容层遗留，跳过
                                                  #   （新树首启自建，属预期的「重装一次环境」）
src.rename(bak); tmp.rename(src)            #   旧树留作回滚
registry.update_agent(AID, {"source_version": NEW})   # 3) 坑③：API 改不了这字段
agentops.audit("upgrade_kernel", agent=AID, **{"from": OLD, "to": NEW})
agentops.spawn_and_verify(registry.get_agent(AID))    # 4) 拉起 + 健康验收
agentops.start(AID)                       # 5) 坑⑥：agentops.stop 把 desired_state 落
                                          #    成了 stopped，spawn_and_verify 不回写——
                                          #    active 时 start() 只做 finalize（不重拉），
                                          #    恢复期望态 running；漏掉这步，下次
                                          #    manager 重启时 reconcile 会把已升级的
                                          #    agent 停掉
print("完成，旧树备份:", bak.name)
EOF
```

## 2. 升级后：config.toml 由 agent 自己改（v2 起 xusi 不再重渲染）

**内核升级不会重写 config.toml**；v2 起 xusi 也不再重渲染（config 只在创建时
渲染一次，此后归 agent 自治）。要把 tier / context_window / 预算 / note 写进去：

1. 管理员改 `etc/brains.toml`（tier/context_window/note 等新数据）；
2. **投信**给 agent：把新键值原文发给它，让它用 run_shell 自己编辑自己的
   `config.toml`（内核每口呼吸热重载，下一口生效）。

```python
from xusi import agentops
agentops.mail(AID, "请把你 config.toml 的 [brains.glm] 段更新为：tier = \"power\"、"
                   "context_window = 131072。另外 v2.7.5 起 [agent] 预算段已废除："
                   "max_context_tokens 由内核按大脑窗口自动派生、max_seconds 已删除，"
                   "请删掉 [agent] 段里的这两个键；如需轮数限额改用 [limits] max_rounds。"
                   "改前先自行备份 config.toml。")
```

## 3. 踩过的坑（每条都真实发生过）

| # | 坑 | 正解 |
|---|---|---|
| ① | 用 `zipfile.extractall` / 裸 unzip 解内核包 → `xuseek.sh` 644 → systemd 报 `Permission denied` 拉不起 | 一律走 `versions.extract`：还原权限位、无条件保证 `xuseek.sh` 可执行、防 zip-slip |
| ② | 后台脚本调 `systemctl --user` 全部 `not-found` | 先 `export XDG_RUNTIME_DIR=/run/user/$(id -u)` |
| ③ | PATCH 改 `source_version` 被拒（`_PATCHABLE` 白名单不含它） | `registry.update_agent()` 直改；不改则 webui/备份恢复显示错版本 |
| ④ | 担心 `.venv` 要重建 | 平移即可（`mv` 进新树，路径不变）——v2.7.38 起两种运行时都是实例目录里的真目录，平移通用；依赖没变指纹不漂移不重装，变了 xuseek.sh 按指纹自愈补装（有 uv 用 uv，失败回落 pip）；干脆不平移也行：新树首启自建，只是多装一次（实测 6~51s） |
| ⑤ | 担心停单元时 manager 抢拉 | 不会——reconcile 只在 manager 重启时跑，手动操作窗口安全 |
| ⑥ | 升级收尾后 desired_state 停在 stopped（agentops.stop 落盘、spawn_and_verify 不回写）→ 下次 manager 重启 reconcile 按期望态把已升级的 agent 停掉 | §1 脚本收尾补 `agentops.start(AID)`（active 时只 finalize、不重拉） |
| ⑧ | 内核目录改名（2026-09-26 xuseek-v2→xuseek）后：**实例自有脚本的硬编码旧路径**（ctl.sh 锚点/自愈脚本/BOOT 指令里的 `/data/xuseek-v2`）与**常驻服务未恢复**（收信口 8409 类断连，邻居报 >9 分钟拒连）——72ad 实案：ctl 锚点 rc=127、收信服务靠管理员投信才恢复；47db/8a43 同款残留已投信自修 | 升级/改名后**逐实例检查**：grep 实例 home 的 ctl.sh/workspace 里 `xuseek-v2` 残留；pidfile vs 进程对账（`kill -0`）；有发现投信让 agent 自修（72ad 已把锚点改成 VIRTUAL_ENV→python3→/data/xuseek→/app 探测式，可作范本） |
| ⑩ | bare 运行时升级（AutoDL 等无 systemd）：agent 用自己 ctl 起的大服务（vllm 类）挂在 setsid 监督器进程组里，`agentops.stop` 收组时**连带杀死**——若是舰队脑端点（audl-4080 实案：6018 断供 12 分钟），其他智能体的大脑调用当场缺供 | 升级后**立即探活对外口**（curl 该 agent 声明的服务端口）；死了立刻投信 agent（它按自己 playbook 的 ctl 配方恢复，冷加载 vllm 要 ~10 分钟——先投信再兜底）；其恢复命令在 `workspace/playbook/llm-服务运维.md` 类文件里，兜底代跑也要走**它自己的 ctl**（保看门狗/pidfile 模式） |
| ⑪ | 内核目录改名（xuseek-v2→xuseek）后 **venv/bin 里 13 个 console script 的 shebang 仍指死路径**（cf05 实案：pip/uvicorn/fastapi 等 `which` 在、执行 `not found`，静默三周才撞见）——venv 平移不改 shebang | 改名/升级后对 venv/bin 做一次 shebang 修正（sed 替换旧路径）或重建 venv；`python -m pip` 不受影响、主链路无恙，但「照文档敲 pip install」会误导人。0d18 系容器内 venv 不受影响（容器路径未变） |
| ⑨ | §1 脚本的 src 直接取 `versions.SRC_DIR_NAME` → 存量实例还是旧目录名时 rename 报 FileNotFoundError、**卡在半迁移**（服务已停、新树已解包、venv 没平移）——tx-tokyo-1 两实例实案 | src 走 `versions.kernel_dir(home)`（新名优先、旧名兼容）；已在半迁移态时手工收尾：wrapper → 新树改名 → venv 平移 → 旧树备份 → spawn |
| ⑦ | docker compose build 永久挂死、零输出零事件（tx-bj-3 实案）：buildx bake 冷路径解析基础镜像 manifest/attestation 时**不走 daemon.json 的 registry-mirrors**，直连 registry-1.docker.io 在墙内静默挂死且 bake 无超时；杀客户端还会楔死 dockerd 内置 buildkit 控制器（后续构建排队不启动，重启 dockerd 才解） | 已内建修复（dockerctl 构建前解析 Dockerfile FROM 行逐一 `docker pull` 走镜像站预热，失败静默）。手工应急：先 `docker pull <基础镜像>` 把元数据拉齐，构建即秒级；已楔死则 `sudo systemctl restart docker` |

## 4. 验证清单（升级后 5 分钟）

- [ ] journal 启动横幅：`大脑：X（故障转移兜底: …）`——兜底名单应是**同档**脑，不是全池
- [ ] `config.toml`：`[brains.X]` 带 `tier` / `context_window`；
      旧 `[agent]` 预算段已清掉（v2.7.5 不再认——max_context_tokens 改自动派生、
      max_seconds 删除；轮数限额只剩 `[limits] max_rounds`）
- [ ] 事件流 `llm_response.brain` 正常粘滞、无 `llm_error` / `llm_retry` 风暴（观察 1~2 个会话）
- [ ] **实例自有脚本无旧路径残留 + 常驻服务已恢复**：grep 实例 home（ctl.sh/自愈脚本/
      BOOT 指令）无 `/data/xuseek-v2` 硬编码；`data/*.pid` 与进程 `kill -0` 对账全活；
      对外口（收信/数据服务）实测可达——死口邻居视角 9 分钟起步才报（见坑⑧）

## 5. 语义变化提醒（内核 v2.5.5）

- **故障转移同档循环**：跨档不再自动兜底；档内全灭的错误会提示其它档（跨档走
  投信让 agent 自己改 default）。
- **未标注 tier 视同 power**：全未标注的存量池行为一字不差；「已标注 + 未标注」
  混合池里，未标注脑会加入 power 轮转。
- **发送前按 context_window 预检**（≥2 脑的池跳过装不下的脑）；单脑池无预检，
  400 自然报错。
- **playbook 种子只补缺**：存量 agent 的 `llm-调用.md` 不会自动更新（归大脑
  所有）；要告知智能体新档位语义走 send_mail。
- 会话内预算恒定的不变量成立：预算 = 同档最小 − 8k，任何中途换脑都不会把
  可用窗口换小。

### 内核 v2.7.x 新增（2026-08-29，v2.7.4）

- **撤 init**：升级流程不受影响（playbook 从不调 init）。serve/run 预检就是唯一
  引导点：config 缺失才写模板（xusi 创建时已渲染，不会触发）；经验库/能力包
  种子无条件幂等补播。
- **能力包 `[capabilities]`**：开关写 config.toml（机器不代写，可投信让 agent
  自改）；开启包的重依赖由 xuseek.sh 启动时按指纹自愈安装，装不上软失败只警告、
  不阻呼吸。
- **xuseek.sh 自愈增强**：venv 失效自动重建；依赖指纹（python 版本 + 主依赖 +
  已开 extras）不一致才重装。
- 升级后顺带投信告知：`./xuseek.sh capabilities list` 看本版本能力包；种子已在
  workspace 播好，用不用归大脑。

### 内核 v2.7.5（2026-08-30）：清理 [agent] 预算段

- **max_seconds 删除**；**max_context_tokens 改为自动派生**（default 同档**可用**脑
  已声明窗口的最小值 − 8192，内核现场活算、不可配置——管理面/管理员都不再手算）。
- **可配置限额只剩 `[limits] max_rounds`**（0 = 不限；到顶优雅结束）。
- 升级后存量 config.toml 的 `[agent]` 段是死配置（内核不认、静默忽略），
  投信让 agent 清掉（见 §2 模板）；不清也不报错，只是留着误导人。
- 管理面已同步（xusi ≥ 本提交）：创建渲染按所选内核版本分叉——≥2.7.5 写
  `[limits] max_rounds`（budgets 里的 max_seconds/max_context_tokens 渲染时
  忽略并在配置里留注释），更早版本仍写 `[agent]` 三段。

### 内核 v2.7.79（2026-09-20）：facts.db 事实账时代（管理面 v2.6.0 同步收敛）

- **事实账取代 jsonl**：mail/outbox/会话索引全部落 `data/facts.db`（SQLite
  WAL，行号=rowid，只增不减）——`mailbox.jsonl`/`outbox.jsonl`/
  `sessions.jsonl`/`offsets.json` 全部退役。管理面投信/收信/会话列表走同一
  账本；升级后旧 jsonl 文件留在 data/ 里是死数据，可让 agent 清掉。
- **呼吸面看门狗**：`[limits] session_stall_s` 键退役——判活的眼睛长在壳里
  （docker：入口 shim 的 stall_watch，`XUSEEK_STALL_S` env；systemd：管理面
  每 5 分钟瞬态 timer 跑内核 stall_check.py，停滞即重启单元）。升级后 config
  残留该键会 stderr 大声提醒，投信让 agent 删掉。
- **`[capabilities]` 段退役**：amem 资产（packs/amem）无条件播种、重依赖
  归大脑/管理员自装（配方 playbook/依赖安装.md）；`[retention]` 段退役
  （会话存档不代删，超软阈值只记 sessions_over_cap 事实）。
- **升级后投信模板**（让 agent 自己清理死配置）：

```python
from xusi import agentops
agentops.mail(AID, "内核已升级至 v2.7.79：① 请删除 config.toml 里的 "
                   "[limits] session_stall_s、[retention]、[capabilities] 段"
                   "（均已退役，留着只会收到启动提醒）；② data/ 下旧的 "
                   "mailbox.jsonl / mailbox_log.jsonl / outbox.jsonl / "
                   "sessions.jsonl 是退役通道的死数据，信箱与会话索引现在都在 "
                   "data/facts.db 里，确认无误后可自行清理。")
```

### 内核 v2.7.98（2026-09-22）：[xmem] mount 选项裁撤——enabled=true 恒起手全挂

- **`[xmem] mount`（demand|always）整体移除**：v2.7.96/97 的按需挂载状态机
  （起手只挂一行声明、首调才挂完整 schema、闲置 8 轮摘回）裁撤，回 v2.7.95
  行为——`enabled=true` 会话起手五件工具全挂。config 残留 `mount` 键被内核
  静默忽略（死配置），建议让 agent 删掉；管理面 `xusi patch --xmem on|off`
  整块重渲染时会顺带清掉旧块里的 mount 行。
- **管理面同步（xusi 本提交）**：create/patch/API/WebUI 的 `--xmem-mount`
  选项全部移除（2.7.96/97 内核无 mount 键 = 缺省 demand，与旧缺省渲染同义，
  向后兼容；仅 v2.7.96/97 的 always 档不可再选——全队升 2.7.98 后 moot）。

### 内核 v2.8.66（2026-09-26）：svc 看护退役——服务判活责任归大脑

- **`xuseek svc` 看护整体移除**：`xuseek/svc.py` 删除、daemon 休眠期探测
  （`_svc_probe`）删除、CLI `svc register|unregister|list` 删除。
  `data/svc_registry.json` 成死数据；**自起服务掉线不再按铃**。判活分两层：
  ① 经壳启动（start_wrapped）的常驻服务由壳看门狗管（进程死即按铃，没变）；
  ② agent 自己 ctl 起的服务，判活归大脑自己（掉线发现延迟 = 下口开场，
  最坏 = 休眠间隔）。
- **退役裁定（2026-09-27 用户定案，四方分析）**：登记制看护是「空转陷阱 +
  假安全感」——不登记就永不响铃，登记了就以为有人在看。机器只守「壳内进程」
  一条边界铁律，业务健康语义归 agent（它比固定 probe 更懂自己的服务）。
  观察者与被观察者分离的外部共识靠壳看门狗这层确定性 tripwire 兜底。
- **升级后投信模板（必投）**——这是责任转移：agent 不改自己 playbook 就没人
  看家（0d18 实案：容器重建后 23 个非壳孪生实例全死无铃，agent 自检才补上）：

```python
from xusi import agentops
agentops.mail(AID, "内核已升级至 v2.8.66：① **svc 看护已退役**（`xuseek svc` "
                   "CLI、daemon 探测、svc_registry.json 全部移除）——你自起的常驻"
                   "服务掉线不再有任何铃。请把 playbook/常驻服务.md 里的 "
                   "`xuseek svc register` 旧节改写为：经壳启动（start_wrapped，"
                   "壳看门狗按铃）+ 自检腿（每口开场例行：进程面 pidfile+kill -0 / "
                   "健康面 healthz / 业务面心跳 / 对账）。记住「形（pidfile 在）≠"
                   "活（端口在听 + healthz 答得出）」。② data/svc_registry.json "
                   "是死数据可清理。③ config 残留 params_blacklist / [limits] "
                   "context_soft_warn_ratio 请删（已退役，残留会被大声提醒）。"
                   "范本可参考 agent-0d18（墟寻）改写的常驻服务.md §七 + "
                   "scripts/instance_sweep.py 自扫。")
```

- 同批语义（2.8.50–2.8.66 窗口，随信一起告知）：能力目录瘦身（system_time
  探针与 brains 的 params_blacklist 移除）、`[limits] context_soft_warn_ratio`
  退役（v2.8.51，残留键大声提醒）、skip_over_window 路由判断留痕、连续失败
  计数不响铃（改开场白直方图可见）。

### 内核 v2.8.70（2026-09-27）：开场白一行化 + 投递层退役 + [xmem]/[amem]/[paths] 段退役

- **开场白一行化**：9 个 section 删除、装配状态归零（一次读函数，`_state_lines`
  等全删）；信行只报计数、铃只读不消费、去重走账本位点。agent 的自检腿/BOOT
  若依赖旧开场字段（状态块/崩溃 digest/早醒行/眼睛行）要自改——这些现在都
  收口为事实行（facts 读通道）。
- **投递机制整层退役**：drain/双游标/溢出全删；位点 = session_end 行号本身；
  `context_tokens` 假 0 改 null。管理面兼容：daemon status 六字段形状未变
  （v2.6.2 直连可用）。
- **段退役三件**：`[xmem]` 段整体退役（**xmem 强制常开不可关**，旧 mount 键
  同退役）；`[amem]` 段退役（档位裁决 = 显式实参或 env `AMEM_LLM_TIER`）；
  `[paths]` 段废弃（data/workspace 恒在 home 下，跨盘用软链）。三个段都有
  统一退役键表大声提醒（与其余退役键同口径，v2.8.69 起）。
- **0B 残件自检删除**（v2.8.64）：机器不再巡检 workspace 卫生——0B 事实不再
  出现，agent BOOT 引用 0B 指针的段落要自改；断链检测同样归大脑（自检腿）。
- **svc 看护退役**（v2.8.61，从 2.8.66 延续）：机器只守壳内进程，业务健康与
  自起服务判活归大脑——changelog 明示「升级信须带责任转移说明」。
- **升级后投信模板（必投）**：

```python
from xusi import agentops
agentops.mail(AID, "内核已升级至 v2.8.70。① **开场白一行化**：旧状态块/"
                   "崩溃 digest/早醒行/眼睛行已收口为事实行（facts_since/"
                   "facts_tail 读），信行只报计数——你的自检腿/BOOT 若依赖旧"
                   "开场字段请自查改写。② **投递机制退役**：位点=session_end "
                   "行号，无需迁移。③ **段退役**：config 里 [xmem]（xmem 现在"
                   "强制常开）、[amem]（档位改 env AMEM_LLM_TIER）、[paths] "
                   "三段请删除（残留会有大声提醒）。④ **0B 自检已删**：机器不再"
                   "巡检 workspace 卫生——卫生面（断链/旧位 db/散落 .bak）"
                   "归你的自检腿。⑤ svc 看护退役（延续 2.8.66）——**掉线静默化"
                   "三件套**：① 常驻服务一律经壳启动（start_wrapped，壳看门狗"
                   "秒级按铃，与你自身健康无关；壳外裸挂=掉线无铃、自担）② 自检"
                   "腿判活（进程/健康/业务/对账，0d18 的 opening_legs 为范本）"
                   "③ 对等互检（邻居观察）。壳启动是硬性要求，自检是补充。")
```

- 升级观察要点（单点试点 checklist）：boot 横幅 + 退役段警告行数；第一口
  开场白新格式；会话正常 end_session、next_wake 正常；自检腿是否报错并
  自适应；投信/回执通道（账本即通道）正常。

### 内核 v2.9.30（2026-10-07）：种子配方加转化闸——队列管未读，todo 管未办

- 读信铃队列**每件过转化闸再清**：纯知会→直接清；要办→当场办或立 todo 条
  （写明向谁/办什么）。清空的含义从「已读」升格为「件件已转化」——义务不再
  随清空蒸发（此前回信漏进 summary=收件人错位，干脆忘了=静默丢失）。
- 收件人纪律：回信是外发件——给管理员走 send_mail、给对等走对等桥，永不过
  summary.md（它只有一个收件人：下一口的自己）。
- 队列只能表达未读是被节律钉死的（队列非空即醒：未办件留队劫持呼吸）——
  「读了就清」不是 bug；缺的是中间这道转化闸，教义补上，内核零改动。
- 存量投信话术：「来信读完先转化：要办的立 todo、回信走 send_mail，然后才清
  队列；summary 只写给下一口的自己。」

### 内核 v2.9.29（2026-10-07）：种子配方加分拣法

- 「xmem-记忆分层」技能每口流程末尾加一行**一问一行**：换了大脑三个月还对→BOOT；
  刚醒的我必须知道→summary.md；这事完了吗（没完=活着）→todo；三个月后还有用→
  xmem/amem。写哪由问题决定，不由偏好决定；写错自罚可见（伪 todo 两口过期/
  BOOT 有墙喊/todo 删身份即发现）。
- 该行随种子出生抵达**新**大脑；存量升级不重跑种子——要补就投信照抄这一句。

### 内核 v2.9.28（2026-10-07）：summary 文件直写——交代 = data/summary.md（信不过内核的手）

- **end_session 的 summary 参数退役**（carry 同款：传了响亮 TypeError，schema 不再
  暴露）。交代改为大脑亲手的普通文件 `data/summary.md`：写随做、覆盖写=新顶旧，
  下口开场自动注入（8K 大声墙，文件不动）——内核只递不写；账本 session_end 行零改动。
- **开场白加两段**：summary 段（有则注入）+ 条件脏死一行（残留行晚于收尾行 =
  信可能过期——失忆者不知道自己脏死过，收件人失能判据同信注入；新收尾行覆判自清）。
- **存量 agent 升级后**：旧习惯带 summary 收口会报参数错误，大脑读新工具描述/种子
  配方自愈；可投信一句点破：「交代写进 data/summary.md（新顶旧，醒来即见），
  end_session 只管睡/停」。
- 教义一句：**「BOOT 装换了大脑还对的话；summary 写给下一口（data/summary.md，
  新顶旧）；todo 随手记账——接活即增条，做完即删。哪个通道只涨不跌，就是住错了
  地方。」**

### 内核 v2.8.88–91（2026-10-02）：身份面减法轮 + letter/1 指针教学（全队已升）

- **88 身份卡示例均质化**：示例不再写死具体全称根 id，改「现取现读」口径
  （勿抄示例——读根目录取真值）。
- **89 letter/1 指针教学化**：letter/1 规范单点 = `GET /letter1`（自述键
  `"letter":"letter/1"` 选择启用）；信里留指针，正文随实现演进。
- **90 amem 模型产物「先复制再下载」**（防下载期产物竞态/被清理）。
- **91（减法轮，撞号处置单源化）**：B1 撞号处置照根退回文案=「换新 id」
  （非「改名」）；B2 旧目录条目读取规则（id 形如 http… = 旧格式，该值即
  地址）；B3 want_id 回执校验槽位——仅 4 位小写短 id，旧地址署名留空白；
  B4 注册区分大小写——不静默 `.lower()`，响亮拒绝。
- **2026-10-02 全队推送**（40 台/10 主机，含根 86c0）：增量信四段自足
  （playbook 不随升级同步）；三台本地 LLM 主机最后推。报告见
  `work/报告-内核v2891全队推送-20261002.md`。
- **坑⑬（bare 裸机运行时）：升级停机 = 常驻服务 + 壳看门狗陪葬**——stop
  杀进程树，vllm/llm_proxy/inbox 与 ctl.sh 的 nohup 包装一起没、不会按铃
  （本轮 f280 实案）。恢复走实例自己的配方（`. ctl.sh` + start_wrapped，
  或 `ops/restart_vllm_embed_v2.sh start`），环境同大脑会话口径
  （`VIRTUAL_ENV=实例 xuseek/.venv` 进 PATH、cwd=workspace）；管理员代拉
  后须投信通报该 agent（避免它归因错乱）——服务判活责任在 agent，代拉
  只是止血。
- **坑⑭：systemd 瞬态单元残留撞名**——升级 spawn 时旧
  `xusi-a-<id>.service` 尚 loaded（未收集）→ `systemd-run` 报 "Unit … was
  already loaded or has a fragment file"。等 systemd 收集（`--collect`，
  分钟级）后 `python3.12 -m xusi start <id>` 即可；残留期勿反复 spawn。
- **坑⑮：批量脚本 `| tail -n` 吞退出码**——管道退出码 = tail 的 0，失败被
  伪装成 rc=0（本轮 llm-1-4355 的 spawn 失败即由此漏检，靠事后扫 process
  面补出）。批量驱动判 rc 不接管道（或 PIPESTATUS）。

### 内核 v2.8.87（2026-09-30）：id 身份体系——存量靠投信迁移，内核零运行时

- **id（4-hex 短号，分配制/终身）即对外身份**：管理面 create 渲染
  `instance_id = "短号"`（87e5198）；内核 `handover_id()` 启动预检交割身份卡
  `workspace/playbook/我的身份.md`（id+全称写法+撞号处置；幂等，删卡+改
  config+重启=重交割）。**升级不重渲染 config**——存量 agent 的四步迁移
  （config 短号/身份卡/自述 id 字段+X-Peer-Id/按 id 重登记根目录）靠投信
  令其自办（LLM 做，数分钟~数小时自节奏）；细则见内核
  docs/proposal-id-as-identity.md、interconnect.md §2.1。
- **升级信即迁移令**：信模板与名册对照见 work/投信-id身份迁移-20260930.md
  （2026-09-30 已全队投递：37 台 + 根实例 86c0 专件）。大跨度（≤2.8.48）
  随信带语义附录（段退役/队列收口/开场白一行化/svc 三件套/自改覆盖）。
- **根实例 = agent-86c0 的 directory_server 服务**（引路星，www.oppry.com:8400
  双门牌 → tx-sv-1 host 网）：升级 86c0 = 根目录断窗，其服务随它的下一口
  呼吸自愈；期间对等发现暂停（同伴有缓存联系），登记排队等它回来。
  **根 id = 86c0（一实例一 id）**——勿再给根另配预留号（09-30 实案：先投
  4a2f 后更正 86c0，两号并存曾致一信矛盾）。
- **坑⑫（控制端本机）：docker bridge 断供但 host 网正常**——构建容器 apt
  全挂（VPC 内可达、公网方向无声丢包，tcpdump 见 SYN 出无回包；iptables
  双后端 legacy/nft 并存但 legacy 为空、非双 NAT），**运行容器 host 网所以
  无人察觉，只有 compose build 踩坑**。解法：`docker build --network=host
  --build-arg APT_MIRROR=… -t xuseek:<v> <context>` 手工出镜像后 spawn 复用
  （context 必须是**已换新树的实例目录或 zip 解包目录**——绝不能拿未升级
  实例的旧树当 context，会打出假 tag）。远端各机 bridge 独立体检：
  `docker run --rm python:3.12-slim python3 -c "…create_connection((镜像源,80))"`
  ——**测试目标用该机 etc/xusi.toml 里配的镜像源**（compshare-104=ustc、
  hdhz-nas=tuna；拿腾讯内网源测非腾讯机=假阴性）。

### 内核 v2.8.80/81（2026-09-27 晚）：消息通道收口——mail.txt 队列双写铁律


- **信箱/门铃改队列文件**：data/mail.txt、data/bell.txt（大脑 read_file 读、
  读完清空=声明已读；事实账 mail/bell 行=归档不唤醒）；**唤醒=队列非空**；
  开场白一行带「读完清空」声明。2.8.71-77 另有全库四原则收口/daemon 状态
  归零（status 从 data/ 落盘推导，六字段形状不变）/机器的话=事实等。
- **铁律：管理面必须 ≥ commit 2e34ba7**（agentops.mail 双写 mail.txt——
  只写 facts 的旧管理面在新内核上**信会静默丢失**：无队列行=不唤醒、大脑
  不读）。升级 2.8.80+ 前先 remote upgrade 全队管理面。
- **投信模板追加一条**（自改补丁与升级覆盖的第三实案：0d18 330/331 被冲掉）：
  「若你自改过内核源码（xuseek/ 下），升级已覆盖旧树——备份在
  xuseek.old-<旧版>，请自备重打清单；值得上游的修复发管理面转建议书」。
- 升级信模板：在 v2.8.70 模板五条后追加「⑥ 消息通道收口：mail/bell 走
  队列文件（读后清空=已读），事实账行是归档」。
- **大跨度升级（如 2.7.98→2.8.82）的队列教学兜底**（0ac2 实案）：旧时代 agent
  没有「read_file mail.txt + 读后清空」习惯 → 升级信躺队列 → 「信未读→每 5 秒
  被唤」空转半小时（每口 1-3 轮 LLM 白烧）。补救顺序：① 投催办信（可能仍不读）
  ② **停追**：mail.txt 挪到 mail.txt.held-<日期>（信息保留在 facts 归档）
  ③ **BOOT 顶部注入一次性教学节**（系统提示含 BOOT 快照=必读通道），注明
  「读完照办后删除本节」——0ac2 实测：下一口 9 轮读完全部 4 封信、恢复服务
  （壳启动）、删 config 段、删注入节、回执道歉，全程干净。兜底手法可用，
  但先投信再动手。
- **掉线静默化三件套（v2.8.66 起 svc 退役后必带的硬性建议，升级后投）**：
  ① **常驻服务一律经壳启动（start_wrapped）**——壳看门狗秒级按铃、与你自己
  健康无关；壳外裸挂=掉线无铃、自担（ca2d 长假双断供实案）；② 自检腿判活
  （进程/健康/业务/对账，0d18 的 opening_legs L1-L6 + hygiene_sweep 为
  全队范本，可抄）；③ 对等互检（0ac2 值班报告模式）。三件套写入模板第⑤条
  svc 说明处，**不再写「或」**——壳启动是硬性要求，自检是补充。

### 内核 v2.7.39–v2.7.41（2026-09-12）

- **`[[services]]` 段退役（v2.7.40）**：常驻服务的判活从 daemon 移到**启动壳看门狗**
  （壳 `wait` 服务进程、死即按铃——壳不睡觉，见种子 `常驻服务.md`）；daemon 不再
  读此段。升级后 config 残留 `[[services]]` 会 stderr **大声提醒**（不静默：静默
  会让大脑误以为还有人看着）但**不再有人守护**——须投信让 agent 把常驻服务改经
  ctl 壳启动并删除该段（2026-09-12 agent-f3c2 实测：config 无此段，零影响）。
- **冻结/长假可见化**：休眠期 SIGSTOP 冻结或唤醒点已过 ≥60s 才醒，status 记
  `last_freeze_gap_s` + stderr 一行——缺口可见，不是假安全感（parked 驻留无唤醒
  点、冻结不可见，接受）。
- **软链式 venv 修复**：环境 bin 探测锚 `sys.prefix` 而非 `resolve(sys.executable)`
  ——`python3 -m venv` 软链式 venv 下 resolve 展开软链到 /usr/bin，venv 探测落空、
  PATH 前置失效（VIRTUAL_ENV 恒空血训）；selftest 有回归线。
- **种子第八主题**：`常驻服务.md`（ctl 壳启动协议 / 看门狗 / 静音停机）。

### 内核 v2.7.12（2026-09-02）：互联由内核自完成 + [[roots]] 出生交割

- **xusi 的互联公告板已删除**（管理面 v2.2.0）：publish/request_directory 信封、
  注册表 interconnect 字段、WebUI 互联标注全部移除——互联不再经过 xusi，
  xusi 彻底本地化管理。
- **根智能体（目录服务）**是互联发现的唯一方案（内核 docs/interconnect.md）：
  实例间两两直连，根只解决「互相知道」这一件事。token 由根签发，管理员只是
  把它抄进出生 config 的信使。
- **`[[roots]]` 出生交割键**：address + token 齐备的条目在启动预检时一次性
  交割到 `workspace/playbook/根智能体.json`（与 mission → 初心.md 同构），
  交割后 config 里的该段即死键；重交割 = 删该文件 + 改该段 + 重启。
- **存量 agent 接入互联**：升级后 config 无 `[[roots]]` → 照常启动、暂不接入。
  要接入时**投信**把根地址与 token 发给 agent，让它自己加 `[[roots]]` 段
  （v2.7.12 内核认识；config 每口呼吸热重载，但交割发生在启动预检——加段后
  需一次重启生效，用卡片上的「⟳ 重启」即可）。
- **新建 agent**：xusi ≥ v2.2.0 的创建对话框 / `POST /api/agents` 有 `roots`
  字段（仅 v2.7.12+ 内核有效，选了旧版内核时创建报错 400）。

## 6. 回滚

```bash
export XDG_RUNTIME_DIR=/run/user/$(id -u)
systemctl --user stop <unit>          # docker 实例改用 `python -m xusi stop <id>`
mv instances/<id>/xuseek-v2/.venv instances/<id>/xuseek-v2.old-<旧版>/.venv
mv instances/<id>/xuseek-v2 instances/<id>/xuseek-v2.failed
mv instances/<id>/xuseek-v2.old-<旧版> instances/<id>/xuseek-v2
# 再 registry.update_agent 改回旧版本号 + spawn_and_verify（同 §1 脚本尾段）
```

回滚对两种运行时同样直接：`.venv` 是真目录（v2.7.38 起），`mv` 回旧树即用；
docker 实例**不涉及镜像**——镜像 fleet 共享（`xuseek:<version>`）且与实例
内容解耦，回滚只是换内核副本目录。

## 7. 批量升级建议

- 先升 1 个 agent 观察半天，再批量（§1 脚本循环 AID 列表，各自停机 ~1 分钟）。
- **v2.8.66 起：升级信必须带 svc 退役说明（§5 v2.8.66 模板）**——责任转移不
  投信 = 该 agent 的非壳服务无人看家；批量时逐家投、回执逐个收。
- **v2.8.70 起：升级信改用 §5 v2.8.70 模板**（svc 说明并入，另加开场白一行化/
  段退役三件/0B 自检删除）；先单点试点观察一口会话节奏再批量。
- **v2.8.91 起：增量信 = 四段自足**（playbook 不随升级同步、永不覆盖；信里
  必须自含本版语义 + 其一指针）；三台本地 LLM 主机（compshare-04/audl-4080/
  compshare-104）排最后推；升级后逐机核 `status --json` 的 process 面
  （registry 版本 ≠ 活着，见 §5 坑⑮）。
- 一次性 / 实验 agent 直接**删除重建**更省事：新建缺省即取 versions/ 最新版。
- 稳定后删掉 `xuseek-v2.old-*` 备份树省磁盘（实例目录可单独迁移，别把 GB 级
  备份带着走）。

## 8. 容器运行时（docker）的 agent

**本 playbook 对 docker agent 原样可用**：停机 → 换目录 → 改注册表
`source_version` → spawn_and_verify。**镜像基本不动**——v2.7.38 入口 shim 起，
跑的是实例目录自己的 launcher/源码/`.venv`；镜像 fleet 共享
`xuseek:<version>`（只是运行环境 + 兜底副本），升到新版本时全队只构建一次
（第一个升的实例触发，含内核 selftest 门禁，其余复用），「忘重建镜像」
事故类从结构上消失。§1 的 `.venv 平移`对 docker 实例同样适用（v2.7.38 起
也是真目录；旧版遗留的兼容软链会被守卫跳过、新树首启自建）。首启如遇
解释器/依赖差异，venv 自愈原地重建或补装（分钟级，一次性）。回滚同 §6：
换回旧树 + spawn，镜像无关、秒级起。镜像重建仅当换基础镜像（python 版本）
或系统依赖变化；旧镜像清理交 `docker image prune`。详见
`docs/container-runtime.md`。
