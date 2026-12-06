# 内核 v2.10.28 评审建议(2026-12-05)

> 2026-12-05 · 评审对象:`73f1f1b`(v2.10.26–28,单提交,16 文件 +205/−16;基线 `67cd8cc`)· 结论:方向成立,建议修 6 条 · 性质:评审建议,未落分支
>
> 本批三个收口版并一个提交:自升级激活教学(只教学,零新机制)、timeout=0 拒绝(config 面 + call_brain 入口双防线)、Dockerfile 去 ghcr uv。方向符合「能让 LLM 做就让 LLM 做」:自升级只讲事实(运行版本/不热加载/激活路径/确认口),不加指纹、扫描、自动重启;timeout=0 把旧 docstring 的错误口径(「0=无上限」,实际是非阻塞立刻失败)变成响亮拒绝。验证:selftest 851/851、e2e 104 项 398s 全过;负对照坐实 timeout=0 修复真实缺陷(旧代码静默放行 0.0、零警告)。
>
> 本批发现多数来自 code-review 技能(max,12 条;2 条被驳回),全部逐条在本机实测复现后才采信;第 6 条(HOME)为本轮评审与技能各自独立发现。
>
> **按「内核只管内核:保证正确,错误上报就可以了;不该内核做的事一定不能做」重审**:九条全部通过——没有任何一条让内核替 LLM 做决定、加扫描或自动纠正。#1–#4 是内核自身的正确性(校验门自己崩、同一概念两个入口行为不一、静默吞错、报错不指因),修法全是「把错误响亮报出来」,改值永远归调用方;#5 是修正系统提示里一句可能为假的断言(内核说的每句话要正确,是否激活仍全归大脑);#6 是部署面声明与实际一致;#7–#9 是文档/注释/测试的正确性。

## 〇 总表

| # | 位置 | 问题 | 一句话 |
|---|------|------|--------|
| 1 | `xuseek/llm.py:610` | call_brain 超大整数 timeout 裸抛 OverflowError | 本提交新校验自己崩——同一提交 config 面防了同情形 |
| 2 | `xuseek/llm.py:554` | make_brain_pool(timeout=0) 直通 socket | 校验只在 call_brain 一层,程序面无门 |
| 3 | `xuseek/config.py:278` | `timeout = true` 静默生效成 1.0 秒 | bool 漏过 `_num` 的 float() 转换;`context_window = true` → 1 同病 |
| 4 | `xuseek/config.py:278` | timeout 超大浮点(1e18+)直通 socket | settimeout 抛 OverflowError,池报「全灭」不指因 |
| 5 | `xuseek/agent.py:63` | 系统提示无条件断言「restart 会拉起」 | 同一前提在工具注记与种子都如实告知,唯独每口注入的这一句漏了——修正错误断言,非加监管 |
| 6 | `Dockerfile:17,:36` | 注释宣称「容器 HOME=/data」但无人设置 | pip --user 实落 /root/.local,重建即丢——与宣称相反 |
| 7 | `tests/selftest.py:6229` | 注释残留旧口径「0/负=read 无上限挂起」 | 全仓唯一残留,误导维护者把 0 放回来 |
| 8 | `docs/kernel-os-interface.md:6` | 接口正本基线仍写「v2.10.20 批次(未发布)」 | v2.10.28 已发布,部署方无从判断契约状态 |
| 9 | `tests/selftest.py:329,:675` | 两条新检查断言偏弱 | 哨兵检查 0 断 0 对拒绝型回归不敏感;-1 臂没钉原因串 |

各条来源:#1–5、#7–9 来自 code-review 技能,逐条实测坐实;#6 评审与技能各自独立发现;#2/#3/#4 是本批新门没封到的既有缺口,因与本批同一主题(timeout 收口)顺手一并修。

## 一 call_brain 的 timeout 校验会在超大整数上崩(#1)

**现状**(`xuseek/llm.py:610`):

```python
    if timeout is not None:
        if (not isinstance(timeout, (int, float)) or isinstance(timeout, bool)
                or not math.isfinite(float(timeout)) or timeout <= 0):
            return {"error": ("timeout 须为正数秒；0 不是“无上限”，"
                              "而是 socket 非阻塞（请求会立刻失败）")}
```

**为什么要紧**:大脑经 `llm_call` 传 `timeout=10**400`(JSON 整数任意精度,工具执行器不做类型/范围收敛),`float()` 裸抛 `OverflowError: int too large to convert to float`——在第一个 try 之前,大脑看到的是 opaque traceback 而非可修正的错误。同一提交里 config 面 `_num` 恰好防了同样的情形(`config.py:269` 的注释写着「旧代码能吃 400 位整数,新代码不能退步到崩机」)——一个面防、另一个面崩。实测(73f1f1b 原样):`call_brain(timeout=10**400)` → OverflowError。

**改法**:校验提成 `_timeout_guard`,顺带把分型、上限(见 #4)、程序面共用(见 #2)一次收口:

```python
def _timeout_guard(timeout) -> str | None:
    """timeout 门（call_brain 与 make_brain_pool 共用一口）：须为正数秒。

    0 不是「无上限」，是 socket 非阻塞（请求立刻失败）；bool/非数字/非有限/
    超大值（socket 层 OverflowError）一律当场拒，错误直达调用方。"""
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
        return "timeout 须为正数秒（数字）"
    try:
        t = float(timeout)
    except OverflowError:
        return "timeout 超出范围（超大整数）——传实际需要的秒数"
    if not math.isfinite(t):
        return "timeout 须为正数秒（有限数字）"
    if t <= 0:
        return ("timeout 须为正数秒；0 不是“无上限”，"
                "而是 socket 非阻塞（请求会立刻失败）")
    if t > READ_TIMEOUT_CEIL:
        return f"timeout 上限 {READ_TIMEOUT_CEIL} 秒——传实际需要的秒数"
    return None
```

call_brain 里替换为:

```python
    if timeout is not None:
        _terr = _timeout_guard(timeout)
        if _terr:
            return {"error": _terr}
```

**配套**:selftest 新钉「超大整数 timeout 当场拒不崩」;现检查(`_tzero` 含「非阻塞」、`_tneg` 含 error)不受影响。

## 二 make_brain_pool 无门(#2)

**现状**(`xuseek/llm.py:554`):`make_brain_pool(timeout=0)` 构造成功,timeout 原样存进池,到达 `httpclient` 的 `settimeout(0)`。实测确认。

**为什么要紧**:程序面(`make_brain_pool().chat(...)`,llm.py docstring 与种子《llm-调用》都教)是大脑写脚本的真实入口——本批教的「0 是非阻塞不是无上限」在程序面绕过门直达 socket,失败形态是裸 socket 错误/间歇失败,没有「timeout 须为正数」的指因。

**改法**:同一门口(见 #1 的 `_timeout_guard`),在 `make_brain_pool` 里 `cfg = cfg or get_config()` 之后:

```python
    if timeout is not None:
        _terr = _timeout_guard(timeout)
        if _terr:
            raise ValueError(_terr)
```

程序面抛 ValueError 带同一信息(程序调用,异常是惯例;校验在入池前,不触网)。

## 三 config 面 bool 漏过(#3)

**现状**(`xuseek/config.py:278`):`timeout = true` 经 `_num` 的 `float(True)=1.0` 通过 lo=0 与 n<=0 检查,**静默**生效成 1.0 秒 read 超时(实测零警告);`context_window = true` → 1、`max_output_tokens = true` → 1 同病。

**为什么要紧**:同一提交里其它一切坏形(0/负/NaN/inf/字符串)都大声拒,唯独 bool 静默——而 1 秒超时的后果(所有请求间歇超时、故障转移抖动)恰是本批要消灭的「不指根因的间歇失败」。工具面 `call_brain` 已明确拒 bool,两面不一致。

**改法**(`_num` 通用通道加一段,全部数字键受益):

```python
    if v is None:
        return default
    if isinstance(v, bool):
        _warn(f"{key} 非法（{v!r:.60}）——布尔不是数字；已按缺省 {default} 处理。")
        return default
    try:
        n = cast(v)
```

**配套**:selftest 新钉「timeout=true 被拒回缺省并大声(布尔不是数字)」。

## 四 config 面 timeout 超大浮点直通(#4)

**现状**:`timeout = 1e18`(甚至 1e308)过校验直达 `settimeout`,本机实测抛 `OverflowError: timestamp out of range for platform time_t`——池里每个脑每次尝试都崩,大脑看到「大脑池全灭(x: timestamp out of range…)」,没有一字指向 timeout 是原因。

**为什么要紧**:新校验既然立了「正数秒」的门,却放行一个必然崩在 socket 层的值——教了入口、漏了天花板。pre-existing(旧代码同病),但与本批同主题,顺手收口。

**改法**:config.py 常量区加:

```python
# read 超时上限（秒）：socket 层对超大值抛 OverflowError（timestamp out of
# range），池只报「全灭」不指因——入口处统一封顶（30 天；长任务按需分轮）
READ_TIMEOUT_CEIL = 86400 * 30
```

`_timeout_val` 在 0 分支后加:

```python
    if n > READ_TIMEOUT_CEIL:
        _warn(f"{key} 非法（{v!r:.60}）——上限 {READ_TIMEOUT_CEIL} 秒；"
              f"已按缺省 {default} 处理。")
        return default
```

工具面同一常量(见 #1 `_timeout_guard` 末段;llm.py 的 import 行加 `READ_TIMEOUT_CEIL`)。30 天远超任何真实 read 任务(部署侧看门狗在分钟量级),不会误伤。

## 五 系统提示修正「restart 拉起」的错误断言(#5)

**现状**(`xuseek/agent.py:63`):自升级行无条件断言「本口收尾后进程干净退出,由外层 systemd/容器 restart 拉起新进程」。同一前提,内核其它两个教学面都是如实告知的:end_session 工具注记写明「内核不自带守护者:没有守护者的裸跑,重启即停机(参数说明里如实告知前提)」(tools/meta.py:69),新种子《内核自升级》也带「裸跑没有外层守护者时 restart=停机,先确认」——唯独系统提示这一句漏了条件。

**为什么要紧**:这不是要不要「加提示」的问题,是内核说的这句话本身不正确——裸跑时它断言了一个不会发生的结果。`docs/container.md:51` 记录过一模一样的实证(「一只智能体改完内核申请重启,就此永久停机」)。重启的决策完全归大脑(种子已教、工具注记已教),内核在这里的义务只有一个:每口注入的这句事实陈述要为真。顺带一提,这类错误事后无法学习——进程退出后做决定的大脑已不存在,没有「失败后自己修正」的下一轮。

**改法**(一句,与工具注记、种子同口径,插在「确认。」与「研究分支」之间):

```text
……新一口查 serve_ready.version / serve_ready 最新行确认。裸跑没有外层守护者时 restart=停机，先确认。研究分支可以不激活。
```

**配套**:与种子《内核自升级》、end_session 工具注记三方同口径。自带部署面已核实都能兑现拉起(serve.service=always、quadlet=always、compose=unless-stopped)——这条警示针对的是部署面之外的裸跑。

## 六 Dockerfile 设 HOME=/data(#6)

**现状**(`Dockerfile:17,:36`):两处注释宣称「容器 HOME=/data,包落 /data/.local」,但 Dockerfile 只设 `XUSEEK_HOME=/data`,compose/quadlet/systemd 也没有任何 `HOME`。python:3.13-slim 的 root 容器 HOME=/root:`pip install --user` 实落 `/root/.local`(容器层),镜像重建即丢——与注释宣称的持久化相反。`docs/container.md:81` 自己教 `-e HOME=/data`,说明要求是明确的,只是三个自带部署面都没落实。

**为什么要紧**:注释直接教大脑「需要 uv 时 `pip install --user uv`」——大脑照做,装的东西随重建消失,还会把「包不见了」误诊为内核问题。上轮 v2.10.25 评审已提过 HOME 未设,本轮重写 uv 段时声明又扩写了一处。

**改法**(一行,声明成真):

```dockerfile
# HOME=/data：pip --user 落 /data/.local（bind mount 内——重建镜像不丢）
ENV XUSEEK_HOME=/data \
    HOME=/data
```

**配套**:墟司容器实测 uid1000 HOME 已是 /data,与本改动一致,无影响。

## 七 杂项(#7 #8 #9)

1. **`tests/selftest.py:6229` 注释残留旧口径**:「0/负=read 无上限挂起」——与本批新口径(0=socket 非阻塞)相反,全仓唯一残留;照着它会有人把 0 作为「无上限哨兵」放回来。改:「NaN 直通=每次 chat 抛错死脑;0=socket 非阻塞(`_timeout_val` 单独大声拒绝)」。
2. **`docs/kernel-os-interface.md:6`**:「版本基线:v2.10.20 批次(未发布)」→「v2.10.20 批次(已随 v2.10.28 发布)」——接口正本不应自称未发布。
3. **测试强度**(selftest 两处):「0 哨兵键不误伤」改断言无警告(`"context_window 非法" not in …`——拒绝型回归会发警告,0 断 0 抓不住);`timeout=-1` 臂钉原因串(`"正数秒" in str(_tneg.get("error"))`)。

## 看过、不建议改

- **config 收 `"1200"` 字符串静默转 1200.0,工具面拒字符串**——temperature 有字符串先例(config.py:233),config 面从宽是既有口径;工具面从严(错误直达)是新收口。两面受众不同(管理员写文件 vs 大脑逐次传参),保持现状。
- **llm_call 工具 schema 不写「0 非法」**——schema 描述未提,但错误直达已闭环(大脑传 0 当场得到解释,下一轮改对),schema 不必复写。
- **net.py timeout 透传**(code-review 提出后被其 verifier 驳回)——selftest 钉住的已文档化设计。
- **uv 种子措辞**——条件式(「需要 uv 时」)+ 文档化 pip 回退,不构成误导。
- **种子三接口引用全部真实**:`facts_tail(type=)` 存在(tools/facts_tools.py:36)、serve_ready body 带 pid/version(daemon.py:92)、daemon 每口 `reload_config()`(daemon.py:388)——「daemon 每口热重载」教学成立。

**按「内核与 LLM 边界」的补充复查**(2026-12-05):本批内核自己做的三件事(系统提示告知运行版本与激活路径、timeout=0 响亮拒绝、去 uv)全部是「如实回事实 + 错误直达」——激活决策、改值、重试都归大脑,方向正确;本建议九条没有引入任何新机制、扫描、自动纠正或监管,全部是让内核自己正确、让错误响亮。上一轮确立的同类判例(v2.10.14 detach 建议⑥撤回:机器不加提示)与本建议 #5 不冲突——detach 的失败事实会回写到大脑能读的 output_file,事后可学;restart 的失败即进程死亡,没有事后,只剩把话说对。

## 验证记录

| 项 | 结果 |
|---|---|
| 基线 `73f1f1b` selftest | 851/851 全过 |
| 基线 e2e | 104 项 398s 全过 |
| 负对照(timeout=0) | 旧代码静默放行 0.0、零警告(评审时实测) |
| 负对照(#1) | 原样 `call_brain(timeout=10**400)` OverflowError 崩(评审时实测) |
| 负对照(#2/#3/#4) | 原样 make_brain_pool(timeout=0) 构造成功 / timeout=true→1.0 静默 / 1e18 直通(评审时实测) |
| 补丁 `git apply -p1 --check` | 干净(8 文件 +82/−16) |
| 补丁后 selftest(导出副本) | **855/855**(+4:超大整数/池门/bool/上限;README/architecture 计数同步 855) |
| 补丁后行为复测 | huge-int 回 error dict;config timeout=true→600.0 大声、context_window=true→0 大声;make_brain_pool(timeout=0) ValueError 同口拒;0/负/NaN/inf/字符串判例不变 |
| 补丁后 e2e(导出副本) | 104 项 398s 全过 |

补丁:`workspace/review-v2.10.28-20261205/v2.10.28-review-fixes.patch`;套用脚本与复现脚本同目录(评审机临时目录 `/tmp/htao_rv21028/`)。

## 墟司侧

- 本批不动 xusi 接口;`ENV HOME=/data` 与 xusi 容器实测现状(uid1000、HOME=/data)一致,无需跟进。
- 自升级教学对舰队是纯增益:五员源码副本有更新、运行进程旧的现状(设计 v2.10.26 的问题陈述)从此有正典激活路径;包已入 xusi versions(v2.10.28)。
- 上轮(v2.10.25)遗留未落地清单不变:httpclient 4 条(代理凭据进隧道、跨源重定向 Authorization、无 UA、Content-Length 截断)、shell 超时 communicate 无界、Quadlet TimeoutStopSec/linger、32K 注入相撞、技能恢复不验脚本、薄发送器教学不同文(agent.py:66/interconnect.md:16/meta.py)、收信口热改不重绑、空行"?"信、Quadlet console、provision id/roots、config 0600、inbox 多写者、systemd console 单元及各 nit——本批相关文件(httpclient/deploy)未动,全部仍开。HOME 一条本轮已修,从遗留划掉。
