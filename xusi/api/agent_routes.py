"""Agent 路由：CRUD + 生命周期（start/stop/pause/resume/restart）+ 投信/收信 + 日志。

按生命周期分：
- CRUD：list / create / get / patch / delete
- 生命周期：5 个 POST /api/agents/{id}/{action}
- 邮箱（唯一的写通道）：POST mail 投信 / GET mailbox 收信
- 日志：GET logs（journalctl，进程宿主职责）
- 观察（只读）：GET events / status（窄通道，详情页用）；会话：GET sessions（磁盘）；
  Boot 自述：GET boot（workspace/BOOT.md，磁盘）；观测台直连：GET ui-url

单 xusi：所有 agent 都在本机 registry。管理动作（PATCH / DELETE）走
`require_admin_agent`；属地读写（5 lifecycle / mail / 观察 / fs）走
`require_agent`——专属 token 也能用，但只能碰绑定的那一个。
"""
import asyncio

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse

from .. import agentops
from .auth import require_agent, require_admin, require_admin_agent, require_auth
from .models import CreateAgentReq, MailReq, PatchAgentReq

router = APIRouter()


# ── CRUD ─────────────────────────────────────────────────────────────

@router.get("/api/agents")
async def api_agents_list(rec: dict = Depends(require_auth)) -> list[dict]:
    """agent 一览（本机 registry）。admin 列全量；专属 token 只回绑定的
    那一个，且 roots 里的根 token 打码（过滤在路由层做——agentops 保持
    角色无关，权限判断不渗进业务层）。"""
    if rec.get("role") == "agent":
        return await asyncio.to_thread(
            agentops.list_status, only_id=rec["agent_id"], mask_roots=True)
    return await asyncio.to_thread(agentops.list_status)


@router.post("/api/agents", status_code=201)
def api_agents_create(req: CreateAgentReq, _rec: dict = Depends(require_admin)) -> dict:
    return agentops.create_agent(
        req.name, req.mission, req.brains, expose=req.expose, port=req.port,
        budgets=req.budgets, note=req.note, source_version=req.source_version,
        # roots 不给（None）= 缺省根（引路星）；显式 [] = 不接根
        roots=([r.model_dump() for r in req.roots] if req.roots is not None else None),
        extra_config=req.extra_config, runtime=req.runtime or "",
        timezone=req.timezone, console=req.console)


@router.get("/api/agents/{agent_id}")
async def api_agent_get(pair: tuple = Depends(require_agent)) -> JSONResponse:
    agent, rec = pair
    # 专属 token 查详情：roots 里的根 token 打码（admin 不受影响）
    return JSONResponse(await asyncio.to_thread(
        agentops.status, agent["id"], mask_roots=(rec.get("role") == "agent")))


@router.patch("/api/agents/{agent_id}")
async def api_agent_patch(req: PatchAgentReq, apply_restart: bool = False,
                          pair: tuple = Depends(require_admin_agent)) -> JSONResponse:
    """改 agent 字段（簿记 + 进程层）。apply_restart=1 对 expose / console（观察台
    开关）立即重启生效（port 创建后固定，PATCH 它返回 400）。"""
    changes = {k: v for k, v in req.model_dump().items() if v is not None}
    if not changes:
        raise HTTPException(400, "请求体里没有任何要修改的字段")
    agent, _rec = pair
    # patch 含 systemd/docker 子进程；apply_restart 时还有分钟级验收
    # （wait_health rt 感知窗，docker 档 360s）——线程池跑，别冻事件循环
    return JSONResponse(await asyncio.to_thread(
        agentops.patch_agent, agent["id"], changes, apply_restart=apply_restart))


@router.delete("/api/agents/{agent_id}")
async def api_agent_delete(pair: tuple = Depends(require_admin_agent)) -> JSONResponse:
    agent, _rec = pair
    # delete 要停单元 + 把整个 home 挪进 .trash（GB 级目录可达分钟）——
    # 线程池跑，别冻事件循环
    return JSONResponse(await asyncio.to_thread(agentops.delete, agent["id"]))


# ── 生命周期（5 个 POST）────────────────────────────────────────────

_LIFECYCLE_ACTIONS = ("start", "stop", "pause", "resume", "restart")


def _lifecycle(agent_id: str, action: str) -> dict:
    fn = {"start": agentops.start, "stop": agentops.stop, "pause": agentops.pause,
          "resume": agentops.resume, "restart": agentops.restart}[action]
    return fn(agent_id)


def _make_lifecycle_handler(action: str):
    async def _h(pair: tuple = Depends(require_agent)) -> JSONResponse:
        agent, _rec = pair
        # 生命周期 = 载体子进程 + 最长分钟级的验收（wait_health rt 感知窗，
        # docker 档 360s）——必须丢线程池；在事件循环上同步等会冻住整个管理面
        return JSONResponse(await asyncio.to_thread(
            _lifecycle, agent["id"], action))
    _h.__name__ = f"api_agent_{action}"
    return _h


for _action in _LIFECYCLE_ACTIONS:
    router.post(f"/api/agents/{{agent_id}}/{_action}")(
        _make_lifecycle_handler(_action))


# ── 邮箱（唯一的写通道）与日志 ────────────────────────────────────

@router.post("/api/agents/{agent_id}/mail")
async def api_agent_mail(req: MailReq, pair: tuple = Depends(require_agent)) -> JSONResponse:
    """投信：admin 向事实账追加 mail 行（唯一的 agent 通信通道）。"""
    agent, _rec = pair
    return JSONResponse(agentops.mail(agent["id"], req.text))


@router.get("/api/agents/{agent_id}/mailbox")
async def api_agent_mailbox(limit: int = 50, box: str = "outbox",
                            pair: tuple = Depends(require_agent)) -> JSONResponse:
    """读事实账尾部：box=outbox 来信（agent→admin，send_mail）；box=inbox
    投信历史（admin→agent，mail 行）。只读展示。"""
    agent, _rec = pair
    # 账本只增不删——读查询走线程池，别冻事件循环
    return JSONResponse(await asyncio.to_thread(
        agentops.mailbox, agent["id"], limit, box=box))


@router.get("/api/agents/{agent_id}/logs")
async def api_agent_logs(limit: int = 200, pair: tuple = Depends(require_agent)) -> JSONResponse:
    """日志：journalctl 该 agent 单元最近 N 行（进程宿主职责，非 agent 接口）。"""
    agent, _rec = pair
    return JSONResponse(await asyncio.to_thread(
        agentops.logs, agent["id"], limit))


# ── 观察（只读 HTTP 窄通道）与会话（磁盘）───────────────────────────

@router.get("/api/agents/{agent_id}/events")
async def api_agent_events(limit: int = 80, pair: tuple = Depends(require_agent)) -> JSONResponse:
    """事件流：只读转发内核 /v1/events（内存环形缓冲，进程重启即清零）。
    token 缺失时 xusi 自动签发一枚写进 data/webui_tokens.json。"""
    agent, _rec = pair
    return JSONResponse({"id": agent["id"], "events": await asyncio.to_thread(
        agentops.observe, agent["id"], "events", limit)})


@router.get("/api/agents/{agent_id}/status")
async def api_agent_status(pair: tuple = Depends(require_agent)) -> JSONResponse:
    """内核自报 status（daemon 状态/下次呼吸/工具统计）：只读转发 /v1/status。"""
    agent, _rec = pair
    return JSONResponse(await asyncio.to_thread(
        agentops.observe, agent["id"], "status"))


@router.get("/api/agents/{agent_id}/sessions")
async def api_agent_sessions(limit: int = 30, pair: tuple = Depends(require_agent)) -> JSONResponse:
    """会话索引：读事实账 session_end 行尾部（最新在前）。不走 HTTP——索引本就是
    磁盘事实，agent 停机也能看历史呼吸。"""
    agent, _rec = pair
    # 账本查询走线程池，别冻事件循环
    return JSONResponse(await asyncio.to_thread(
        agentops.sessions, agent["id"], limit))


@router.get("/api/agents/{agent_id}/sessions/{session_id}")
async def api_agent_session_detail(session_id: str, pair: tuple = Depends(require_agent)) -> JSONResponse:
    """单口呼吸完整总结：读 data/sessions/<id>.json 存档的 result 段（session_end
    索引已瘦身——final_summary/tokens/成本/时长全归存档）。磁盘事实，停机也能看。"""
    agent, _rec = pair
    return JSONResponse(await asyncio.to_thread(
        agentops.session_detail, agent["id"], session_id))


@router.get("/api/agents/{agent_id}/boot")
async def api_agent_boot(pair: tuple = Depends(require_agent)) -> JSONResponse:
    """Boot 自述：读磁盘 workspace/BOOT.md 全文（内核 /v1/status 只回
    {exists, chars}，全文走这里；agent 停机也能看）。缺失（首口呼吸前）
    → exists=false；超 64k 截断打 truncated。"""
    agent, _rec = pair
    return JSONResponse(await asyncio.to_thread(agentops.boot, agent["id"]))


@router.get("/api/agents/{agent_id}/ui-url")
async def api_agent_ui_url(pair: tuple = Depends(require_agent)) -> JSONResponse:
    """观测台直连入口（浏览器直连 agent 端口，不走管理面反代）：
    返回 {port, token, expose, active, enabled}——token 缺失自动签发进
    data/webui_tokens.json；host 由前端按浏览器视角拼。观察台关着（新 agent
    缺省）→ enabled=false、token 空：没有入口，前端置灰并提示可改参打开。"""
    agent, _rec = pair
    return JSONResponse(await asyncio.to_thread(agentops.ui_url, agent["id"]))
