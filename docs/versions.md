# xuseek-v2 版本仓库

管理员把不同版本的 xuseek-v2 源码打包成 zip 投放到 `versions/` 目录（**整个目录
不入 git**——zip 里是私有源码），创建 agent 时即可按版本号选用。WebUI「新建
agent」对话框与 `POST /api/agents` 的 `source_version` 字段都从这里取版本
（清单接口：`GET /api/versions`）。

## 命名约定

```
xuseek-v<版本号>.zip      # 统称 xuseek——版本升级不改包名前缀
```

历史前缀 `xuseek2-` / `xuseek-v2-` 只读兼容（存量包，勿再新增）。
版本号以字母或数字开头，仅含 `字母 数字 . _ -`，≤64 位。例如：

- `xuseek-v2.8.48.zip`
- `xuseek-v2-20260821.zip`

不符合命名的文件会被清单静默忽略。

## 打包方法

在 xuseek-v2 的 git 检出目录里（自动排除运行时产物）：

```bash
cd /path/to/xuseek-v2
git archive --format=zip -o /path/to/xusi/versions/xuseek-v2-v2.3.0.zip HEAD
```

或用 zip（显式排除）：

```bash
zip -r /path/to/xusi/versions/xuseek-v2-v2.3.0.zip . \
    -x ".venv/*" ".git/*" "__pycache__/*" "*.pyc"
```

## 包内结构（两种都认）

- 源码根（含 `xuseek/__init__.py`）直接在压缩包根部；或
- 包在唯一的一级子目录里（如 `xuseek-v2/xuseek/__init__.py`）。

`.venv` / `.git` / `__pycache__` / `*.pyc` 成员解压时自动跳过；
绝对路径、`..`、符号链接成员一律不落地（防 zip-slip）。

## 语义

- **versions/ 是 xuseek-v2 源码的唯一事实源**：新建 agent 一律从这里解压版本包。
- **缺省（不选版本）→ 本仓库最新版**：源码解压到 `instances/<id>/xuseek/`，
  每实例一份私有副本（内核零第三方依赖，不建 `.venv`；解释器由部署提供）——
  实例目录自洽，**可单独迁移**
  （整个 `instances/<id>/` 拷走即可）；实例之间互不影响，不同 agent 可跑不同版本。
  删除 agent 时副本随实例目录一起进 `.trash`。实际版本记入注册表，创建后不可改。
- **显式版本** → 用该版本（同样是私有副本）。
- **仓库为空 → 无法创建 agent**（create 报错、doctor FAIL）——请先投放版本包。
- 已有 agent 不受影响。
- **存量 agent 升级内核**（「创建后不可改」约束的是创建流程；升级是目录级操作）
  的标准做法见 [kernel-upgrade.md](kernel-upgrade.md)；创建/迁移/升级/复原/组网
  的整体生命周期见 [agent-lifecycle.md](agent-lifecycle.md)。
