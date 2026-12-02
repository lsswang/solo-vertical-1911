"""模拟送股清分柜 —— 单元与验收测试（标准库 unittest，无第三方依赖）。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from clearing import scenarios as S
from clearing.allocation import build_batch
from clearing.counter import SeparatedCounter, SharedCounter
from clearing.ledger import reconcile
from clearing.matching import process_order, ticket_fill_feasible
from clearing.models import (
    BuyTicket,
    Customer,
    Nominee,
    SellOrder,
    Trade,
    TradeLeg,
)
from clearing.store import Store
from clearing.vouchers import (
    deliver_voucher,
    issue_vouchers,
    pump_entrance,
    verify_voucher,
)


class AllocationAnchorTests(unittest.TestCase):
    def test_canonical_base_numbers(self):
        case = S.run_case_base()
        failed = [c for c in case.checks if not c.passed]
        self.assertEqual(failed, [], [f"{c.label}: 期望 {c.expected} 实际 {c.actual}" for c in failed])
        self.assertTrue(case.ok)

    def test_transfer_before_close(self):
        case = S.run_case_transfer()
        failed = [c for c in case.checks if not c.passed]
        self.assertEqual(failed, [], [f"{c.label}: 期望 {c.expected} 实际 {c.actual}" for c in failed])

    def test_min_two_blocks_one_share(self):
        case = S.run_case_min_two()
        self.assertTrue(case.ok)
        store = case.store
        yi = store.get_orders(S.BATCH_A)[0]
        self.assertEqual(yi.filled, 0)

    def test_dual_path_equivalence_and_blocking(self):
        case = S.run_case_dual()
        failed = [c for c in case.checks if not c.passed]
        self.assertEqual(failed, [], [f"{c.label}: 期望 {c.expected} 实际 {c.actual}" for c in failed])
        self.assertEqual(case.extra["diffs"], [])

    def test_b2_tie_late_and_reopen(self):
        with tempfile.TemporaryDirectory() as d:
            case = S.run_case_b2_reopen(d)
            failed = [c for c in case.checks if not c.passed]
            self.assertEqual(failed, [], [f"{c.label}: 期望 {c.expected} 实际 {c.actual}" for c in failed])
            # 真正的新进程式重开
            reopened = Store.open(d)
            rep = reconcile(reopened, S.BATCH_B2)
            self.assertTrue(rep["ok"], rep["problems"])
            self.assertEqual(rep["unsold_total"], 1)
            self.assertEqual(str(rep["cash_total"]), "9")

    def test_odd_lot_rule_case(self):
        case = S.run_odd_lot_case()
        self.assertTrue(case.ok)


class MatchingRuleTests(unittest.TestCase):
    def test_price_priority_then_arrival_tie(self):
        tickets = [
            BuyTicket("T-LOW", 2, "7", 5, False, 1),
            BuyTicket("T-HI", 1, "8", 1, False, 1),
            BuyTicket("T-TIE-LATE", 3, "7", 1, False, 1),
            BuyTicket("T-TIE-EARLY", 0, "7", 1, False, 1),
        ]
        fills = []
        order = SellOrder("O1", 1, "C1", cap=3, min_price="6")
        produced = process_order(order, tickets, fills, {}, allocated=3,
                                 batch_no="B", now="t", mode="SHARED")
        self.assertEqual([f.ticket_id for f in produced],
                         ["T-HI", "T-TIE-EARLY", "T-LOW"])
        self.assertEqual([f.qty for f in produced], [1, 1, 1])

    def test_minimum_quantity_blocks(self):
        t = BuyTicket("K2", 1, "7", 5, False, 2)
        self.assertFalse(ticket_fill_feasible(t, 1))
        self.assertTrue(ticket_fill_feasible(t, 2))
        # 客户只有 1 股、买券起卖量 2：实际撮合时 qty=min(1,5)=1 不满足最小量
        t1 = BuyTicket("K2-ONE", 1, "7", 1, False, 2)
        fills = []
        order = SellOrder("O1", 1, "C1", cap=1, min_price="6")
        produced = process_order(order, [t1], fills, {}, allocated=1,
                                 batch_no="B", now="t", mode="SHARED")
        self.assertEqual(produced, [])
        self.assertEqual(order.status, "PROCESSED")
        self.assertEqual(order.filled, 0)
        self.assertEqual(t1.remaining, 1)

    def test_odd_one_concession(self):
        t = BuyTicket("K-ODD", 1, "5", 1, True, 10)
        self.assertTrue(ticket_fill_feasible(t, 1))
        self.assertFalse(ticket_fill_feasible(t, 2))  # 特批只覆盖零散一股
        fills = []
        order = SellOrder("O1", 1, "C1", cap=1, min_price="5")
        produced = process_order(order, [t], fills, {}, allocated=1,
                                 batch_no="B", now="t", mode="SHARED")
        self.assertEqual(len(produced), 1)
        self.assertEqual(produced[0].net_cash, "5")

    def test_client_cap_and_allocation_limits(self):
        tickets = [BuyTicket("K", 1, "10", 10, False, 1)]
        fills = []
        order = SellOrder("O1", 1, "C1", cap=2, min_price="0")
        process_order(order, tickets, fills, {}, allocated=5,
                      batch_no="B", now="t", mode="SHARED")
        self.assertEqual(sum(f.qty for f in fills), 2)  # 上限 2
        self.assertEqual(tickets[0].remaining, 8)


class HeadOfLineBlockingTests(unittest.TestCase):
    def _store_three_clients(self) -> Store:
        store = Store()
        store.add_nominee(Nominee("N1", "名义"))
        for cid, seq in [("C1", 1), ("C2", 2), ("C3", 3)]:
            store.add_customer(Customer(cid, cid, seq, "N1"))
        store.add_trade(Trade("T1", "2026-11-01", "2026-11-02", [
            TradeLeg("C1", 1), TradeLeg("C2", 1), TradeLeg("C3", 1)]))
        batch = build_batch("B-HOL", "2026-12-01", 1, 1,
                            list(store.customers.values()), list(store.nominees.values()),
                            store.trades, "t")
        from clearing.allocation import approve_batch
        approve_batch(batch, "t")
        store.put_batch(batch)
        store.set_tickets("B-HOL", [BuyTicket("K-COMP", 1, "10", 3, False, 1)])
        for seq, cid in enumerate(["C1", "C2", "C3"], start=1):
            store.add_order_for_batch("B-HOL", SellOrder(
                f"O-{cid}", seq, cid, cap=1, min_price="0"))
        return store

    def test_later_order_cannot_bypass_missing_voucher(self):
        store = self._store_three_clients()
        batch = store.get_batch("B-HOL")
        issue_vouchers(store, batch, "t")
        counter = SeparatedCounter(store, "B-HOL")
        # 只到 C1（队首）与 C3（后来者）的凭单；C2 凭单未到
        for cid in ("C1", "C3"):
            deliver_voucher(store, f"V-B-HOL-{cid}", "t")
        pump_entrance(store, counter, "t")

        fills = counter.run_all("t")
        self.assertEqual([f.customer_id for f in fills], ["C1"])
        orders = {o.customer_id: o for o in store.get_orders("B-HOL")}
        self.assertEqual(orders["C1"].status, "PROCESSED")
        self.assertEqual(orders["C2"].status, "WAIT_VOUCHER")
        self.assertEqual(orders["C3"].status, "PENDING")  # 被队首挡住，即便凭单已到
        self.assertEqual(store.get_tickets("B-HOL")[0].remaining, 2)

        # C2 凭单到柜后，队列按原顺序全部完成
        deliver_voucher(store, "V-B-HOL-C2", "t")
        pump_entrance(store, counter, "t")
        fills2 = counter.run_all("t")
        self.assertEqual([f.customer_id for f in fills2], ["C2", "C3"])
        self.assertEqual(store.get_tickets("B-HOL")[0].remaining, 0)
        self.assertTrue(reconcile(store, "B-HOL")["ok"])

    def test_shared_counter_uses_approved_table_directly(self):
        store = self._store_three_clients()
        counter = SharedCounter(store, "B-HOL")
        fills = counter.run_all("t")
        self.assertEqual([f.customer_id for f in fills], ["C1", "C2", "C3"])
        self.assertTrue(reconcile(store, "B-HOL")["ok"])


class VoucherSealTests(unittest.TestCase):
    def test_tampered_voucher_fails_verification(self):
        store = Store()
        store.add_nominee(Nominee("N1", "名义"))
        store.add_customer(Customer("C1", "甲", 1, "N1"))
        batch = build_batch("B-V", "2026-12-01", 2, 3,
                            list(store.customers.values()), list(store.nominees.values()),
                            [], "t")
        from clearing.allocation import approve_batch
        approve_batch(batch, "t")
        store.put_batch(batch)
        vs = issue_vouchers(store, batch, "t")
        v = vs[0]
        self.assertTrue(verify_voucher(v))
        v.allocated += 1
        self.assertFalse(verify_voucher(v))


class DemoAllCasesTests(unittest.TestCase):
    def test_every_case_ok(self):
        cases = S.run_all_cases()
        self.assertEqual(len(cases), 6)
        for case in cases:
            with self.subTest(case=case.key):
                bad = [f"{c.label}({c.expected}!={c.actual})" for c in case.checks if not c.passed]
                self.assertEqual(bad, [], f"{case.key} 失败: {bad}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
