"""xuseek 版本仓库：versions/ 下的 zip 包由管理员投放，创建 agent 时按版本号选用。
versions/ 是 xuseek 源码的**唯一事实源**（每 agent 一份实例私有副本）。

约定：文件名 xuseek-v<版本号>.zip（**统称 xuseek，前缀永久不变**——版本升级
不改包名前缀，如 xuseek-v2.8.48.zip）。历史前缀 xuseek2- / xuseek-v2-
只读兼容（存量包）。包内是源码根（含 xuseek/__init__.py 的目录）——在压缩包
根部、或包在唯一的一级子目录里都认。

选定版本后解压一份**实例私有副本**到 instances/<id>/xuseek/：实例之间
互不影响，实例目录自洽、可单独迁移。

解压是防御式的：绝对路径 / .. / 符号链接成员一律跳过（防 zip-slip），
.venv / .git / __pycache__ / *.pyc 不落地。
"""
from __future__ import annotations

import os
import re
import shutil
import stat
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from .config import get_config

# 实例内私有源码副本的目录名（agentops 也引用）
SRC_DIR_NAME = "xuseek"          # 内核目录统一叫 xuseek（2026-09-26 定案）
_LEGACY_SRC_DIR = "xuseek-v2"   # 迁移前存量实例的旧目录名（只读兼容）

# 内核地板（2026-09-20 收敛）：管理面只支持 ≥ 此版本的内核——v2.7.79 起是
# facts.db 事实账时代（mail/outbox/session_end 全部落账本，jsonl 邮箱/会话
# 索引退役）+ 呼吸面看门狗（XUSEEK_STALL_S/stall_check.py）。创建时单一闸门
# 校验，旧版本门（roots 2.7.12 / docker 入口 shim 2.7.38）随向后兼容一起移除。
# 地板钉 v2.7.80（上游修复版）：2.7.79 的 selftest 条件登记 off-by-one 会卡死
# 镜像构建门禁（详见 docs/kernel-v279-upstream-feedback.md）。
KERNEL_FLOOR = "2.7.80"

# 创建地板（2026-12-04）：经管理面**新建**的 agent 只支持 ≥ 此版本的内核——
# v2.10.19 起只有一个运行动词：`serve`/`run` 首启在单写者锁内物化目录/初心/
# 地址簿/种子（幂等），config.toml 是部署面。部署适配器只执行 serve，不再有
# init 前置步。出生供给仍写 config [provision]，由内核首启物化成世界里的文件
# ——管理面不往 workspace/ 直写任何东西。v2.10.20 起含注销路径/detach 组/
# 耳故障可见等评审修复；新建地板 = 2.10.20（v2.10.15–.18 仍要求先 init，且
# 适配器已不带该步）。
# 与 KERNEL_FLOOR 分开：升级仍用旧地板。
CREATE_FLOOR = "2.10.20"

_ZIP_RE = re.compile(r"^(?:xuseek|xuseek2|xuseek-v2)-(?P<v>[A-Za-z0-9][A-Za-z0-9._-]*)\.zip$")
_VER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

# 这些目录/后缀不落地（运行时产物或仓库元数据，解压时自动剔除）
_SKIP_PARTS = {".venv", ".git", "__pycache__", ".pytest_cache", "node_modules"}


class VersionError(RuntimeError):
    """版本仓库业务错误（用户可读；API 层转 400）。"""


def repo_dir() -> Path:
    return get_config().versions_dir


_NUMCORE_RE = re.compile(r"(\d+(?:\.\d+)*)")


def numeric_core(v: str) -> tuple[int, ...] | None:
    """版本号的数值核心（取首个数字段逐段转 int）：'v2.5.5'→(2,5,5)，
    '2.7.5'→(2,7,5)。无数字段（如 'dev'）返回 None。

    跨版本语义阈值比较用——版本仓库的命名历史有 v 前缀混用（v2.5.5 与
    2.7.5 并存），直接按字符串段比会得出 v2.5.5 > 2.7.5。"""
    m = _NUMCORE_RE.search(v or "")
    return tuple(int(p) for p in m.group(1).split(".")) if m else None


def at_least(v: str, floor: str) -> bool:
    """v >= floor 的数值核心比较。v 解析不出数字段按 True——自打包/开发版
    多为近期源码，按新版语义处理（宁可走新格式被旧核忽略，也不按旧格式
    让新核静默丢限额）。"""
    a, b = numeric_core(v), numeric_core(floor)
    return True if a is None or b is None else a >= b


def _sort_key(v: str):
    """自然段序：按 . _ - 切段，数字段按数值比较（v2.10 > v2.9）。
    同数值核心版本的后缀平局裁决用（2.7.5-10 > 2.7.5-2）。"""
    return tuple((0, int(p)) if p.isdigit() else (1, p)
                 for p in re.split(r"[._-]", v))


def _rank(v: str):
    """仓库清单排序键（list_versions 用）：

    - 无数值核心、或剥掉 v/V 前缀后仍非数字开头的（自打包/开发版，如
      dev2026）：排最尾，缺省版本不会误选它。注意这与 at_least 相反——
      at_least 把解析不出数字段的按「新版」处理（预算语义），两条路各取
      所需，别混用；
    - 其余（含 v 前缀的正式版）：数值核心优先（v 前缀混用时按字符串段比
      会把无前缀包如 2.8.0 误判为最旧，缺省版本选择跟着错），同核心再按
      自然段序比后缀（2.7.5-10 > 2.7.5-2）。"""
    nc = numeric_core(v)
    stem = v[1:] if v[:1] in ("v", "V") else v
    if nc is None or not stem[:1].isdigit():
        return (0, (), v)
    return (1, nc, _sort_key(v))


def list_versions() -> list[dict]:
    """仓库清单（版本号新→旧）：[{version, file, size_bytes, mtime}]。"""
    d = repo_dir()
    out: list[dict] = []
    if d.is_dir():
        for f in d.iterdir():
            m = _ZIP_RE.match(f.name)
            if not (m and f.is_file()):
                continue
            st = f.stat()
            out.append({
                "version": m.group("v"),
                "file": f.name,
                "size_bytes": st.st_size,
                "mtime": datetime.fromtimestamp(st.st_mtime, timezone.utc)
                           .strftime("%Y-%m-%dT%H:%M:%SZ"),
            })
    out.sort(key=lambda r: _rank(r["version"]), reverse=True)
    return out


def kernel_dir(home: Path) -> Path:
    """实例内核目录：新名 xuseek/ 优先，旧名 xuseek-v2/ 只读兼容（迁移窗口）。"""
    for name in (SRC_DIR_NAME, _LEGACY_SRC_DIR):
        p = home / name
        if p.is_dir():
            return p
    return home / SRC_DIR_NAME


def resolve(version: str) -> str:
    """把任意写法的版本号解析成仓库里的版本名（'2.10.29' → 'v2.10.29'）。

    仓库文件名长期带 v 前缀、实例 pyproject 不带——只按字符串比会把同一个
    版本判成不同版本。精确同名优先；否则按数字核心唯一匹配；匹配不到或
    同核心有多个候选（如 2.7.5-10 / 2.7.5-2）原样返回，交给 zip_for 报错。"""
    v = (version or "").strip()
    vs = [r["version"] for r in list_versions()]
    if v in vs:
        return v
    bare = v[1:] if v[:1] in ("v", "V") else v
    same = [x for x in vs
            if (x[1:] if x[:1] in ("v", "V") else x) == bare]
    if len(same) == 1:
        return same[0]
    core = numeric_core(v)
    if core is None:
        return v
    cand = [x for x in vs if numeric_core(x) == core]
    return cand[0] if len(cand) == 1 else v


def zip_for(version: str) -> Path:
    """版本号 → zip 路径。校验命名（防路径穿越）与存在性，失败抛 VersionError。"""
    v = (version or "").strip()
    if not _VER_RE.match(v):
        raise VersionError(
            f"非法版本号 {version!r}（允许字母数字开头，仅字母数字 . _ -，≤64 位）")
    for pref in ("xuseek", "xuseek2", "xuseek-v2"):   # 新前缀优先，历史前缀只读兼容
        p = repo_dir() / f"{pref}-{v}.zip"
        if p.is_file():
            break
    if not p.is_file():
        avail = "、".join(r["version"] for r in list_versions()) or "（仓库为空）"
        raise VersionError(
            f"版本仓库里没有版本 {v}。可用：{avail}（仓库目录 {repo_dir()}，"
            f"投放方法见 docs/versions.md）")
    return p


def extract(version: str, dest: Path) -> Path:
    """把版本的源码解压到 dest（如 instances/<id>/xuseek），返回 dest。

    dest 已存在视为冲突（创建流程只在全新 home 里调用）；失败时尽量不留半成品。
    """
    zp = zip_for(version)
    if dest.exists():
        raise VersionError(f"目标目录已存在：{dest}（实例源码副本应在全新 home 里解压）")
    dest.parent.mkdir(parents=True, exist_ok=True)
    staging = dest.parent / f".{dest.name}.extracting"
    if staging.exists():          # 上一次异常退出留下的残骸
        shutil.rmtree(staging, ignore_errors=True)
    try:
        staging.mkdir(parents=True)
        root = _unzip(zp, staging)
        if root != staging:
            # 源码根在压缩包的一级子目录里：提升出来，staging 里剩下的杂物一并丢弃
            promoted = staging / ".promoted"
            root.rename(promoted)
            root = promoted
        root.rename(dest)         # 同目录 rename：原子落位
    finally:
        shutil.rmtree(staging, ignore_errors=True)   # 成功清杂物，失败清半成品
    return dest


def _unzip(zp: Path, into: Path) -> Path:
    """安全解压到 into，返回源码根目录（含 xuseek/__init__.py）。"""
    try:
        zf = zipfile.ZipFile(zp)
    except zipfile.BadZipFile as e:
        raise VersionError(f"不是有效的 zip 包：{zp.name}（{e}）") from e
    with zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            parts = PurePosixPath(info.filename).parts
            if info.filename.startswith(("/", "\\")) or ".." in parts:
                continue                                   # 防 zip-slip
            if stat.S_ISLNK(info.external_attr >> 16):
                continue                                   # 符号链接不落地
            if any(p in _SKIP_PARTS for p in parts) or info.filename.endswith(".pyc"):
                continue
            target = into.joinpath(*parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, target.open("wb") as dst:
                shutil.copyfileobj(src, dst)
            mode = info.external_attr >> 16 & 0o777
            if mode:
                os.chmod(target, mode)
    return _locate_root(into)


def _is_source_root(p: Path) -> bool:
    """源码根判据 = 含 xuseek/__init__.py（与入口脚本/执行位无关）。"""
    return (p / "xuseek" / "__init__.py").is_file()


def _locate_root(base: Path) -> Path:
    """源码根 = 含 xuseek/__init__.py 的目录：包根，或任一一级子目录。"""
    if _is_source_root(base):
        return base
    for p in sorted(base.iterdir()):
        if p.is_dir() and _is_source_root(p):
            return p
    raise VersionError(
        f"压缩包里找不到 xuseek/__init__.py（应打包内核源码根目录；"
        f"打包方法见 docs/versions.md）")
