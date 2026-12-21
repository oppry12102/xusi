r"""Windows 原生 docker 载体：agent 容器生命周期（compose + NAT 端口发布）。

与 dockerctl.py（Linux，host 网络）同一 Runtime 协议、同形函数；本模块在
sys.platform == "win32" 时由 agentops._rt() 对 runtime="docker" 分派。
inspect/状态归一/错误分类直接复用 dockerctl 的实现（docker inspect 语义
两平台一致）；差异集中在四处：

1. **镜像**：Linux 侧从实例 Dockerfile（Debian 基底）构建；Windows 容器
   只能跑 Windows 基底——镜像 = FROM cfg.win_base_image（python 官方
   windowsservercore）+ pip 烘 uv/psutil，Dockerfile 由本模块渲染在
   .compose/<unit>/（构建上下文只有它自己，实例源码目录不动——实例里那份
   Dockerfile 是 Debian 的，在 Windows daemon 上必然构建失败）。fleet 同
   版本共享 tag（xuseek-win:<version>），同版本第二个实例起免构建。
2. **网络**：Windows 容器无 host 网络模式——NAT 发布段（cfg.win_docker_ports，
   缺省不发布）替代。收信口语义缺口：内核按 peers.json 自条目地址决定
   绑环回/绑通配（_self_inbox_addr），环回绑定在容器里 NAT 不可达——
   「地址既是绑定提示又是对外可达地址」的双重语义在容器形态下冲突。
   零内核改动方案 = 发布段只对绑通配的大脑生效；环回收信口照常工作于
   outbox 投信（bind mount 文件语义，不经端口）。彻底解法（绑定提示与
   对外地址拆开）是上游变更请求，另案。
3. **进程控制**：容器里没有 pgrep/kill//proc——一律 docker exec python +
   psutil（镜像烘好）。exec 进程自己的 cmdline 含匹配关键字，会匹配到
   自身（2026-12-13 实测）——查找时排除 os.getpid()。
4. **停止**：compose down 对 Windows 容器是控制台事件 + 宽限期后硬杀；
   内核的干净停机通道（data/stop.request 轮询）经 bind mount 原样可用——
   stop 先落旗、等进程退出、再 down 回收（硬杀只是超预算兜底）。

HOME/USERPROFILE/XUSEEK_HOME 钉 C:\data（实例根挂载点）：Windows 侧 ~ 走
USERPROFILE，pip/uv 缓存随 bind mount 落盘。容器内写 bind mount 文件的
宿主属主是 NT VIRTUAL MACHINE 虚拟 SID（hyperv 隔离），可写性靠宿主目录
继承 ACE——实例目录必须留在继承宽松的盘（2026-12-13 试车结论）。

docker CLI 定位：PATH 里有就用；否则回部署根 var/docker-payload/docker/
（本机服务化安装的实位）。daemon 服务须以 `-G <管理面用户>` 启动，否则
命名管道拒绝非提权访问（Windows 版 docker.sock 组权限问题）。
"""
from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path

# docker CLI 解析单一事实源在 dockerctl._docker_bin（PATH 优先，回部署根
# var/docker-payload/docker/docker.exe 兜底）；本模块的直接调用与重导出的
# 协议函数（unit_state 等，内部走 dockerctl._run）都经它。
from .dockerctl import (DockerError, _NO_WINDOW, _docker_bin, _err_kind,
                        _instance_tz, _inspect, _run, _yq, cleanup,
                        compose_file_for, journal_tail, unit_brief,
                        unit_load_state, unit_state)

# 默认 PyPI 镜像（与 dockerctl.DEFAULT_UV_INDEX_URL 同一默认；显式空串 = 关闭）
DEFAULT_UV_INDEX_URL = "https://pypi.tuna.tsinghua.edu.cn/simple"

_STOP_BUDGET_S = 40        # stop.request 落旗后等内核退出的预算（超了 down 硬停兜底）
_POLL_INTERVAL_S = 2.0


def _compose_args(unit: str) -> list[str]:
    """compose 命令公共前缀（project name 显式钉 unit——与 dockerctl 同理）。"""
    return [_docker_bin(), "compose", "-f", str(compose_file_for(unit)), "-p", unit]


def _pip_index() -> str:
    from .config import get_config
    v = get_config().docker_pip_index
    return DEFAULT_UV_INDEX_URL if v is None else v


def docker_available() -> tuple[bool, str]:
    """探测 docker daemon 与 compose 插件，返回 (可用, 提示)。

    Windows 版：无 socket 可看——daemon 在线探测本身就是管道权限检查
    （管道 ACL 拒绝 = permission denied）；提示给可行动的服务修复命令。
    """
    try:
        _run([_docker_bin(), "version", "--format", "{{.Server.Version}}"],
             timeout=15)
    except FileNotFoundError:
        return False, ("docker CLI 未找到（PATH 无 docker，部署根 "
                       "var/docker-payload/ 也没有）——Windows 容器载体不可用")
    except DockerError as e:
        low = str(e).lower()
        if "permission denied" in low or "access is denied" in low:
            return False, (
                "当前用户无 docker_engine 命名管道访问权限——服务须以 "
                "-G <管理面用户> 启动：sc config docker binPath= "
                "\"<dockerd 路径> --run-service -G <用户>\" 后重启服务")
        return False, f"docker daemon 不可用：{e}"
    try:
        _run([_docker_bin(), "compose", "version"], timeout=15)
    except DockerError as e:
        return False, f"docker compose 插件不可用：{e}"
    return True, ""


# ── 镜像 ─────────────────────────────────────────────────────────────────

def _image_tag(version: str) -> str:
    """fleet 共享 tag（xuseek-win:<version>）——与 dockerctl._image_tag 同法。"""
    ver = (version or "latest").strip()
    ver = "".join(c if c.isalnum() or c in "._-" else "-" for c in ver) or "latest"
    return f"xuseek-win:{ver}"


def _roots_sst() -> Path:
    """宿主根证书库快照（certutil -generateSSTFromWU 产物）的固定落点。"""
    from .config import get_config
    return get_config().root / "var" / "docker-payload" / "roots.sst"


def _shell_zip() -> Path:
    """POSIX shell 载体（MinGit busybox 变体 zip）的固定落点。

    Windows 容器没有 /bin/sh——内核 run_shell 契约是「部署提供 POSIX shell
    （XUSEEK_SHELL），内核不猜 cmd.exe」。busybox 的 sh 形态（ash.exe）是
    POSIX 兼容 + coreutils 内建分发（sed/grep/find 不占 PATH）。来源：
    git-for-windows release 的 MinGit-*-busybox-64-bit.zip（华为云镜像直连，
    github/frippery 在墙内不通）；宿主手动投放这一个文件即可。
    """
    from .config import get_config
    return get_config().root / "var" / "docker-payload" / "mingit-busybox.zip"


# 镜像内的 shell 落点（与 Dockerfile 的 COPY 目标一致；compose 的 XUSEEK_SHELL 同源）
SHELL_IN_IMAGE = "C:\\tools\\mingit\\ucrt64\\bin\\ash.exe"


def _render_dockerfile(has_roots: bool, has_shell: bool) -> str:
    """win 载体镜像 Dockerfile：python 官方 windowsservercore 基底 + uv/psutil/tzdata。

    psutil 是本模块容器内进程控制（kill_signal/main_stopped）的依赖；
    uv 与 Linux 侧镜像对齐（大脑自装包的工具面一致）；tzdata 补 Windows 容器
    没有 IANA 时区库的缺口——内核 zoneinfo 解析 display_timezone（如
    Asia/Shanghai）必需，缺失时会话预检崩溃循环（2026-12-13 agent-383e 实测）。
    索引走构建参数——渲染期注入 cfg.docker_pip_index（缺省清华源，显式空串
    = 直连）。
    has_roots：构建上下文里有宿主根证书快照（roots.sst）时才渲染根库导入——
    镜像根库是旧快照，缺新根（api.z.ai 链）时 python 验签报「self-signed
    certificate in chain」（宿主同证书正常，同天实测根因）。python 在 Windows
    走系统证书库，库新即解。快照刷新：宿主 `certutil -generateSSTFromWU
    var/docker-payload/roots.sst` 后 `docker rmi xuseek-win:<版本>` 触发重建。
    不在构建期跑 generateSSTFromWU——docker 29 的 RUN 用 powershell 包装
    （ErrorActionPreference=Stop），certutil 下载时输出 stderr 即判死
    （exec 里 cmd 语义能过、build 里必挂，2026-12-13 实测）。
    has_shell：构建上下文里有 MinGit busybox zip 时才烘 shell（见 _shell_zip）。
    COPY 目标与 tar 解包路径一律正斜杠（buildkit 会吞反斜杠，同天实测）。"""
    idx = _pip_index()
    env_line = f"ENV PIP_INDEX_URL={_yq(idx)}\n" if idx else ""
    roots_line = (
        # 目标路径用正斜杠：buildkit 会把反斜杠当字符合并成非法 entry 名
        "COPY roots.sst C:/Windows/Temp/roots.sst\n"
        "RUN certutil -addstore -f Root C:/Windows/Temp/roots.sst\n"
    ) if has_roots else ""
    shell_line = (
        "COPY mingit-busybox.zip C:/Windows/Temp/mingit.zip\n"
        "RUN mkdir C:/tools/mingit; tar -xf C:/Windows/Temp/mingit.zip"
        " -C C:/tools/mingit\n"
    ) if has_shell else ""
    return (
        "# 由 xusi 管理面渲染（runtime=docker on Windows）——不要手改。\n"
        # FROM 不加引号：Dockerfile 的镜像引用不接受引号（tag 字符集本身安全）
        f"FROM {_base_image()}\n"
        f"ARG PIP_INDEX_URL=\"\"\n"
        f"{env_line}"
        "RUN pip install --no-cache-dir uv psutil tzdata\n"
        f"{roots_line}"
        f"{shell_line}"
    )


def _base_image() -> str:
    from .config import get_config
    return get_config().win_base_image


# ── compose 渲染 ─────────────────────────────────────────────────────────

def _render_compose(unit: str, source_dir: Path, home: Path,
                    version: str) -> str:
    """渲染 compose.yaml（Windows NAT 版，全绝对路径字面量、无 ${} 插值）。

    与 dockerctl._render_compose 的同构点：镜像 tag 随版本、渲染目录在实例根
    之外、json-file 日志轮转、restart unless-stopped、TZ 随实例 config.toml。
    差异：Windows 盘符路径、NAT 发布段替代 host 网络、无 user 钉 uid
    （容器用户与宿主用户不同域，落盘属主靠继承 ACE，见模块 docstring）。"""
    from .config import get_config
    cfg = get_config()
    home = Path(home).resolve()
    idx = _pip_index()
    index_env = ""
    if idx:
        index_env = (
            "      UV_INDEX_URL: {j}\n"
            "      PIP_INDEX_URL: {j}\n"
            "      UV_DEFAULT_INDEX: {j}\n"
        ).format(j=_yq(idx))
    ports = ""
    if (cfg.win_docker_ports or "").strip():
        ports = f"    ports:\n      - {_yq(cfg.win_docker_ports.strip())}\n"
    try:
        _rel = Path(source_dir).resolve().relative_to(home).as_posix()
    except ValueError:
        _rel = "xuseek"
    workdir = "C:\\data\\" + _rel.replace("/", "\\")
    from . import localshare
    share_vol = ""
    if localshare.mountable(home, cfg.share_dir):
        share_vol = ("      - "
                     + _yq(f"{cfg.share_dir}:{localshare.CONTAINER_MOUNT}") + "\n")
    tz = _instance_tz(home, cfg.display_timezone)
    # 环境值一律走 _yq（json 转义）：C:\\data 直写在 f-string 里会变成单反斜杠
    # ——YAML 双引号标量的 \\d 是非法转义，compose 解析直接报错（2026-12-13 冒烟实测）
    cdata = _yq("C:\\data")
    # 预先拼好卷路径：Python 3.11 的 f-string 表达式内不允许反斜杠
    win_home_vol = _yq(home + ":C:\\data")
    # shell 归部署（内核契约）：镜像烘了 busybox（ash）才渲染 XUSEEK_SHELL——
    # 缺失时内核按约定用 /bin/sh，容器里没有，run_shell 会响亮报错（不静默）
    shell_env = ""
    if _shell_zip().is_file():
        shell_env = f"      XUSEEK_SHELL: {_yq(SHELL_IN_IMAGE)}\n"
    return f"""# 由 xusi 管理面渲染（runtime=docker on Windows）——不要手改：spawn 每次都会
# 重渲染，路径/镜像 tag 恒与注册表一致。排障见 docs/container-runtime.md。
services:
  xuseek:
    build:
      context: {_yq(str(compose_file_for(unit).parent))}
      dockerfile: Dockerfile
    image: {_yq(_image_tag(version))}
    container_name: {_yq(unit)}
{ports}    volumes:
      - {win_home_vol}
{share_vol}    working_dir: {_yq(workdir)}
    entrypoint: ["python", "-m", "xuseek"]
    environment:
      TZ: {_yq(tz)}
      HOME: {cdata}
      USERPROFILE: {cdata}
      XUSEEK_HOME: {cdata}
{shell_env}{index_env}    restart: unless-stopped
    stop_grace_period: 30s
    command: ["serve"]
    logging:
      driver: json-file
      options:
        max-size: "10m"
        max-file: "3"
"""


# ── 协议函数 ─────────────────────────────────────────────────────────────

def spawn_agent(unit: str, source_dir: str, home: str, *,
                version: str = "") -> None:
    """渲染 compose + Dockerfile →（镜像缺失才）构建 → 预拉基底 → 拉起容器。

    构建在 up 之前同步完成（不挤占 startup 验收窗）；基底镜像走 daemon 的
    registry-mirrors 预拉（buildx 对 FROM 的解析不走 mirror——dockerctl
    _prepull_bases 的 Windows 版，基底显式已知，比解析 Dockerfile 更简单）。
    """
    ok, hint = docker_available()
    if not ok:
        raise DockerError(f"docker 不可用：{hint}")
    src = Path(source_dir)
    if not (src / "xuseek" / "__init__.py").is_file():
        raise DockerError(
            f"实例内核副本不含 xuseek/__init__.py（{src}——实例目录被改动？）："
            f"请从版本仓库重新解压或重建实例")
    state = unit_state(unit)
    if state in ("active", "activating"):
        raise DockerError(f"容器 {unit} 已在运行（{state}）")
    if state != "not-found":
        try:
            subprocess.run(_compose_args(unit) + ["rm", "-f"],
                           capture_output=True, encoding="utf-8", errors="replace", timeout=30,
                           check=False, creationflags=_NO_WINDOW)
        except subprocess.TimeoutExpired:
            pass

    # 渲染（原子：tmp + os.replace，与 dockerctl 同手法）——compose 与 Dockerfile
    # 同目录，构建上下文就是渲染目录本身
    cf = compose_file_for(unit)
    cf.parent.mkdir(parents=True, exist_ok=True)
    tmp = cf.with_suffix(".yaml.tmp")
    tmp.write_text(_render_compose(unit, src, Path(home), version),
                   encoding="utf-8")
    tmp.chmod(0o600)
    os.replace(tmp, cf)
    df = cf.parent / "Dockerfile"
    # 构建上下文备料：根证书快照 + POSIX shell zip（宿主 var/docker-payload/
    # 固定落点；缺 = 不烘，行为退化见 _render_dockerfile/_render_compose 注释）
    roots_src = _roots_sst()
    has_roots = roots_src.is_file()
    if has_roots:
        shutil.copy2(roots_src, cf.parent / "roots.sst")
    shell_src = _shell_zip()
    has_shell = shell_src.is_file()
    if has_shell:
        shutil.copy2(shell_src, cf.parent / "mingit-busybox.zip")
    dtmp = df.with_suffix(".Dockerfile.tmp")
    dtmp.write_text(_render_dockerfile(has_roots, has_shell), encoding="utf-8")
    dtmp.chmod(0o600)
    os.replace(dtmp, df)

    # 基底预拉：buildx 解析 FROM 不走 daemon.json 的 registry-mirrors（Linux 侧
    # tx-bj-3 同根坑）——pull 走 mirror 把基底预热进本地，build 全本地。失败
    # 静默：只是预热，compose build 仍会给真实报错。
    base = _base_image()
    try:
        subprocess.run([_docker_bin(), "pull", base], capture_output=True,
                       encoding="utf-8", errors="replace", timeout=900, check=False,
                       creationflags=_NO_WINDOW)
    except (subprocess.TimeoutExpired, OSError):
        pass

    tag = _image_tag(version)
    has_image = subprocess.run([_docker_bin(), "image", "inspect", tag],
                               capture_output=True,
                               encoding="utf-8", errors="replace",
                               timeout=30,
                               creationflags=_NO_WINDOW).returncode == 0
    if not has_image:
        try:
            subprocess.run(_compose_args(unit) + ["build"], capture_output=True,
                           encoding="utf-8", errors="replace", timeout=1800, check=True,
                           creationflags=_NO_WINDOW)
        except subprocess.TimeoutExpired as e:
            raise DockerError(f"镜像构建超时（30 分钟）：{tag}") from e
        except subprocess.CalledProcessError as e:
            out = ((e.stdout or "") + (e.stderr or "")).strip().splitlines()
            raise DockerError(
                f"镜像构建失败：{tag}（输出尾部：\n" + "\n".join(out[-30:]))
    _run(_compose_args(unit) + ["up", "-d"], timeout=180)


def _daemon_pid(unit: str) -> int | None:
    """容器内 xuseek daemon 进程的容器 PID（exec python + psutil 查 cmdline）。

    匹配 '-m xuseek' + 'serve'；**排除 exec 自身**——exec 的 python 的
    cmdline 含 -c 源码文本，关键字必中自身（2026-12-13 试车教训）。
    容器未运行/daemon 未起/容器内 psutil 缺失 → None（吞一切异常）。"""
    script = (
        "import os,sys,psutil;me=os.getpid();"
        "print(next((str(p.info['pid']) for p in psutil.process_iter(['pid','cmdline'])"
        " if p.info['pid']!=me and '-m xuseek' in ' '.join(str(c) for c in (p.info['cmdline'] or []))"
        " and 'serve' in ' '.join(str(c) for c in (p.info['cmdline'] or []))),\"\"))"
    )
    try:
        r = subprocess.run(
            [_docker_bin(), "exec", unit, "python", "-c", script],
            capture_output=True, encoding="utf-8", errors="replace", timeout=60,
            creationflags=_NO_WINDOW)
    except (subprocess.TimeoutExpired, OSError):
        return None
    out = (r.stdout or "").strip()
    return int(out) if out.isdigit() else None


def _exec_ps_action(unit: str, pid: int, action: str) -> str:
    """容器内对指定 pid 执行 psutil 动作，返回状态文本。action ∈
    suspend/resume/terminate/status。"""
    script = (
        "import sys,psutil;p=psutil.Process(int(sys.argv[1]));a=sys.argv[2];"
        "getattr(p,a)() if a!='status' else None;print(p.status())"
    )
    r = subprocess.run(
        [_docker_bin(), "exec", unit, "python", "-c", script, str(pid), action],
        capture_output=True, encoding="utf-8", errors="replace", timeout=60,
        creationflags=_NO_WINDOW)
    if r.returncode != 0:
        raise DockerError((r.stderr or r.stdout or "").strip().splitlines()[-1]
                          if (r.stderr or r.stdout or "").strip()
                          else f"exec 失败 exit {r.returncode}")
    return (r.stdout or "").strip()


def main_stopped(unit: str) -> bool:
    """daemon 主进程是否处于冻结态（psutil STATUS_STOPPED）。

    与 systemdctl/dockerctl.main_stopped 同一判据（只读）；容器状态仍 running。
    """
    pid = _daemon_pid(unit)
    if not pid:
        return False
    try:
        return _exec_ps_action(unit, pid, "status") == "stopped"
    except DockerError:
        return False


def kill_signal(unit: str, sig: str) -> None:
    """SIGSTOP → psutil suspend（冻结 daemon 主进程）；SIGCONT → resume。

    只冻 daemon，不碰大脑自起的服务（与 systemd/docker(Linux) 语义一致）。
    Windows 容器无 kill(1)——一律 exec python + psutil。
    """
    pid = _daemon_pid(unit)
    if not pid:
        raise DockerError(f"找不到 agent daemon 进程（容器 {unit} 未运行或 daemon 未起）")
    action = {"SIGSTOP": "suspend", "SIGCONT": "resume"}.get(sig)
    if not action:
        raise DockerError(f"不支持的信号：{sig}（Windows 容器载体只做 SIGSTOP/SIGCONT）")
    _exec_ps_action(unit, pid, action)


def reset_failed(unit: str) -> None:
    """noop：容器没有 failed 阻塞态（与 dockerctl 同语义的协议对称占位）。"""
    return None


# ── 停止/重启：stop.request 干净停机通道 ────────────────────────────────

def _home_for(unit: str) -> Path:
    """unit → 实例根（stop.request 落旗位置）。unit_name 是纯格式
    （xusi-a-<id>），反解确定；compose 渲染目录不走这条路（dockerctl 老
    注释反的就是那种反解当布局依据的 hack——这里只是旗位置，实例根的
    唯一事实源是 cfg.instance_home）。"""
    from .config import get_config
    return get_config().instance_home(unit.removeprefix("xusi-a-"))


def _request_clean_stop(unit: str) -> None:
    """落内核停机旗（data/stop.request）并等 daemon 退出——内核的干净停机
    通道经 bind mount 原样可用（winctl 同一旗）。容器未运行时跳过等待。"""
    if unit_state(unit) != "active":
        return
    flag = _home_for(unit) / "data" / "stop.request"
    try:
        flag.parent.mkdir(parents=True, exist_ok=True)
        flag.write_text("", encoding="utf-8")
    except OSError:
        pass                      # 旗落不了就只能靠 down 的宽限期硬停兜底
    deadline = time.monotonic() + _STOP_BUDGET_S
    while time.monotonic() < deadline:
        if unit_state(unit) != "active":
            return
        time.sleep(_POLL_INTERVAL_S)


def stop(unit: str) -> None:
    """干净停 + 回收：先落 stop.request 等内核退，再 compose down。

    down 尊重 stop_grace_period 30s（硬停兜底）；容器不存在视为成功。
    """
    if unit_load_state(unit) == "not-found":
        return
    _request_clean_stop(unit)
    try:
        _run(_compose_args(unit) + ["down"], timeout=120)
    except DockerError as e:
        if unit_load_state(unit) == "not-found":
            return
        raise


def restart(unit: str) -> None:
    """干净重启：落旗等退 → compose up -d（容器还在，up 会重新启动它）。"""
    _request_clean_stop(unit)
    _run(_compose_args(unit) + ["up", "-d"], timeout=180)

# cleanup 重导出自 dockerctl（删渲染目录的同一件事，无需两份实现）
