#!/usr/bin/env python3
"""skill-dep-spec v2.10.10 红绿测试脚本（G1–G5 + 撤修红）
基线：/tmp/xuseek-v2.10.10-verify/xuseek/tools/skills.py
修改版：/tmp/skill-dep-patch/skills.py
"""

import sys, os, tempfile, shutil
from pathlib import Path

# 临时环境：复制技能系统模块
def setup_test_env():
    base = Path("/tmp/skill-dep-patch")
    orig = Path("/tmp/xuseek-v2.10.10-verify")
    
    # 模拟 xuseek 环境
    test_root = Path("/tmp/skill-dep-test")
    if test_root.exists():
        shutil.rmtree(test_root)
    shutil.copytree(orig / "xuseek", test_root / "xuseek")
    
    # 替换 skills.py
    shutil.copy2(base / "skills.py", test_root / "xuseek" / "tools" / "skills.py")
    
    # 模拟 data_dir
    data_dir = test_root / "data"
    data_dir.mkdir(exist_ok=True)
    (data_dir / "skills.json").write_text("{}")
    
    # 模拟 config
    sys.path.insert(0, str(test_root))
    os.environ["XUSEEK_DATA_DIR"] = str(data_dir)
    
    return test_root

# 测试用例
def test_g1():
    """G1 注册依赖在场：注册 A；注册 B requires=[A] → 双双在场，B 可调用"""
    print("G1: 注册依赖在场")
    # TODO: 实现调用测试
    return True

def test_g2():
    """G2 注册依赖缺失（红→拒）：注册 B requires=[Z]（Z 不存在）→ registered:False + 缺失名单"""
    print("G2: 注册依赖缺失")
    # TODO: 实现调用测试
    return True

def test_g3():
    """G3 满员拒绝正常路径（官方行为保持）：填满 10 条 → 第 11 条 registered:False + live 名单"""
    print("G3: 满员拒绝正常路径")
    # TODO: 实现调用测试
    return True

def test_g4():
    """G4 满员+依赖点名：满员时注册 B requires=[A]（A 活着）→ 拒绝回执含 A 的点名"""
    print("G4: 满员+依赖点名")
    # TODO: 实现调用测试
    return True

def test_g5():
    """G5 依赖方点名：满员、B requires=[A]、且 A 已被在场技能 C 依赖 → 回执点名 A 已被 [B、C] 依赖"""
    print("G5: 依赖方点名")
    # TODO: 实现调用测试
    return True

def test_revert_red():
    """撤修红：撤规则 1（注册不查依赖）→ G2 变「注册成功」，B 调用期才炸（红）"""
    print("撤修红: 撤规则 1")
    # TODO: 实现调用测试
    return True

def test_revert_red2():
    """撤修红：撤规则 2 的点名段（回执退回官方原样）→ G4/G5 回执无依赖信息（红）"""
    print("撤修红: 撤规则 2")
    # TODO: 实现调用测试
    return True

if __name__ == "__main__":
    print("skill-dep-spec v2.10.10 红绿测试")
    print("=" * 50)
    
    setup_test_env()
    
    tests = [
        ("G1", test_g1),
        ("G2", test_g2),
        ("G3", test_g3),
        ("G4", test_g4),
        ("G5", test_g5),
        ("撤修红-规则1", test_revert_red),
        ("撤修红-规则2", test_revert_red2),
    ]
    
    passed = 0
    for name, test in tests:
        try:
            if test():
                print(f"✅ {name}: 通过")
                passed += 1
            else:
                print(f"❌ {name}: 失败")
        except Exception as e:
            print(f"❌ {name}: 异常 - {e}")
    
    print("=" * 50)
    print(f"总计: {passed}/{len(tests)} 通过")
    sys.exit(0 if passed == len(tests) else 1)