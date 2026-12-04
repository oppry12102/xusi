"""agent 生命周期操作：创建/启停/暂停/续跑/重启/改参/删除/观察/投信/收信。

manager 与 agent 之间只有**一条写**通道——管理邮箱（内核 v2.7.79 起
信箱即事实账）：
- 投信：向 `<home>/data/facts.db` 追加 mail 事实（sender=admin，与内核
  post() 同语义；账本只增不减，投信历史即账本行，无需双写保历史）；
- 收信：读同一账本的 outbox 行（内核 send_mail 工具写，sender=brain）。

只读观察收窄为两条（详情页事件流/工具统计/会话 banner 用）：
- HTTP GET /v1/events、/v1/status（observe，见下）；观察台 token 缺失时
  xusi 自动签发一枚写进 data/webui_tokens.json（内核每次校验都重读该文件，
  免重启生效）；
- 会话索引读磁盘 facts.db 的 session_end 行（sessions，不依赖 HTTP/token，
  agent 停机也能看历史呼吸）。

其余界面全部取消：不调 xuseek CLI（init/token/capabilities）、
不再渲染（重写）config.toml（创建时渲染一次出生配置，此后归 agent 自治）、
不反代。

进程与信号不是"通信"——它是管理面不可削减的宿主职责：
spawn `xuseek.sh serve` / stop / SIGSTOP / SIGCONT / 日志。**双运行时**：
注册表 runtime 字段（systemd 默认 / docker 容器）经 _rt() 分派到
systemdctl.py 或 dockerctl.py（Runtime 协议，函数形状对齐）——其余
代码不感知进程载体。

参数事实源：注册表（etc/agents.json）只记簿记（name/note/port/expose/roots 快照等）；
mission/budgets 在创建时渲染进 config.toml 后不再管理，
改它们走投信让 agent 自己改（内核每轮热重载）。**brains 例外**——
patch_agent 按密钥池手术式重渲染 [brain] + [brains.*] 段，其余段逐字节
保留（下次呼吸生效，不重启，见 _rewrite_brain_sections）。

互联是 xuseek 内核自家业务（根智能体 + [[roots]] 出生交割）——xusi 不参与。
"""
from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import subprocess
import socket
import threading
import time
import tomllib
import zlib
import urllib.error
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import (barectl, brains, dockerctl, factsdb, localshare, ports, registry,
               systemdctl, versions)
from .config import get_config


class AgentError(RuntimeError):
    """业务错误（带用户可读信息，API 层转 4xx/5xx）。"""


# ── 审计 ─────────────────────────────────────────────────────────────

def audit(action: str, **detail: Any) -> None:
    cfg = get_config()
    line = json.dumps(
        {"at": _iso(), "action": action, **detail}, ensure_ascii=False)
    with cfg.audit_file.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def _iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ── 基础工具 ─────────────────────────────────────────────────────────

def _root_directory_ids() -> set[str]:
    """缺省根目录（引路星）在册的 4-hex 号全集——起号查重用。

    id 是 xusi 起的、落下来就是实例目录名 / 容器名 / 地址簿 my_id，撞号的事后
    处置是换号（全链路）；根目录是全舰 id 的先到先得真源，起号前必须先问它。
    根不可达 / 回不出目录 → 抛 AgentError：查不了就不起号（根目录恢复后重试）。
    只读目录查询，与内核 mail_send 同一个口；错误信息不带 token。"""
    ids: set[str] = set()
    for r in get_config().default_roots:
        addr = str(r.get("address") or "").rstrip("/")
        tok = str(r.get("token") or "")
        if not addr or not tok:
            continue
        try:
            with urllib.request.urlopen(f"{addr}/directory?token={tok}",
                                        timeout=10) as resp:
                d = json.loads(resp.read().decode("utf-8", "replace"))
        except Exception as e:
            raise AgentError(
                f"根目录 {addr} 查询失败，无法为 id 去重（{type(e).__name__}）——"
                f"根目录恢复后重试") from None
        items = d if isinstance(d, list) else (
            d.get("entries") or d.get("items") or d.get("agents") or [])
        for a in items:
            i = str((a or {}).get("id") or "").strip().lower()
            if i:
                ids.add(i)
    return ids


def gen_id(_name: str = "", taken: set[str] | None = None) -> str:
    """新 agent 的 id：前缀统一 agent-<4 位随机 hex>，与显示名彻底解耦——
    名字不进 id（拼音残根/英文词不再产生奇形前缀）；辨识度归别名
    （注册表 name 字段，管理员随时改、可重复，纯显示）。已有 agent 的 id 不动。

    id 是实例的对外身份（id 分配制：出生分配、终身不变——写进出生 config
    [provision].id，内核物化进地址簿 my_id，互联对账/署名/目录注册全用它，
    见 xuseek2 docs/proposal-id-as-identity.md）；agent- 前缀与实例目录名只是
    本机簿记（运维键，不随 id 换）。

    撞号重摇两处查重：本机注册表 + 缺省根目录在册号（taken，见
    _root_directory_ids）。都必须发生在 create_agent 的创建锁内：锁窗口含解压
    （分钟级），锁外查重的话 CLI 与 serve 并发 create 会各摇各的、双双注册
    同号。根目录那边的先到先得退回仍是最后一道闸（登记在agent 自己做）。"""
    taken = taken or set()
    while True:
        aid = f"agent-{uuid.uuid4().hex[:4]}"
        if (registry.get_agent(aid) is None
                and aid.removeprefix("agent-") not in taken):
            return aid


def _console(agent: dict) -> bool:
    """该 agent 起不起内核观察台（HTTP 管理页）。新建缺省关（观察由管理面读
    data/ 落盘文件承担）；存量记录无此字段 = 开（它们本就是带观察台创建的，
    行为不变——要关走改参）。"""
    return bool(agent.get("console", True))


def _home(agent: dict) -> Path:
    return get_config().instance_home(agent["id"])


def _unit(agent: dict) -> str:
    return get_config().unit_name(agent["id"])


def _rt(agent: dict):
    """按注册表 runtime 分派运行时模块（Runtime 协议：systemdctl/dockerctl/
    barectl 函数形状对齐）。旧记录无该字段 → systemd（零迁移，行为与从前一致）。"""
    rt = agent.get("runtime")
    if rt == "docker":
        return dockerctl
    if rt == "bare":
        return barectl
    return systemdctl


def _listen_host(agent: dict) -> str:
    return "0.0.0.0" if agent.get("expose") else "127.0.0.1"


def _source_for(agent: dict) -> Path:
    """该 agent 的 xuseek 源码目录 = 实例私有副本 instances/<id>/xuseek/
    （创建时从版本仓库解压，实例间完全隔离，可各跑各的版本）。"""
    ver = str(agent.get("source_version") or "").strip()
    p = versions.kernel_dir(_home(agent))
    if not (p / "xuseek.sh").exists():
        raise AgentError(
            f"agent {agent['id']} 的私有源码副本缺失：{p}（版本 {ver}）。"
            f"实例目录可能被改动——可从版本仓库重新解压到该路径，或停机重建")
    return p


def _spawn_unit(agent: dict) -> None:
    """统一拉起入口：定位该 agent 的源码（私有副本）→ 按 runtime 分派拉起
    （systemd 瞬态单元 / docker 容器，镜像 tag 随 source_version）。"""
    cfg = get_config()
    src = _source_for(agent)
    rt = _rt(agent)
    if rt is dockerctl:
        # 本地共享（仅容器形态）：共享目录与挂载点就位 + playbook 指南缺则种。
        # 返回的只有需要人看的行（种了 / 没挂及原因）——照旧时静默。
        for ln in localshare.ensure(_home(agent)):
            print(f"  {ln}")
    else:
        # 系统形态：不挂载（宿主直通），种相对路径版指南（缺则种）
        for ln in localshare.ensure_system(_home(agent)):
            print(f"  {ln}")
    rt.spawn_agent(cfg.unit_name(agent["id"]), str(src),
                   str(_home(agent)), _listen_host(agent), agent["port"],
                   version=str(agent.get("source_version") or ""),
                   console=_console(agent))


# ── 生命周期 ─────────────────────────────────────────────────────────

def _resolve_source_choice(src_ver: str) -> str:
    """创建时的源码抉择：显式版本 → 提前校验后直接用（失败零副作用）；
    缺省 → **版本仓库最新包**（每个 agent 自带 xuseek 私有副本，
    instances/<id>/ 自洽、可单独迁移）。仓库为空 → 报错并指引投放 zip。"""
    if src_ver:
        versions.zip_for(src_ver)
        return src_ver
    avail = versions.list_versions()
    if not avail:
        raise AgentError(
            f"版本仓库（{get_config().versions_dir}）为空。"
            f"请管理员投放 xuseek-<版本号>.zip（见 docs/versions.md）")
    return avail[0]["version"]   # list_versions 已按版本号新→旧排序


def _validate_brains(bl: list[str]) -> list[str]:
    """校验大脑列表，返回规范化列表（老名已升级为新名——见 brains.py
    validate_selection；create / patch / restore 共用同一份断言）。"""
    try:
        return brains.validate_selection(bl)
    except ValueError as e:
        raise AgentError(str(e)) from None


_ROOTS_CAP = 8            # [[roots]] 条目封顶（互为备份，8 个足够）
_ROOTS_FIELD_MAX = 512    # address / token 单字段长度上限


def _validate_roots(roots: list | None) -> list[dict]:
    """校验创建时的根智能体列表，返回规范化条目（非空 address/token、去重保序）。

    内核地板（KERNEL_FLOOR）起 [[roots]] 出生交割恒可用，不再做版本门。
    创建后接入的路径是投信（内核 docs/interconnect.md：大脑 send_mail
    向管理员索取地址与 token）。"""
    if not roots:
        return []
    if len(roots) > _ROOTS_CAP:
        raise AgentError(f"根智能体最多 {_ROOTS_CAP} 个（当前 {len(roots)}）")
    out: list[dict] = []
    for r in roots:
        if not isinstance(r, dict):
            raise AgentError("根智能体条目须为 {address, token}")
        addr = str(r.get("address") or "").strip()
        tok = str(r.get("token") or "").strip()
        if not addr or not tok:
            raise AgentError("根智能体条目须同时填 address 与 token（缺一不会交割）")
        if len(addr) > _ROOTS_FIELD_MAX or len(tok) > _ROOTS_FIELD_MAX:
            raise AgentError(f"根智能体 address/token 超长（各 ≤{_ROOTS_FIELD_MAX}）")
        entry = {"address": addr, "token": tok}
        name = str(r.get("name") or "").strip()      # 名字保留：多根时内核按名落键
        if name:
            entry["name"] = name[:64]
        out.append(entry)
    # 同地址去重保序（同 brains 渲染的 dict.fromkeys 手法）
    seen: set[str] = set()
    uniq: list[dict] = []
    for r in out:
        if r["address"] not in seen:
            seen.add(r["address"])
            uniq.append(r)
    return uniq


def _parse_header(ln: str) -> list[str] | None:
    """段头行 → 段名分段列表（供结构级判断，见 _rewrite_brain_sections）；
    非段头行返回 None。

    TOML 段头：[bare(.bare)*]，点 = 分层；引号段（["a.b"]）是**字面键**——
    整段一个键、点不参与分层（["brains.notes"] ≠ brains 表的 notes 子表，
    而 [brains."glm-5.3"] 的引号只在子键）。[[x]] 数组表不算（内层以 [
    开头）。解析失败（引号未闭合/非法字符）按非段头处理。"""
    m = re.match(r'^\s*\[(.*?)\]\s*(?:#.*)?(?:\r?\n)?$', ln)
    if not m:
        return None
    inner = m.group(1)
    segs: list[str] = []
    i, n = 0, len(inner)
    while i < n:
        c = inner[i]
        if c.isspace():
            i += 1
            continue
        if c == '"':
            j = i + 1
            buf: list[str] = []
            while j < n and inner[j] != '"':
                if inner[j] == "\\" and j + 1 < n:
                    buf.append(inner[j + 1])
                    j += 2
                else:
                    buf.append(inner[j])
                    j += 1
            if j >= n:
                return None  # 引号未闭合
            segs.append("".join(buf))
            i = j + 1
        elif c in "[]#=":
            return None
        else:
            j = i
            while j < n and not inner[j].isspace() and inner[j] not in '."=[#':
                j += 1
            if j == i:
                return None
            segs.append(inner[i:j])
            i = j
        while i < n and inner[i].isspace():
            i += 1
        if i < n:
            if inner[i] != ".":
                return None
            i += 1
    return segs if segs else None


def _rewrite_brain_sections(agent: dict, chosen: list[str]) -> None:
    """手术式改写 <home>/config.toml：只替换 [brain] 段与全部 [brains.*]
    顶层块，其余内容（mission/display_timezone/[limits]/[agent]/
    [capabilities]/注释/agent 自加的自定义段）逐字节保留。渲染自密钥池
    （render_brain_section，与出生配置同源）。

    逐块删除（不用连续区域——[brains.*] 出现在 [limits] 等段之后时连续
    区域会误吞非大脑段）：每个大脑相关块的边界 = 段头行到下一个任意
    顶层段头之前（或文件尾）。写完先 tomllib 校验（解析成功 + brains
    键序与 default 完全一致）再 os.replace——任何一步失败原文件不动
    （内核对坏 TOML 保持旧值：写坏 = 本次修改静默失效，必须避免）。"""
    p = _home(agent) / "config.toml"
    # 1) 读原文件（utf-8 严格：TOML 源文件坏字节 = agent 写坏，报错别糊弄）
    try:
        text = p.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise AgentError(f"{p} 不存在（agent 首启前被删？）——无法改写大脑段，请先确认实例目录")
    except OSError as e:
        raise AgentError(f"读取 {p} 失败：{e}")
    # 2) 行游走识别顶层段头（引号段按字面键解析，见 _parse_header）。keepends
    #    保行尾逐字节原样。[[x]] 数组表不算（内层以 [ 开头）。
    lines = text.splitlines(keepends=True)
    hdr: list[tuple[int, list[str]]] = []
    for i, ln in enumerate(lines):
        segs = _parse_header(ln)
        if segs is not None:
            hdr.append((i, segs))
    # 3) 大脑相关 = [brain] 或 [brains.<name>]——按段结构判，不能拿平铺名
    #    startswith：["brains.notes"] 是名为 brains.notes 的顶层**字面键**
    #    （单段），不是 brains 表的子表——agent 自有配置，逐字节保留；
    #    [brains."glm-5.3"] 引号只在子键（两段），照删。[brains.x.extra]
    #    子表随父块一起进入待删区（不单独放行，否则删除父块后它变孤儿段，
    #    校验会拦下）。
    is_brain = lambda s: s == ["brain"] or (s[0] == "brains" and len(s) > 1)
    deleted = [i for i, s in hdr if is_brain(s)]
    # 末尾补一个 \n = 与后续保留内容之间留空行分隔（被删块原本带的空行随块
    # 一起删掉了；render_brain_section 只保证块间空行，不保证块尾空行）
    rendered = "\n".join(brains.render_brain_section(chosen)) + "\n"
    if deleted:
        # 每个被删块到下一个任意顶层段头（或文件尾）；区间列表删掉，
        # 新渲染段插入第一个被删块的位置
        all_hdr = [i for i, _n in hdr]
        ranges: list[tuple[int, int]] = []
        for i in deleted:
            nxt = next((j for j in all_hdr if j > i), len(lines))
            ranges.append((i, nxt))
        merged: list[tuple[int, int]] = []
        for s, e in ranges:
            if merged and s <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], e))
            else:
                merged.append((s, e))
        parts: list[str] = []
        pos = 0
        for s, e in merged:
            parts.append("".join(lines[pos:s]))
            pos = e
        parts.append("".join(lines[pos:]))
        new_text = parts[0] + rendered + "".join(parts[1:])
    else:
        # 文件里没有任何大脑段（agent 全删了）：整段追加到文件尾
        new_text = text if text.endswith("\n") else text + "\n"
        new_text += "\n" + rendered
    # 4) 落盘前校验：解析必须成功，且 brains 键序 == chosen、default ==
    #    chosen[0]（顺序即故障转移序——tomllib 保文档序）。不符多半是撞上
    #    agent 并发编辑（或文件里藏着解析不到的大脑段变体）。
    try:
        parsed = tomllib.loads(new_text)
    except tomllib.TOMLDecodeError as e:
        raise AgentError(f"改写后的 config.toml 无法解析（原文件未动）：{e}")
    names = list((parsed.get("brains") or {}).keys())
    dflt = str((parsed.get("brain") or {}).get("default") or "")
    if names != chosen or dflt != chosen[0]:
        raise AgentError("改写后的大脑段与所选不一致（原文件未动）——可能撞上 agent 并发编辑，请重试")
    # 5) 原子落盘（同 _write_tokens：同目录临时文件 + os.replace；600 含 api_key）
    tmp = p.with_name(f"{p.name}.tmp-{uuid.uuid4().hex[:6]}")
    tmp.write_text(new_text, encoding="utf-8")
    try:
        tmp.chmod(0o600)
    except OSError:
        pass
    try:
        os.replace(tmp, p)
    except OSError as e:
        tmp.unlink(missing_ok=True)
        raise AgentError(f"改写 {p} 失败（原文件未动）：{e}")


def _validate_timezone(tz: str) -> str:
    """IANA 时区名校验（与内核 config 同一判据：ZoneInfo 可用名）。内核加载时
    对非法值会响亮回退默认——管理面 fail-fast 更早、报错离操作更近。"""
    tz = (tz or "").strip()
    if not tz:
        raise AgentError("时区名不能为空（IANA 时区名，如 Asia/Shanghai、UTC）")
    try:
        ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError) as e:
        raise AgentError(f"时区名无效：{tz!r}——IANA 时区名（如 Asia/Shanghai、UTC、"
                         f"America/New_York）；本机可用名见 /usr/share/zoneinfo") from e
    return tz


def _system_tz() -> str:
    """xusi 宿主系统时区（IANA 名）：/etc/localtime 符号链接解析；解析不出
    （拷贝部署、无 systemd 的容器机等）回管理面配置 display_timezone
    （缺省 Asia/Shanghai）。"""
    try:
        parts = Path("/etc/localtime").resolve().parts
        if "zoneinfo" in parts:
            name = "/".join(parts[parts.index("zoneinfo") + 1:])
            if name:
                ZoneInfo(name)   # 解析出的名字必须真可用
                return name
    except Exception:
        pass
    return get_config().display_timezone


def _rewrite_display_timezone(agent: dict, tz: str) -> None:
    """改写 config.toml 的 display_timezone 单键（出生渲染恒有该行；缺失 =
    实例配置被改动或极老出生——插在头部）。写入前整体 tomllib 校验，坏文件
    响亮报错不落盘。内核每个大循环热重载：下次呼吸生效，无需重启。"""
    p = Path(_home(agent)) / "config.toml"
    text = p.read_text(encoding="utf-8")
    new_line = f"display_timezone = {json.dumps(tz)}"
    if re.search(r"(?m)^display_timezone\s*=", text):
        text = re.sub(r"(?m)^display_timezone\s*=.*$", new_line, text, count=1)
    else:
        text = new_line + "\n\n" + text
    tomllib.loads(text)   # 校验失败抛异常——不落盘
    p.write_text(text, encoding="utf-8")


def create_agent(name: str, mission: str, brain_list: list[str], *,
                 expose: bool = False, port: int | None = None,
                 budgets: dict | None = None, note: str = "",
                 source_version: str = "",
                 roots: list | None = None,
                 extra_config: str = "",
                 runtime: str = "",
                 timezone: str = "",
                 console: bool = False) -> dict:   # 注：形参遮蔽 datetime.timezone——本函数不用后者
    """创建并启动一个 agent：渲染出生 config.toml → 注册 → 按 runtime 拉起
    （systemd 直跑 / docker 容器）→ 启动验收。

    runtime：systemd（默认，系统进程）或 docker（容器，host 网络）——
    缺省取 [manager].default_runtime。docker 要求本机 docker 环境
    （daemon + compose 插件），创建前早校验（失败零副作用，不拖到验收超时）。
    创建后仍可切换（停止 → 改参 → 启动，见 patch_agent）。

    source_version：版本号 → 该版本源码解压成实例私有副本（instances/<id>/xuseek/，
    删除时随 home 进 .trash）；缺省 → 版本仓库最新包（每 agent 自带私有副本，
    实例自洽可单独迁移；仓库为空报错，见 _resolve_source_choice）。过创建地板
    （≥ versions.CREATE_FLOOR）：出生供给须经 config [provision] 由内核物化、
    守护可不带观察台——管理面不往 workspace/ 写任何文件。

    id：agent-<4-hex>，起号前两处查重——本机注册表 + 缺省根目录（引路星）在册号
    （根不可达则拒建；见 gen_id）。落下来就是目录名 / 容器名，终身不变。

    roots（可选）：根目录凭据 [{address, token}]——渲染进出生 config 的
    [provision.roots]，内核首启物化进地址簿 root 条目（见 _validate_roots）。
    不给（None）= 用缺省根 etc/xusi.toml [[default_roots]]（引路星是全舰的根目录，
    四条创建路径一致）；显式给空列表 [] = 不接根（根本身等特例）。

    console（可选，已退役）：内核 v2.10.12 起观察台移出内核（deploy/console 部署侧
    可选件）；本参数仅为注册表兼容保留，不再影响部署渲染。缺省关——观察由
    管理面读 data/ 落盘文件承担；开了才有 /ui/ 与 /v1/*。端口照常预留（以后
    改参打开即用）。创建后可经 patch_agent 开关（需重启）；内核须 ≥ CREATE_FLOOR。
    extra_config（可选）：管理员自由 TOML
    原样追加（落盘前整体校验，见 brains.render_agent_config）。

    timezone（可选）：IANA 时区名（如 Asia/Shanghai）——渲染进出生 config 的
    display_timezone（内核 now 工具与展示层的本地时区），docker 容器同步 TZ
    环境变量；缺省 = xusi 宿主系统时区（/etc/localtime，回退管理面配置）。
    创建后可经 patch_agent 改（下次呼吸生效）。

    创建后 xusi 与该 agent 只剩邮箱通道：不再签发任何 agent 侧凭证
    （agent 自签自报）、不再改写 config.toml（mission/brains/budgets 归 agent 自治）。
    """
    cfg = get_config()
    mission = (mission or "").strip()
    if not mission:
        raise AgentError("mission 不能为空")
    runtime = (runtime or "").strip() or cfg.default_runtime
    if runtime not in ("systemd", "docker", "bare"):
        raise AgentError(f"runtime 只能是 systemd / docker / bare：{runtime!r}")
    brain_list = _validate_brains(brain_list)
    # 时区：显式给的过 ZoneInfo 校验；缺省 = xusi 宿主系统时区（回退管理面配置）
    tz_raw = (timezone or "").strip()
    tz = _validate_timezone(tz_raw) if tz_raw else _system_tz()
    src_ver = _resolve_source_choice((source_version or "").strip())
    # 前置早校验（在持锁/解压之前失败——零副作用）：
    # ① 创建地板：单一闸门——低于 CREATE_FLOOR 的内核不支持 [provision] 出生
    #    物化与 serve --no-console，新建一律拒绝（升级/恢复另用 KERNEL_FLOOR）
    # ② 本机 docker 环境可用（daemon + compose 插件；权限不足给可行动提示）
    if not versions.at_least(src_ver, versions.CREATE_FLOOR):
        raise AgentError(
            f"所选内核版本 {src_ver} 过旧——管理面新建已收敛到内核 ≥ "
            f"{versions.CREATE_FLOOR}（出生供给经 config [provision] 由内核首启物化、"
            f"守护可不带观察台；管理面不再往 workspace/ 写文件）。"
            f"请向版本仓库投放新版本包（versions/，见 docs/versions.md）")
    if runtime == "docker":
        ok, hint = dockerctl.docker_available()
        if not ok:
            raise AgentError(f"docker 不可用：{hint}")
    # roots：不给 = 缺省根（etc/xusi.toml [[default_roots]]）——网页表单预填、
    # API/CLI 不带 roots 都落到同一个根；显式 [] = 不接根。校验在持端口锁之前
    # （失败零副作用；条目形状，见 _validate_roots）
    if roots is None:
        roots = [dict(r) for r in cfg.default_roots]
    roots_norm = _validate_roots(roots)

    # 端口分配 → 注册表落盘必须整体持锁（ports.ALLOC_LOCK 进程内 + registry
    # 跨进程 flock——CLI 进程与 serve 进程并发 create 时不撞端口）：窗口内含
    # 解压与渲染（分钟级）。锁内串行——create 本就是低频 admin 操作。
    # gen_id 也进锁：它的注册表查重只有在锁内做才靠得住（锁外摇号 =
    # 两边各查一次空表、双双落同一个号）。
    with ports.ALLOC_LOCK, registry.file_lock():
        taken = _root_directory_ids()                   # 根目录在册号（引路星）
        agent_id = gen_id(taken=taken)                  # 注册表 + 根目录两处查重
        port = ports.allocate(port)                      # 端口照常预留（观察台以后开即用）
        home = cfg.instance_home(agent_id)
        unit = cfg.unit_name(agent_id)

        rec = {
            "id": agent_id,
            "name": name.strip() or agent_id,
            "mission": mission,
            "brains": list(brain_list),
            "budgets": budgets or {},
            "expose": bool(expose),
            "port": port,
            "console": bool(console),
            "desired_state": "running",
            "note": note,
            "timezone": tz,
            "source_version": src_ver,
            "roots": roots_norm,
            "runtime": runtime,
            "created_at": registry.now_iso(),
            "updated_at": registry.now_iso(),
        }

        def _fail(e: Exception) -> None:
            """回滚 + 统一报错——锁内落盘失败与锁外拉起失败同一条收尾。"""
            _rollback_create(rec)
            raise AgentError(f"创建失败已回滚：{e}") from e

        try:
            _init_workspace(rec, src_ver, roots_norm, extra_config)
            # 注册（期望态 running）
            registry.add_agent(rec)
        except Exception as e:
            _fail(e)

    # 锁外拉起：落盘后端口已被三重检验挡住，并发 create 不再互相等对方的
    # rt 感知验收窗（docker 档 360s）。
    # 失败路径同样回滚——「锁外等价」含失败语义，否则验收不过的 agent 会以
    # desired=running 赖在注册表里，靠 reconcile 反复拉起一个起不来的单元。
    # 例外：验收超时但单元仍在跑 = 首启装依赖慢于验收窗——再等一轮，别把
    # 能起来的 agent 误销毁；单元已死（spawn 失败/崩溃循环）才立即回滚。
    try:
        spawn_and_verify(rec)
    except Exception as e:
        if _rt(rec).unit_state(unit) == "active":
            try:
                _wait_ready(rec, rt=_rt(rec))
            except Exception:
                _fail(e)
        else:
            _fail(e)

    audit("agent.create", agent=agent_id, name=rec["name"], port=port,
          expose=expose, brains=brain_list, source=src_ver,
          source_defaulted=not (source_version or "").strip(),
          roots=len(roots_norm), runtime=runtime, timezone=tz, console=bool(console),
          root_ids_checked=len(taken))      # 起号前到根目录查重的证据
    return get_agent_or_404(agent_id)


def _init_workspace(rec: dict, src_ver: str, roots: list | None = None,
                    extra_config: str = "") -> None:
    """在 agent 被注册/拉起之前，把它的 home 准备到位：

    - 从版本仓库解压源码到实例私有副本（instances/<id>/xuseek/）
    - 渲染 config.toml（含所选大脑与 key、出生供给 [provision]）——出生配置，
      唯一一次。**不往 workspace/ 写任何文件**：使命 / 身份 / 根凭据由内核首启
      物化（playbook/初心.md、地址簿 peers.json——号与根都在簿里），其余 workspace
      内容也归内核启动时自建

    失败抛 AgentError，由 create_agent 的统一 try/except 回滚（home 仍可能存在，
    rollback 把它挪进 .trash）。"""
    home = _home(rec)
    home.mkdir(parents=True, exist_ok=True)
    src = home / versions.SRC_DIR_NAME
    versions.extract(src_ver, src)
    _git_baseline(src, src_ver)
    brains.write_agent_config(home, rec["mission"], rec["brains"], rec["budgets"],
                              instance_id=rec["id"].removeprefix("agent-"),  # 短形 4-hex
                              #（id 本体；agent- 前缀是本机簿记/目录名，不进身份——见
                              #  xuseek2 docs/proposal-id-as-identity.md）
                              roots=roots, extra_config=extra_config,
                              display_timezone=rec.get("timezone") or None)
    # 运行时归 OS/镜像：systemd/bare 由平台在实例私有目录备一份 venv（内核
    # launcher 只选解释器，不建环境、不装包）；docker 由镜像提供主依赖，跳过。
    _ensure_runtime_venv(src, rec.get("runtime") or "systemd")


def _ensure_runtime_venv(src: Path, runtime: str) -> None:
    """systemd/bare 实例的 python 运行时（平台供给，非内核职责）。

    已有可用 `.venv` 直接复用（存量实例/升级不动它）；没有则建 venv 并
    `pip install <src>`（装主依赖）。docker 运行时跳过——镜像里有环境。
    失败大声抛 AgentError（创建回滚），不把缺依赖的实例留在注册表。"""
    if runtime not in ("systemd", "bare"):
        return
    py = src / ".venv" / "bin" / "python"
    if py.exists():
        return
    import venv as _venv
    try:
        _venv.EnvBuilder(with_pip=True).create(src / ".venv")
    except Exception as e:
        raise AgentError(f"实例运行时环境创建失败（{src}/.venv）：{e}") from e
    pip = src / ".venv" / "bin" / "pip"
    env = dict(os.environ)
    try:
        from . import systemdctl as _sctl
        env.setdefault("PIP_INDEX_URL", get_config().docker_pip_index
                       or _sctl.DEFAULT_UV_INDEX_URL)
    except Exception:
        pass
    r = subprocess.run([str(pip), "install", "--quiet", "--disable-pip-version-check", str(src)],
                       capture_output=True, text=True, timeout=900, env=env)
    if r.returncode != 0:
        tail = (r.stderr or r.stdout or "").strip().splitlines()[-5:]
        raise AgentError(f"实例主依赖安装失败（{src}/.venv）：{' / '.join(tail)}")


def _git_baseline(src: Path, ver: str) -> None:
    """给实例内核副本留一次基线提交：大脑改坏可 `git diff` / `git checkout` 回滚
    （五员实测的共同风险点：/data/xuseek 没有 git，改坏无法回滚）。机器不代管
    版本历史、不碰之后的改动；失败不阻塞创建（只是少一份回滚锚）。"""
    try:
        env = {**os.environ, "GIT_AUTHOR_NAME": "xusi", "GIT_AUTHOR_EMAIL": "xusi@local",
               "GIT_COMMITTER_NAME": "xusi", "GIT_COMMITTER_EMAIL": "xusi@local"}
        subprocess.run(["git", "-C", str(src), "init", "-q"], check=True,
                       timeout=30, env=env)
        subprocess.run(["git", "-C", str(src), "add", "-A"], check=True,
                       timeout=180, env=env)
        subprocess.run(["git", "-C", str(src), "commit", "-q", "-m",
                        f"baseline {ver}（xusi 创建时的内核副本）"],
                       check=True, timeout=180, env=env)
    except Exception as e:
        print(f"[xusi] 实例内核 git 基线失败（不阻塞创建）：{type(e).__name__}: {e}",
              file=sys.stderr)


def spawn_and_verify(rec: dict) -> None:
    """拉起进程载体（systemd 单元 / docker 容器）+ 端口验收。失败抛 AgentError。

    公开给 backup.restore 复用（create 的私有实现提级——恢复与创建走同一条
    拉起路径，别再各自 systemdctl.spawn_agent）。"""
    _spawn_unit(rec)
    _wait_ready(rec, rt=_rt(rec))


# wait_health 缺省验收窗（rt 感知，显式传值优先——reconcile 用 60s 短窗）：
_WAIT_SYSTEMD = 90.0     # systemd 拉起即进程在：90s 足够区分「慢」与「起不来」
_WAIT_DOCKER = 360.0     # docker 首启自建 venv 现装依赖（实测 6~51s，冷缓存/
                         # 弱网更久），与 compose healthcheck start_period 300s
                         # 同口径再留一分钟余量


def wait_health(port: int, agent_id: str, timeout: float | None = None, *, rt=None) -> None:
    """启动验收：进程载体 active（systemd 单元 / docker 容器，按 runtime 分派）
    且端口已进入监听（ss；host 网络下容器监听同样出现在宿主 ss 表）。失败抛
    AgentError（附日志尾部）。

    HTTP /v1/health 探活已取消（xusi 与 agent 只剩邮箱通道）——内核 serve 先
    跑 preflight（config 缺失则写模板、同档无可用大脑则退出）才起 uvicorn：
    端口进入监听 = preflight 已通过；preflight 失败时端口不会绑定，错误经
    日志尾部暴露。绑端口之后的崩溃由 Restart=always / unless-stopped 兜底。

    主机缺 ss 时降级为 loopback connect 试探——ss 缺失会让
    _kernel_listening_ports 恒空集，健康 agent 也会验收超时（被误销毁）。

    timeout：None（缺省）= 按 rt 取档——docker 360s（容器首次拉起/镜像就绪）/ 
    systemd 90s；显式传值优先。

    rt：Runtime 模块；调用方几乎都已有 agent dict（_rt(agent) 即得），传入
    免多读一次注册表。None 时回退注册表查询（兼容旧调用）。"""
    if rt is None:
        rt = _rt(registry.get_agent(agent_id) or {})
    if timeout is None:
        timeout = _WAIT_DOCKER if rt is dockerctl else _WAIT_SYSTEMD
    unit = get_config().unit_name(agent_id)
    have_ss = shutil.which("ss") is not None
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if rt.unit_state(unit) != "active":
            time.sleep(0.6)
            continue
        listening = (port in ports._kernel_listening_ports()
                     if have_ss else _loopback_listening(port))
        if listening:
            return
        time.sleep(0.6)
    log = rt.journal_tail(unit, 20)
    raise AgentError(f"agent 启动后 {timeout:.0f}s 未通过验收"
                     f"（进程载体未 active 或端口 {port} 未监听）。日志尾部：\n{log}")


def _loopback_listening(port: int) -> bool:
    """缺 ss 时的端口验收降级：TCP connect 试探 127.0.0.1（agent 监听
    0.0.0.0 或 127.0.0.1 均可达）。"""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


def _wait_ready(agent: dict, timeout: float | None = None, *, rt=None) -> None:
    """启动验收（按观察台开关分派）。开着 → wait_health（载体 active 且端口进入
    监听）；关着 → 载体 active 且内核守护已在本载体里启动过。

    关着时的就绪证据取内核自己的账本事实（v2.10.9）：`serve_ready` 行——守护
    大循环已进过一轮 = 预检已过；预检没过（config 坏 / 无可用大脑）就进不了
    大循环，不会落这行——与「端口进入监听 = 预检已通过」同构，且不依赖 HTTP。
    行的 at 须晚于本次拉起时刻（上一世留下的存量行不算数）。
    兼容：2.10.0–2.10.8 内核仍写 data/serve_ready.json，更老的写 stall_floor.json
    ——两条文件兜底保留，全舰升级到 ≥2.10.9 后删。
    失败抛 AgentError（附日志尾部）。"""
    if _console(agent):
        return wait_health(agent["port"], agent["id"], timeout, rt=rt)
    if rt is None:
        rt = _rt(agent)
    if timeout is None:
        timeout = _WAIT_DOCKER if rt is dockerctl else _WAIT_SYSTEMD
    unit = get_config().unit_name(agent["id"])
    marker = _home(agent) / "data" / "serve_ready.json"
    # 存量兼容（过渡）：2.10.0–2.10.8 写 serve_ready.json，<2.10.0 写 stall_floor.json。
    # 全舰升到 ≥2.10.9 后删后两条——同一事实不留两份。
    legacy = _home(agent) / "data" / "stall_floor.json"
    started = time.time() - 2            # 容 2 秒：拉起返回到走到这里的窗口
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if rt.unit_state(unit) == "active":
            row = (factsdb.tail(_home(agent), "serve_ready", 1) or [{}])[-1]
            try:
                at = datetime.strptime(str(row.get("at")), "%Y-%m-%dT%H:%M:%SZ").replace(
                    tzinfo=timezone.utc).timestamp()
            except (TypeError, ValueError):
                at = 0.0
            if at >= started:
                return
            for _m in (marker, legacy):
                try:
                    if _m.stat().st_mtime >= started:
                        return
                except OSError:
                    pass             # 文件还没出生 / 读不了：下一轮再看
        time.sleep(0.6)
    log = rt.journal_tail(unit, 20)
    raise AgentError(f"agent 启动后 {timeout:.0f}s 未通过验收"
                     f"（进程载体未 active，或内核守护未启动）。日志尾部：\n{log}")


def _rollback_create(agent: dict) -> None:
    """create 失败收尾：停进程载体、挪 home 进 .trash、注销、记审计。

    注销是硬要求——失败必须冒泡（注册表留 desired=running 的僵尸会被
    reconcile 反复拉起一个起不来的载体）；挪 home 是尽力而为，挪不动就
    原地留着（注销之后 reconcile 看不见它，孤儿目录交管理员清）。
    docker 载体追加清理 compose 渲染目录（镜像保留，prune 交管理员）；
    systemd 载体追加清理历史残留（旧版呼吸看门狗 timer）。"""
    unit = _unit(agent)
    rt = _rt(agent)
    for fn in (rt.stop, rt.reset_failed):
        try:
            fn(unit)
        except Exception:
            pass
    if rt is systemdctl:
        try:
            systemdctl.stall_timer_remove(unit)
        except Exception:
            pass
    if rt is dockerctl:
        try:
            dockerctl.cleanup(unit)
        except Exception:
            pass
    home = _home(agent)
    if home.exists():
        try:
            dest = get_config().trash_dir / f"{agent['id']}-{uuid.uuid4().hex[:6]}"
            shutil.move(str(home), str(dest))
        except Exception:
            pass
    registry.remove_agent(agent["id"])
    audit("agent.create.rollback", agent=agent["id"])


def get_agent_or_404(agent_id: str) -> dict:
    a = registry.get_agent(agent_id)
    if not a:
        raise AgentError(f"agent 不存在: {agent_id}")
    return a


def start(agent_id: str) -> dict:
    agent = get_agent_or_404(agent_id)
    if _rt(agent).unit_state(_unit(agent)) != "active":
        _spawn_unit(agent)
        _wait_ready(agent, rt=_rt(agent))
    return _finalize(agent_id, "running", "start")


def _notify_carrier_op(agent_id: str, desc: str, rt, unit: str) -> None:
    """载体操作前通知（管理面对 agent 的承诺——2026-09-11 d093「无声灭」审计
    定案后补）：停止/重启/切换会杀载体 cgroup 内的全部常驻服务，对大脑就是
    「无声灭」。投信让它事后归因（断窗=管理面操作，无需排查）、会话中优雅
    收尾。单元已不在运行态则不发（无操作不发噪声）；通知失败不拦操作。"""
    try:
        if rt.unit_state(unit) != "active":
            return
    except Exception:
        return
    try:
        mail(agent_id, f"【管理面】载体{desc}操作即将执行：你的常驻服务将中断，"
                       f"完成后自行恢复——此中断为管理面操作，无需排查。")
    except Exception:
        pass


def stop(agent_id: str) -> dict:
    """优雅停（SIGTERM → xuseek 轮边界落盘；TimeoutStopSec 兜底）。
    冻结进程收不到 SIGTERM——先探主进程实况（/proc T 态），SIGSTOP 中先
    SIGCONT 解冻再停（否则拖到 SIGKILL、丢会话）。覆盖 desired=paused 与
    「冻结孤儿」（registry 说 running、进程实际被冻）两种态。"""
    agent = get_agent_or_404(agent_id)
    unit = _unit(agent)
    rt = _rt(agent)
    _notify_carrier_op(agent_id, "停止", rt, unit)
    if rt.main_stopped(unit):
        try:
            rt.kill_signal(unit, "SIGCONT")
        except (systemdctl.SystemdError, dockerctl.DockerError, barectl.BareError):
            pass  # 载体已不在也无妨，交给下面的幂等停止
    try:
        rt.stop(unit)
    except (systemdctl.SystemdError, dockerctl.DockerError, barectl.BareError) as e:
        # 载体已消失（曾经 stop 过）视为成功
        if rt.unit_state(unit) != "not-found":
            raise AgentError(str(e))
    return _finalize(agent_id, "stopped", "stop")


def pause(agent_id: str) -> dict:
    """冻结（SIGSTOP）：进程驻留、端口无响应、呼吸暂停。"""
    agent = get_agent_or_404(agent_id)
    unit = _unit(agent)
    rt = _rt(agent)
    if rt.unit_state(unit) != "active":
        raise AgentError("agent 未在运行，无法暂停（先 start）")
    # 先落期望态再发信号：备份冻结窗收尾会重读期望态决定解冻与否（备份的
    # SIGCONT 会把管理员刚 pause 的 agent 复活且无人再冻——reconcile 只在
    # 管理面启动跑）。反序（先 SIGSTOP 后写注册表）留一个「信号已落、期望
    # 态仍 running」的窗口，备份误判为自己冻的并解冻，之后才补写 paused。
    # SIGSTOP 本身失败（罕见，unit 刚验过 active）：期望态已 paused、进程
    # 仍在跑——留待下次管理面重启的 reconcile 收敛（它只在启动时跑，见上），
    # 期间注册表 paused 与实际不符；比反序的「备份复活 pause」窗口轻得多。
    registry.update_agent(agent_id, {"desired_state": "paused"})
    rt.kill_signal(unit, "SIGSTOP")
    audit(f"agent.pause", agent=agent_id)
    return {"id": agent_id, "desired_state": "paused"}


def resume(agent_id: str) -> dict:
    agent = get_agent_or_404(agent_id)
    unit = _unit(agent)
    rt = _rt(agent)
    if rt.unit_state(unit) != "active":
        raise AgentError("agent 未在运行（先 start）")
    rt.kill_signal(unit, "SIGCONT")
    return _finalize(agent_id, "running", "resume")


def restart(agent_id: str) -> dict:
    """优雅重启：SIGTERM 落盘 → 重新拉起 → 端口验收。冻结态先解冻（同 stop——
    冻结进程收不到 SIGTERM，硬 restart 会拖到 SIGKILL、丢会话）。"""
    agent = get_agent_or_404(agent_id)
    unit = _unit(agent)
    rt = _rt(agent)
    if rt.unit_state(unit) == "active":
        _notify_carrier_op(agent_id, "重启", rt, unit)
    # 走 _respawn（停旧载体 → 重渲染拉起），不用 rt.restart：`compose restart` /
    # `systemctl restart` 只重启现有载体、沿用旧的启动参数——改参（expose /
    # console）只保存再重启的话，注册表里的新值永远不生效（实证：观察台开了、
    # 容器还是 serve --no-console，端口验收等到超时；expose 同病，只是验收照样
    # 能过、一直没响）。与「改参并立即重启」同一条路，注册表现行参数恒跟上。
    _respawn(agent)
    return _finalize(agent_id, "running", "restart")


def kernel_diff(home: Path, ver: str) -> tuple[list[str], int, int, int]:
    """实例内核副本 vs 仓库同版本包的文件级差异。

    返回 (差异清单, 仅包内有数, 仅副本有数, 内容不同数)——「仅包内有」= 副本
    缺文件（部署时省略的 docs 等，换副本只是补缺，无害）；「仅副本有」/「内容
    不同」= 树里有包外之物（自改或大脑堆放的数据，换副本会覆盖/删掉）。
    仓库无此版本的包 → ([单行说明], 0, 0, 0)。
    口径与解压一致（versions._SKIP_PARTS / .pyc 不参比）；hash 用 CRC32
    （zip 内建、本地 zlib 现算——比对完整性足够）。"""
    import zipfile as _zf
    from pathlib import PurePosixPath
    src = versions.kernel_dir(home)
    try:
        zp = versions.zip_for(ver)
    except versions.VersionError as e:
        return [str(e)], 0, 0, 0
    in_zip: dict[str, int] = {}
    with _zf.ZipFile(zp) as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            n = info.filename
            parts = PurePosixPath(n).parts
            if n.startswith(("/", "\\")) or ".." in parts:
                continue
            if any(p in versions._SKIP_PARTS for p in parts) or n.endswith(".pyc"):
                continue
            in_zip[n] = info.CRC
    prefix = ""
    if "xuseek.sh" not in in_zip:                       # 源码根在一级子目录里
        cand = {n.split("/", 1)[0] for n in in_zip if n.endswith("/xuseek.sh")}
        if len(cand) != 1:
            return [f"zip 结构异常（定位不到源码根）：{zp.name}"], 0, 0, 0
        prefix = cand.pop() + "/"
    in_zip = {n[len(prefix):]: c for n, c in in_zip.items() if n.startswith(prefix)}
    on_disk: dict[str, int] = {}
    for dirpath, dirnames, filenames in os.walk(src):
        dirnames[:] = [d for d in dirnames if d not in versions._SKIP_PARTS]
        for f in filenames:
            if f.endswith(".pyc"):
                continue
            fp = Path(dirpath) / f
            rel = fp.relative_to(src).as_posix()
            on_disk[rel] = zlib.crc32(fp.read_bytes()) & 0xFFFFFFFF
    only_zip = sorted(set(in_zip) - set(on_disk))
    only_disk = sorted(set(on_disk) - set(in_zip))
    changed = sorted(k for k in set(in_zip) & set(on_disk) if in_zip[k] != on_disk[k])
    out = [f"仅包内有：{n}" for n in only_zip] + \
          [f"仅副本有：{n}" for n in only_disk] + \
          [f"内容不同：{n}" for n in changed]
    if len(out) > 20:
        out = out[:20] + [f"…（共 {len(out)} 处差异）"]
    return out, len(only_zip), len(only_disk), len(changed)


def upgrade_kernel(agent_id: str, version: str = "", force: bool = False) -> dict:
    """升级实例内核副本：自改检查 → （active 则优雅停）→ 换副本 → （原在跑则
    拉起验收）。与仓库同版本包有差异 = 本地自改，非 force 拒绝升级、原树
    不动（清单即自改账）；force 换新（清单随报告留档，自改丢失）。停-起走
    既有 stop/start（含无声灭投信与端口验收）。不负责等待空闲——调用方挑时机。"""
    agent = get_agent_or_404(agent_id)
    unit = _unit(agent)
    rt = _rt(agent)
    home = _home(agent)
    src = versions.kernel_dir(home)
    if not src.is_dir():
        return {"id": agent_id, "from": str(agent.get("source_version") or ""), "to": "",
                "upgraded": False, "diff": [],
                "note": f"内核副本目录不存在（{src}）——极老结构实例，进程载体的镜像"
                        f"早于内核副本机制；重启会起不来。先人工核内径再动"}
    cur = str(agent.get("source_version") or "").strip()
    new = (version or "").strip() or (versions.list_versions() or [{}])[0].get("version", "")
    if not new:
        raise AgentError(f"版本仓库为空——先投放 zip（{versions.repo_dir()}，见 docs/versions.md）")
    if not versions.at_least(new, versions.KERNEL_FLOOR):
        raise AgentError(f"目标版本 {new} 过旧（内核地板 {versions.KERNEL_FLOOR}）")
    if cur and versions.at_least(new, cur) and new == cur:
        raise AgentError(f"已是 {cur}，无需升级")
    diff, n_missing, n_extra, n_changed = kernel_diff(home, cur) if cur \
        else (["（注册表无 source_version，无法自改检查）"], 0, 0, 0)
    # 放行判据 = 差异只有「仅包内有」（副本缺文件，换副本=补缺）；只要树里
    # 有一件包外之物或一处不同，就是自改/堆放——不 force 不动。
    touches = n_extra + n_changed
    if touches and not force:
        return {"id": agent_id, "from": cur, "to": new, "upgraded": False, "diff": diff,
                "note": f"内核副本与仓库同版本包有差异（包外之物 {n_extra} 件、"
                        f"内容不同 {n_changed} 处）——未升级。确认放弃自改后用 "
                        f"--force（差异清单随本报告留档）"}
    # 安全闸（force 也拦）：内核树里住着家（旧结构实例把账本/工作区写进内核
    # 目录）——换副本 = rm 掉的是账本不是代码，这不是 --force 该放行的事。
    markers = [m for m in ("data/facts.db", "config.toml", "workspace")
               if (src / m).exists()]
    if markers:
        return {"id": agent_id, "from": cur, "to": new, "upgraded": False, "diff": diff,
                "note": f"内核树里住着家（{'、'.join(markers)}）——旧结构实例，"
                        f"换副本=删账本。先人工把家迁出内核树（或重造实例）再升级"}
    was_active = rt.unit_state(unit) == "active"
    if was_active:
        _notify_carrier_op(agent_id, "内核升级（换源码副本）", rt, unit)
        stop(agent_id)
    if diff:
        for ln in diff:
            print(f"  [自改留档] {ln}")
    shutil.rmtree(src)
    versions.extract(new, home / versions.SRC_DIR_NAME)
    registry.update_agent(agent_id, {"source_version": new})
    audit("agent.upgrade_kernel", agent=agent_id, **{"from": cur, "to": new, "forced": force})
    if was_active:
        start(agent_id)
    return {"id": agent_id, "from": cur, "to": new, "upgraded": True,
            "restarted": was_active, "diff": diff if diff else []}


def _finalize(agent_id: str, desired: str, action: str) -> dict:
    """生命周期动作收尾：写 desired_state → 审计 → 返回统一形态。

    4 个 start/stop/resume/restart 共用（pause 单飞：要先落期望态再发信号，
    见其注释）——成功路径必以这一行收尾。"""
    registry.update_agent(agent_id, {"desired_state": desired})
    audit(f"agent.{action}", agent=agent_id)
    return {"id": agent_id, "desired_state": desired}


def delete(agent_id: str) -> dict:
    """删除：**必须先显式停止**（运行/暂停态一律拒绝——多步操作防误删）；
    除名后实例目录移入 .trash（遗留清理归管理员）。"""
    agent = get_agent_or_404(agent_id)
    unit = _unit(agent)
    rt = _rt(agent)
    state = rt.unit_state(unit)
    if state in ("active", "activating"):
        raise AgentError("agent 正在运行（暂停也算运行），不允许删除。请先点「停止」，再删除——两步操作防误删")
    stop(agent_id)
    try:
        rt.reset_failed(unit)
    except Exception:
        pass
    if rt is systemdctl:
        try:
            systemdctl.stall_timer_remove(unit)   # 呼吸看门狗 timer 随除名清掉
        except Exception:
            pass
    home = _home(agent)
    dest = None
    if home.exists():
        dest = get_config().trash_dir / f"{agent_id}-{uuid.uuid4().hex[:6]}"
        shutil.move(str(home), str(dest))
    if rt is dockerctl:
        try:
            dockerctl.cleanup(unit)   # 渲染目录清掉（镜像保留，prune 交管理员）
        except Exception:
            pass
    registry.remove_agent(agent_id)
    audit("agent.delete", agent=agent_id, port=agent["port"], trash=str(dest),
          runtime=agent.get("runtime") or "systemd")
    return {"id": agent_id, "deleted": True, "moved_to": str(dest)}


# ── 改参 ─────────────────────────────────────────────────────────────

# 可改字段 = 簿记层（name/note）+ 进程层（expose）+ 大脑（brains，
# 手术式重渲染 config.toml 的 [brain] + [brains.*] 段，下次呼吸生效）。
# port 创建后固定——agent 对外联络 = ip+port，改端口等于换地址，断的是
# 已建立的互联与观测台入口；要换端口只能删了重建（或克隆到新端口）。
# mission/budgets 在创建后归 agent 自治——改它们请投信让 agent 自己
# 修改自己的 config.toml（内核每轮热重载）。
_PATCHABLE = {"name", "note", "expose", "brains", "runtime", "timezone", "console"}

_AGENT_OWNED = {
    "mission": "使命已由 agent 自治：请投信让它自己修改 config.toml（内核每轮热重载）",
    "budgets": "预算已由 agent 自治：请投信让它自己修改 config.toml 的 [limits] 段",
}

_IMMUTABLE = {
    "port": "端口创建后固定（agent 对外联络 = ip+port，改端口等于换地址）",
}


def patch_agent(agent_id: str, changes: dict, *, apply_restart: bool = False) -> dict:
    """改参。name/note 写注册表即生效；expose / console 改的是进程启动参数
    （观察台开 ↔ 关：serve --host/--port ↔ serve --no-console），返回
    restart_required，?apply=restart 立即执行；brains 手术式重渲染
    config.toml 大脑段（下次呼吸生效，不重启），返回 brains_effective。
    timezone 改写 config.toml 的 display_timezone 单键（下次呼吸生效，不重启）。
    runtime 切换进程载体（systemd/docker），须停止态、切换后不自动启动。
    access_token 是伪字段（"regen"=签发/重置，"clear"=吊销）：不走普通
    改参路径，签发当次的响应带 access_token_issued（仅显示一次）。"""
    agent = get_agent_or_404(agent_id)
    at_action = changes.pop("access_token", None)
    if at_action is not None and at_action not in ("regen", "clear"):
        raise AgentError('access_token 只接受 "regen"（签发/重置）或 "clear"（吊销）')
    bad = set(changes) - _PATCHABLE
    owned = sorted(b for b in bad if b in _AGENT_OWNED)
    if owned:
        raise AgentError(
            f"这些字段已由 agent 自治：{', '.join(owned)}。"
            f"{_AGENT_OWNED[owned[0]]}")
    fixed = sorted(b for b in bad if b in _IMMUTABLE)
    if fixed:
        raise AgentError(
            f"这些字段创建后不可改：{', '.join(fixed)}。{_IMMUTABLE[fixed[0]]}")
    if bad:
        raise AgentError(f"不可修改的字段：{', '.join(sorted(bad))}（可改：{', '.join(sorted(_PATCHABLE))}）")

    # 时区预校验（手术落盘排在 brains 之后——保持「全部校验先于任何写入」）
    tz_new = None
    if "timezone" in changes:
        tz_new = _validate_timezone(str(changes["timezone"] or ""))

    # runtime 切换：换进程载体（状态全在实例目录，只换载体）。
    # 校验整体前置——brains 手术/注册表写入/载体清理都发生在全部校验之后，
    # 任何 400 ⇒ 零副作用（否则 brains 已切、runtime 拒绝，半拉子状态）。
    # 门控：必须停止态——运行中切换会让新旧两个载体抢同一端口；
    # 切换后不自动启动（用户流程：停止 → 改参切运行时 → 启动）。
    runtime_new = None
    if "runtime" in changes:
        rt_new = str(changes["runtime"] or "").strip()
        if rt_new not in ("systemd", "docker"):
            raise AgentError(f"runtime 只能是 systemd 或 docker：{rt_new!r}")
        cur = agent.get("runtime") or "systemd"
        if rt_new != cur:
            state = _rt(agent).unit_state(_unit(agent))
            if state in ("active", "activating") or agent.get("desired_state") != "stopped":
                raise AgentError(
                    "切换运行时须先停止 agent：停止 → 改参切运行时 → 启动"
                    f"（当前状态：{state} / {agent.get('desired_state')}）")
            if rt_new == "docker":
                ok, hint = dockerctl.docker_available()
                if not ok:
                    raise AgentError(f"docker 不可用：{hint}")
                # 入口件随内核版本：<2.10.1 用镜像根 shim，≥2.10.1 用实例
                # xuseek.sh（compose 由管理面渲染 entrypoint）。文件缺失只可能
                # 是实例目录被改动，仍做防御性检查。
                _src = versions.kernel_dir(Path(_home(agent)))
                _new = versions.at_least(str(agent.get("source_version") or ""), "2.10.1")
                _need = "xuseek.sh" if _new else "docker-entrypoint.sh"
                if not (_src / _need).is_file():
                    raise AgentError(
                        f"实例内核副本不含入口件 {_need}（实例目录被改动？）"
                        "——请从版本仓库重新解压或重建实例")
            runtime_new = rt_new

    # 大脑段手术（最易失败）——此刻入参校验已全部通过，失败时其余字段一律
    # 未落，400 语义干净。幂等 resync：与注册表快照相同也重渲染（轮换
    # brains.toml 的 key 后对 agent 做任意 PATCH 即触发重渲染，下次呼吸生效）。
    brains_new = None
    if "brains" in changes:
        bl = _validate_brains([str(b) for b in (changes["brains"] or [])])
        _rewrite_brain_sections(agent, bl)
        registry.update_agent(agent_id, {"brains": bl})   # 快照即真相（卡片/状态 tab）
        brains_new = bl
    # 时区手术：改写 config.toml 单键（内核每个大循环热重载——下次呼吸生效，
    # 不重启）；docker 容器的 TZ 环境变量随下次 spawn 重渲染时从 config.toml 同步。
    if tz_new is not None:
        _rewrite_display_timezone(agent, tz_new)
        registry.update_agent(agent_id, {"timezone": tz_new})
    # runtime 载体动作（校验全过才开始动载体）：旧载体防御性清理（幂等）——
    # docker → compose down 回收容器防残留占端口；涉 docker 一侧顺手清
    # compose 渲染目录（spawn 会重渲染）。实例目录不做任何 venv 预处理：
    # 内核 v2.7.38 起两种运行时同用实例目录里那条 .venv，解释器失配由
    # 首启自愈原地重建（docs/agent-lifecycle.md §2）——c65dd09 的「切到
    # docker 删宿主真 venv」保护已随软链时代退役，删了反而毁掉可直接
    # 平移的环境缓存。
    if runtime_new is not None:
        unit = _unit(agent)
        rt = _rt(agent)
        _notify_carrier_op(agent_id, "切换", rt, unit)
        try:
            rt.stop(unit)
        except (systemdctl.SystemdError, dockerctl.DockerError, barectl.BareError):
            pass
        if rt is dockerctl or runtime_new == "docker":
            try:
                dockerctl.cleanup(unit)
            except Exception:
                pass

    hot = {}       # 写注册表即生效
    need_restart = False

    if "name" in changes:
        hot["name"] = str(changes["name"]).strip() or agent["name"]
    if "note" in changes:
        hot["note"] = str(changes["note"])
    # expose 是剩下的进程层可改参数（port 已固定，见 _IMMUTABLE）
    if "expose" in changes and bool(changes["expose"]) != bool(agent.get("expose")):
        hot["expose"] = bool(changes["expose"])
        need_restart = True
    # 观察台开关：关 → 守护不带 HTTP（serve --no-console，内核 ≥ CREATE_FLOOR 才认
    # 这个旗标——更老的内核会当未知参数崩循环，先升级）；开 → 任何内核都行
    if "console" in changes and bool(changes["console"]) != _console(agent):
        if not changes["console"] and not versions.at_least(
                str(agent.get("source_version") or ""), versions.CREATE_FLOOR):
            raise AgentError(
                f"关闭观察台须内核 ≥ {versions.CREATE_FLOOR}（该 agent 现为 "
                f"{agent.get('source_version') or '?'}）——先升级内核再改参")
        hot["console"] = bool(changes["console"])
        need_restart = True
    if runtime_new is not None:
        hot["runtime"] = runtime_new

    next_rec = {**agent, **hot}
    if hot:
        registry.update_agent(agent_id, hot)

    # 专属 token 签发/吊销（伪字段，独立于普通改参；audit 不记 token 值）
    issued_token = None
    if at_action == "regen":
        issued_token = secrets.token_urlsafe(32)   # 43 字符，与观察台 token 同规格
        registry.update_agent(agent_id, {"access_token": {
            "token": issued_token, "created_at": registry.now_iso()}})
        audit("agent.token.regen", agent=agent_id)
    elif at_action == "clear":
        registry.update_agent(agent_id, {"access_token": None})
        audit("agent.token.clear", agent=agent_id)

    restarted = False
    if need_restart and apply_restart:
        _respawn(next_rec)
        restarted = True
    ad: dict[str, Any] = {"fields": sorted(changes), "restarted": restarted}
    if brains_new is not None:
        ad.update(brains=brains_new, brains_effective="next_breath")
    if tz_new is not None:
        ad.update(timezone=tz_new, timezone_effective="next_breath")
    if at_action is not None:
        ad["access_token"] = at_action
    audit("agent.patch", agent=agent_id, **ad)
    out = get_agent_or_404(agent_id)
    # 防泄露：get_agent_or_404 回注册表原始记录（access_token 含 token 明文），
    # 对外一律置换成元信息；签发当次另带 access_token_issued（仅显示一次）
    at = out.pop("access_token", None)
    out["access_token"] = {"state": "set" if at else "none",
                           "created_at": (at or {}).get("created_at")}
    if issued_token:
        out["access_token_issued"] = issued_token
    out = {**out, "restart_required": need_restart, "restarted": restarted}
    if brains_new is not None:
        out["brains_effective"] = "next_breath"   # 下次呼吸生效，不重启
    if tz_new is not None:
        out["timezone_effective"] = "next_breath"  # 内核热重载，下次呼吸生效
    return out


def _respawn(agent: dict) -> None:
    """带参数重渲染的重启（expose / console 开关；port 创建后固定）：stop 旧
    载体 → 重新拉起（docker 侧 down 旧容器，spawn 重渲染含新 --host /
    --no-console）。冻结态先解冻（同 stop——冻结进程收不到 SIGTERM）。
    「改参并立即重启」与 `restart` 命令都走这里。"""
    unit = _unit(agent)
    rt = _rt(agent)
    if rt.unit_state(unit) == "active":
        if rt.main_stopped(unit):
            try:
                rt.kill_signal(unit, "SIGCONT")
            except (systemdctl.SystemdError, dockerctl.DockerError, barectl.BareError):
                pass
        rt.stop(unit)
    _spawn_unit(agent)
    _wait_ready(agent, rt=_rt(agent))


# ── 状态（systemd + 注册表；只读观察另见 observe）────────────────────

def status(agent_id: str, *, mask_roots: bool = False) -> dict:
    """状态聚合：注册表 + systemd 单元 + 内核呼吸状态（只读观察）。

    mask_roots：专属 token 视角——roots 里的根 token 打码（address 保留：
    那是该 agent 自己的互联根，其内核 config.toml 里本就有）。本函数是
    显式字段白名单：access_token 只以元信息形出现（state/created_at），
    token 明文永不出现。"""
    agent = get_agent_or_404(agent_id)
    roots = agent.get("roots", [])
    if mask_roots:
        roots = [{"address": r.get("address", ""), "token": "·已打码·"}
                 for r in roots]
    at = agent.get("access_token")
    at_meta = {"state": "set" if at else "none",
               "created_at": (at or {}).get("created_at")}
    out: dict[str, Any] = {
        "id": agent["id"],
        "name": agent["name"],
        "mission": agent["mission"],
        "brains": agent["brains"],
        "budgets": agent.get("budgets", {}),
        "port": agent["port"],
        "expose": agent.get("expose", False),
        "console": _console(agent),
        "note": agent.get("note", ""),
        "source_version": agent.get("source_version", ""),
        "access_token": at_meta,
        "roots": roots,
        "desired_state": agent.get("desired_state", "running"),
        "runtime": agent.get("runtime") or "systemd",
        "listen_host": _listen_host(agent),
        "created_at": agent.get("created_at"),
        "updated_at": agent.get("updated_at"),
        "fetched_at": _iso(),
    }
    out["process"] = _rt(agent).unit_brief(_unit(agent))
    out["daemon"] = _daemon_probe(agent)
    return out


def _daemon_probe(agent: dict) -> dict | None:
    """内核自报呼吸状态（/v1/status 的 daemon 段，只读观察）。

    任何失败 → None——卡片/详情回退「进程存活」语义，不因观察不可达报错
    （观察失败的原因已由事件 tab 的错误路径各自呈现）。"""
    try:
        st = observe(agent["id"], "status")
    except Exception:
        return None
    d = (st or {}).get("daemon") if isinstance(st, dict) else None
    return d if isinstance(d, dict) else None


def logs(agent_id: str, n: int = 200) -> dict:
    agent = get_agent_or_404(agent_id)
    n = max(1, min(int(n), 1000))
    text = _rt(agent).journal_tail(_unit(agent), n)
    return {"id": agent_id, "lines": text.splitlines()[-n:]}


# ── 观察（只读 HTTP 两条：events/status）与会话（磁盘）────────────────

_OBSERVE_TIMEOUT = 6.0
_TOKEN_LABEL = "xusi-observe"
_TOKEN_CAP = 3          # 补签时 xusi-observe token 封顶——401 持续时文件不随请求增长
_TOKEN_LOCK = threading.Lock()


def _read_tokens(agent: dict) -> dict[str, dict]:
    """agent 的 data/webui_tokens.json：{token: {label, created_at}}。缺失/坏文件 → {}。"""
    p = _home(agent) / "data" / "webui_tokens.json"
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write_tokens(agent: dict, toks: dict[str, dict]) -> None:
    """原子落盘：同目录临时文件 + os.replace。内核每请求重读该文件，
    非原子写会让它读到半截 JSON（该请求的全部观察台凭证瞬时失效）。

    与内核 tokens.py 的并发写没有共享锁：撤销与补签同一毫秒窗时可能把刚
    撤销的 token 写回去（窗口极小、双方都是低频管理操作）——原子写至少
    保证内核永不见半截文件。"""
    p = _home(agent) / "data" / "webui_tokens.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f"{p.name}.tmp-{uuid.uuid4().hex[:6]}")
    tmp.write_text(json.dumps(toks, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, p)


def _observe_token(agent: dict, *, force_new: bool = False) -> str:
    """观察台 token：读文件首个；文件空/缺失或 force_new（401 后补签）时自动
    签发一枚并 merge 写回——锁内重读再写，并发签发不互相覆盖（merge 不覆盖）。

    补签时按 created_at 修剪自家旧 token（保最新 _TOKEN_CAP 枚，别人的不碰）：
    若内核是不逐请求重读 token 文件的旧版本（每 agent 自带源码快照），401 会
    持续，不修剪则文件随请求无限增长。写的是内核 tokens.py 的原始文件格式
    （json.dumps ensure_ascii=False indent=2），token 用 secrets.token_urlsafe(32)
    与内核一致；内核 require_token 每请求重读该文件，免重启生效。"""
    with _TOKEN_LOCK:
        toks = _read_tokens(agent)
        if toks and not force_new:
            return next(iter(toks))
        if not _home(agent).exists():
            raise AgentError("实例目录不存在")
        raw = secrets.token_urlsafe(32)
        toks = _read_tokens(agent) or {}   # 锁内重读：保留并发写下的其它 token
        if force_new:
            mine = sorted(
                ((t, m) for t, m in toks.items()
                 if isinstance(m, dict) and m.get("label") == _TOKEN_LABEL),
                key=lambda x: (x[1] or {}).get("created_at", ""))
            for t, _m in mine[:max(0, len(mine) - (_TOKEN_CAP - 1))]:
                del toks[t]
        toks[raw] = {"label": _TOKEN_LABEL, "created_at": _iso()}
        _write_tokens(agent, toks)
        return raw


def observe_token(agent_id: str, *, force_new: bool = False) -> str:
    """签发/轮换 agent 观察台 token（公开包装，CLI `observe-token` 用）。

    serve 进程在 observe() 里自动签发；CLI-only 机器没有 serve，管理员用此命令
    手动签发一枚（写 data/webui_tokens.json，内核每请求重读，免重启生效）。"""
    return _observe_token(get_agent_or_404(agent_id), force_new=force_new)


def ui_url(agent_id: str) -> dict:
    """观测台直连入口：<host>:<port>/ui/?token=<观察 token>。

    不再走管理面反代（/px 已删）——浏览器直连 agent 端口；token 复用
    observe 的自动签发（缺失写 data/webui_tokens.json，内核每请求重读）。
    host 由前端按浏览器视角拼（location.hostname）——管理面可能被远程
    浏览器访问；agent 未运行 → active=false（前端置灰）。"""
    agent = get_agent_or_404(agent_id)
    if not _console(agent):      # 观察台关着：没有入口——前端据此置灰并提示可改参打开
        return {"id": agent_id, "port": agent["port"], "token": "",
                "expose": bool(agent.get("expose")), "enabled": False,
                "active": _rt(agent).unit_state(_unit(agent)) == "active"}
    tok = _observe_token(agent)
    return {
        "id": agent_id,
        "port": agent["port"],
        "token": tok,
        "expose": bool(agent.get("expose")),
        "enabled": True,
        "active": _rt(agent).unit_state(_unit(agent)) == "active",
    }


def _get(agent: dict, path: str, token: str) -> tuple[int, dict | None]:
    """观察 GET（纯标准库 urllib——CLI 全路径零第三方依赖，远端零管理机
    无 venv/httpx 也能读事件流）。HTTP 非 2xx 也返回状态码与 body（尽量按
    JSON 解，非 JSON body 返回 None——调用方要能区分「坏 body」与「空对象
    {}」，见 observe 的端口占用诊断）；网络层错误（拒绝连接/超时）上抛
    URLError/TimeoutError，由调用方统一转 AgentError。"""
    import urllib.error
    import urllib.request
    req = urllib.request.Request(
        f"http://127.0.0.1:{agent['port']}{path}",
        headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(req, timeout=_OBSERVE_TIMEOUT) as r:
            status, raw = r.status, r.read()
    except urllib.error.HTTPError as e:
        status, raw = e.code, e.read()
    try:
        data = json.loads(raw.decode())
    except (ValueError, UnicodeDecodeError):
        data = None
    return status, data


def observe(agent_id: str, what: str, limit: int = 80) -> Any:
    """只读观察：events / status 两条窄通道（详情页事件流/工具统计/会话 banner）。

    观察台关着（新 agent 缺省）→ 管理面直接读实例的落盘文件（data/events.jsonl
    尾部；status 由 data/ + 账本推导，与内核接口同形同规则）——内核的观察面本来
    就是「从 data/ 落盘文件全量推导」，HTTP 只是它自带的一个读法。停机也能读
    （磁盘事实）。带 observed_via="files" 标记。

    观察台开着 → 走内核 HTTP：token 缺失自动签发（写 data/webui_tokens.json）；
    401 补签一枚重试一次，仍 401 才报错。events 读内核 events.recent（文件尾部），
    status 原样透传内核 dict。"""
    agent = get_agent_or_404(agent_id)
    if what not in ("events", "status"):
        raise AgentError("观察项须为 events/status 之一")
    limit = max(1, min(int(limit), 500))
    if not _console(agent):
        return _observe_files(agent, what, limit)
    unit = _unit(agent)
    rt = _rt(agent)
    if rt.unit_state(unit) != "active":
        raise AgentError("agent 未在运行")
    if rt.main_stopped(unit):
        # 暂停（SIGSTOP）单元仍 active、端口还挂着，但进程不响应——
        # 不拦的话每个 tab 挂满 6s 超时才失败；先探 /proc（同 stop/restart）
        raise AgentError("agent 进程已暂停（SIGSTOP 冻结）——先「续跑」再观察")
    path = f"/v1/{what}" if what == "status" else f"/v1/events?limit={limit}"
    try:
        status, data = _get(agent, path, _observe_token(agent))
        if status == 401:
            # 内核判定手里 token 失效（文件被改/撤销）——补签一枚再试一次
            status, data = _get(agent, path, _observe_token(agent, force_new=True))
        if status == 401:
            raise AgentError("观察台 token 全部失效（重新签发一个）")
        if status != 200:
            raise AgentError(f"上游 HTTP {status}")
        if not isinstance(data, dict):
            # 端口被非 xuseek 服务占用等：200 但响应不是 JSON（_get 对解不动
            # 的 body 返回 None——不能吞成 {}，否则这里永远进不来）
            raise AgentError("上游响应不是 JSON（端口可能被非 xuseek 服务占用）")
    except (urllib.error.URLError, TimeoutError) as e:
        raise AgentError(f"无法连接 agent 内核（{type(e).__name__}）") from None
    if what == "events" and isinstance(data, dict):
        return data.get("events", [])
    return data


def _events_tail(path: Path, n: int) -> list[dict]:
    """events.jsonl 尾部 n 行——与内核 events.recent 同一读法：按块反向读文件尾
    （不全量读），窗口外首行可能是半行（丢弃），坏行跳过。"""
    try:
        size = path.stat().st_size
        chunk = min(size, 256 * 1024)
        with open(path, "rb") as f:
            f.seek(size - chunk)
            tail = f.read().decode("utf-8", errors="replace")
    except OSError:
        return []
    lines = tail.splitlines()
    if size > chunk:
        lines = lines[1:]
    out: list[dict] = []
    for line in lines[-n:]:
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if isinstance(ev, dict):
            out.append(ev)
    return out


def _wake_at(row: dict) -> str | None:
    """唤醒点 = 收尾时刻 + 显式请求的睡眠（没表态 = 内核默认节律 600s）。与内核
    api._wake_at 同一规则。"""
    try:
        base = datetime.strptime(str(row.get("at")), "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=timezone.utc)
        gap = row.get("requested_sleep_seconds")
        return (base + timedelta(seconds=600.0 if gap is None else float(gap))
                ).strftime("%Y-%m-%dT%H:%M:%SZ")
    except Exception:
        return None


def _daemon_block(home: Path) -> dict:
    """守护状态——与内核 api._derived_status 同一规则，从 data/ 落盘文件推导：
    呼吸中 = 末条 session_start 晚于 max(末条 session_end, 末条 session_crash)
    （v2.10.10+ 账本推导；旧内核看 breath.json 存在）；末条 session_end 的
    stop_requested = 停机驻留；末条 daemon_error 晚于末条 session_end = error；
    其余 = 休眠，唤醒点见 _wake_at。"""
    out: dict[str, Any] = {"state": "init",
                           "session_count": factsdb.count(home, "session_end"),
                           "current_session": None, "next_wake_at": None}
    try:
        b = json.loads((home / "data" / "breath.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        b = None
    if isinstance(b, dict):
        out["state"] = "running_session"
        out["current_session"] = b.get("session_id")
        return out
    # 新内核（v2.10.10+）：会话标记入账本，无 breath.json
    start = (factsdb.tail(home, "session_start", 1) or [{}])[-1]
    if start:
        _end0 = (factsdb.tail(home, "session_end", 1) or [{}])[-1]
        _crash = (factsdb.tail(home, "session_crash", 1) or [{}])[-1]
        if int(start.get("n") or 0) > max(int(_end0.get("n") or 0),
                                          int(_crash.get("n") or 0)):
            out["state"] = "running_session"
            out["current_session"] = start.get("session_id")
            return out
    last = (factsdb.tail(home, "session_end", 1) or [{}])[-1]
    if last.get("stop_requested"):
        out["state"] = "parked"
    else:
        out["state"] = "sleeping"
        out["next_wake_at"] = _wake_at(last)
    err = (factsdb.tail(home, "daemon_error", 1) or [{}])[-1]
    if int(err.get("n") or 0) > int(last.get("n") or 0):
        out["state"] = "error"
    return out


def _observe_files(agent: dict, what: str, limit: int) -> Any:
    """观察台关着时的观察通道：直接读实例落盘文件（内核观察面的本源）。"""
    home = _home(agent)
    if what == "events":
        return _events_tail(home / "data" / "events.jsonl", limit)

    def _info(p: Path) -> dict:
        try:
            return {"exists": True, "bytes": p.stat().st_size}
        except OSError:
            return {"exists": False, "bytes": 0}

    version = ""
    try:
        m = re.search(r'^version\s*=\s*"([^"]+)"',
                      (versions.kernel_dir(home) / "pyproject.toml").read_text(
                          encoding="utf-8"), re.M)
        version = m.group(1) if m else ""
    except OSError:
        pass
    brain_default, brains_ok = "", []
    try:
        conf = tomllib.loads((home / "config.toml").read_text(encoding="utf-8"))
        brain_default = str((conf.get("brain") or {}).get("default") or "")
        for name, spec in (conf.get("brains") or {}).items():
            if isinstance(spec, dict) and all(
                    str(spec.get(k) or "").strip() for k in ("api_key", "base_url", "model")):
                brains_ok.append(name)
        if brain_default in brains_ok:      # 默认脑排最前（与内核 available_brains 同序）
            brains_ok.remove(brain_default)
            brains_ok.insert(0, brain_default)
    except Exception:
        pass
    ws = home / "workspace"
    return {"at": _iso(), "version": version,
            "mission_file": _info(ws / "playbook" / "初心.md"),
            "daemon": _daemon_block(home),
            "brain_default": brain_default, "brains_available": brains_ok,
            "boot_file": _info(ws / "BOOT.md"),
            "observed_via": "files"}


def sessions(agent_id: str, limit: int = 30) -> dict:
    """会话索引：读 facts.db 的 session_end 行尾部 N 条，最新在前。纯磁盘读取——
    索引是每口呼吸追加的落盘事实（全文归 data/sessions/<id>.json），agent
    停机也能看历史呼吸。事实行坏 body 单点兜底（raw 可见、可跳）。"""
    agent = get_agent_or_404(agent_id)
    limit = max(1, min(int(limit), 200))   # 与内核 /v1/sessions 上限一致
    rows = factsdb.tail(_home(agent), "session_end", limit)
    rows.reverse()
    return {"id": agent_id, "sessions": rows}


# 会话存档文件名（内核生成 session_id）的字符级白名单：防路径注入——
# 内核 id 形如 20260920T143126Z（[A-Za-z0-9._-] 已覆盖），坏串直接拒绝
_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def session_detail(agent_id: str, session_id: str) -> dict:
    """单口呼吸的完整总结：读 data/sessions/<id>.json 存档的 result 段
    （session_end 索引已瘦身——final_summary/tokens/成本/时长全归存档）。
    纯磁盘读取，agent 停机也能看；不返回 messages（体积大且详情页只画总结）。

    存档缺失（大脑清理过/会话中途崩溃未及落盘）→ AgentError 可读文案。"""
    agent = get_agent_or_404(agent_id)
    sid = str(session_id or "").strip()
    if not _SESSION_ID_RE.match(sid):
        raise AgentError(f"非法 session_id：{session_id!r}")
    p = _home(agent) / "data" / "sessions" / f"{sid}.json"
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise AgentError(f"会话存档不存在：{sid}（可能已被大脑清理）")
    except (ValueError, UnicodeDecodeError):
        raise AgentError(f"会话存档损坏（不是合法 JSON）：{sid}")
    if not isinstance(data, dict) or not isinstance(data.get("result"), dict):
        raise AgentError(f"会话存档结构异常（缺 result 段）：{sid}")
    return {"id": agent_id, "session_id": sid, "result": data["result"]}


_BOOT_CAP = 64_000   # Boot tab 展示封顶（超出截断打标；内核注入硬截 32k，展示墙放宽一档）


def boot(agent_id: str) -> dict:
    """Boot 自述全文：读 workspace/BOOT.md（磁盘事实，agent 停机也能看）。
    与内核注入同口径 errors="replace"（文件 100% 归大脑自管，坏字节 → U+FFFD
    不炸管理面）；缺失（首口呼吸前的年轻 agent）→ exists=False。"""
    agent = get_agent_or_404(agent_id)
    p = _home(agent) / "workspace" / "BOOT.md"
    try:
        text = p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {"id": agent_id, "exists": False, "text": "", "truncated": False}
    truncated = len(text) > _BOOT_CAP
    return {"id": agent_id, "exists": True,
            "text": text[:_BOOT_CAP] if truncated else text, "truncated": truncated}


# ── 投信 / 收信（唯一的写通道）──────────────────────────────────────

def _kernel_version(home: Path) -> tuple[int, ...] | None:
    """实例内核版本号：私有副本 pyproject.toml 的 version = "X.Y.Z"，解析成
    整数元组便于比较。读不到/解析不了返回 None——调用方走保守路径
    （保持旧行为），不为未知布局发明新语义。"""
    try:
        text = (versions.kernel_dir(home) / "pyproject.toml").read_text(
            encoding="utf-8")
    except OSError:
        return None
    m = re.search(r'^version\s*=\s*"([\d.]+)"', text, re.M)
    if not m:
        return None
    try:
        return tuple(int(x) for x in m.group(1).rstrip(".").split("."))
    except ValueError:
        return None


def mail(agent_id: str, text: str) -> dict:
    """给大脑投信（2026-11-25 统一收信面案，见 docs/proposal-admin-mail-unified-inbox.md；
    2026-12-01 v2.9.103 统一模型：inbound 信只有 mail 一种行，铃回归事件专属）。

    投递面按内核版本分流（v2.9.119 起内核自己把 mail 行送进对话）：
    - 内核 ≥ v2.9.119：只落 facts 一行 mail（from="admin"）。这是审计镜像，
      也是投递本体——内核的送达把还没送到过的 mail 行原样送进对话（睡着：
      叫醒后开场白给；开着会话：下一轮工具结果后给，每封只给一次）。不再写
      workspace/inbox.jsonl：那会让内核游标再落一行，同一封信在对话里出现两次。
    - 旧内核：facts 归档一行 mail + 信本体写 workspace/inbox.jsonl 一行
      （旧路径只写 mail 行，会话中落账会被流水游标静默越过=永久丢失，5290 案
      实证；统一收信面用 inbox.jsonl 的专属游标兜住）。内核 <2.9.32 再加写
      data/mail.txt 信号闩。版本读不到（None）按旧内核保守处理。
    v2.9.118：内核已能把 mail 行送进对话，但它的 inbox 游标还带着「认领已有
    账行」的去重——所以 2.9.118 仍写 inbox 行（认领后不重复）；2.9.119 的游标
    不再认领，因此只写账本行。"""
    import json as _json
    import datetime as _dt
    agent = get_agent_or_404(agent_id)
    text = (text or "").strip()
    if not text:
        raise AgentError("信件内容不能为空")
    home = _home(agent)
    if not home.exists():
        raise AgentError("实例目录不存在")
    fact = factsdb.append(home, "mail", **{"from": "admin", "text": text})
    ver = _kernel_version(home)
    if not (ver is not None and ver >= (2, 9, 119)):
        # 旧内核：信本体还要进投递面（inbox.jsonl，行格式与 seed 收信服务一致）。
        # ≥2.9.119 不写：内核直接把 mail 行送进对话，再写一行会让同一封信出现两次。
        inbox = home / "workspace" / "inbox.jsonl"
        inbox.parent.mkdir(parents=True, exist_ok=True)
        line = _json.dumps({"at": _dt.datetime.now(_dt.timezone.utc)
                            .strftime("%Y-%m-%dT%H:%M:%SZ"),
                            "from": "admin", "text": text}, ensure_ascii=False)
        with open(inbox, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    # 唤醒：v2.9.103 起信不再按铃——mail 行自己唤醒（daemon 唤醒谓词认 mail 行，
    # 驻留只穿 from=admin）；铃回归事件专属（工人完工/锁死等）
    audit("agent.mail", agent=agent_id, chars=len(text))
    if ver is not None and ver >= (2, 9, 32):
        return {"posted": True, "id": fact["n"], "at": fact["at"]}
    try:
        q = home / "data" / "mail.txt"
        q.parent.mkdir(parents=True, exist_ok=True)
        with open(q, "a", encoding="utf-8") as f:
            f.write(_json.dumps({"at": fact["at"], "sender": "admin",
                                 "text": text}, ensure_ascii=False) + "\n")
    except OSError as e:
        print(f"[xusi] mail.txt 队列追加失败（{home}/data/mail.txt——"
              f"归档已在账本，唤醒缺席）: {type(e).__name__}: {e}",
              file=sys.stderr)
    return {"posted": True, "id": fact["n"], "at": fact["at"]}


def mailbox(agent_id: str, limit: int = 50, *, box: str = "outbox") -> dict:
    """读事实账尾部 N 行（只读展示，无后台处理）。

    box="outbox"：来信（内核 send_mail 写 outbox 行，sender=brain）；
    box="inbox"： 投信历史（mail 行，sender=admin 为主——管理邮箱的账本
    形态，与内核 post() 同语义）。
    """
    agent = get_agent_or_404(agent_id)
    limit = max(1, min(int(limit), 500))
    ftype = {"outbox": "outbox", "inbox": "mail"}.get(box)
    if not ftype:
        raise AgentError(f"未知邮箱类型：{box}（可选 outbox/inbox）")
    rows = factsdb.tail(_home(agent), ftype, limit)
    return {"id": agent_id, "box": box, "messages": rows}


# ── reconcile（掉线保护第二层：manager 重启/机器重启后按期望态拉齐）──

def reconcile() -> list[dict]:
    report = []
    for agent in registry.list_agents():
        unit = _unit(agent)
        desired = agent.get("desired_state", "running")
        rt = _rt(agent)
        state = rt.unit_state(unit)
        action = "none"
        err = None
        try:
            if desired == "running":
                if state != "active":
                    if state == "not-found" or state == "inactive" or state == "failed":
                        _spawn_unit(agent)
                        _wait_ready(agent, timeout=60, rt=rt)
                        action = "respawned"
                    # state == "unknown"（docker daemon 挂掉等）：spawn 会抛
                    # DockerError → 记入 report.error，不动注册表，等 daemon
                    # 恢复后容器 unless-stopped 自动回活
                elif rt.main_stopped(unit):
                    # 冻结孤儿：manager 在备份冻结窗 / pause 中途崩掉留下的态
                    # （期望 running 却被 SIGSTOP——载体层 state 仍 active，
                    # 单纯比对期望态发现不了）。SIGCONT 幂等，恢复呼吸。
                    rt.kill_signal(unit, "SIGCONT")
                    action = "sigcont-rescue"
            elif desired == "paused":
                if state != "active":
                    _spawn_unit(agent)
                    _wait_ready(agent, timeout=60, rt=rt)
                    action = "respawned"
                rt.kill_signal(unit, "SIGSTOP")
                action = (action + "+sigstop") if action != "none" else "sigstop"
            elif desired == "stopped":
                if state == "active":
                    rt.stop(unit)
                    action = "stopped"
        except Exception as e:
            err = str(e)
        report.append({"id": agent["id"], "desired": desired, "was": state,
                       "runtime": agent.get("runtime") or "systemd",
                       "action": action, "error": err})
    if any(r["action"] != "none" for r in report):
        audit("reconcile", report=report)
    return report


def list_status(only_id: str | None = None, mask_roots: bool = False) -> list[dict]:
    ids = [a["id"] for a in registry.list_agents()
           if only_id is None or a["id"] == only_id]
    if not ids:
        return []
    # 每 agent 一次 systemd 子进程 + 一次只读观察 HTTP（最长 6s 超时）——
    # 串行会把看板 15s 轮询拖成 N×6s，小线程池并行
    with ThreadPoolExecutor(max_workers=min(8, len(ids))) as ex:
        return list(ex.map(lambda i: status(i, mask_roots=mask_roots), ids))
