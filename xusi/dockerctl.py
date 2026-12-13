"""Docker 运行时操控：agent 容器生命周期（compose + host 网络）。

函数形状与 systemdctl.py 对齐（Runtime 协议）：
spawn_agent / unit_state / unit_brief / unit_load_state / stop / restart /
main_stopped / kill_signal / reset_failed / journal_tail。

容器名 = systemd 单元名（xusi-a-<id>，复用 cfg.unit_name）；compose.yaml 由
管理面渲染在 instances/.compose/<unit>/compose.yaml —— 实例根（/data 挂载）
之外的兄弟目录，容器内大脑看不到也改不到；spawn 每次重渲染，路径/端口/
镜像 tag 恒与注册表一致。镜像与实例内容解耦（跑的是实例目录自己的
xuseek/ 源码）；镜像入口 = tini + `python3 -m xuseek`，部署渲染
working_dir=源码根、XUSEEK_HOME=/data；serve 首启物化世界。
fleet 同版本共享一个 tag（xuseek:<version>），同版本第二个实例起免构建。
容器是可弃的一次性运行时，实例状态全在 bind mount（见内核 DOCKER.md 与
docs/agent-lifecycle.md）。

信号路径（main_stopped/kill_signal）走 docker exec 在容器内完成——管理面是
普通用户（systemd --user），对宿主 root 的容器进程发不了信号；docker exec
以容器内 root 身份行动，与 systemd 模式同样只作用于 daemon 主进程
（不用 docker pause——那会连大脑自起的服务一起冻，语义不一致）。

daemon 主进程定位：容器入口 exec `python3 -m xuseek …` 启动 daemon，
容器内 pgrep -f 匹配该 cmdline（镜像自带 procps）。误匹配概率极低，最坏
后果只是冻错进程，与 systemd 侧「杀错 PID」同类风险。

manager_running 不在此协议内：xusi 管理面自身恒为 systemd 用户服务。
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tomllib
from pathlib import Path

# 默认 PyPI 镜像（与 systemdctl.DEFAULT_UV_INDEX_URL 同一默认，cfg.docker_pip_index
# 未配置时用它；显式空串 = 关闭镜像）。本机直连 pypi.org 不可达的历史教训。
DEFAULT_UV_INDEX_URL = "https://pypi.tuna.tsinghua.edu.cn/simple"


class DockerError(RuntimeError):
    pass


def _docker_bin() -> str:
    """docker CLI 可执行文件：PATH 优先，回部署根固定落点兜底。

    Windows 原生机（服务化安装、无 Docker Desktop）docker 不在 PATH——
    所有子进程调用经这里解析，找不到时 FileNotFoundError 语义不变
    （docker_available 的「docker 未安装」提示照常成立）。"""
    import shutil
    w = shutil.which("docker")
    if w:
        return w
    try:
        from .config import get_config
        p = get_config().root / "var" / "docker-payload" / "docker" / "docker.exe"
        if p.is_file():
            return str(p)
    except Exception:
        pass
    return "docker"


# CREATE_NO_WINDOW：管理面在 Windows 上是 pythonw（无窗口），shell 出去的
# 控制台程序（docker/git）会各自分配新控制台 = 每次操作闪一个黑窗。本机
# 载体链所有子进程统一带上；POSIX 无此常量（getattr 兜 0，传 0 无副作用）。
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _run(cmd: list[str], timeout: float = 30) -> str:
    if cmd and cmd[0] == "docker":
        cmd = [_docker_bin()] + cmd[1:]
    try:
        r = subprocess.run(cmd, capture_output=True,
                           encoding="utf-8", errors="replace",
                           timeout=timeout, creationflags=_NO_WINDOW)
    except subprocess.TimeoutExpired as e:
        raise DockerError(f"命令超时：{' '.join(cmd[:3])} …（{e.timeout}s）") from e
    if r.returncode != 0:
        err = (r.stderr or r.stdout or "").strip().splitlines()
        raise DockerError(err[-1] if err else f"exit {r.returncode}: {' '.join(cmd[:4])}")
    return r.stdout


def docker_available() -> tuple[bool, str]:
    """探测 docker daemon 与 compose 插件，返回 (可用, 提示)。

    三层探测：socket 可读性预判 → daemon 在线 → compose 插件可调。
    权限不足（当前用户不在 docker 组）与 daemon 挂掉都要识别为不可用——
    spawn 前置与 doctor 共用；提示必须可行动（usermod -aG docker）。
    socket 预判先行：管理面是 systemd --user 普通用户场景，无写权限时
    docker CLI 也会说 permission denied，先做本地检查少走一条子进程；
    CLI 报错的字符串匹配只作兜底（i18n/新版本措辞变化不可依赖）。
    """
    # ① socket 可读性预判
    sock = Path("/var/run/docker.sock")
    if sock.exists() and not os.access(sock, os.R_OK | os.W_OK):
        return False, (
            f"当前用户无 docker.sock 访问权限（{sock} 不可读写）——"
            f"sudo usermod -aG docker $USER 后重新登录"
        )
    # ② daemon 在线
    try:
        _run(["docker", "version", "--format", "{{.Server.Version}}"], timeout=15)
    except FileNotFoundError:
        # docker 本体未安装——subprocess.run 找不到可执行文件时抛
        # FileNotFoundError，此前未兜底会一路炸穿 doctor（POSIX 上无 docker
        # 属正常形态：该机只用 systemd 载体即可，bare 已退役）
        return False, "docker 未安装（本机无 docker 环境——POSIX 用 systemd 载体即可）"
    except DockerError as e:
        msg = str(e)
        low = msg.lower()
        if "permission denied" in low or ("dial unix" in low and "permission" in low):
            return False, (
                f"当前用户无 docker.sock 访问权限——sudo usermod -aG docker $USER 后重新登录"
                f"（原始：{msg}）"
            )
        return False, f"docker daemon 不可用：{msg}"
    # ③ compose 插件
    try:
        _run(["docker", "compose", "version"], timeout=15)
    except DockerError as e:
        return False, f"docker compose 插件不可用：{e}"
    return True, ""


# ── compose 渲染 ─────────────────────────────────────────────────────────

def compose_file_for(unit: str) -> Path:
    """渲染目录按 unit 命名（不按 agent id——避免从 unit 反解 id 的 hack）。"""
    from .config import get_config
    return get_config().compose_dir / unit / "compose.yaml"


def _compose_args(unit: str) -> list[str]:
    """compose 命令公共前缀。project name 显式钉为 unit——不依赖 compose
    对 compose.yaml 所在目录名的推导（渲染目录名 = unit，推导结果其实一致，
    显式钉死是为了杜绝改名/移动目录引起的静默行为变化）。"""
    return ["docker", "compose", "-f", str(compose_file_for(unit)), "-p", unit]


def _prepull_bases(src: Path) -> None:
    """解析实例 Dockerfile 的 FROM 行并逐一 docker pull（镜像站预热元数据）。

    根因（tx-bj-3 实案）：buildx bake 冷路径要解析基础镜像的 manifest/
    attestation，该解析不走 daemon.json 的 registry-mirrors——直连
    registry-1.docker.io 在墙内静默挂死、bake 无超时 ⇒ 构建永久卡死且零
    docker 事件（杀客户端还会楔死 dockerd 内置 buildkit 控制器，后续构建
    排队不启动，重启 dockerd 才解）。docker pull 走镜像站，预热后 bake 冷
    路径全本地。失败静默——只是预热，compose build 仍会给真实报错。"""
    df = src / "Dockerfile"
    if not df.is_file():
        return
    text = df.read_text(encoding="utf-8", errors="replace")
    bases: list[str] = []
    for ln in text.splitlines():
        s = ln.strip()
        if not s.upper().startswith("FROM"):
            continue
        parts = s.split(None, 1)[1].split("#", 1)[0].strip()
        img = re.split(r"\s+AS\s+", parts, flags=re.IGNORECASE)[0].strip()
        if img and img.lower() != "scratch":
            bases.append(img)
    # COPY --from=<镜像> 的构建阶段同样要在 build 前预热（v2.10 Dockerfile 的
    # ghcr.io/astral-sh/uv：buildx 直连 ghcr 在墙内会静默挂死）。
    for m in re.finditer(r"COPY\s+--from=([^\s]+)", text):
        img = m.group(1)
        if "/" in img or ":" in img:
            bases.append(img)
    for img in dict.fromkeys(bases):
        try:
            subprocess.run(["docker", "pull", img], capture_output=True,
                           encoding="utf-8", errors="replace", timeout=180, check=False,
                           creationflags=_NO_WINDOW)
        except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
            pass


def _image_tag(version: str) -> str:
    """fleet 共享 tag（xuseek:<version>）：镜像只是运行环境（python/uv/系统
    工具 + 兜底源码副本），与实例内容解耦——同版本 N 个实例只构建一次，
    第二个起 spawn 的 image inspect 判存直接放行。构建上下文是某个实例的
    内核副本，但副本间同源（同一版本 zip 解出），差异无实质影响。"""
    ver = (version or "latest").strip()
    # tag 合法字符集 [A-Za-z0-9._-]；非法字符替换为 -（版本号经 versions._VER_RE
    # 校验过，这里只是兜底）
    ver = "".join(c if c.isalnum() or c in "._-" else "-" for c in ver) or "latest"
    return f"xuseek:{ver}"


def _strip_uv_copy(df: Path) -> None:
    """构建兜底（XUSI_DOCKER_NO_UV=1）：去掉 Dockerfile 的 ghcr uv 拷贝段。

    墙内 ghcr.io 可能不可达（buildx 的 COPY --from=镜像 解析直连 ghcr、不走
    daemon 的 registry-mirrors，会静默挂死）；内核零第三方依赖、不用 uv——
    需要 uv 时容器内 `pip install --user uv` 即可。"""
    if not df.is_file():
        return
    text = df.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines(keepends=True)
    kept = [ln for ln in lines
            if not re.match(r"\s*COPY\s+--from=ghcr\.io/astral-sh/uv", ln)]
    if len(kept) != len(lines):
        df.write_text("".join(kept), encoding="utf-8")


def _strip_console_install(df: Path) -> None:
    """构建兜底（XUSI_DOCKER_NO_CONSOLE=1）：去掉 Dockerfile 的观察台依赖段。

    观察台是部署侧可选件（deploy/console，内核身体不用）；小镜像/镜像源缺
    py3.13 wheel 时可跳过。xusi 观察读盘，不需要该服务。"""
    if not df.is_file():
        return
    lines = df.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)
    kept: list[str] = []
    skipping = False
    for ln in lines:
        if re.match(r"\s*RUN\s+if\s+\[\s*-n\s+\"\$PIP_INDEX\"\s+\]", ln):
            skipping = True
            continue
        if skipping:
            if "deploy/console/requirements.txt" in ln:
                skipping = False
            continue
        kept.append(ln)
    if len(kept) != len(lines):
        df.write_text("".join(kept), encoding="utf-8")


def _render_compose(unit: str, source_dir: Path, home: Path,
                    version: str) -> str:
    """渲染 compose.yaml（全绝对路径字面量、无 ${} 插值——文件自足可审计）。

    与内核 compose.example.yaml 的差异：build context 指实例私有副本
    xuseek、镜像 tag 含版本、logging 补 json-file 轮转（docker 默认无上限，
    长跑 agent 会写穿磁盘）、**user 钉为管理面用户**（cfg.docker_user）——
    内核模板默认 root，但 root 写进 /data 的文件宿主属主是 root，管理面
    （普通用户）就写不了 facts.db（投信与观察
    token 签发会 PermissionError）。钉成管理面用户后容器内大脑的能力与
    systemd 模式完全对齐（同 uid），落盘文件属主一致，管理面读写照常。
    低端口直听（80/443）不靠 cap_add——Linux 语义上 --cap-add 只扩大
    bounding set，非 root 进程 CapEff 仍为 0（实测无效，已回退）。特权
    端口在宿主侧直接取消：sysctl ip_unprivileged_port_start=0（install
    ⑤ 缺省铺好 + sysctl.d 持久化，host 网络下全队生效）。
    **HOME=/data**：HOME 钉 /data 让大脑工具的缓存落 bind mount（/data/.cache），
    裸 user 起容器时镜像 /etc/passwd 无此 uid → Docker 落 HOME=/ 的坑不再回来。
    运行时由镜像提供（内核不建 venv、不装包、不发现环境）。容器入口归部署：
    镜像 ENTRYPOINT = tini + `python3 -m xuseek`；本函数显式渲染 working_dir
    = 实例内源码路径（cwd=源码根）与 XUSEEK_HOME=/data（实例根）。启动前由
    spawn_agent 直接 up serve；首启物化在身体锁内完成（v2.10.20）。
    healthcheck start_period 300s 给镜像/首次启动留余量。"""
    from .config import get_config
    cfg = get_config()
    pip_index = cfg.docker_pip_index
    if pip_index is None:
        pip_index = DEFAULT_UV_INDEX_URL
    index_env = ""
    pip_arg = ""
    if pip_index:
        index_env = (
            "      UV_INDEX_URL: {j}\n"
            "      PIP_INDEX_URL: {j}\n"
            "      UV_DEFAULT_INDEX: {j}\n"
        ).format(j=_yq(pip_index))
        pip_arg = f"        PIP_INDEX: {_yq(pip_index)}\n"
    # 进程死由 compose restart 拉起；容器内没有 sd_notify 消费者，内核不再
    # 自建停滞看门狗。收信口由 serve 进程内起（读 peers.json 自条目 address）。
    # 内核 v2.10.12 起观察台已移出内核（deploy/console 部署侧可选件）——身体恒为
    # 纯守护，不绑观察台端口。就绪由 agentops._wait_ready 读内核落盘事实
    # （serve_ready）判定，故不配 healthcheck；进程死由 restart 拉起。
    command = '["serve"]'
    healthcheck = ""
    # 源码根（容器内路径）= 实例根挂载点 /data + source_dir 相对实例根的路径。
    # cwd 必须在这里，`python3 -m xuseek` 才 import 得到实例自己的内核副本。
    try:
        _rel = Path(source_dir).resolve().relative_to(Path(home).resolve()).as_posix()
    except ValueError:
        _rel = "xuseek"
    workdir = f"/data/{_rel}"
    # 本地共享（localshare.py）：同机同用户的容器智能体共用一个目录，容器里
    # 挂在 /data/share——与世界根并排、在它外面（内核工具对绝对路径无沙箱，
    # 零内核改动）。共享目录不在、或实例侧挂载点处已有实例自己的内容 →
    # 这一行不渲染（不挂）。
    from . import localshare
    share_vol = ""
    if localshare.mountable(home, cfg.share_dir):
        share_vol = f"      - {_yq(f'{cfg.share_dir}:{localshare.CONTAINER_MOUNT}')}\n"
    # 容器 TZ：读实例 config.toml 的 display_timezone——文件即真相（出生渲染
    # 恒有；patch 时区手术改的也是它，agent 自治手改同样同步），缺失/坏文件
    # 回管理面默认。compose 每次 spawn 都重渲染，所以 patch 后重启即跟上。
    tz = _instance_tz(home, cfg.display_timezone)
    return f"""# 由 xusi 管理面渲染（runtime=docker）——不要手改：spawn 每次都会重渲染，
# 路径/端口/镜像 tag 恒与注册表一致。镜像 fleet 共享（xuseek:<version>）：
# 升级 source_version 只换内核副本，镜像不动。排障见 docs/container-runtime.md。
services:
  xuseek:
    build:
      context: {_yq(str(source_dir))}
      args:
        XUSEEK_EXTRAS: {_yq(_apt_mirror_arg(cfg.docker_apt_mirror))}
        APT_MIRROR: {_yq(_apt_mirror_arg(cfg.docker_apt_mirror))}
{pip_arg}    image: {_yq(_image_tag(version))}
    container_name: {_yq(unit)}
    network_mode: host
    user: {_yq(cfg.docker_user)}
    volumes:
      - {_yq(f"{home}:/data")}
{share_vol}    working_dir: {_yq(workdir)}
    environment:
      TZ: {_yq(tz)}
      HOME: "/data"
      XUSEEK_HOME: "/data"
{index_env}    restart: unless-stopped
    stop_grace_period: 30s
    command: {command}
{healthcheck}    logging:
      driver: json-file
      options:
        max-size: "10m"
        max-file: "3"
"""


def _yq(s: str) -> str:
    """JSON 双引号字符串——JSON 是 YAML 子集，标量一律走它防注入/转义问题。"""
    import json
    return json.dumps(s, ensure_ascii=False)


def _apt_mirror_arg(value: str) -> str:
    """APT_MIRROR 构建参数：内核 Dockerfile 的 sed 以整段
    「s|http://deb.debian.org|$APT_MIRROR|g」替换 deb822 sources 的 URI——
    镜像值必须自带 scheme 才能产出合法 URI（无 scheme = Malformed entry，
    2026-12-08 tx-83-215 首装实测）。这里统一补 https://，配置值兼容旧写法。"""
    v = (value or "").strip()
    if v and "://" not in v:
        v = "https://" + v
    return v


def _instance_tz(home: Path, default: str) -> str:
    """容器 TZ：读实例 config.toml 的 display_timezone——文件即真相（出生渲染
    恒有；patch 时区手术改的也是它，agent 自治手改同样同步），缺失/坏文件
    回管理面默认。compose 每次 spawn 都重渲染，所以 patch 后重启即跟上。
    （dockerctl/windockerctl 两渲染共用的单源。）"""
    try:
        v = tomllib.loads((Path(home) / "config.toml").read_text(encoding="utf-8")
                          ).get("display_timezone")
        if isinstance(v, str) and v.strip():
            return v.strip()
    except Exception:
        pass
    return default


# ── 协议函数 ─────────────────────────────────────────────────────────────

def _inspect(unit: str, fmt: str, timeout: float = 15) -> str:
    """docker inspect 单属性取值；容器不存在/daemon 不可用归一为 DockerError
    （调用方按错误文案区分 not-found 与 unknown）。"""
    return _run(["docker", "inspect", unit, "--format", fmt], timeout=timeout).strip()


def _err_kind(e: Exception) -> str:
    """DockerError → not-found（容器不存在） / unknown（daemon 挂、权限等）。"""
    msg = str(e).lower()
    if "no such" in msg:
        return "not-found"
    return "unknown"


def spawn_agent(unit: str, source_dir: str, home: str, *,
                version: str = "") -> None:
    """渲染 compose → （镜像缺失才）构建 → 拉起容器（host 网络）。

    内核 v2.10.12 起观察台移出内核（deploy/console 部署侧可选件）——身体恒为
    纯守护，容器不绑任何观察台端口；观察由管理面读 data/ 落盘文件承担。

    构建参数（PIP_INDEX/APT_MIRROR/XUSEEK_EXTRAS）直接渲染进 compose 文件，
    不走 CLI 传参——文件自足可审计。构建在 compose up 之前同步完成，不挤占
    startup 验收窗（docker 档 360s，首启可能现构建镜像）。
    """
    ok, hint = docker_available()
    if not ok:
        raise DockerError(f"docker 不可用：{hint}")
    src = Path(source_dir)
    if os.environ.get("XUSI_DOCKER_NO_UV") == "1":
        _strip_uv_copy(src / "Dockerfile")
    if os.environ.get("XUSI_DOCKER_NO_CONSOLE") == "1":
        _strip_console_install(src / "Dockerfile")
    if not (src / "xuseek" / "__init__.py").is_file():
        raise DockerError(
            f"实例内核副本不含 xuseek/__init__.py（{src}——实例目录被改动？）："
            f"请从版本仓库重新解压或重建实例")
    state = unit_state(unit)
    if state in ("active", "activating"):
        raise DockerError(f"容器 {unit} 已在运行（{state}）")
    # exited / failed / created 等残留：up 前先 rm 一次（compose rm -f 幂等）——
    # 否则 container_name 撞名报 Conflict（down 没回收干净的旧容器、
    # daemon 挂掉后手动启的遗留）。rm 失败不阻塞：up 仍会给出真实报错
    if state != "not-found":
        try:
            subprocess.run(_compose_args(unit) + ["rm", "-f"],
                           capture_output=True, encoding="utf-8", errors="replace", timeout=30,
                           check=False, creationflags=_NO_WINDOW)
        except subprocess.TimeoutExpired:
            pass

    # 每次重渲染（原子：tmp + os.replace + 600，与 registry._save 同手法）——
    # 镜像 tag 恒与注册表一致
    cf = compose_file_for(unit)
    cf.parent.mkdir(parents=True, exist_ok=True)
    tmp = cf.with_suffix(".yaml.tmp")
    tmp.write_text(_render_compose(unit, src, Path(home), version),
                   encoding="utf-8")
    tmp.chmod(0o600)
    os.replace(tmp, cf)

    tag = _image_tag(version)
    has_image = subprocess.run(["docker", "image", "inspect", tag],
                               capture_output=True,
                               encoding="utf-8", errors="replace",
                               timeout=30,
                               creationflags=_NO_WINDOW).returncode == 0
    if not has_image:
        # 先预热基础镜像（tx-bj-3 实案）：buildx bake 的冷路径要解析基础镜像的
        # manifest/attestation，且该解析不走 daemon.json 的 registry-mirrors——
        # 直连 registry-1.docker.io 在墙内静默挂死、bake 无超时 → 构建永久卡死
        # 且零事件。docker pull 走镜像站，把元数据预热进本地缓存后，bake 冷路径
        # 全本地、秒级解析。pull 失败静默（只是预热，compose build 仍给真实报错）。
        _prepull_bases(src)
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
    # 部署契约（v2.10.20）：只有一个动作——up serve；首启物化在身体锁内完成。
    _run(_compose_args(unit) + ["up", "-d"], timeout=120)


def unit_state(unit: str) -> str:
    """active / activating / inactive / failed / not-found / unknown。

    daemon 挂掉/权限不足 → unknown（**不是** not-found）——delete/reconcile
    据此区分「容器不存在」与「查不到」，前者才能放心清理。"""
    try:
        status, exit_code = _inspect(unit, "{{.State.Status}}|{{.State.ExitCode}}").split("|", 1)
    except DockerError as e:
        return _err_kind(e)
    if status == "running":
        return "active"
    if status == "restarting":
        return "activating"
    if status == "paused":          # docker pause 未用，预留
        return "active"
    if status == "exited":
        return "failed" if (exit_code or "0") != "0" else "inactive"
    return "inactive"               # created / dead / removed 残余


def unit_brief(unit: str) -> dict:
    """容器摘要，形状与 systemdctl.unit_brief 逐键对齐（UI 零差异消费）。"""
    try:
        out = _inspect(unit, "{{.State.Status}}|{{.State.Pid}}|{{.RestartCount}}"
                            "|{{.State.StartedAt}}|{{.State.ExitCode}}")
        status, pid, nres, started, exit_code = out.split("|", 4)
    except DockerError as e:
        kind = _err_kind(e)
        return {"active": kind, "sub": "", "main_pid": None, "auto_restarts": 0,
                "last_exit_status": None, "active_since": None, "error": str(e)}
    if status == "running":
        active, sub = "active", "running"
    elif status == "restarting":
        active, sub = "activating", "restarting"
    elif status == "paused":
        active, sub = "active", "paused"
    elif status == "exited":
        active, sub = ("failed", "exited") if (exit_code or "0") != "0" else ("inactive", "exited")
    else:
        active, sub = "inactive", status or "created"
    return {
        "active": active,
        "sub": sub,
        # State.Pid = 容器 PID 1（tini）的宿主 PID，仅展示语义——
        # main_stopped/kill_signal 不用它（走容器内 daemon 进程）
        "main_pid": int(pid) if pid.lstrip("-").isdigit() else None,
        "auto_restarts": int(nres) if nres.lstrip("-").isdigit() else 0,
        "last_exit_status": int(exit_code) if exit_code.lstrip("-").isdigit() else None,
        "active_since": started or None,
    }


def unit_load_state(unit: str) -> str:
    """loaded / not-found / unknown。"""
    try:
        _inspect(unit, "{{.Id}}")
        return "loaded"
    except DockerError as e:
        return _err_kind(e)


def stop(unit: str) -> None:
    """compose down：停 + 回收容器（对标 systemd 瞬态单元停止后回收）。
    幂等：容器不存在视为成功。down 尊重 compose 的 stop_grace_period 30s
    （> 内核 10s 优雅停窗，SIGTERM 落盘后回收）。"""
    if unit_load_state(unit) == "not-found":
        return
    try:
        _run(_compose_args(unit) + ["down"], timeout=120)
    except DockerError as e:
        # 竞态/渲染文件缺失：容器已不在即视为已停止（与 systemdctl.stop 的
        # "not loaded" 容错同构）
        if unit_load_state(unit) == "not-found":
            return
        raise


def restart(unit: str) -> None:
    """复用现有容器重启（agentops 只在 unit active 时调它——与 systemdctl
    同语义）。"""
    _run(_compose_args(unit) + ["restart"], timeout=120)


def _daemon_pid(unit: str) -> int | None:
    """容器内 xuseek daemon 进程的容器 PID（pgrep 匹配 cmdline；镜像带 procps）。

    容器入口以 `exec python3 -m xuseek serve` 启动 daemon——
    匹配 "-m xuseek serve"。容器未运行/daemon 未起 → None（吞 DockerError）。
    """
    try:
        r = subprocess.run(
            # 模式不能以 "-" 开头（pgrep 会当选项解析）——用 python.* 前缀锚住
            # daemon 的 cmdline（/usr/local/bin/python3 -m xuseek serve …）
            ["docker", "exec", unit, "pgrep", "-f", "python.*-m xuseek serve"],
            capture_output=True, encoding="utf-8", errors="replace", timeout=15,
            creationflags=_NO_WINDOW)
    except (subprocess.TimeoutExpired, OSError):
        return None
    if r.returncode != 0:
        return None
    for line in r.stdout.strip().splitlines():
        if line.strip().isdigit():
            return int(line.strip())
    return None


def main_stopped(unit: str) -> bool:
    """daemon 主进程是否处于 SIGSTOP 冻结态（容器内 /proc State: T）。

    与 systemdctl.main_stopped 同一判据（只读，不改状态）；systemd 层（这里是
    docker 层）看不出冻结——容器状态仍 running。"""
    pid = _daemon_pid(unit)
    if not pid:
        return False
    try:
        out = _run(["docker", "exec", unit, "ps", "-o", "stat=", "-p", str(pid)],
                   timeout=15)
    except DockerError:
        return False
    return out.strip().startswith("T")


def kill_signal(unit: str, sig: str) -> None:
    """给容器内 daemon 主进程发信号（SIGSTOP/SIGCONT：暂停/续跑）。

    走 docker exec 在容器内发——管理面是普通用户，对宿主 root 的容器进程
    发不了信号；exec 以容器内 root 行动。只冻 daemon，不碰 tini 与大脑
    自起的服务（与 systemd 模式「只冻主进程」语义一致）。"""
    pid = _daemon_pid(unit)
    if not pid:
        raise DockerError(f"找不到 agent daemon 进程（容器 {unit} 未运行或 daemon 未起）")
    _run(["docker", "exec", unit, "kill", f"-{sig}", str(pid)], timeout=15)


def reset_failed(unit: str) -> None:
    """noop：容器没有 systemd 的 failed 阻塞态，down 已回收。协议对称占位。"""
    return None


def journal_tail(unit: str, n: int = 200) -> str:
    """容器最近 n 行日志（json-file，compose 渲染时配了 10m×3 轮转）。

    docker logs 把容器 stderr 原样镜像到自己的 stderr（内核 serve 的输出
    实测走这条）——必须 stderr 并入 stdout 再读，否则拿到空串。"""
    try:
        r = subprocess.run([_docker_bin(), "logs", "--tail", str(n),
                            "--timestamps", unit],
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           encoding="utf-8", errors="replace", timeout=15,
                           check=True, creationflags=_NO_WINDOW)
        return r.stdout
    except subprocess.TimeoutExpired:
        return "（日志读取超时）"
    except subprocess.CalledProcessError as e:
        return f"（日志读取失败：exit {e.returncode}）"
    except OSError as e:
        return f"（日志读取失败：{e}）"


def cleanup(unit: str) -> None:
    """删 compose 渲染目录（delete/回滚/runtime 切换用）。镜像保留——
    fleet 共享（xuseek:<version>），本就不能按实例删；`docker image prune`
    交给管理员（docs/container-runtime.md）。

    与同 unit 的 spawn 存在理论竞争窗口（rmtree vs mkdir）；spawn 端每次
    mkdir 都带 exist_ok=True，自愈。cleanup 是清理动作，不抛错——抛错会让
    上层 patch_agent 把「改参切运行时」回退到旧载体，体验上「改了等于没改」。"""
    d = compose_file_for(unit).parent
    try:
        shutil.rmtree(d)
    except FileNotFoundError:
        pass  # 并发已被另一侧 rmtree 先一步，OK
    except OSError as e:
        print(f"[xusi] cleanup({unit}) 失败：{e}")
