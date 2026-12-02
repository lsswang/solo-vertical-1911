#!/usr/bin/env bash
# 一键冒烟：单元测试 + 全场景演示 + 两进程 seed/reopen + 基准 CLI 小例
set -euo pipefail
cd "$(dirname "$0")/.."

echo "== 1/4 单元测试 =="
python3 run.py test

echo "== 2/4 全流程验收演示（题目全部数值锚点） =="
python3 run.py demo > /tmp/clearing-demo.txt
grep -q "断言检查 105/105 通过" /tmp/clearing-demo.txt
grep -q "总体结果: ✅ 全部验收通过" /tmp/clearing-demo.txt
echo "demo OK -> /tmp/clearing-demo.txt"

echo "== 3/4 两进程：seed-b2 -> reopen 对照 =="
rm -rf /tmp/clearing-smoke-b2
python3 run.py seed-b2 --data /tmp/clearing-smoke-b2 >/dev/null
python3 run.py reopen --data /tmp/clearing-smoke-b2 > /tmp/clearing-reopen.txt
grep -q "核对结论: ✅ 全部平衡" /tmp/clearing-reopen.txt
grep -q "收盘款合计 9 元" /tmp/clearing-reopen.txt
echo "reopen OK"

echo "== 4/4 基准 CLI：乙 1 股 @7 实收 7 =="
rm -rf /tmp/clearing-smoke-canon
python3 run.py init-canonical --data /tmp/clearing-smoke-canon >/dev/null
python3 run.py add-order --data /tmp/clearing-smoke-canon --batch B-20261201-01 \
  --customer C-YI --cap 1 --min-price 6 >/dev/null
python3 run.py run-shared --data /tmp/clearing-smoke-canon --batch B-20261201-01 \
  > /tmp/clearing-canon.txt
grep -q "实收盘款     : 7 元" <(python3 run.py query C-YI --batch B-20261201-01 \
  --data /tmp/clearing-smoke-canon)
echo "canonical OK"

echo
echo "ALL SMOKE CHECKS PASSED"
