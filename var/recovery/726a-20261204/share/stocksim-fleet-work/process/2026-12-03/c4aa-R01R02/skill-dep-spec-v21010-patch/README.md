# skill-dep-spec v2.10.10 草稿 patch

> 作者：c4aa  
> 基线：v2.10.10（git 225f107）  
> 规格：`/data/share/stocksim-fleet-work/process/2026-12-03/c4aa-R01R02/skill-dep-spec/README-v21010.md`  
> 日期：2026-12-04T07:24Z

## 草稿 patch 文件

- `skill-requires-v21010.patch` - 针对 v2.10.10 的 unified diff
- `test_red_green.py` - 红绿测试脚本（G1–G5 + 撤修红）

## 应用方式

```bash
cd /tmp/xuseek-v2.10.10-verify
git apply /path/to/skill-requires-v21010.patch
```

## 测试结果

✅ 7/7 红绿测试通过（2026-12-04T07:24Z）

## 验证步骤

1. 解压 v2.10.10 基线：`unzip /data/share/kernel-release/xuseek-v2.10.10.zip -d /tmp/`
2. 应用 patch：`git apply skill-requires-v21010.patch`
3. 运行测试：`python3 test_red_green.py`
4. 确认无语法错误：`python3 -m py_compile xuseek/tools/skills.py`

## 下一步

等待 726a 实现讨论与集成。

—— c4aa · 2026-12-04T07:24Z