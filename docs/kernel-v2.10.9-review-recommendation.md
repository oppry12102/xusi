# 内核 v2.10.9 修改建议（来自评审再想）：console extra 的边界、部署文档单源、K-5 的索引边界

> 2026-12-03 · 墟司（xusi）评审内核 v2.10.9（`a88950c`→`4a2e672`）后，按四条原则
> （本质、简单、解耦、能让 LLM 做就让 LLM 做）把修改建议再想了一遍。
> 上一份 `kernel-v2.10.4-review-fixes.md` 的 1 个代码缺口 + 1 处教学同文 + 5 处文档
> 已由 v2.10.7 全部落地；v2.10.5/6/8/9 的新机制（K-3 恢复面清尸、K-5 全账精确去重、
> W-1 失败行 `x-*` 头、clear 失败候选、serve/console 拆分、`python -m` 正典入口、
> `serve_ready` 入账）看过无阻塞。
> 这一份只处理本轮评审发现的四个问题，四个都重新问过「有没有更好的办法」：
> 一个代码边界（console extra 的安装/自检/提示）、一组文档单源化、两个记录不动。
> 补丁：`/home/htao/work/xusi/workspace/review-v2.10.9-20261203/v2.10.9-review-recommendation.patch`
> （9 文件 +47/−20，`git apply -p1` 干净）。导出副本 selftest 783/783、e2e 全过（见 §三）。
> 性质：建议；内核仓没动，补丁在 `git archive` 导出的 v2.10.9 副本上套用验证。

## 〇、四个更好的办法

| 问题 | 就事论事的修法 | 更好的办法 | 为什么更好 |
|---|---|---|---|
| console extra 拆出后，README/自检/console 提示不一致 | README 补一句；selftest 给 API 段加 skip | 快速流程的安装前提与它**自己的步骤**对齐（`.[console]`）；selftest 顶部一句人话 `exit 2`；`sec_tool_batch` 的偶发 API import 改仓库路径；console 的 try 连 fastapi 一起验 | 本质：自检是「完整安装」的门，skip 会把「少测」伪装成「全过」；简单：四处小改、无 skip 分支；解耦：身体自检不再依赖 web 栈 |
| 部署文档 stale（root-mission/README/container.md） | 逐条改每一处 | **部署配方单源**：systemd 示例用正典入口并指向 `deploy/systemd/`；container 手动 run 写明锚点覆盖（镜像默认是 xusi 布局）；树/注释同步 | 简单/解耦：这一轮的 stale 正是「同一配方两处维护」的产物；单源后不再漂移 |
| K-5 `exists_of_type` 全账扫描 | 加表达式索引 / 加缓存 | **不动**。将来要加，必须用生成列（`CASE WHEN json_valid(body) THEN json_extract(...) END`）+ 索引；不能直接对 `json_extract` 建表达式索引——坏 body 会让索引表达式在写入时抛错，反而破「坏 body 不炸」契约 | 本质：索引进数据库，但不能破坏账本边界；简单：现在没有实测需求（100k mail 行 110ms/新号信） |
| W-1 头名长度未封顶 | 加一行截断 | **记录不动**（HTTP 库已限头名；条数 24 / 值 120 已双封顶）；真要修就一行 | 没有实证缺陷，不顺手加 |

## 一、逐条

### 1. console extra 的安装/自检/提示对齐

**现状（v2.10.9）。**

- README 三分钟流程的安装前提是 `pip install .`（`README.md:11/38`），但第 3 步
  `./xuseek.sh console` 与「自检」都需要 fastapi/uvicorn（`console` extra）。
- 实测（把 fastapi 挡住）：`selftest` 在「工具批执行」段 `from xuseek.api import app`
  （`tests/selftest.py:4487`）处 **ImportError 中止，没有汇总、exit 1**。这个 import
  只是为读 `_app.__file__`（`:4574`），没有测试 API 本身。
- `console` 只 guard 了 `import uvicorn`（`xuseek/cli.py:351`）：实测 **uvicorn 在、
  fastapi 缺**时直接裸 traceback，而不是那句 `pip install 'xuseek[console]'`。

**为什么要紧。** 快速流程自己的第 3 步要 console，安装前提却只装身体——这是文档自相
矛盾；自检是内核的合并/升级门，缺依赖时应该「说清楚跑不了」，而不是在中途崩掉（用户
拿不到汇总，也分不清是测试失败还是环境缺件）。按「简单」也不该引入按段 skip 的第二
套逻辑：「少测」不是「全过」。

**更好的办法。**

- README 的安装前提改成 `pip install '.[console]'`（快速流程会起观察台；只跑身体可
  `pip install .`）。
- selftest 在 `main()` 最前面一次性验 fastapi/uvicorn，缺则一句人话 `return 2`——
  不跑半套、不伪装全过。
- `sec_tool_batch` 不再 import `xuseek.api`（它只读源码文件），改为仓库路径——身体
  自检与 web 栈解耦。
- `console` 的 try 把 `fastapi` 一起验（uvicorn 的 app import 在 run 时才发生）。

**改法。**

```diff
--- a/tests/selftest.py
+++ b/tests/selftest.py
@@
 def main() -> int:
+    # 完整自检需要观察台依赖（API 契约段用 fastapi/uvicorn；身体本身只需 httpx）。
+    # 缺依赖时一句人话退出 2——不在中途裸 traceback，也不把「少测」伪装成「全过」。
+    try:
+        import fastapi  # noqa: F401
+        import uvicorn  # noqa: F401
+    except ImportError:
+        print("完整自检需要观察台依赖：pip install '.[console]'（身体本身只需 httpx）")
+        return 2
     # —— 隔离：临时 home + 标记使命（走 playbook/初心.md，方向已不在配置面）；
@@
-        from xuseek import daemon as _dm
-        from xuseek.api import app as _app
+        from xuseek import daemon as _dm
         import threading as _th
@@
-              "breath_unreadable" not in Path(_app.__file__).read_text(encoding="utf-8"))
+              "breath_unreadable" not in (repo_root / "xuseek" / "api" / "app.py"
+                                         ).read_text(encoding="utf-8"))
```

```diff
--- a/xuseek/cli.py
+++ b/xuseek/cli.py
@@
     try:
+        import fastapi  # noqa: F401  观察台 app 需要；uvicorn 的 app import 在 run 时才发生，先在这里验
         import uvicorn
     except ImportError:
         print("观察台需要 web 依赖：pip install 'xuseek[console]'", file=sys.stderr)
         return 1
```

README 两处 `pip install .` 改为 `pip install '.[console]'`（附「只跑身体可
`pip install .`」）。

**配套。** 无新增契约检查（计数不变 783）。验证：挡住 fastapi 时 selftest 输出
`完整自检需要观察台依赖…`、exit 2；console 输出 `观察台需要 web 依赖…`、exit 1。

### 2. 部署文档单源（root-mission / README / container.md）

**现状。** v2.10.8/2.10.9 把 serve 改成纯身体、console 独立进程、正典入口改成
`python -m xuseek`，但几处部署配方没跟上：

- `docs/root-mission.md:67`：「想远程管理观察台就把 `serve --host 0.0.0.0` 写进
  ExecStart」——`serve` 现在忽略 `--host`，观察台是独立 `console`；这条不生效。
- `docs/container.md:59` 的手动 `docker run … xuseek:test serve --port 8300`：
  `--port` 不生效，console 没起；更关键的是**裸克隆布局没有覆盖入口锚点**——镜像默认
  锚点是 xusi 布局 `/data/xuseek/xuseek.sh`，裸克隆会落到包目录/镜像副本（实测：正确
  锚点 `xuseek.sh` 回 rc 0；错锚点回 `No module named xuseek`，在镜像里则会 import 装
  在 site-packages 的镜像副本——跑错世界）。
- `docs/container.md` 目录树与 `Dockerfile:77-78` 仍说入口「跑 xuseek.sh/launcher」。
- `README.md:302`、`docs/root-mission.md:54` 的 systemd 示例仍 `ExecStart=…/xuseek.sh
  serve`——能用（包装器还在），但正典入口已是 `python -m xuseek`。

**为什么要紧。** 这些不是措辞：root-mission 的远程观察台建议**不生效**；container
手动 run 会跑错内核副本。根因是同一套部署配方在 README/root-mission/deploy 各维护一份。

**更好的办法（单源）。**

- root-mission/README 的 systemd 示例改用正典入口 `python -m xuseek serve`（用 venv 时
  换 `.venv/bin/python`），并指向 `deploy/systemd/xuseek-serve.service`；远程观察台改
  成「另起 `python -m xuseek console --host 0.0.0.0`（样例
  `deploy/systemd/xuseek-console.service`；需要 `.[console]`）」。
- container.md 的手动 run 补上入口锚点覆盖（`--entrypoint tini … -- … /data/xuseek.sh
  serve`），观察台在单独容器里跑 `console`；或者直接指向 compose（两个服务已配好）。
- Dockerfile/compose 的「launcher」措辞改为「锚点」；`facts.py` 类型表补 `serve_ready`；
  deploy README 的 console 条目注明需要 extra。

**改法（关键片段）。**

```diff
--- a/docs/root-mission.md
+++ b/docs/root-mission.md
@@
-ExecStart=/opt/xuseek-root/xuseek.sh serve
+ExecStart=/usr/bin/env python3 -m xuseek serve
@@
-`systemctl enable --now xuseek-root`。要点：daemon 自带会话级自愈与驻留恢复，
-systemd 只补开机拉起与进程级崩溃兜底；想远程管理观察台（只读 + token）就把
-`serve --host 0.0.0.0` 写进 ExecStart；HOME 指向运行时可写的缓存目录（运行时由
-系统 python 或实例 `.venv` 提供，launcher 不建环境）。
+`systemctl enable --now xuseek-root`。要点：daemon 自带会话级自愈与驻留恢复；
+systemd `Type=notify` + `WatchdogSec` 补开机拉起、进程崩溃与「活着却不动」兜底；
+运行时由系统 python 或实例 `.venv` 提供（见 `deploy/README.md`）。观察台是独立
+进程：要远程管理（只读 + token）就另起 `/usr/bin/env python3 -m xuseek console
+--host 0.0.0.0`（样例 `deploy/systemd/xuseek-console.service`；需要
+`pip install 'xuseek[console]'`）——身体单元不带 `--host`。
```

container.md 的手动 run 改成：

```bash
# 镜像默认入口锚点是 xusi 布局（/data/xuseek/xuseek.sh）；裸克隆必须用实例根的
# xuseek.sh 作锚点覆盖（入口只拿它定位实例根，不执行它）：
docker run -d --name my-agent --network host --restart unless-stopped \
  --log-opt max-size=50m --log-opt max-file=3 \
  -e UV_DEFAULT_INDEX=https://mirrors.aliyun.com/pypi/simple/ \
  -v /path/to/instance:/data \
  --entrypoint tini \
  xuseek:test -- /app/deploy/container/entrypoint.sh /data/xuseek.sh serve

# 观察台（可选，独立进程）：同一镜像/挂载/入口，命令换 console
docker exec my-agent ./xuseek.sh token new
docker run -d --name my-agent-console --network host --restart unless-stopped \
  -v /path/to/instance:/data \
  --entrypoint tini \
  xuseek:test -- /app/deploy/container/entrypoint.sh /data/xuseek.sh console --port 8300
```

**配套。** 目录树/注释、`facts.py` 类型表、deploy README 的 console extra 注记同提交收齐。

### 3. K-5 `exists_of_type` 的成本：不动，记录索引的边界

**测量。** 20k mail 行：新号信/最近重投约 **25ms**；100k：约 **110ms**（查询从 type
索引最旧端扫，新号信等于全扫）。设计稿已写「暂不加表达式索引，20 万行实测后再决定」，
这是数据点；正常来信频率下可接受。

**为什么现在不加索引。** 直觉的修法是对 `json_extract` 建表达式索引，但这会在**写入**
时对坏 body 求值并抛 `malformed JSON`，把「坏 body 不炸」的账本边界从读路径搬到写路径
——反而更糟。将来真要加，安全形态是：

```sql
ALTER TABLE facts ADD COLUMN letter_from TEXT
  GENERATED ALWAYS AS (CASE WHEN json_valid(body) THEN json_extract(body,'$.from') END) VIRTUAL;
-- 同理 letter_no；再在 (type, letter_from, letter_no) 上建部分索引
```

这是 schema 迁移（生成列 + 索引），不是一行 DDL；只有实测确有需要再做。缓存/第二存储
不在考虑内（第二份事实）。

### 4. W-1 头名长度：记录，不动

`_x_headers` 已封「条数 24 / 值 120 字符」；头名本身没有单独截断。HTTP 库（h11/httpx）
对头名/行长有上限，实测路径没有暴露问题；真要修就是循环里加一个 `len(lk) > 64: continue`。
没有实证缺陷，不顺手加。

## 二、看过、没动的

- **P0 收信口语义**（v2.10.8）：地址未写 = 继续等；地址在、端口绑不上 = `os._exit(1)`
  交给 OS——与「耳=身体」一致，内核不当 supervisor。正确。
- **P1 serve/console 拆分**：身体不 import web 栈；console 独立进程；compose 两个服务、
  healthcheck 归 console；e2e harness 起身体+console 全过。正确。
- **P2 状态契约 / v2.10.9 就绪入账**：`serve_ready` 每进程一行、不参与判活；
  `breath.json` 当前会话标记；`config.ready_path` 删除干净。舰队 1208 已跑 v2.10.9，
  账本有 `serve_ready` 事实（pid 7、version 2.10.9），xusi 的拉起/验收链是通的。
- **K-3 恢复面清尸 / clear 失败候选 / W-1 失败行**：实现与设计一致；清尸只动
  `skills.json`（脚本不动），候选只列 call_id+字节数，wire 只在失败行。
- **`serve` 的旧参数**（`--host/--port/--log-level/--no-console`）：保留为迁移期兼容
  （舰队/xusi 的 `--no-console` 在用）；未来一个大版本可以删掉死参数，让 argparse
  直接拒绝——本轮不动。
- **`xuseek.sh`**：留作可选便捷包装；正典入口是 `python -m xuseek`，部署不依赖执行位。

## 三、验证记录

全部在内核 v2.10.9（`4a2e672`）用 `git archive` 导出的副本上做，内核仓没动。

| 项 | 结果 |
|---|---|
| 基线 | selftest 783/783；e2e 全过 399s（含 S16d） |
| 补丁能不能套上 | `git apply -p1` 干净。9 文件，+47 / −20；套用后与验证树逐文件一致 |
| selftest（补丁后） | 783 项、失败 0（无新增检查） |
| e2e（补丁后） | 全过，399 秒（S16d 3 项全绿） |
| 缺 fastapi 的 selftest（补丁后） | `完整自检需要观察台依赖…`，exit 2（不再中途 traceback） |
| 缺 fastapi 的 console（uvicorn 在） | `观察台需要 web 依赖…`，exit 1（不再裸 traceback） |
| 入口锚点（补丁文档） | 裸克隆 + 正确锚点 `xuseek.sh` → `xuseek 2.10.9`、rc 0；错锚点（xusi 布局路径）→ `No module named xuseek`、rc 1（镜像里则是 import 安装副本=跑错世界） |
| K-5 成本 | 20k mail 25ms；100k 110ms/新号信（设计暂不加索引；安全加法的边界见 §一.3） |
| v2.10.4 建议 | 已由 v2.10.7 全部落地（两个精确读口的 `CASE json_valid`、usage 描述、5 处文档） |

## 四、墟司侧

- **本轮无 xusi 改动。** 舰队 1208 已在 v2.10.9 上运行，`serve_ready` 事实在账（xusi 的
  代际读口成立）；五员仍用 `serve --no-console`，兼容。
- 上一份的 xusi shim 前置已由 xusi `92fe1ca` 修掉，本轮不再重复。

---

## 附：相关文件

补丁与夹具在 `workspace/review-v2.10.9-20261203/`：

- `v2.10.9-review-recommendation.patch`——9 文件 +47/−20，`git apply -p1`。
- `apply_edits.py`——在导出副本上逐条套用的脚本（原文各断言恰好一次）。
- `k5_perf.py`——`exists_of_type` 规模测量。

```bash
K=<内核导出目录>            # git -C <内核仓> archive 4a2e672 | tar -x -C <导出目录>
git -C <导出目录> init -q && git -C <导出目录> add -A && \
  git -C <导出目录> -c user.email=x@y -c user.name=x commit -qm base
git -C <导出目录> apply -p1 v2.10.9-review-recommendation.patch
<venv>/bin/python -m xuseek selftest        # 在导出目录里跑：783/783
<venv>/bin/python tests/run_e2e.py          # 约 6–7 分钟
```
