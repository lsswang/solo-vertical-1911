#!/usr/bin/env python3
"""模拟送股清分柜 —— 程序入口。

用法:
    python run.py demo          # 运行题目全部验收场景并打印中文报告
    python run.py test          # 运行单元测试
    python run.py seed-b2       # 建立两名义户同余数+迟到交割会次并落盘
    python run.py reopen        # 重开存档对照发券账与未售余额
    python run.py --help        # 查看全部柜面命令
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from clearing.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
