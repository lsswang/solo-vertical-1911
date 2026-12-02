"""``python run.py demo`` 的全流程中文演练报告。"""
from __future__ import annotations

import sys

from . import scenarios as S
from .ledger import customer_ledger
from .report import header, render_batch_table, render_customer, render_reconcile, table


def _checks_block(case: S.CaseResult) -> str:
    rows = [
        [c.label, c.expected, c.actual, "PASS" if c.passed else "FAIL"]
        for c in case.checks
    ]
    return table(
        ["检查项", "期望", "实际", "结果"],
        [46, 20, 20, 6], rows,
        aligns=["l", "l", "l", "c"],
    )


def run_demo(data_dir: str | None = None, out=None) -> bool:
    out = out or sys.stdout
    w = lambda s="": out.write(s + "\n")

    w(header("托管研究室 · 模拟送股清分柜 —— 从零全流程验收演练", 92))
    w("口径：登记日设为日末；交易日与交割日归档；闭市时已交割整数股才入名簿。")
    w("清分：子户按有理数比例算精确获派 → 名义户合计向下取整（碎额作废）→")
    w("      先落实每户整数部分 → 名义户实收余量按分数余数降序逐股补整，平余数按事前登记顺序。")
    w("售股：按客户来单序，在合格且单价最优的买券上逐笔成交（同价按到件序），")
    w("      每笔同时满足买券最小量与客户余量；手续费固定 0；行情全部虚构。")
    w("双轨：共用柜面按核准表办理；分柜凭单经本地交件入口到柜，队首缺单则整队阻塞。")

    cases = S.run_all_cases(data_dir)
    all_ok = True

    for case in cases:
        all_ok = all_ok and case.ok
        w(header(f"{case.title}  [{'全部通过' if case.ok else '存在失败'}]", 92))
        w(_checks_block(case))

        if case.key == "base" and case.store is not None:
            w(render_batch_table(case.store.get_batch(case.batch_no)))
            w("")
            w(render_customer(customer_ledger(case.store, case.batch_no, "C-YI")))
            w("")
            w(render_customer(customer_ledger(case.store, case.batch_no, "C-JIA")))
            w("")
            w(render_reconcile(case.store, case.batch_no))

        elif case.key == "transfer" and case.store is not None:
            w(render_batch_table(case.store.get_batch(case.batch_no)))
            w("")
            w(render_customer(customer_ledger(case.store, case.batch_no, "C-YI")))
            w("")
            w(render_customer(customer_ledger(case.store, case.batch_no, "C-JIA")))

        elif case.key == "min_two" and case.store is not None:
            w(render_customer(customer_ledger(case.store, case.batch_no, "C-YI")))
            w("")
            w(render_reconcile(case.store, case.batch_no))

        elif case.key == "dual":
            w("")
            w("阻塞阶段现场快照（分柜：入口暂停且乙凭单未到，队首阻塞）：")
            bo = case.extra.get("blocked_orders", [])
            w(table(
                ["来单序", "委托", "客户", "状态", "已成交"],
                [8, 14, 12, 16, 8],
                [[str(o["order_seq"]), o["order_id"], o["customer_id"],
                  o["status"], str(o["filled"])] for o in bo],
                aligns=["r", "l", "l", "l", "r"],
            ))
            w("买券权威余额（阻塞期间原样未动）:")
            bt = case.extra.get("blocked_tickets", [])
            w(table(
                ["买券", "单价", "剩余量", "起卖量", "允许零散一股"],
                [10, 8, 8, 10, 14],
                [[t["ticket_id"], t["price"], str(t["remaining"]),
                  str(t["round_lot_min"]), "是" if t["allow_odd_one"] else "否"]
                 for t in bt],
                aligns=["l", "r", "r", "r", "c"],
            ))
            diffs = case.extra.get("diffs", [])
            w("")
            w(f"凭单到柜、输入相同后，共用柜面与分柜路径对照差异: "
              f"{'无差异 —— 新股/成交/现金/买券余额完全一致 ✅' if not diffs else diffs}")
            w("")
            split = case.extra["split_store"]
            w(render_reconcile(split, case.batch_no))

        elif case.key == "b2" and case.store is not None:
            w(f"持久化目录（可用 `python run.py reopen --data {case.extra['root']}` 再次重开）: "
              f"{case.extra['root']}")
            w(render_batch_table(case.store.get_batch(case.batch_no)))
            w("")
            w(render_reconcile(case.store, case.batch_no))

    total = sum(len(c.checks) for c in cases)
    passed = sum(1 for c in cases for ch in c.checks if ch.passed)
    w(header("演练结论", 92))
    w(f"断言检查 {passed}/{total} 通过；场景 {sum(1 for c in cases if c.ok)}/{len(cases)} 全部通过。")
    w("")
    w("题目锚点复核:")
    w("  1) 登记日末甲2乙1、每3股派2 → 名义户实收2，余数 乙2/3 > 甲1/3，")
    w("     整数落实 甲1、乙0，补整1股给乙 → 甲乙各得1股。")
    w("  2) 仅乙全卖、底价6，七元收一股买券满足全部约束 → 乙成交1股@7，实收7。")
    w("  3) 乙那1股过户闭市前完成（交割日=登记日）→ 名簿变为甲3乙0，")
    w("     甲获2股；乙本次获派0，委托被归属校验拒绝、不能卖。")
    w("  4) 原名簿不变、合格买券起卖量改为2 → 乙仅1股不满足最小量，")
    w("     无成交，乙留股1、实收盘款0。")
    w("  5) 同批次双柜演练：入口暂停+乙凭单未到 → 分柜队首阻塞，甲后来委托不得越位；")
    w("     凭单到柜后两条路径报告完全一致。")
    w("  6) 第二会次两名义户同余数（各 1/2）按事前登记序破平；迟到交割 T-LATE")
    w("     （交割 2026-12-08 > 登记 2026-12-05）排除名簿；重开应用后发券账与")
    w("     未售余额、成交、现金、买券守恒全部对照平衡。")
    w("")
    w("总体结果: " + ("✅ 全部验收通过" if all_ok else "❌ 存在未通过检查"))
    return all_ok
