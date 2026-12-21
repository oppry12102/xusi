"""agent 生命周期操作：创建/启停/暂停/续跑/重启/改参/删除/观察/投信/收信。

manager 与 agent 之间只有**一条写**通道——管理邮箱（内核 v2.7.79 起
信箱即事实账）：
- 投信：向 `<home>/data/facts.db` 追加 mail 事实（sender=admin，与内核
  post() 同语义；账本只增不减，投信历史即账本行，无需双写保历史）；
- 收信：读同一账本的 outbox 行（内核 send_mail 工具写，sender=brain）。

只读观察一律读盘（详情页事件流/工具统计/会话 banner 用；agent 停机也能读）：
- events：旧内核读 data/events.jsonl 尾部；新内核（无 events 模块）从 facts.db 最近事实推导；
  status：data/ + 事实账推导（observe，见下）；
- 会话索引读磁盘 facts.db 的 session_end 行（sessions）。
内核 v2.10.12 起观察台移出内核——xusi 不再走 agent HTTP、不签发观察 token。

其余界面全部取消：管理面进程不 import 内核、不反代；创建时写一次
config.toml 与初始世界（playbook/初心.md；身份/根走内核 `xuseek id` / `xuseek peer add root` 命令），
此后归 agent 自治。部署适配器按内核公开契约执行两个动作：唯一运行动词 `serve`；
xusi 只在创建阶段写初始文件，启动后不再触碰 workspace。

进程与信号不是"通信"——它是管理面不可削减的宿主职责：
spawn `python3 -m xuseek serve` / stop / SIGSTOP / SIGCONT / 日志。**双运行时**：
注册表 runtime 字段（systemd 默认 / docker 容器）经 _rt() 分派到
systemdctl.py 或 dockerctl.py（Runtime 协议，函数形状对齐）——其余
代码不感知进程载体。

参数事实源：注册表（etc/agents.json）只记簿记（name/note/roots 快照等）；
mission 在创建时写入 playbook/初心.md、budgets 写入 config.toml 后不再管理，
改它们走投信让 agent 自己改（内核每轮热重载）。**brains 例外**——
patch_agent 按密钥池手术式重渲染 [brain] + [brains.*] 段，其余段逐字节
保留（下次呼吸生效，不重启，见 _rewrite_brain_sections）。

互联是 xuseek 内核自家业务（根智能体 + 地址簿根条目）——xusi 不参与。
"""
from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import subprocess
import sys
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

from . import (brains, dockerctl, factsdb, localshare, registry,
               runtime_contract, systemdctl, versions, winctl, windockerctl)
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

    id 是实例的对外身份（id 分配制：出生分配、终身不变——创建时写进
    workspace/peers.json 的 my_id，互联对账/署名/目录注册全用它，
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


def _home(agent: dict) -> Path:
    return get_config().agent_home(agent)


def _unit(agent: dict) -> str:
    return get_config().unit_name(agent["id"])


def _rt(agent: dict):
    """按注册表 runtime 分派运行时模块（Runtime 协议：systemdctl/dockerctl
    函数形状对齐）。旧记录无该字段 → systemd（零迁移，行为与从前一致）。
    runtime="docker" 按平台分派：Windows 原生机（本机）走 windockerctl
    （compose + NAT + psutil exec），POSIX 走 dockerctl（host 网络）。"""
    rt = agent.get("runtime")
    if rt == "docker":
        return windockerctl if sys.platform == "win32" else dockerctl
    if rt == "win":
        return winctl
    return systemdctl


def runtime_state(agent: dict) -> str:
    """按注册表 runtime 查 agent 载体状态（doctor/status 统一入口）。

    只读；载体模块须满足 xusi/runtime_contract.py 的 Runtime 契约。
    """
    return _rt(agent).unit_state(_unit(agent))


def _source_for(agent: dict) -> Path:
    """该 agent 的 xuseek 源码目录 = 实例私有副本 instances/<id>/xuseek/
    （创建时从版本仓库解压，实例间完全隔离，可各跑各的版本）。"""
    ver = str(agent.get("source_version") or "").strip()
    p = versions.kernel_dir(_home(agent))
    if not (p / "xuseek" / "__init__.py").is_file():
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
    if rt is dockerctl or rt is windockerctl:
        # 本地共享（仅容器形态）：共享目录与挂载点就位 + playbook 指南缺则种。
        # 返回的只有需要人看的行（种了 / 没挂及原因）——照旧时静默。
        for ln in localshare.ensure(_home(agent)):
            print(f"  {ln}")
    elif rt is winctl:
        # 全原生 Windows（管理面本身在 Windows 上）：无本地共享语义。
        pass
    else:
        # 系统形态：不挂载（宿主直通），种相对路径版指南（缺则种）
        for ln in localshare.ensure_system(_home(agent)):
            print(f"  {ln}")
    rt.spawn_agent(cfg.unit_name(agent["id"]), str(src),
                   str(_home(agent)),
                   version=str(agent.get("source_version") or ""))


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


def _validate_brains(bl: list[str], owner: str = "") -> list[str]:
    """校验大脑列表，返回**按成本序排好**的规范化列表（见 brains.py
    validate_selection；create / patch 共用同一份断言 ⇒ 池序只有这一处口径）。

    **自指守卫**（owner = 该智能体自己的 id，如 agent-fad0）：聚合腿的 provider
    就是那个网关自己的名字（provider = 票主）——若某智能体挂了**自己**的聚合腿，
    就是网关调网关（fad0 → fad0）⇒ 成环、请求回旋。故大声拒绝。"""
    try:
        out = brains.validate_selection(bl)
    except ValueError as e:
        raise AgentError(str(e)) from None
    if owner:
        own = str(owner).strip().lower()
        if own.startswith("agent-"):
            own = own[len("agent-"):]
        bad = []
        for b in out:
            spec = brains.get_brain(b) or {}
            if str(spec.get("provider") or "").strip().lower() == own:
                bad.append(b)
        if bad:
            raise AgentError(
                f"自指：{owner} 不能挂自己的聚合腿（{', '.join(bad)}）——"
                f"网关调网关会成环（provider 就是那个网关自己）")
    return out


_ROOTS_CAP = 8            # [[roots]] 条目封顶（互为备份，8 个足够）
_ROOTS_FIELD_MAX = 512    # address / token 单字段长度上限


def _validate_roots(roots: list | None) -> list[dict]:
    """校验创建时的根智能体列表，返回规范化条目（非空 address/token、去重保序）。

    创建时直接写入地址簿根条目；创建后接入的路径是投信（大脑用
    `python3 -m xuseek send` 向管理员索取地址与 token）。"""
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
                 budgets: dict | None = None, note: str = "",
                 source_version: str = "",
                 roots: list | None = None,
                 extra_config: str = "",
                 runtime: str = "",
                 timezone: str = "",
                 agent_id: str = "") -> dict:
    """创建并启动一个 agent：渲染出生 config.toml → 注册 → 按 runtime 拉起
    （systemd 直跑 / docker 容器）→ 启动验收。

    runtime：systemd（默认，系统进程）或 docker（容器，host 网络）——
    缺省取 [manager].default_runtime。docker 要求本机 docker 环境
    （daemon + compose 插件），创建前早校验（失败零副作用，不拖到验收超时）。
    创建后仍可切换（停止 → 改参 → 启动，见 patch_agent）。

    source_version：版本号 → 该版本源码解压成实例私有副本（instances/<id>/xuseek/，
    删除时随 home 进 .trash）；缺省 → 版本仓库最新包（每 agent 自带私有副本，
    实例自洽可单独迁移；仓库为空报错，见 _resolve_source_choice）。过创建地板
    （≥ versions.CREATE_FLOOR）：守护为纯身体（无观察台）；创建时直接写初始
    世界文件（初心/地址簿），启动后不再碰 workspace。

    id：agent-<4-hex>，起号前两处查重——本机注册表 + 缺省根目录（引路星）在册号
    （根不可达则拒建；见 gen_id）。落下来就是目录名 / 容器名，终身不变。
    可用 agent_id 参数显式指定（形态 agent-<4-hex> 或裸 4-hex，小写）——用于
    重建场景保住原号（2026-12-05 主人令：股票舰队 17 员 id 不变）；指定后仍走
    同样的两处查重，撞号即拒，不悄悄换号。

    roots（可选）：根目录凭据 [{address, token}]——创建时调用实例内核
    `xuseek peer add root` 写入地址簿根条目（见 _validate_roots）。
    不给（None）= 用缺省根 etc/xusi.toml [[default_roots]]（引路星是全舰的根目录，
    四条创建路径一致）；显式给空列表 [] = 不接根（根本身等特例）。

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
    # 平台 × 载体闸门（runtime_contract 单源）：Windows 原生机只收 win/docker，
    # POSIX 只收 systemd/bare/docker——违选当场 400，不进解压/渲染（那之后的
    # spawn 爆炸 + 全量回滚是最贵的失败方式）。default_runtime 也过这道闸
    # （配置写错平台不存在的值，同样拒绝并指路）。
    if runtime not in runtime_contract.platform_runtimes():
        raise AgentError(
            f"runtime 只能是 {' / '.join(runtime_contract.platform_runtimes())}"
            f"（本平台）：{runtime!r}"
            + ("——systemd/bare 是 POSIX 载体" if sys.platform == "win32" else
               "——win 是 Windows 原生载体"))
    brain_list = _validate_brains(brain_list, owner=str(agent_id or ""))
    # 时区：显式给的过 ZoneInfo 校验；缺省 = xusi 宿主系统时区（回退管理面配置）
    tz_raw = (timezone or "").strip()
    tz = _validate_timezone(tz_raw) if tz_raw else _system_tz()
    src_ver = _resolve_source_choice((source_version or "").strip())
    # 前置早校验（在持锁/解压之前失败——零副作用）：
    # ① 创建地板：单一闸门——低于 CREATE_FLOOR 的内核不支持纯守护身体等
    #    当代契约，新建一律拒绝（升级/恢复另用 KERNEL_FLOOR）
    # ② 本机 docker 环境可用（daemon + compose 插件；权限不足给可行动提示）
    if not versions.at_least(src_ver, versions.CREATE_FLOOR):
        raise AgentError(
            f"所选内核版本 {src_ver} 过旧——管理面新建已收敛到内核 ≥ "
            f"{versions.CREATE_FLOOR}（内核需支持 `xuseek id` / `xuseek peer add root` 命令与初始世界文件契约）。"
            f"请向版本仓库投放新版本包（versions/，见 docs/versions.md）")
    if runtime == "docker":
        dmod = windockerctl if sys.platform == "win32" else dockerctl
        ok, hint = dmod.docker_available()
        if not ok:
            raise AgentError(f"docker 不可用：{hint}")
    # roots：不给 = 缺省根（etc/xusi.toml [[default_roots]]）——网页表单预填、
    # API/CLI 不带 roots 都落到同一个根；显式 [] = 不接根。校验在持端口锁之前
    # （失败零副作用；条目形状，见 _validate_roots）
    if roots is None:
        roots = [dict(r) for r in cfg.default_roots]
    roots_norm = _validate_roots(roots)

    # 注册表落盘持跨进程 flock：CLI 与 serve 并发 create 不互相覆盖；gen_id
    # 也进锁——锁外摇号 = 两边各查一次空表、双双落同一个号。锁窗口含解压与
    # 渲染（分钟级）；create 本就是低频 admin 操作。
    with registry.file_lock():
        taken = _root_directory_ids()                   # 根目录在册号（引路星）
        # 显式指定 id（重建保号场景） vs 摇号：两条路径查重层级不同——
        # 显式 --id 是声明"我要用这个号、我负责"：只查本机注册表（防同机真撞），
        # 跳过引路星在册查重——引路星设计上支持"同 id 重登记覆盖"，旧条目由新员
        # 起来后覆盖即注销（2026-12-05 主人令：股票舰队 17 员 id 不变重建；
        # 若仍查引路星会全部撞号被拒，违背保号本意）。摇号路径两处查重不变。
        aid_req = (agent_id or "").strip().lower()
        if aid_req:
            if not aid_req.startswith("agent-"):
                aid_req = f"agent-{aid_req}"
            short = aid_req.removeprefix("agent-")
            if len(short) != 4 or any(c not in "0123456789abcdef" for c in short):
                raise AgentError(
                    f"agent_id 形态坏：{agent_id!r}——须 agent-<4-hex> 或裸 4-hex（小写）")
            if registry.get_agent(aid_req) is not None:
                raise AgentError(f"agent_id 撞号：{aid_req} 已在本机注册表")
            agent_id_final = aid_req
        else:
            agent_id_final = gen_id(taken=taken)        # 注册表 + 根目录两处查重
        home = cfg.instance_home(agent_id_final)
        unit = cfg.unit_name(agent_id_final)

        rec = {
            "id": agent_id_final,
            "name": name.strip() or agent_id_final,
            "mission": mission,
            "brains": list(brain_list),
            "budgets": budgets or {},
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
    # 例外：验收超时但单元仍在跑 = 首启镜像构建/初始化慢于验收窗——再等一轮，
    # 别把能起来的 agent 误销毁；单元已死（spawn 失败/崩溃循环）才立即回滚。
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

    audit("agent.create", agent=agent_id_final, name=rec["name"],
          brains=brain_list, source=src_ver,
          source_defaulted=not (source_version or "").strip(),
          roots=len(roots_norm), runtime=runtime, timezone=tz,
          root_ids_checked=len(taken))      # 起号前到根目录查重的证据
    return get_agent_or_404(agent_id_final)


def _run_kernel_cli(src: Path, home: Path, argv: list[str]) -> None:
    """在实例内核副本上执行只读/写入命令（`xuseek id` / `xuseek peer add root`）——schema 留在内核。"""
    env = dict(os.environ)
    old_pp = env.get("PYTHONPATH")
    env["PYTHONPATH"] = str(src) + (os.pathsep + old_pp if old_pp else "")
    cp = subprocess.run(
        [sys.executable, "-m", "xuseek", "--home", str(home), *argv],
        cwd=str(src), env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=60)
    if cp.returncode != 0:
        msg = (cp.stderr or cp.stdout or "").strip()[:300]
        raise AgentError(
            f"内核初始化失败（xuseek {' '.join(argv[:2])} rc={cp.returncode}）：{msg}")


def _write_initial_world(home: Path, src: Path, mission: str,
                         instance_id: str, roots: list | None) -> None:
    """写初始世界：初心.md 直接写文本；身份/根走内核命令（内核独占 peers schema）。

    - `workspace/playbook/初心.md` ← mission
    - `xuseek id <id>` → 最小地址簿 + my_id
    - 每个根 → `xuseek peer add <key> <address> <token> [--name …]`（首根 key=root）
    """
    mission = (mission or "").strip()
    if mission:
        pb = home / "workspace" / "playbook"
        pb.mkdir(parents=True, exist_ok=True)
        (pb / "初心.md").write_text(mission + "\n", encoding="utf-8")
    iid = str(instance_id or "").strip().lower()
    if iid:
        _run_kernel_cli(src, home, ["id", iid])
    used: set[str] = set()
    for r in roots or []:
        if not isinstance(r, dict):
            continue
        addr = str(r.get("address") or "").strip()
        tok = str(r.get("token") or "").strip()
        if not addr or not tok:
            continue
        name = str(r.get("name") or "").strip()
        if "root" not in used:
            key = "root"
        elif name and name != "root" and name not in used:
            key = name
        else:
            n = 2
            while f"root{n}" in used:
                n += 1
            key = f"root{n}"
        used.add(key)
        argv = ["peer", "add", key, addr, tok]
        if name:
            argv.extend(["--name", name])
        if r.get("inbox_address"):
            argv.extend(["--inbox-address", str(r["inbox_address"])])
        if r.get("inbox_token"):
            argv.extend(["--inbox-token", str(r["inbox_token"])])
        _run_kernel_cli(src, home, argv)


def _init_workspace(rec: dict, src_ver: str, roots: list | None = None,
                    extra_config: str = "") -> None:
    """在 agent 被注册/拉起之前，把它的 home 准备到位：

    - 从版本仓库解压源码到实例私有副本（instances/<id>/xuseek/）
    - 渲染运行时 config.toml（只含大脑与 key / 时区等）
    - 初始世界：使命直写 `workspace/playbook/初心.md`；身份/根调用实例内核
      `xuseek id` / `xuseek peer add root` 写入地址簿（peers schema 归内核）

    失败抛 AgentError，由 create_agent 的统一 try/except 回滚（home 仍可能存在，
    rollback 把它挪进 .trash）。"""
    home = _home(rec)
    home.mkdir(parents=True, exist_ok=True)
    src = home / versions.SRC_DIR_NAME
    versions.extract(src_ver, src)
    _git_baseline(src, src_ver)
    brains.write_agent_config(home, rec["brains"], rec["budgets"],
                              extra_config=extra_config,
                              display_timezone=rec.get("timezone") or None)
    _write_initial_world(home, src, rec["mission"],
                         rec["id"].removeprefix("agent-"), roots)
    # 运行时归 OS/镜像：内核零第三方依赖，不建 venv、不装包、不发现环境。
    # 解释器由部署适配器（systemd/bare/docker）在拉起命令里给。


def _git_baseline(src: Path, ver: str) -> None:
    """给实例内核副本留一次基线提交：大脑改坏可 `git diff` / `git checkout` 回滚
    （五员实测的共同风险点：/data/xuseek 没有 git，改坏无法回滚）。机器不代管
    版本历史、不碰之后的改动；失败不阻塞创建（只是少一份回滚锚）。"""
    try:
        env = {**os.environ, "GIT_AUTHOR_NAME": "xusi", "GIT_AUTHOR_EMAIL": "xusi@local",
               "GIT_COMMITTER_NAME": "xusi", "GIT_COMMITTER_EMAIL": "xusi@local"}
        # creationflags：pythonw（无窗口管理面）shell 出 git 会闪控制台黑窗
        subprocess.run(["git", "-C", str(src), "init", "-q"], check=True,
                       timeout=30, env=env, creationflags=dockerctl._NO_WINDOW)
        subprocess.run(["git", "-C", str(src), "add", "-A"], check=True,
                       timeout=180, env=env, creationflags=dockerctl._NO_WINDOW)
        subprocess.run(["git", "-C", str(src), "commit", "-q", "-m",
                        f"baseline {ver}（xusi 创建时的内核副本）"],
                       check=True, timeout=180, env=env,
                       creationflags=dockerctl._NO_WINDOW)
    except Exception as e:
        print(f"[xusi] 实例内核 git 基线失败（不阻塞创建）：{type(e).__name__}: {e}",
              file=sys.stderr)


def spawn_and_verify(rec: dict) -> None:
    """拉起进程载体（systemd 单元 / docker 容器）+ 端口验收。失败抛 AgentError。

    create/reconcile 共用同一条拉起验收路径。"""
    _spawn_unit(rec)
    _wait_ready(rec, rt=_rt(rec))


# 启动验收窗（rt 感知，显式传值优先——reconcile 用 60s 短窗）：
_WAIT_SYSTEMD = 90.0     # systemd 拉起即进程在：90s 足够区分「慢」与「起不来」
_WAIT_DOCKER = 360.0     # docker 首启可能现构建镜像（冷缓存/弱网更久）留足余量


def _wait_ready(agent: dict, timeout: float | None = None, *, rt=None) -> None:
    """启动验收：载体 active 且内核守护已在本载体里启动过（内核 v2.10.12 起
    观察台移出内核，验收不再看任何 HTTP 端口）。

    就绪证据取内核自己的账本事实（v2.10.9）：`serve_ready` 行——守护
    大循环已进过一轮 = 预检已过；预检没过（config 坏 / 无可用大脑）就进不了
    大循环，不会落这行——与「端口进入监听 = 预检已通过」同构，且不依赖 HTTP。
    行的 at 须晚于本次拉起时刻（上一世留下的存量行不算数）。
    兼容：2.10.0–2.10.8 内核仍写 data/serve_ready.json，更老的写 stall_floor.json
    ——两条文件兜底保留，全舰升级到 ≥2.10.9 后删。
    失败抛 AgentError（附日志尾部）。"""
    if rt is None:
        rt = _rt(agent)
    if timeout is None:
        timeout = (_WAIT_DOCKER if rt in (dockerctl, windockerctl)
                   else _WAIT_SYSTEMD)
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
    if rt in (dockerctl, windockerctl):
        try:
            rt.cleanup(unit)
        except Exception:
            pass
    home = _home(agent)
    if home.exists():
        try:
            dest = get_config().trash_dir_for(agent.get("runtime")) / \
                f"{agent['id']}-{uuid.uuid4().hex[:6]}"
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
        except (systemdctl.SystemdError, dockerctl.DockerError, winctl.WinError):
            pass  # 载体已不在也无妨，交给下面的幂等停止
    try:
        rt.stop(unit)
    except (systemdctl.SystemdError, dockerctl.DockerError, winctl.WinError) as e:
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
    # 先落期望态再发信号：任何 SIGCONT 收尾都会重读期望态决定解冻与否；
    # 反序（先 SIGSTOP 后写注册表）留一个「信号已落、期望态仍 running」的
    # 窗口，可能把刚暂停的 agent 复活且无人再冻（reconcile 只在管理面启动跑）。
    # SIGSTOP 本身失败（罕见，unit 刚验过 active）：期望态已 paused、进程
    # 仍在跑——留待下次管理面重启的 reconcile 收敛（它只在启动时跑，见上），
    # 期间注册表 paused 与实际不符；比反序的「复活 pause」窗口轻得多。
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
    # `systemctl restart` 只重启现有载体、沿用旧的启动参数——重渲染拉起保证
    # 注册表现行参数恒跟上。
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
    _marker = "xuseek/__init__.py"
    if _marker not in in_zip:                           # 源码根在一级子目录里
        cand = {n.split("/", 1)[0] for n in in_zip if n.endswith("/" + _marker)}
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
    # 盘上版本优先：智能体自主升级只换自己实例的副本，注册表可能还停在
    # 创建时。判「已是目标版」与自改 diff 都必须以盘上为准。
    cur = _observed_source_version(home) or str(agent.get("source_version") or "").strip()
    new = (version or "").strip() or (versions.list_versions() or [{}])[0].get("version", "")
    if not new:
        raise AgentError(f"版本仓库为空——先投放 zip（{versions.repo_dir()}，见 docs/versions.md）")
    if not versions.at_least(new, versions.KERNEL_FLOOR):
        raise AgentError(f"目标版本 {new} 过旧（内核地板 {versions.KERNEL_FLOOR}）")
    # 同一版本的写法可能一边带 v 一边不带（仓库 v2.10.29 / 盘上 2.10.29）：
    # 按数字核心判等，不能直接比字符串。
    if cur and versions.numeric_core(cur) and \
            versions.numeric_core(cur) == versions.numeric_core(new):
        raise AgentError(f"已是 {cur}，无需升级")
    # 自改检查要拿**这个构建**的包来比：包 id 是注册表里的 source_version
    # （fork 构建带后缀，如 v2.10.33-wincmp），而盘上版本是内核自报的数字版
    # （2.10.33）——拿盘上版本去解析会落到上游原版包（不含 Windows 层），
    # 于是满屏「仅副本有/内容不同」的假自改，升级被无谓地拒掉。
    # 注册表为准（agent 自主升级过则注册表落后 → 比出真差异 → 拒绝，符合预期）。
    repo_hint = str(agent.get("source_version") or "").strip() or cur
    cur_repo = versions.resolve(repo_hint) if repo_hint else ""
    diff, n_missing, n_extra, n_changed = kernel_diff(home, cur_repo) if cur_repo \
        else (["（盘上与注册表都读不到 source_version，无法自改检查）"], 0, 0, 0)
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
        dest = get_config().trash_dir_for(agent.get("runtime")) / \
            f"{agent_id}-{uuid.uuid4().hex[:6]}"
        shutil.move(str(home), str(dest))
    if rt in (dockerctl, windockerctl):
        try:
            rt.cleanup(unit)   # 渲染目录清掉（镜像保留，prune 交管理员）
        except Exception:
            pass
    registry.remove_agent(agent_id)
    audit("agent.delete", agent=agent_id, trash=str(dest),
          runtime=agent.get("runtime") or "systemd")
    return {"id": agent_id, "deleted": True, "moved_to": str(dest)}


# ── 改参 ─────────────────────────────────────────────────────────────

# 可改字段 = 簿记层（name/note）+ 大脑（brains，手术式重渲染 config.toml 的
# [brain] + [brains.*] 段，下次呼吸生效）+ runtime + timezone。
# mission/budgets 在创建后归 agent 自治——改它们请投信让 agent 自己
# 修改自己的 config.toml（内核每轮热重载）。
_PATCHABLE = {"name", "note", "brains", "runtime", "timezone"}

_AGENT_OWNED = {
    "mission": "使命已由 agent 自治：请投信让它自己修改 config.toml（内核每轮热重载）",
    "budgets": "预算已由 agent 自治：请投信让它自己修改 config.toml 的 [limits] 段",
}

def patch_agent(agent_id: str, changes: dict, *, apply_restart: bool = False) -> dict:
    """改参。name/note 写注册表即生效；brains 手术式重渲染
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
        # 平台 × 载体闸门（与 create 同源 runtime_contract；patch 历史白名单
        # 本就不含 bare，交集后 POSIX=systemd/docker/win→不含 bare、
        # Windows=win/docker——顺带修掉 POSIX 上切 win 必死（spawn os.name
        # 守卫拒）的旧坑）
        valid_rt = tuple(r for r in ("systemd", "docker", "win")
                         if r in runtime_contract.platform_runtimes())
        if rt_new not in valid_rt:
            raise AgentError(
                f"runtime 只能是 {' / '.join(valid_rt)}（本平台）：{rt_new!r}")
        cur = agent.get("runtime") or "systemd"
        if rt_new != cur:
            state = _rt(agent).unit_state(_unit(agent))
            if state in ("active", "activating") or agent.get("desired_state") != "stopped":
                raise AgentError(
                    "切换运行时须先停止 agent：停止 → 改参切运行时 → 启动"
                    f"（当前状态：{state} / {agent.get('desired_state')}）")
            if rt_new == "docker":
                dmod = windockerctl if sys.platform == "win32" else dockerctl
                ok, hint = dmod.docker_available()
                if not ok:
                    raise AgentError(f"docker 不可用：{hint}")
                # 源码根判据 = xuseek/__init__.py（无入口脚本/执行位依赖）。
                _src = versions.kernel_dir(Path(_home(agent)))
                if not (_src / "xuseek" / "__init__.py").is_file():
                    raise AgentError(
                        f"实例内核副本不完整（{_src} 缺 xuseek/__init__.py，"
                        "实例目录被改动？）——请从版本仓库重新解压或重建实例")
            runtime_new = rt_new

    # 大脑段手术（最易失败）——此刻入参校验已全部通过，失败时其余字段一律
    # 未落，400 语义干净。幂等 resync：与注册表快照相同也重渲染（轮换
    # brains.toml 的 key 后对 agent 做任意 PATCH 即触发重渲染，下次呼吸生效）。
    brains_new = None
    if "brains" in changes:
        bl = _validate_brains([str(b) for b in (changes["brains"] or [])],
                               owner=str(agent_id))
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
    # compose 渲染目录（spawn 会重渲染）。实例目录不碰任何环境目录：
    # 内核不建 venv、不装包、不发现环境；.venv 若存在只是大脑自己的缓存。
    if runtime_new is not None:
        unit = _unit(agent)
        rt = _rt(agent)
        _notify_carrier_op(agent_id, "切换", rt, unit)
        try:
            rt.stop(unit)
        except (systemdctl.SystemdError, dockerctl.DockerError, winctl.WinError):
            pass
        if rt in (dockerctl, windockerctl) or runtime_new == "docker":
            try:
                (windockerctl if sys.platform == "win32" else dockerctl
                 ).cleanup(unit)
            except Exception:
                pass

    hot = {}       # 写注册表即生效

    if "name" in changes:
        hot["name"] = str(changes["name"]).strip() or agent["name"]
    if "note" in changes:
        hot["note"] = str(changes["note"])
    if runtime_new is not None:
        hot["runtime"] = runtime_new

    next_rec = {**agent, **hot}
    if hot:
        registry.update_agent(agent_id, hot)

    # 专属 token 签发/吊销（伪字段，独立于普通改参；audit 不记 token 值）
    issued_token = None
    if at_action == "regen":
        issued_token = secrets.token_urlsafe(32)   # 43 字符（专属 token）
        registry.update_agent(agent_id, {"access_token": {
            "token": issued_token, "created_at": registry.now_iso()}})
        audit("agent.token.regen", agent=agent_id)
    elif at_action == "clear":
        registry.update_agent(agent_id, {"access_token": None})
        audit("agent.token.clear", agent=agent_id)

    restarted = False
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
    out = {**out, "restart_required": False, "restarted": restarted}
    if brains_new is not None:
        out["brains_effective"] = "next_breath"   # 下次呼吸生效，不重启
    if tz_new is not None:
        out["timezone_effective"] = "next_breath"  # 内核热重载，下次呼吸生效
    return out


def _respawn(agent: dict) -> None:
    """重渲染重启：stop 旧载体 → 重新拉起（docker 侧 down 旧容器，spawn 重渲染）。
    冻结态先解冻（同 stop——冻结进程收不到 SIGTERM）。`restart` 命令走这里。"""
    unit = _unit(agent)
    rt = _rt(agent)
    if rt.unit_state(unit) == "active":
        if rt.main_stopped(unit):
            try:
                rt.kill_signal(unit, "SIGCONT")
            except (systemdctl.SystemdError, dockerctl.DockerError, winctl.WinError):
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
        "note": agent.get("note", ""),
        # source_version = 注册表簿记（创建/上次 xusi 升级）；智能体自主升级
        # 只改自己实例的源码副本，不回写注册表。展示/判版本以实例盘上为准。
        "source_version": agent.get("source_version", ""),
        "source_version_observed": _observed_source_version(_home(agent)),
        "access_token": at_meta,
        "roots": roots,
        "desired_state": agent.get("desired_state", "running"),
        "runtime": agent.get("runtime") or "systemd",
        "timezone": agent.get("timezone") or "",
        "created_at": agent.get("created_at"),
        "updated_at": agent.get("updated_at"),
        "fetched_at": _iso(),
    }
    out["process"] = _rt(agent).unit_brief(_unit(agent))
    out["daemon"] = _daemon_probe(agent)
    return out


def _daemon_probe(agent: dict) -> dict | None:
    """呼吸状态（由 data/ 落盘 + 事实账推导；只读观察）。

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

def observe(agent_id: str, what: str, limit: int = 80) -> Any:
    """只读观察：events / status 两条窄通道（详情页事件流/工具统计/会话 banner）。

    一律读实例落盘文件（data/events.jsonl 尾部；status 由 data/ + 账本推导）——
    内核 v2.10.12 起观察台已移出内核，管理面不再依赖 agent HTTP。停机也能读
    （磁盘事实）。"""
    agent = get_agent_or_404(agent_id)
    if what not in ("events", "status"):
        raise AgentError("观察项须为 events/status 之一")
    limit = max(1, min(int(limit), 500))
    return _observe_files(agent, what, limit)


_EVENT_TEXT_MAX = 2000      # 事件里正文/预览字段上限（字符）——观察面不搬运 MB 级原文
_EVENT_ARGS_MAX = 2000      # 工具参数展示上限


def _ev_epoch(s: Any) -> float | None:
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp()
    except Exception:
        return None


def _ev_iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _ev_clip(v: Any, cap: int = _EVENT_TEXT_MAX) -> str:
    s = "" if v is None else (v if isinstance(v, str) else str(v))
    return s if len(s) <= cap else s[:cap] + "…"


def _ev_tokens(usage: Any) -> dict[str, int | None]:
    u = usage if isinstance(usage, dict) else {}

    def _int(v: Any) -> int | None:
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return int(v)
        return None

    ind = u.get("input_tokens_details") if isinstance(u.get("input_tokens_details"), dict) else {}
    outd = u.get("output_tokens_details") if isinstance(u.get("output_tokens_details"), dict) else {}
    return {"input": _int(u.get("input_tokens")),
            "output": _int(u.get("output_tokens")),
            "cached": _int(ind.get("cached_tokens")),
            "reasoning": _int(outd.get("reasoning_tokens"))}


def _ev_user_text(msg: dict) -> str:
    c = msg.get("content")
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        parts: list[str] = []
        for seg in c:
            if isinstance(seg, dict) and isinstance(seg.get("text"), str):
                parts.append(seg["text"])
            elif isinstance(seg, str):
                parts.append(seg)
        return "\n".join(parts)
    return "" if c is None else str(c)


def _ev_assistant_text(item: dict) -> str:
    c = item.get("content")
    if isinstance(c, str):
        return c
    parts: list[str] = []
    for seg in c or []:
        if not isinstance(seg, dict):
            continue
        if seg.get("type") == "output_text":
            parts.append(str(seg.get("text") or ""))
        elif seg.get("type") == "refusal":
            parts.append(str(seg.get("refusal") or ""))
        elif seg.get("type") == "text":
            parts.append(str(seg.get("text") or ""))
    return "".join(parts)


def _ev_reasoning_text(item: dict) -> str:
    parts: list[str] = []
    for seg in item.get("content") or []:
        if isinstance(seg, dict):
            t = seg.get("text") if isinstance(seg.get("text"), str) else (
                seg.get("summary_text") if isinstance(seg.get("summary_text"), str) else "")
            if t.strip():
                parts.append(t)
        elif isinstance(seg, str) and seg.strip():
            parts.append(seg)
    for seg in item.get("summary") or []:
        if isinstance(seg, dict):
            t = seg.get("text") or seg.get("summary_text")
            if isinstance(t, str) and t.strip():
                parts.append(t)
        elif isinstance(seg, str) and seg.strip():
            parts.append(seg)
    return "\n".join(parts)


def _ev_split_blocks(messages: list) -> tuple[list[dict], dict]:
    """会话 messages → 块序列：每块 = [中途投递 user 消息…] + [模型产出项…] + [工具结果项…]。
    同时返回全量 function_call_output 的 {call_id: item} 索引。"""
    items = list(messages or [])
    while items and isinstance(items[0], dict) and items[0].get("role") == "system":
        items.pop(0)
    outs: dict = {}
    for it in items:
        if isinstance(it, dict) and it.get("type") == "function_call_output":
            cid = it.get("call_id")
            if cid is not None:
                outs[cid] = it
    blocks: list[dict] = []
    cur: dict = {"users": [], "model": [], "outputs": []}

    def flush() -> None:
        nonlocal cur
        if cur["users"] or cur["model"] or cur["outputs"]:
            blocks.append(cur)
        cur = {"users": [], "model": [], "outputs": []}

    for it in items:
        if not isinstance(it, dict):
            continue
        if it.get("role") == "user":
            flush()
            cur["users"].append(it)
        elif it.get("type") == "function_call_output":
            cur["outputs"].append(it)
        else:
            if cur["outputs"]:
                flush()
            cur["model"].append(it)
    flush()
    return blocks, outs


def _ev_block_parts(block: dict) -> tuple[str, str, list[dict]]:
    texts: list[str] = []
    reasons: list[str] = []
    fcs: list[dict] = []
    for it in block.get("model") or []:
        if not isinstance(it, dict):
            continue
        typ = it.get("type")
        if typ == "message" or (not typ and it.get("role") == "assistant"):
            s = _ev_assistant_text(it)
            if s.strip():
                texts.append(s)
        elif typ == "reasoning":
            r = _ev_reasoning_text(it)
            if r.strip():
                reasons.append(r)
        elif typ == "function_call":
            fcs.append(it)
    return "\n".join(texts), "\n".join(reasons), fcs


def _ev_tool_event(fc_item: dict, outs: dict, *, at: str, sid: str,
                   rnd: int | None) -> dict:
    """一个 function_call → 事件：tool_exec / tool_error / tool_timeout + 参数/结果预览。"""
    name = str(fc_item.get("name") or "?")
    raw_args = fc_item.get("arguments")
    if isinstance(raw_args, str):
        args = raw_args
    else:
        try:
            args = json.dumps(raw_args, ensure_ascii=False)
        except Exception:
            args = str(raw_args)
    call_id = fc_item.get("call_id")
    out_item = outs.get(call_id) if call_id is not None else None
    raw_out = out_item.get("output") if isinstance(out_item, dict) else None
    if isinstance(raw_out, (dict, list)):
        try:
            raw_out = json.dumps(raw_out, ensure_ascii=False)
        except Exception:
            raw_out = str(raw_out)
    parsed = None
    if isinstance(raw_out, str) and raw_out.strip():
        try:
            parsed = json.loads(raw_out)
        except Exception:
            parsed = None
    ev_type = "tool_exec"
    extra: dict[str, Any] = {}
    preview = ""
    if isinstance(parsed, dict):
        if parsed.get("timed_out") is True:
            ev_type = "tool_timeout"
        elif "traceback" in parsed or (
                "error" in parsed
                and not any(k in parsed for k in ("ok", "__end_session__", "exit_code"))):
            ev_type = "tool_error"
        out_txt = parsed.get("output")
        err_txt = parsed.get("error")
        if isinstance(out_txt, str) and out_txt:
            preview = out_txt
        elif isinstance(out_txt, str) and not err_txt:
            preview = out_txt
        elif isinstance(parsed.get("stdout"), str) and parsed.get("stdout"):
            preview = parsed["stdout"]
        elif isinstance(err_txt, str):
            preview = err_txt
        else:
            preview = raw_out if isinstance(raw_out, str) else ""
        for k in ("ok", "exit_code", "timed_out", "error"):
            if k in parsed:
                val = parsed[k]
                extra[k] = _ev_clip(val, 500) if isinstance(val, str) else val
        if isinstance(parsed.get("output_file"), str):
            extra["output_file"] = _ev_clip(parsed["output_file"], 300)
        for k in ("action", "wake_after_s", "wake_on", "restart"):
            if k in parsed:
                extra[k] = parsed[k]
    else:
        preview = raw_out if isinstance(raw_out, str) else ""
        if out_item is None:
            extra["pending"] = True
    ev: dict[str, Any] = {
        "event": ev_type, "at": at, "tool": name,
        "args": _ev_clip(args, _EVENT_ARGS_MAX),
        "preview": _ev_clip(preview),
        "preview_chars": len(preview),
        "call_id": call_id,
        "session_id": sid,
        "round": rnd,
    }
    if len(args) > _EVENT_ARGS_MAX:
        ev["args_chars"] = len(args)
    ev.update(extra)
    return ev


def _ev_enrich_end(sess: dict, result: Any) -> None:
    ev = sess.get("end_event")
    if not isinstance(ev, dict) or not isinstance(result, dict):
        return
    for k in ("elapsed_s", "started_at", "ended_at", "rounds", "context_tokens",
              "max_context_tokens", "delivered_n", "wake_after_s", "wake_on",
              "restart", "stop_reason"):
        if k in result and k not in ev:
            ev[k] = result[k]


def _derive_session_events(sid: str, sess: dict, messages: list) -> list[tuple[tuple, dict]]:
    """把一口会话的 messages（存档或运行中快照）展开成细化事件：
    delivered（开场/中途投递）→ llm_response（正文/思考/工具数）→ tool_exec/error/timeout。
    与 facts.db 的 main llm_subcall 成功行按序配对（窗口缺行时从末尾对齐，缺元数据的
    旧块仍保留内容与工具事件）。返回 [(sort_key, event), …]。"""
    blocks, outs = _ev_split_blocks(messages)
    out: list[tuple[tuple, dict]] = []
    serial = 0

    def emit(ep: float, nk: int, sub: int, ev: dict) -> None:
        nonlocal serial
        serial += 1
        out.append(((ep, nk, sub, serial), ev))

    start_n = int(sess.get("start_n") or 0)
    start_ep = float(sess.get("start_epoch") or 0.0)
    start_at = str(sess.get("start_at") or (_ev_iso(start_ep) if start_ep else ""))
    end_n = int(sess.get("end_n") or 0)
    end_ep = float(sess.get("end_epoch") or 0.0)
    end_at = str(sess.get("end_at") or "")
    opening_block = blocks[0] if blocks else None
    opening_consumed = False

    def emit_users(block: dict, *, ep: float, nk: int, at: str, when: str,
                   sub_base: int = 5) -> None:
        nonlocal opening_consumed
        for ui, um in enumerate(block.get("users") or []):
            if block is opening_block and ui == 0:
                if opening_consumed:
                    continue
                opening_consumed = True
                w = "start"
            else:
                w = when
            text = _ev_user_text(um)
            if not text.strip():
                continue
            if text.lstrip().startswith("[meter]"):
                emit(ep, nk, sub_base + ui, {
                    "event": "meter", "at": at, "session_id": sid,
                    "content": _ev_clip(text, 500)})
            else:
                emit(ep, nk, sub_base + ui, {
                    "event": "delivered", "at": at, "when": w,
                    "session_id": sid, "chars": len(text),
                    "preview": _ev_clip(text)})

    def emit_tools(fcs: list[dict], *, ep: float, nk: int, at: str,
                   rnd: int | None, sub_base: int = 30) -> None:
        for ti, fc in enumerate(fcs):
            emit(ep, nk, sub_base + ti,
                 _ev_tool_event(fc, outs, at=at, sid=sid, rnd=rnd))

    def enrich(ev: Any, content: str, reasoning: str, fcs: list[dict]) -> None:
        if not isinstance(ev, dict):
            return
        if content:
            ev["content"] = _ev_clip(content)
            ev["content_chars"] = len(content)
        if reasoning:
            ev["reasoning"] = _ev_clip(reasoning)
            ev["reasoning_chars"] = len(reasoning)
        if fcs:
            ev["tool_count"] = len(fcs)

    if opening_block is not None:
        emit_users(opening_block, ep=start_ep, nk=start_n, at=start_at, when="start")
    model_blocks = [b for b in blocks if b.get("model") or b.get("outputs")]
    rows_ok = [m for m in sess.get("main") or [] if m.get("ok")]
    pairs: list[tuple[dict, dict]] = []
    orphans: list[dict] = []
    if rows_ok:
        if len(model_blocks) >= len(rows_ok):
            pairs = list(zip(model_blocks[-len(rows_ok):], rows_ok))
            orphans = model_blocks[:-len(rows_ok)]
        else:
            pairs = list(zip(model_blocks, rows_ok[-len(model_blocks):]))
    else:
        orphans = list(model_blocks)
    for oi, b in enumerate(orphans):
        base = 1000 + oi * 100
        content, reasoning, fcs = _ev_block_parts(b)
        ev = {"event": "llm_response", "at": start_at, "session_id": sid,
              "round": None, "brain": "", "model": "", "status": ""}
        enrich(ev, content, reasoning, fcs)
        emit(start_ep, start_n, base + 30, ev)
        emit_tools(fcs, ep=start_ep, nk=start_n, at=start_at, rnd=None,
                   sub_base=base + 60)
        if b is not opening_block:
            emit_users(b, ep=start_ep, nk=start_n, at=start_at, when="mid",
                       sub_base=base + 5)
    for b, m in pairs:
        ep = float(m.get("epoch") or 0.0)
        nk = int(m.get("n") or 0)
        at = str(m.get("at") or "")
        rnd = m.get("round")
        emit_users(b, ep=ep, nk=nk, at=at, when="mid", sub_base=5)
        content, reasoning, fcs = _ev_block_parts(b)
        enrich(m.get("event"), content, reasoning, fcs)
        emit_tools(fcs, ep=ep, nk=nk, at=at, rnd=rnd, sub_base=30)
    paired_ids = {id(b) for b, _ in pairs} | {id(b) for b in orphans}
    for b in blocks:
        if id(b) in paired_ids:
            continue
        emit_users(b, ep=(end_ep or start_ep), nk=(end_n or start_n),
                   at=(end_at or start_at), when="mid", sub_base=5)
    return out


def _events_from_facts(home: Path, n: int) -> list[dict]:
    """新内核事件流（v2.10.45+ 无 events.py）：facts.db + 会话存档/快照合成，
    按时间排序取最后 n 条（旧→新）。

    - facts.db：进程/会话生命周期、llm_subcall（拆 llm_request + llm_response/llm_error，
      子调用池 → llm_subcall）、mail/bell/sent、daemon/inbox 等全部事实；
    - 会话 messages（data/sessions/<sid>.json 或运行中的 .partial.json）：开场/中途
      投递（delivered）、模型正文/思考（并入 llm_response）、每次工具调用
      （tool_exec / tool_error / tool_timeout，参数 + 结果预览）；
    - 不新增第二份日志：观察面只读内核既有单一事实源（facts.db + sessions）。
    """
    n = max(1, int(n))
    cap = max(n * 4, 1500)
    rows_all: list[dict] = []
    try:
        rows_all.extend(factsdb.tail(home, None, cap))
    except Exception:
        pass
    for typ, k in (("session_start", 20), ("session_end", 20), ("session_crash", 10)):
        try:
            rows_all.extend(factsdb.tail(home, typ, k))
        except Exception:
            pass
    by_n: dict[int, dict] = {}
    for r in rows_all:
        if isinstance(r, dict) and isinstance(r.get("n"), int):
            by_n[r["n"]] = r
    rows = [by_n[k] for k in sorted(by_n)]
    entries: list[tuple[tuple, dict]] = []
    serial = 0

    def emit(ep: float, nk: int, sub: int, ev: dict) -> None:
        nonlocal serial
        serial += 1
        entries.append(((ep, nk, sub, serial), ev))

    sessions: dict[str, dict] = {}
    cur_sid: str | None = None
    cur_round = 0
    for r in rows:
        typ = str(r.get("type") or "")
        at = str(r.get("at") or "")
        ep = _ev_epoch(at) or 0.0
        nk = int(r.get("n") or 0)
        if typ == "session_start":
            sid = str(r.get("session_id") or "")
            cur_sid = sid
            cur_round = 0
            emit(ep, nk, 0, {"event": "session_start", "at": at, "session_id": sid})
            if sid:
                sessions[sid] = {"start_n": nk, "start_at": at, "start_epoch": ep,
                                 "main": [], "end_event": None}
            continue
        if typ in ("session_end", "session_crash"):
            ev = {k: v for k, v in r.items() if k not in ("n", "type")}
            ev["event"] = typ
            ev.setdefault("at", at)
            emit(ep, nk, 0, ev)
            if cur_sid in sessions:
                sessions[cur_sid]["end_n"] = nk
                sessions[cur_sid]["end_at"] = at
                sessions[cur_sid]["end_epoch"] = ep
                sessions[cur_sid]["end_event"] = ev
            cur_sid = None
            cur_round = 0
            continue
        if typ == "llm_subcall":
            pool = str(r.get("pool") or "main")
            brain = str(r.get("brain") or "")
            model = str(r.get("model") or "")
            usage = r.get("usage") if isinstance(r.get("usage"), dict) else {}
            try:
                elapsed = round(float(r.get("duration_ms") or 0) / 1000.0, 2)
            except Exception:
                elapsed = 0.0
            att = r.get("attempt", 1)
            try:
                att = int(att)
            except Exception:
                att = 1
            toks = _ev_tokens(usage)
            base_ev: dict[str, Any] = {
                "at": at, "brain": brain, "model": model, "pool": pool,
                "elapsed_s": elapsed,
                "context_tokens": toks["input"],
                "input_tokens": toks["input"], "output_tokens": toks["output"],
                "cached_tokens": toks["cached"], "reasoning_tokens": toks["reasoning"],
                "usage": usage,
            }
            if r.get("id"):
                base_ev["id"] = r["id"]
            if r.get("context_window"):
                base_ev["context_window"] = r["context_window"]
            if cur_sid:
                base_ev["session_id"] = cur_sid
            has_err = bool(r.get("error") or r.get("error_class"))
            err_ev: dict[str, Any] = {}
            if has_err:
                err_ev["error_class"] = r.get("error_class") or ""
                err_ev["error"] = _ev_clip(r.get("error") or r.get("error_class") or "", 500)
                if r.get("http_status") is not None:
                    err_ev["http_status"] = r["http_status"]
                if r.get("error_body"):
                    err_ev["error_body"] = _ev_clip(r.get("error_body"), 1000)
            if pool == "main":
                if att <= 1:
                    cur_round += 1
                rnd = cur_round
                req_ev = {"event": "llm_request", "at": at, "round": rnd,
                          "brain": brain, "model": model, "pool": pool,
                          "attempt": att}
                if cur_sid:
                    req_ev["session_id"] = cur_sid
                emit(ep, nk, 10, req_ev)
                if not has_err:
                    ev = {"event": "llm_response", "at": at, "round": rnd,
                          "status": r.get("status") or "", **base_ev}
                    emit(ep, nk, 20, ev)
                    if cur_sid in sessions:
                        sessions[cur_sid]["main"].append({
                            "n": nk, "at": at, "epoch": ep, "round": rnd, "ok": True,
                            "event": ev})
                else:
                    ev = {"event": "llm_error", "at": at, "round": rnd,
                          "attempt": att, "status": r.get("status") or "",
                          "brain": brain, "model": model, "pool": pool,
                          "elapsed_s": elapsed, **err_ev}
                    if cur_sid:
                        ev["session_id"] = cur_sid
                    emit(ep, nk, 20, ev)
                    if cur_sid in sessions:
                        sessions[cur_sid]["main"].append({
                            "n": nk, "at": at, "epoch": ep, "round": rnd, "ok": False})
                continue
            ev = {"event": "llm_subcall", "at": at, "attempt": att,
                  "status": r.get("status") or "", **base_ev}
            if has_err:
                ev.update(err_ev)
            emit(ep, nk, 20, ev)
            continue
        ev = {k: v for k, v in r.items() if k not in ("n", "type")}
        ev["event"] = typ
        ev.setdefault("at", at)
        if typ in ("mail", "sent", "outbox"):
            for fld in ("text", "reply"):
                if isinstance(ev.get(fld), str):
                    raw_txt = ev[fld]
                    ev[fld] = _ev_clip(raw_txt)
                    ev[fld + "_chars"] = len(raw_txt)
        elif typ == "bell":
            if isinstance(ev.get("note"), str):
                raw_txt = ev["note"]
                ev["note"] = _ev_clip(raw_txt)
                ev["note_chars"] = len(raw_txt)
        emit(ep, nk, 0, ev)

    # 会话存档/运行快照 → 正文、思考、工具调用、送达事件（只加载最近若干口）
    sdir = home / "data" / "sessions"
    if sdir.is_dir() and sessions:
        ordered = sorted(sessions.items(),
                         key=lambda kv: (kv[1].get("start_epoch") or 0.0), reverse=True)
        loaded = 0
        derived_count = 0
        for sid, sess in ordered:
            if loaded >= 12:
                break
            if loaded >= 1 and derived_count >= n * 2 + 20:
                break
            if not sid or not _SESSION_ID_RE.match(sid):
                continue
            messages: list | None = None
            ap = sdir / f"{sid}.json"
            pp = sdir / f"{sid}.partial.json"
            if ap.is_file():
                try:
                    raw = json.loads(ap.read_text(encoding="utf-8"))
                    if isinstance(raw, dict):
                        msgs = raw.get("messages")
                        messages = msgs if isinstance(msgs, list) else None
                        _ev_enrich_end(sess, raw.get("result"))
                except Exception:
                    messages = None
            if messages is None and pp.is_file():
                try:
                    raw = json.loads(pp.read_text(encoding="utf-8"))
                    if isinstance(raw, list):
                        messages = raw
                except Exception:
                    messages = None
            if not isinstance(messages, list):
                continue
            loaded += 1
            derived = _derive_session_events(sid, sess, messages)
            derived_count += len(derived)
            entries.extend(derived)

    entries.sort(key=lambda x: x[0])
    return [ev for _, ev in entries[-n:]]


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
    """唤醒点：v2.10.48 扁平 wake_after_s（None=不定时/驻留）；v2.10.47 continuation；
    旧内核 requested_sleep_seconds / 默认节律 600s。与内核 api._wake_at 同一规则。"""
    try:
        base = datetime.strptime(str(row.get("at")), "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=timezone.utc)
        cont = row.get("continuation")
        if isinstance(cont, dict):
            wake = cont.get("wake_at")
            if wake is None:
                return None
            return datetime.fromtimestamp(float(wake), tz=timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%SZ")
        if "wake_after_s" in row:
            wake = row.get("wake_after_s")
            if wake is None:
                return None
            return (base + timedelta(seconds=float(wake))
                    ).strftime("%Y-%m-%dT%H:%M:%SZ")
        gap = row.get("requested_sleep_seconds")
        return (base + timedelta(seconds=600.0 if gap is None else float(gap))
                ).strftime("%Y-%m-%dT%H:%M:%SZ")
    except Exception:
        return None


def _wake_on_admin_only(wake_on: Any) -> bool:
    """wake_on 是否只等管理员来信（v2.10.48 驻留：wake_after_s=null +
    wake_on=[{"type":"mail","from":"admin"}] 等元素；空条件/任意信号不算）。"""
    if not isinstance(wake_on, list) or not wake_on:
        return False
    for cond in wake_on:
        if not isinstance(cond, dict):
            return False
        if cond.get("type") != "mail" or cond.get("from") != "admin":
            return False
    return True


def _daemon_block(home: Path) -> dict:
    """守护状态——与内核 api._derived_status 同一规则，从 data/ 落盘文件推导：
    呼吸中 = 末条 session_start 晚于 max(末条 session_end, 末条 session_crash)
    （v2.10.10+ 账本推导；旧内核看 breath.json 存在）；末条 session_end 的
    stop_requested / v2.10.48 wake_after_s=null+wake_on 只等 admin 来信 = 驻留；
    末条 daemon_error 晚于末条 session_end = error；其余 = 休眠，唤醒点见 _wake_at。"""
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
    cont = last.get("continuation")
    if isinstance(cont, dict):
        if cont.get("action") == "run" and cont.get("wake_at") is None:
            out["state"] = "parked"
        else:
            out["state"] = "sleeping"
            out["next_wake_at"] = _wake_at(last)
    elif last.get("stop_requested"):
        out["state"] = "parked"
    elif "wake_after_s" in last and str(last.get("stop_reason") or "") == "end_session":
        # v2.10.48 扁平唤醒参数：wake_after_s=null 无定时（wake_on 只等 admin 来信 = 驻留）；
        # 数字 = 定时休眠（at + wake_after_s）
        if last.get("wake_after_s") is None:
            out["state"] = "parked" if _wake_on_admin_only(last.get("wake_on")) else "sleeping"
        else:
            out["state"] = "sleeping"
            out["next_wake_at"] = _wake_at(last)
    else:
        out["state"] = "sleeping"
        out["next_wake_at"] = _wake_at(last)
    err = (factsdb.tail(home, "daemon_error", 1) or [{}])[-1]
    if int(err.get("n") or 0) > int(last.get("n") or 0):
        out["state"] = "error"
    return out


def _observe_files(agent: dict, what: str, limit: int) -> Any:
    """观察通道：直接读实例落盘文件（events.jsonl / data / 事实账）。"""
    home = _home(agent)
    if what == "events":
        # 旧内核还有 events 模块：维持原 events.jsonl 读法（含工具事件）；
        # 新内核已删事件模块：从 facts.db 推导，保持详情页事件流可用。
        if (versions.kernel_dir(home) / "xuseek" / "events.py").is_file():
            return _events_tail(home / "data" / "events.jsonl", limit)
        return _events_from_facts(home, limit)

    def _info(p: Path) -> dict:
        try:
            return {"exists": True, "bytes": p.stat().st_size}
        except OSError:
            return {"exists": False, "bytes": 0}

    version = _observed_source_version(home)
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


def _final_text_from_messages(messages) -> str:
    """从存档 messages 取最后一条 assistant message 的正文（展示派生）。"""
    for m in reversed(messages if isinstance(messages, list) else []):
        if not isinstance(m, dict) or m.get("type") != "message":
            continue
        parts: list[str] = []
        for seg in m.get("content") or []:
            if not isinstance(seg, dict):
                continue
            if seg.get("type") == "output_text":
                parts.append(str(seg.get("text") or ""))
            elif seg.get("type") == "refusal":
                parts.append(str(seg.get("refusal") or ""))
        text = "".join(parts)
        if text:
            return text
    return ""


def _summary_for_session(home: Path, res: dict, messages) -> tuple[str, str]:
    """会话交代（end_session summary）取值与来源。

    优先级：新内核存档 `summary_md`（会话结束时快照的 workspace/summary.md）→
    旧档 `final_summary` → 会话窗口内落盘的当前 workspace/summary.md（兼容已存的
    v2.10.48 存档：文件 mtime 落在本口 started_at..ended_at 之间即属本口）→
    末条 assistant 正文（展示派生兜底）。"""
    sm = res.get("summary_md")
    if isinstance(sm, str):
        return sm, "summary_md"
    fs = res.get("final_summary")
    if isinstance(fs, str) and fs.strip():
        return fs, "final_summary"
    p = home / "workspace" / "summary.md"
    try:
        st = p.stat()
        txt = p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        st, txt = None, ""
    if st is not None and txt.strip():
        a = _ev_epoch(res.get("started_at"))
        b = _ev_epoch(res.get("ended_at"))
        if a is not None and b is not None and (a - 1.0) <= st.st_mtime <= (b + 2.0):
            return txt, "summary_md_window"
    d = _final_text_from_messages(messages)
    return (d, "last_message") if d else ("", "")


def session_detail(agent_id: str, session_id: str) -> dict:
    """单口呼吸的完整总结：读 data/sessions/<id>.json 存档的 result 段
    （session_end 索引已瘦身——tokens/成本/时长归存档；会话交代 summary 见
    _summary_for_session：新内核 summary_md > 旧档 final_summary > 会话窗口内
    summary.md > 末条 assistant 正文）。纯磁盘读取，agent 停机也能看；不返回 messages。

    存档缺失（大脑清理过/会话中途崩溃未及落盘）→ AgentError 可读文案。"""
    agent = get_agent_or_404(agent_id)
    home = _home(agent)
    sid = str(session_id or "").strip()
    if not _SESSION_ID_RE.match(sid):
        raise AgentError(f"非法 session_id：{session_id!r}")
    p = home / "data" / "sessions" / f"{sid}.json"
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise AgentError(f"会话存档不存在：{sid}（可能已被大脑清理）")
    except (ValueError, UnicodeDecodeError):
        raise AgentError(f"会话存档损坏（不是合法 JSON）：{sid}")
    if not isinstance(data, dict) or not isinstance(data.get("result"), dict):
        raise AgentError(f"会话存档结构异常（缺 result 段）：{sid}")
    res = dict(data["result"])
    summary, source = _summary_for_session(home, res, data.get("messages"))
    res["final_summary"] = summary
    res["summary_source"] = source
    return {"id": agent_id, "session_id": sid, "result": res}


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

def _observed_source_version(home: Path) -> str:
    """实例内核副本自己声明的版本（pyproject.toml version 原样，如 "2.10.29"）。

    这是「盘上实际是什么」的事实源；注册表 source_version 只是创建/上次 xusi
    升级的簿记——智能体自主升级不会回写注册表。读不到/坏 → ""（调用方回退）。"""
    try:
        text = (versions.kernel_dir(home) / "pyproject.toml").read_text(
            encoding="utf-8")
    except OSError:
        return ""
    m = re.search(r'^version\s*=\s*"([^"]+)"', text, re.M)
    return m.group(1) if m else ""


def _kernel_version(home: Path) -> tuple[int, ...] | None:
    """实例内核版本号：盘上版本（_observed_source_version）解析成整数元组
    便于比较。读不到/解析不了返回 None——调用方走保守路径（保持旧行为），
    不为未知布局发明新语义。"""
    v = _observed_source_version(home)
    if not v:
        return None
    try:
        return tuple(int(x) for x in v.rstrip(".").split("."))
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
                    # 冻结孤儿：manager 在 pause 中途崩掉留下的态
                    # （期望 running 却被 SIGSTOP——载体层 state 仍 active，
                    # 单纯比对期望态发现不了）。SIGCONT 幂等，恢复呼吸。
                    rt.kill_signal(unit, "SIGCONT")
                    action = "sigcont-rescue"
                # reconcile 不做会话健康判定（曾有的 docker 停滞看门狗已撤）：
                # llm_subcall 沉默 ≠ 停滞（长工具调用动辄 40 分钟无大脑调用），
                # 误杀代价 ≫ 漏判代价；载体死活由 docker restart / systemd
                # Restart / win supervisor 各自兜住，会话健康归内核与智能体。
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
