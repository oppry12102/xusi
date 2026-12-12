"""主密钥池：etc/brains.toml —— 管理员维护的大脑（LLM 厂商）模板。

创建 agent 时从这里取模板，连同 api_key 直写进 agent 的 config.toml（600）
——出生配置。此后 config.toml 归 agent 自治：改 mission / 调预算投信让
agent 自己改（内核每个大循环热重载，无需重启）。**唯一例外**：大脑段——
改参接口按密钥池手术式重渲染 [brain] + [brains.*] 段（agentops
_rewrite_brain_sections，下次呼吸生效，不重启），其余段绝不触碰。
xusi 不读回 config.toml（手术改写是唯一写入口）。
"""
from __future__ import annotations

import json
import re
import sys
import time
import tomllib
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from .config import get_config

# 渲染进 agent config.toml 时允许透传的可选字段（v2 config 认识的）
# （no_think_dialect 已随内核 v2.9.73 语义键层退役；tier 随内核 v2.9.78 档位
# 退役——池不分档，配置序就是经济排序）
_OPTIONAL_FIELDS = ("temperature", "timeout", "price_prompt", "price_completion",
                    "context_window", "vision", "provider")


def _load_pool() -> dict[str, dict]:
    """加载密钥池：一家厂商一个 [brains.X] 段。

    `models = [...]`（可选）：该厂商段展开为**每模型一个平级池条目**——
    条目名 = 模型名（模型名自带厂商前缀），api_key/base_url/temperature/
    context_window/note/price 等其余字段继承厂商段，模型间不分级。没有
    models 的厂商段照旧单条目（名字 = 段名，model = 单值）。"""
    f: Path = get_config().brains_file
    try:
        with f.open("rb") as fp:
            raw = tomllib.load(fp)
    except FileNotFoundError:
        return {}
    except Exception:
        return {}
    out: dict[str, dict] = {}
    for name, spec in raw.get("brains", {}).items():
        if not isinstance(spec, dict):
            continue
        spec = dict(spec)
        models = spec.get("models")
        if isinstance(models, list) and models:
            for m in models:
                if not isinstance(m, str) or not m.strip():
                    continue
                entry = {k: v for k, v in spec.items() if k != "models"}
                entry["model"] = m.strip()
                out[m.strip()] = entry
        else:
            out[str(name)] = spec
    for entry in out.values():
        _normalize_context_window(entry)
    return out


def _normalize_context_window(spec: dict) -> None:
    """context_window 类型归一："190000" → 190000。字符串会让护栏推导
    静默跳过，而内核侧仍按 int 解析——管理面与内核两套规则必须同源。
    接受正整数串（含 "+190000" / " 190000 "），以及小数位全 0 / 科学计数
    表示的整数（"190000.0" / "1.9e5"）；非整数浮点串（"190000.5"）拒绝——按
    整数语义，避免静默丢精度。"""
    w = spec.get("context_window")
    if isinstance(w, str):
        s = w.strip()
        try:
            i = int(s)
            if i > 0:
                spec["context_window"] = i
        except ValueError:
            try:
                f = float(s)
                if f > 0 and f.is_integer():
                    spec["context_window"] = int(f)
            except (ValueError, OverflowError):
                pass


def pool_names() -> list[str]:
    """密钥池里的大脑名（有序）。"""
    return list(_load_pool().keys())


def pool_specs() -> dict[str, dict]:
    """密钥池全量条目（展开后，含 api_key）——仅进程内 CLI 用（check-brains），
    绝不进 HTTP 响应（对外展示走 pool_summary）。"""
    return _load_pool()


# ── 选择面分组（给人看的；与 cost_class 是两个轴）──
# cost_class = 计费/额度类（池序按它排：换腿次序＝成本次序）；
# group = **档位分组**（免费 / pro / flash / 聚合），决定创建时脑怎么分组选。
# 主人 12-11 定：免费＝本地免费（自托管）＋云免费档（flash 档免费）；
# pro＝pro 档（glm-5.4、minimax-M4、kimi-k3.1-pro 等，含按量 pro）；
# flash＝flash 档（glm-5.3-flash、minimax-m3.1-flash、火山 flash、deepseek-flash）；
# 聚合＝fad0 / c150 网关中转（它自己按成本序选腿）。
GROUPS = ("free", "pro", "flash", "agg")
_GROUP_TITLES = {"free": "免费", "pro": "pro", "flash": "flash", "agg": "聚合"}


def group_of(spec: dict) -> str:
    """池条目的选择面分组（未声明 ⇒ 空串，落"其他"列，不猜）。"""
    g = str(spec.get("group") or "").strip().lower()
    return g if g in GROUPS else ""


def group_members(group: str, pool: dict | None = None) -> list[str]:
    """某组的池条目名（按池序）——CLI --brains-group 用。"""
    pool = _load_pool() if pool is None else pool
    g = str(group or "").strip().lower()
    if g not in GROUPS:
        raise ValueError(f"脑分组只有 {', '.join(GROUPS)}（没有 {group!r}）")
    return [n for n, spec in pool.items() if group_of(spec) == g]


def pool_summary() -> list[dict]:
    """对外展示（绝不回 api_key）：名称、model、是否已配 key、选择面分组。"""
    return [
        {
            "name": name,
            "base_url": str(spec.get("base_url", "")),
            "model": str(spec.get("model", "")),
            "has_key": bool(spec.get("api_key")),
            "group": group_of(spec),
        }
        for name, spec in _load_pool().items()
    ]


def get_brain(name: str) -> dict | None:
    return _load_pool().get(name)


# ── 成本类（池条目的**管理面**元数据：内核不认这个键，只用来排池序）──
# agg  聚合网关（内部自己按成本序选；不含它自己）
# self 自托管（不花厂商钱，占我方/共享机容量）
# month 月卡/套餐（额度内，沉没）
# paid 按量/付费余额（真钱）
COST_CLASSES = ("agg", "self", "month", "paid")
_COST_RANK = {c: i for i, c in enumerate(COST_CLASSES)}
_COST_FALLBACK = "paid"   # 未声明 ⇒ 按最贵处理——不把未知当便宜
_COST_RANK_UNKNOWN = len(COST_CLASSES)   # 未声明的排在**所有已声明类之后**
                                      # （比付费还后：未知的可能就是钱）


def order_by_cost(chosen: list[str], pool: dict[str, dict] | None = None) -> list[str]:
    """按成本类排池序（稳定排序：类内保持管理员给的相对序）。

    池序 = 主脑（第一条）+ 换腿次序（其余）——换腿次序必须按成本类排，否则
    主脑一挂，内核会先烧付费腿再轮到月卡/免费腿（绕开"免费先用、其次月卡、
    最后付费"的次序）。类从池条目的 `cost_class` 字段来；**未声明 ⇒ 按最贵
    （paid）处理并大声**——没声明就是没声明，不猜（也不把未知当便宜）。

    主脑（第一条）不作自托管腿：自托管是我们的共享机（有占比闸），不作全舰
    主脑；没有别的腿时才用它。（内核池 = [default] + 其余 ⇒ default 必须是第一条。）"""
    pool = _load_pool() if pool is None else pool
    cls: dict[str, str] = {}
    rank: dict[str, int] = {}
    unknown: list[str] = []
    for b in chosen:
        spec = pool.get(b) or {}
        c = str(spec.get("cost_class") or "").strip().lower()
        if c in _COST_RANK:
            cls[b] = c
            rank[b] = _COST_RANK[c]
        else:
            cls[b] = _COST_FALLBACK
            rank[b] = _COST_RANK_UNKNOWN
            unknown.append(b)
    if unknown:
        print(f"[xusi] 池条目未声明 cost_class（{'、'.join(unknown)}）——按最贵（paid）"
              f"排后并告警；合法类：{'、'.join(COST_CLASSES)}", file=sys.stderr)
    # 同类内：**auto（托底入口）排第一**——主脑（第一条）要是那个"什么都行的"
    # 入口；同类的点名腿（fad0/glm-5.3-flash 之类）是给大脑点名用的调色板，
    # 排在它前面会把主脑变成某一条点名腿（现场验证踩过：主脑从 fad0/auto 变成了
    # fad0/glm-5.3-flash）。其余同类腿保持管理员给的相对序。
    def _k(b):
        spec = pool.get(b) or {}
        is_auto = str(spec.get("model") or "").strip().lower() == "auto"
        return (rank[b], 0 if is_auto else 1)
    ranked = sorted(chosen, key=_k)
    if len(ranked) > 1 and cls[ranked[0]] == "self":
        for i, b in enumerate(ranked):
            if cls[b] != "self":
                ranked = [b] + ranked[:i] + ranked[i+1:]
                break
    return ranked


def validate_selection(bl: list[str]) -> list[str]:
    """校验大脑选择：非空、都在密钥池里、都有 key。失败抛 ValueError（带用户可读信息）。

    返回**规范化列表**（段名已作废：池键只有 provider/model 一种写法）。
    create / patch 共用同一份断言——原先另一处手抄了一份等价检查，
    两处会各自漂移，收敛到这里。"""
    if not bl:
        raise ValueError("至少选择一家大脑")
    pool = _load_pool()
    normalized: list[str] = []
    for b in bl:
        b = str(b)
        if b in pool:
            normalized.append(b)
            continue
        # 段名一律作废：池键只有 provider/model 一种写法（2026-12-10 起）
        raise ValueError(f"密钥池中没有这个大脑：{b}")
    dups = sorted({b for b in normalized if normalized.count(b) > 1})
    if dups:
        raise ValueError(f"大脑列表有重复（渲染会产生坏 TOML）：{', '.join(dups)}")
    no_key = [b for b in normalized if not pool[b].get("api_key")]
    if no_key:
        raise ValueError(f"这些大脑没配 api_key（etc/brains.toml）：{', '.join(no_key)}")
    # 校验通过 ⇒ 按成本类排池序（主脑第一条 + 换腿次序）——单一口径，
    # create / patch 都经这里，管理员不必手排。
    return order_by_cost(normalized, pool)


def _q(s: Any) -> str:
    """TOML 基本字符串：JSON 字符串转义规则与 TOML 兼容。"""
    return json.dumps(str(s), ensure_ascii=False)


_BARE_SEGMENT_RE = re.compile(r"^[A-Za-z0-9_\-]+$")


def _section(segs: list[str]) -> str:
    """段路径 → 段头行。含点的段须**逐段**引号：裸段头里的点是分层符，
    [brains.glm-5.3] 会解析成嵌套表 brains.glm-5."3"；而整串引号
    ["brains.glm-5.3"] 会变成一个字面键（点不再分层）——正确写法是
    [brains."glm-5.3"]。调用方按逻辑段传入（脑名是一个段，其中的点
    不参与分层）。"""
    return "[" + ".".join(s if _BARE_SEGMENT_RE.match(s) else f'"{s}"'
                          for s in segs) + "]"


def render_brain_blocks(chosen: list[str]) -> list[str]:
    """每个所选大脑一个 [brains.<name>] 块（含 note 提示注释、
    api_key/base_url/model、_OPTIONAL_FIELDS 透传，块尾 "" 空行）。

    chosen 已去重保序。render_agent_config（出生配置）与 agentops 的
    改参手术共用这份渲染——两处必须同源。"""
    pool = _load_pool()
    lines: list[str] = []
    for name in chosen:
        spec = pool[name]
        lines.append(_section(["brains", name]))
        # 面向智能体的使用提示（渲染注释通道，内核解析值不受影响）：note 是
        # 该脑特有事实（如"免费（自托管）"）——粗活/难活的指引各家脑用 note
        # 自述，代码不替它说（tier 档位已随内核 v2.9.78 退役，池=配置序）。
        note = spec.get("note")
        if isinstance(note, str) and note.strip():
            for ln in note.strip().splitlines():
                lines.append(f"# {ln.strip()}")
        lines.append(f"api_key = {_q(spec.get('api_key', ''))}")
        lines.append(f"base_url = {_q(spec.get('base_url', ''))}")
        lines.append(f"model = {_q(spec.get('model', ''))}")
        for k in _OPTIONAL_FIELDS:
            if k in spec and spec[k] not in ("", None):
                v = spec[k]
                if isinstance(v, str):
                    lines.append(f"{k} = {_q(v)}")
                elif isinstance(v, bool):
                    # TOML 布尔必须小写（Python 直渲是 True/False = 非法）
                    lines.append(f"{k} = {'true' if v else 'false'}")
                else:
                    lines.append(f"{k} = {v}")
        lines.append("")
    return lines


def render_brain_section(chosen: list[str]) -> list[str]:
    """[brain] default 段 + 全部 [brains.*] 块（chosen[0] = default）。

    render_agent_config 与 agentops 改参手术共用——出生配置与手术改写
    必须逐字节同源。"""
    return ["[brain]", f"default = {_q(chosen[0])}", ""] + render_brain_blocks(chosen)


def render_agent_config(mission: str, brains: list[str], budgets: dict | None = None,
                        display_timezone: str | None = None,
                        instance_id: str = "",
                        roots: list | None = None,
                        extra_config: str = "") -> str:
    """渲染 agent 的 config.toml 全文（注册表数据 → 配置文件，单向渲染）。

    ⚠ brains 列表顺序即语义：chosen[0] 渲染为 [brain] default——主回路
    首选脑与故障转移分档的锚点。

    预算只透传管理员的显式 budgets（0 = 不限）；不做推导——会话预算的
    缺省推导（同档可用脑最小窗口 − 8k）是内核自己的事务（xuseek 现场活算、显式
    值优先、热重载即时生效），管理面不替它做决策，也不烙过期快照。
    限额段恒为 [limits] max_rounds（内核地板起 [agent] 三段已删除，
    max_seconds/max_context_tokens 收到也渲染不进配置）。

    mission / instance_id / roots（出生供给）：渲染进 config 的 [provision] 段——
    内核首启物化成世界里的文件（使命 → playbook/初心.md；id → 地址簿 my_id；
    根 → 地址簿根条目，一个根一条；已存在的文件不覆写）。管理面只写
    config.toml，**不往 workspace/ 写任何文件**（2026-12-02：此前直写初心/身份卡
    的 write_birth_three 已退役——内核 v2.9.104 起自己会做；v2.9.117 起内核也
    不再写身份卡：号只在地址簿 peers.json 这一份）。

    extra_config（可选）：管理员手写的自由 TOML（[amem] 等内核可选段
    或未来新段）原样追加到文件末尾——xusi 不必追踪内核每个新配置段。
    落盘前整体 tomllib 校验：渲染产物必须是合法 TOML（坏段直接拒绝创建）。"""
    pool = _load_pool()
    # 去重保序：重复名会渲染出两个同名段 → 坏 TOML（validate_selection 已
    # 拦常规路径，这里防直调绕过）
    chosen = list(dict.fromkeys(b for b in brains if b in pool))
    if not chosen:
        raise ValueError("密钥池中没有任何可用的大脑（etc/brains.toml）")
    cfg = get_config()
    tz = display_timezone or cfg.display_timezone
    b = dict(budgets or {})

    lines = [
        "# ═══════════════════════════════════════════════════════════════════",
        "# 本文件由墟司（xusi 管理面）在创建时渲染一次——出生配置。",
        "# 此后归你（agent）自治：调预算请直接编辑（内核每个大循环热重载，无需",
        "# 重启；改前建议自行留底）。方向/使命改 playbook/初心.md（内核热重载），",
        "# 身份号在 workspace/peers.json 的 my_id。例外：大脑段 [brain] + [brains.*]",
        "# 由管理面改参按密钥池重渲染——你在这两段里的手改会被覆盖（下次呼吸生效）。",
        "# 新大脑的 api_key 可经管理邮箱向管理员索取。",
        "# ═══════════════════════════════════════════════════════════════════",
        "",
        f'display_timezone = {_q(tz)}',
        "",
    ]
    # mission / instance_id / roots 自 2026-11-23 起不再渲染：三者是死键
    # （内核 ≥v2.9.3x 文件即一切，playbook 三件才是事实源），旧内核兼容的
    # 前提随全舰统一 v2.9.52 终结；存量由管理面 2026-11-23 一次性清偿。
    lines.extend(render_brain_section(chosen))
    # 预算段：只写管理员显式给的键（0 = 不限），不做推导；缺省不写段，
    # 由内核按自身默认（按大脑窗口自动派生）处理。
    if b:
        lines.append("# 探索回路安全网：可配置限额只剩 max_rounds（0 = 不限）；")
        lines.append("# max_context_tokens 由内核按大脑窗口自动派生，max_seconds 已移除；")
        lines.append("# 热重载即时生效）")
        lines.append("[limits]")
        for k in ("max_rounds",):
            if k in b:
                lines.append(f"{k} = {int(b[k])}")
        dropped = [k for k in ("max_seconds", "max_context_tokens") if k in b]
        if dropped:
            lines.append(f"# 这些键已由内核接管/移除，渲染时忽略：{', '.join(dropped)}")
        lines.append("")
    # 出生供给段 [provision]：使命 / id / 根凭据——内核首启物化的输入面
    # （物化后即弃读；文件已存在不覆写）。根凭据不再单独落出生记录文件
    # （根智能体.json 已退役，v2.9.105 起）。
    _prov = []
    _m = (mission or "").strip()
    if _m:
        _prov.append(f"mission = {_q(_m)}")
    _iid = (instance_id or "").strip()
    if _iid:
        _prov.append(f"id = {_q(_iid)}")
    if _prov or roots:
        lines.append("# [provision] 出生供给段（内核首启物化的输入面：使命 → playbook/初心.md、")
        lines.append("# id → 地址簿 my_id、根 → 地址簿根条目（一个根一条）；")
        lines.append("# 已存在的文件不覆写）：")
        lines.append("[provision]")
        lines.extend(_prov)
        lines.append("")
    if roots:
        for r in roots:
            addr = str(r.get("address") or "").rstrip("/")
            tok = str(r.get("token") or "")
            if not addr or not tok:
                continue
            lines.append("[[provision.roots]]")
            lines.append(f"address = {_q(addr)}")
            lines.append(f"token = {_q(tok)}")
            if r.get("name"):
                lines.append(f"name = {_q(str(r['name']))}")
            if r.get("role"):
                lines.append(f"role = {_q(str(r['role']))}")
            lines.append("")
    # 附加配置（可选）：管理员自由 TOML 原样追加（逃生舱，见模块 docstring）
    extra = (extra_config or "").strip()
    if extra:
        lines.extend(["", extra])
    text = "\n".join(lines)
    # 落盘前整体校验：出生配置必须是合法 TOML（内核 preflight 对坏 TOML 静默
    # 保持旧值——渲染侧必须挡住，否则坏附加配置会静默生效为零配置）
    try:
        tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise ValueError(f"渲染出的 config.toml 无法解析（附加配置写坏？）：{e}") from None
    return text


def write_agent_config(home: Path, mission: str, brains: list[str],
                       budgets: dict | None = None,
                       instance_id: str = "",
                       roots: list | None = None,
                       extra_config: str = "",
                       display_timezone: str | None = None) -> Path:
    """渲染并写入 <home>/config.toml（chmod 600，含 api_key）。

    只在创建时调用——出生配置，首写即终写；此后该文件归 agent 自治，
    xusi 不再读回、不再重渲染（大脑段的改参手术除外）。mission / instance_id /
    roots 渲染进 [provision]（见 render_agent_config）——这是管理面交给新 agent
    的全部出生供给，不另写 workspace/。"""
    text = render_agent_config(mission, brains, budgets,
                               display_timezone=display_timezone,
                               instance_id=instance_id,
                               roots=roots, extra_config=extra_config)
    p = home / "config.toml"
    p.write_text(text, encoding="utf-8")
    p.chmod(0o600)
    return p


def probe_brain(spec: dict, timeout: float = 60.0) -> dict:
    """连通性实测：GET /models（模型在册？）+ 最小 Responses 调用（内核同款
    wire，max_output_tokens=2048——推理模型 reasoning 吃输出预算，512 实测会被
    深思考打穿成空回：z.ai/glm-4.5-flash 16s、c150/auto 24.3s，2026-12-12）。

    请求不带 temperature（各家都接受缺省；kimi 只允许服务端默认）。
    纯标准库（urllib）——CLI-only 远端机器直跑（「先测再加」固化成命令）。
    单脑失败不抛，errors 进报告——其余脑照测。"""
    base = str(spec.get("base_url") or "")
    key = str(spec.get("api_key") or "")
    model = str(spec.get("model") or "")
    rep: dict = {"model": model, "models_listed": False, "probe_status": 0,
                 "probe_latency": 0.0, "reply": "", "errors": []}
    if not (base and key and model):
        rep["errors"].append("缺 base_url/api_key/model")
        return rep
    headers = {"Authorization": f"Bearer {key}"}
    try:
        req = urllib.request.Request(base.rstrip("/") + "/models", headers=headers)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = json.loads(r.read().decode())
        ids = [m.get("id") for m in body.get("data", []) if isinstance(m, dict)]
        # 只作参考，不算失败：部分厂商的 /models 不枚举别名（如 kimi coding
        # 端点认 kimi-k3 但列表里没有）——/responses 200 才是可用性的硬标准。
        rep["models_listed"] = model in ids
        if not rep["models_listed"]:
            shown = ", ".join(ids[:12]) + ("…" if len(ids) > 12 else "")
            rep["models_note"] = f"/models 未列出（responses 可用即算过）" + \
                (f"（在册：{shown}）" if shown else "")
    except Exception as e:
        rep["models_note"] = f"/models 失败（responses 可用即算过）：{e}"
    payload = json.dumps({
        "model": model,
        "input": "ping（连通性测试），只回 ok 两个字母",
        "max_output_tokens": 2048,
    }).encode()
    # 内核同款 wire：POST {base_url}/responses（llm.py 协议铁律「Responses，不是
    # 已弃用的 chat/completions」）——探针必须对齐内核 wire，否则探出来的是
    # 另一个协议面的答案而非腿的可用性（智谱 /api/v1 票：chat 面 403
    # model_access_denied、Responses 面 200，2026-12-12 实证）。
    req = urllib.request.Request(base.rstrip("/") + "/responses", data=payload,
                                 headers={**headers, "Content-Type": "application/json"},
                                 method="POST")
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = json.loads(r.read().decode())
        rep["probe_status"] = r.status
        rep["probe_latency"] = round(time.time() - t0, 1)
        texts = []
        for item in body.get("output") or []:
            for c in (item or {}).get("content") or []:
                if isinstance(c, dict) and c.get("type") == "output_text" and c.get("text"):
                    texts.append(str(c["text"]))
        if texts:
            rep["reply"] = " ".join(texts).strip()
        else:
            rep["errors"].append(
                "responses 响应结构异常（没有 output[].content[].output_text）")
    except urllib.error.HTTPError as e:
        rep["probe_status"] = e.code
        try:
            detail = str(json.loads(e.read().decode()))[:160]
        except Exception:
            detail = ""
        rep["errors"].append(f"responses HTTP {e.code}" + (f"：{detail}" if detail else ""))
    except Exception as e:
        rep["errors"].append(f"responses 失败：{e}")
    return rep
