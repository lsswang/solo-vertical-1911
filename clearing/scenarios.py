"""脚本化验收场景（题目全部数值锚点 + 双柜交接演练 + 重开对照）。

每个 ``run_case_*`` 返回 :class:`CaseResult`，既被 ``python run.py demo``
渲染成中文演练报告，也被 ``tests/`` 单元测试直接断言。
"""
from __future__ import annotations

import tempfile
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

from .allocation import approve_batch, build_batch
from .counter import SeparatedCounter, SharedCounter
from .ledger import compare_paths, customer_ledger, path_report, reconcile
from .models import (
    BuyTicket,
    Customer,
    Nominee,
    SellOrder,
    Trade,
    TradeLeg,
)
from .store import Store
from .vouchers import (
    deliver_voucher,
    issue_vouchers,
    pause_entrance,
    pump_entrance,
    resume_entrance,
    verify_voucher,
)

T_RECORD_A = "2026-12-01"
T_CLOSE = "2026-12-01T17:30:00"
T_VOUCHER = "2026-12-01T18:00:00"
T_TRADE = "2026-12-02T09:35:00"

BATCH_A = "B-20261201-01"
BATCH_DUAL = "B-20261201-DUAL"
BATCH_B2 = "B-20261205-02"


@dataclass
class Check:
    label: str
    expected: str
    actual: str
    passed: bool


@dataclass
class CaseResult:
    key: str
    title: str
    ok: bool
    checks: list[Check] = field(default_factory=list)
    store: Store | None = None
    batch_no: str | None = None
    extra: dict = field(default_factory=dict)

    def expect(self, label: str, expected, actual) -> bool:
        if isinstance(expected, Decimal) or isinstance(actual, Decimal):
            passed = Decimal(str(expected)) == Decimal(str(actual))
        else:
            passed = expected == actual
        self.checks.append(Check(label, str(expected), str(actual), passed))
        self.ok = self.ok and passed
        return passed


# ---------------------------------------------------------------- 场景一：基准

def seed_canonical(root: str | None = None, *, transfer: bool = False,
                    min_two: bool = False) -> Store:
    """登记日末甲 2 股、乙 1 股，每 3 股派 2 股的基准名簿。"""
    store = Store(root)
    store.add_nominee(Nominee("N1", "华信名义户"))
    store.add_customer(Customer("C-JIA", "甲", 1, "N1"))
    store.add_customer(Customer("C-YI", "乙", 2, "N1"))

    # 交易日与交割日双双存档；均在登记日前/当日闭市前交割
    store.add_trade(Trade(
        "T-001", "2026-11-20", "2026-11-21",
        [TradeLeg("C-JIA", 2)], "甲买入 2 股，已交割"))
    store.add_trade(Trade(
        "T-002", "2026-11-25", "2026-11-26",
        [TradeLeg("C-YI", 1)], "乙买入 1 股，已交割"))
    if transfer:
        # 那一股从乙到甲的过户赶在闭市前完成：交易日 11-30，交割日=登记日
        store.add_trade(Trade(
            "T-003", "2026-11-30", T_RECORD_A,
            [TradeLeg("C-YI", -1), TradeLeg("C-JIA", 1)],
            "乙的 1 股过户给甲，登记日当日闭市前完成交割"))

    batch = build_batch(
        BATCH_A, T_RECORD_A, 2, 3,
        list(store.customers.values()), list(store.nominees.values()),
        store.trades, "2026-12-01T17:00:00",
        note="每三股派二股教学会次",
    )
    approve_batch(batch, T_CLOSE)
    store.put_batch(batch)

    if min_two:
        ticket = BuyTicket("K-7", 1, "7", 1, False, 2,
                           memo="七元买券；本次仅把合格买券起卖量订为 2 股")
    else:
        ticket = BuyTicket("K-7", 1, "7", 1, False, 1,
                           memo="七元实盘买券，收一股（起卖量 1）")
    store.set_tickets(BATCH_A, [ticket])
    store.save()
    return store


def run_case_base() -> CaseResult:
    """题目基准：甲乙各得一股；乙全卖、最低 6 元；7 元收一股买券 → 乙实收 7。"""
    case = CaseResult("base", "情景一｜基准送股与乙卖一股收七元", True)
    store = seed_canonical()
    case.store, case.batch_no = store, BATCH_A
    batch = store.get_batch(BATCH_A)

    jia = batch.row_for("C-JIA")
    yi = batch.row_for("C-YI")
    nom = batch.nominees[0]
    case.expect("名义户合计持股", 3, nom.total_holding)
    case.expect("名义户精确获派", "2", str(nom.exact_total))
    case.expect("发行人实收（合计向下取整）", 2, nom.issuer_new)
    case.expect("补整池=实收-整数落实", 1, nom.rounding_pool)
    case.expect("甲精确获派", "4/3", jia.exact_text())
    case.expect("甲分数余数", "1/3", jia.rem_text())
    case.expect("甲整数部分", 1, jia.integer_part)
    case.expect("甲补整顺位", 2, jia.rank)
    case.expect("甲实名获派", 1, jia.allocated)
    case.expect("乙精确获派", "2/3", yi.exact_text())
    case.expect("乙分数余数", "2/3", yi.rem_text())
    case.expect("乙整数部分", 0, yi.integer_part)
    case.expect("乙补整顺位（余数最大）", 1, yi.rank)
    case.expect("乙获得逐股补整", 1, yi.rounding_share)
    case.expect("乙实名获派", 1, yi.allocated)

    store.add_order_for_batch(BATCH_A, SellOrder(
        "O-YI-1", 1, "C-YI", cap=1, min_price="6",
        note="乙委托全卖，最低含费到手价 6 元"))
    counter = SharedCounter(store, BATCH_A)
    fills = counter.run_all(T_TRADE)
    case.expect("成交笔数", 1, len(fills))
    if fills:
        f = fills[0]
        case.expect("成交买券", "K-7", f.ticket_id)
        case.expect("成交数量", 1, f.qty)
        case.expect("成交单价", "7", f.price)
        case.expect("手续费", "0", f.fee)
        case.expect("乙实收盘款", "7", f.net_cash)
    yi_led = customer_ledger(store, BATCH_A, "C-YI")
    jia_led = customer_ledger(store, BATCH_A, "C-JIA")
    case.expect("乙重查-新股", 1, yi_led.new_shares)
    case.expect("乙重查-已卖", 1, yi_led.sold_shares)
    case.expect("乙重查-未售", 0, yi_led.unsold_shares)
    case.expect("乙重查-实收盘款", "7", str(yi_led.cash))
    case.expect("甲未委托-新股", 1, jia_led.new_shares)
    case.expect("甲未委托-已卖", 0, jia_led.sold_shares)
    case.expect("甲未委托-现金", "0", str(jia_led.cash))
    case.expect("买券剩余量", 0, store.get_tickets(BATCH_A)[0].remaining)
    rep = reconcile(store, BATCH_A)
    case.expect("关账核对全部平衡", True, rep["ok"])
    case.extra["reconcile"] = rep
    return case


# ---------------------------------------------------------------- 场景二：过户先完成

def run_case_transfer() -> CaseResult:
    """那一股乙→甲过户闭市前完成：乙不能卖，甲获两股。"""
    case = CaseResult("transfer", "情景二｜过户赶在闭市前完成：乙不能卖，甲获两股", True)
    store = seed_canonical(transfer=True)
    case.store, case.batch_no = store, BATCH_A
    batch = store.get_batch(BATCH_A)
    jia, yi = batch.row_for("C-JIA"), batch.row_for("C-YI")

    case.expect("T-003 视为已交割入名簿", [], batch.excluded_trades)
    case.expect("甲登记日名簿股数", 3, jia.holding)
    case.expect("乙登记日名簿股数", 0, yi.holding)
    case.expect("甲精确获派", "2", jia.exact_text())
    case.expect("甲实名获派两股", 2, jia.allocated)
    case.expect("乙实名获派", 0, yi.allocated)
    case.expect("补整池为 0", 0, batch.nominees[0].rounding_pool)

    store.add_order_for_batch(BATCH_A, SellOrder(
        "O-YI-1", 1, "C-YI", cap=1, min_price="6",
        note="乙仍下全卖单，但名簿已无其股份"))
    counter = SharedCounter(store, BATCH_A)
    fills = counter.run_all(T_TRADE)
    order = store.get_orders(BATCH_A)[0]
    case.expect("乙委托成交笔数", 0, len(fills))
    case.expect("乙委托被归属校验拒绝", "REJECTED", order.status)
    case.expect("拒绝原因含本次获派为零", True, "获派 0" in order.reject_reason)
    yi_led = customer_ledger(store, BATCH_A, "C-YI")
    jia_led = customer_ledger(store, BATCH_A, "C-JIA")
    case.expect("乙不能卖-新股", 0, yi_led.new_shares)
    case.expect("乙不能卖-已卖", 0, yi_led.sold_shares)
    case.expect("乙不能卖-现金", "0", str(yi_led.cash))
    case.expect("甲获两股-新股", 2, jia_led.new_shares)
    case.expect("甲获两股-已卖", 0, jia_led.sold_shares)
    case.expect("七元买券仍未动用", 1, store.get_tickets(BATCH_A)[0].remaining)
    case.expect("关账核对全部平衡", True, reconcile(store, BATCH_A)["ok"])
    return case


# ---------------------------------------------------------------- 场景三：起卖量两股

def run_case_min_two() -> CaseResult:
    """恢复原名簿，只把合格买券起卖量订为 2：乙留股一、实收零。"""
    case = CaseResult("min_two", "情景三｜买券起卖量订为两股：乙留股一、实收零", True)
    store = seed_canonical(min_two=True)
    case.store, case.batch_no = store, BATCH_A
    ticket = store.get_tickets(BATCH_A)[0]
    case.expect("买券起卖量", 2, ticket.round_lot_min)
    case.expect("买券剩余量", 1, ticket.remaining)

    store.add_order_for_batch(BATCH_A, SellOrder(
        "O-YI-1", 1, "C-YI", cap=1, min_price="6",
        note="乙全卖 1 股，最低价 6"))
    counter = SharedCounter(store, BATCH_A)
    fills = counter.run_all(T_TRADE)
    order = store.get_orders(BATCH_A)[0]
    case.expect("最小量不满足→无成交", 0, len(fills))
    case.expect("委托已处理但零成交", "PROCESSED", order.status)
    yi_led = customer_ledger(store, BATCH_A, "C-YI")
    case.expect("乙留股一-新股", 1, yi_led.new_shares)
    case.expect("乙留股一-已卖", 0, yi_led.sold_shares)
    case.expect("乙留股一-未售", 1, yi_led.unsold_shares)
    case.expect("乙实收零", "0", str(yi_led.cash))
    case.expect("买券余额仍是 1（未消耗）", 1, store.get_tickets(BATCH_A)[0].remaining)
    case.expect("关账核对全部平衡", True, reconcile(store, BATCH_A)["ok"])
    return case


# ---------------------------------------------------------------- 场景四：双柜对照 + 入口暂停阻塞

def seed_dual_store(root: str | None = None) -> Store:
    """与基准同名簿同比例，但加入甲的第二张委托与第二张竞争买券。

    来单序：#1 乙（1 股，底价 6）；#2 甲（1 股，底价 0）。
    买券：K1 七元 1 股（起卖 1）；K2 六元 2 股（起卖 1）。
    """
    store = Store(root)
    store.add_nominee(Nominee("N1", "华信名义户"))
    store.add_customer(Customer("C-JIA", "甲", 1, "N1"))
    store.add_customer(Customer("C-YI", "乙", 2, "N1"))
    store.add_trade(Trade("T-001", "2026-11-20", "2026-11-21",
                          [TradeLeg("C-JIA", 2)]))
    store.add_trade(Trade("T-002", "2026-11-25", "2026-11-26",
                          [TradeLeg("C-YI", 1)]))
    batch = build_batch(BATCH_DUAL, T_RECORD_A, 2, 3,
                        list(store.customers.values()), list(store.nominees.values()),
                        store.trades, "2026-12-01T17:00:00",
                        note="双柜交接演练批次")
    approve_batch(batch, T_CLOSE)
    store.put_batch(batch)
    store.set_tickets(BATCH_DUAL, [
        BuyTicket("K-7", 1, "7", 1, False, 1, memo="七元收一股"),
        BuyTicket("K-6", 2, "6", 2, False, 1, memo="六元两张"),
    ])
    store.add_order_for_batch(BATCH_DUAL, SellOrder(
        "O-YI-1", 1, "C-YI", 1, "6", note="乙先来单，全卖，底价6"))
    store.add_order_for_batch(BATCH_DUAL, SellOrder(
        "O-JIA-2", 2, "C-JIA", 1, "0", note="甲后来单，全卖，底价0"))
    store.save()
    return store


def run_case_dual() -> CaseResult:
    """同一批次：共用柜面直接办；分柜入口首次暂停且乙凭单未到 → 队首阻塞；
    凭单到柜后两条路结果完全一致。"""
    case = CaseResult("dual", "情景四｜共用柜面 vs 分柜凭单：暂停交接、队首阻塞与等价", True)
    case.batch_no = BATCH_DUAL

    # ---- 路径 A：共用柜面，按已核准表直接办理
    shared = seed_dual_store()
    sc = SharedCounter(shared, BATCH_DUAL)
    s_fills = sc.run_all("2026-12-02T09:30:00", step_prefix="shared")
    s_report = path_report(shared, BATCH_DUAL, "SHARED")
    case.expect("共用路径成交笔数", 2, len(s_fills))
    yi_s = customer_ledger(shared, BATCH_DUAL, "C-YI")
    jia_s = customer_ledger(shared, BATCH_DUAL, "C-JIA")
    case.expect("共用-乙成交券/价/量", "K-7@7x1",
                f"{yi_s.fills[0].ticket_id}@{yi_s.fills[0].price}x{yi_s.fills[0].qty}")
    case.expect("共用-乙现金", "7", str(yi_s.cash))
    case.expect("共用-甲成交券/价/量", "K-6@6x1",
                f"{jia_s.fills[0].ticket_id}@{jia_s.fills[0].price}x{jia_s.fills[0].qty}")
    case.expect("共用-甲现金", "6", str(jia_s.cash))

    # ---- 路径 B：分柜，清分中心签发全部凭单
    split = seed_dual_store()
    batch_d = split.get_batch(BATCH_DUAL)
    vouchers = issue_vouchers(split, batch_d, T_VOUCHER)
    case.expect("签发凭单数（全体子户）", 2, len(vouchers))
    v_yi = split.voucher_for_customer_batch("C-YI", BATCH_DUAL)
    v_jia = split.voucher_for_customer_batch("C-JIA", BATCH_DUAL)
    case.expect("乙凭单记载获派/顺位", "1/#1", f"{v_yi.allocated}/#{v_yi.rank}")
    case.expect("甲凭单记载获派/顺位", "1/#2", f"{v_jia.allocated}/#{v_jia.rank}")
    case.expect("凭单封印非空且验签通过", True,
                all(verify_voucher(v) for v in vouchers))

    counter = SeparatedCounter(split, BATCH_DUAL)

    # ---- 首次暂停本地发券交接入口；甲凭单已到入口托盘，乙凭单还未到
    pause_entrance(split)
    deliver_voucher(split, v_jia.voucher_id, "2026-12-01T18:10:00")
    accepted_while_paused = pump_entrance(split, counter, "2026-12-01T18:11:00")
    case.expect("入口暂停时签收数", 0, len(accepted_while_paused))
    case.expect("甲凭单停在入口", "AT_ENTRANCE",
                split.get_voucher(v_jia.voucher_id).status)
    case.expect("柜面尚未签收任何凭单", 0, len(counter.accepted_vouchers))

    # ---- 柜面按正式来单序推进：队首乙无凭单 → 整队阻塞，甲不得越位
    blocked_fills = counter.run_all("2026-12-02T09:30:00", step_prefix="split-wait")
    o_yi = split.get_orders(BATCH_DUAL)[0]
    o_jia = split.get_orders(BATCH_DUAL)[1]
    case.expect("阻塞阶段成交笔数", 0, len(blocked_fills))
    case.expect("队首乙委托状态", "WAIT_VOUCHER", o_yi.status)
    case.expect("后来的甲委托仍排队（未越位处理）", "PENDING", o_jia.status)
    case.expect("竞争买券 K-7 未被消耗", 1,
                [t for t in split.get_tickets(BATCH_DUAL) if t.ticket_id == "K-7"][0].remaining)
    k6 = [t for t in split.get_tickets(BATCH_DUAL) if t.ticket_id == "K-6"][0]
    case.expect("竞争买券 K-6 余额不变", 2, k6.remaining)
    case.expect("阻塞阶段无成交台账", 0, len(split.get_fills(BATCH_DUAL)))

    # 抓取阻塞瞬间的队列/买券快照，供演练报告如实回放
    case.extra["blocked_orders"] = [
        {"order_seq": o.order_seq, "order_id": o.order_id, "customer_id": o.customer_id,
         "status": o.status, "filled": o.filled}
        for o in split.get_orders(BATCH_DUAL)
    ]
    case.extra["blocked_tickets"] = [
        {"ticket_id": t.ticket_id, "price": t.price, "remaining": t.remaining,
         "round_lot_min": t.round_lot_min, "allow_odd_one": t.allow_odd_one}
        for t in split.get_tickets(BATCH_DUAL)
    ]

    # ---- 乙凭单到柜；恢复入口，统一签收，继续同一顺序
    deliver_voucher(split, v_yi.voucher_id, "2026-12-02T09:40:00")
    resume_entrance(split)
    accepted = pump_entrance(split, counter, "2026-12-02T09:41:00")
    case.expect("恢复后签收凭单数（甲+乙）", 2, len(accepted))
    final_fills = counter.run_all("2026-12-02T09:42:00", step_prefix="split-go")
    case.expect("凭单到柜后成交笔数", 2, len(final_fills))

    d_report = path_report(split, BATCH_DUAL, "SPLIT")
    diffs = compare_paths(s_report, d_report)
    case.expect("两条路径标准化报告完全一致", [], diffs)
    case.extra["shared_report"] = s_report
    case.extra["split_report"] = d_report
    case.extra["diffs"] = diffs
    case.store = split
    case.extra["split_store"] = split
    case.extra["shared_store"] = shared
    case.ok = case.ok and reconcile(split, BATCH_DUAL)["ok"]
    return case


# ---------------------------------------------------------------- 场景五：两名义户同余数 + 迟到交割 + 重开对照

B2_CUSTOMERS = [
    Customer("C-JIA", "甲", 1, "N1"),
    Customer("C-BING", "丙", 2, "N1"),
    Customer("C-WU", "戊", 5, "N1"),
    Customer("C-YI", "乙", 3, "N2"),
    Customer("C-DING", "丁", 4, "N2"),
]


def seed_b2(root: str | Path | None = None) -> Store:
    """第二个会次：两个名义户各有一对同余数子户；一笔迟到交割被排除；
    分柜凭单交售股柜后成交；结果落盘以便重开对照。"""
    store = Store(str(root) if root is not None else None)
    store.add_nominee(Nominee("N1", "华信名义户"))
    store.add_nominee(Nominee("N2", "安达名义户"))
    for c in B2_CUSTOMERS:
        store.add_customer(c)

    # 每两股派一股（比例 1/2）
    store.add_trade(Trade("T-B2-1", "2026-11-24", "2026-11-25",
                          [TradeLeg("C-JIA", 1)], "甲持仓 1 股已交割"))
    store.add_trade(Trade("T-B2-2", "2026-11-24", "2026-11-25",
                          [TradeLeg("C-BING", 1)], "丙持仓 1 股已交割"))
    store.add_trade(Trade("T-B2-3", "2026-11-26", "2026-11-27",
                          [TradeLeg("C-YI", 1)], "乙持仓 1 股已交割"))
    store.add_trade(Trade("T-B2-4", "2026-11-26", "2026-11-27",
                          [TradeLeg("C-DING", 1)], "丁持仓 1 股已交割"))
    # 迟到交割：12-04 成交，12-08 才交割；登记日 12-05 日末闭市时未交割
    store.add_trade(Trade(
        "T-LATE", "2026-12-04", "2026-12-08",
        [TradeLeg("C-BING", -1), TradeLeg("C-WU", 1)],
        "丙→戊 1 股过户，交割日晚于登记日，本次名簿排除"))

    batch = build_batch(
        BATCH_B2, "2026-12-05", 1, 2,
        list(store.customers.values()), list(store.nominees.values()),
        store.trades, "2026-12-05T17:00:00",
        note="两名义户同余数 + 迟到交割会次",
    )
    approve_batch(batch, "2026-12-05T17:30:00")
    store.put_batch(batch)

    store.set_tickets(BATCH_B2, [
        BuyTicket("K-B2-1", 1, "9", 1, False, 1, memo="九元 1 股"),
        BuyTicket("K-B2-2", 2, "6", 2, False, 2, memo="六元 2 股，整批起卖 2"),
        BuyTicket("K-B2-3", 3, "6", 1, True, 10, memo="六元 1 股；整批 10 但允许零散一股"),
    ])
    # 来单序：甲、乙（各获 1 股，底价均 7），丙、丁（本次获派 0，仍下单验证归属）
    store.add_order_for_batch(BATCH_B2, SellOrder(
        "O-B2-1", 1, "C-JIA", 1, "7", note="甲全卖，最低到手 7"))
    store.add_order_for_batch(BATCH_B2, SellOrder(
        "O-B2-2", 2, "C-YI", 1, "7", note="乙全卖，最低到手 7"))
    store.add_order_for_batch(BATCH_B2, SellOrder(
        "O-B2-3", 3, "C-BING", 1, "0", note="丙与甲余数并列但登记序靠后，补整落空、获派 0"))
    store.add_order_for_batch(BATCH_B2, SellOrder(
        "O-B2-4", 4, "C-DING", 1, "0", note="丁未补到，获派 0"))

    # 分柜路径：签发 → 全部经入口到柜签收 → 按序办理
    issue_vouchers(store, batch, "2026-12-05T18:00:00")
    counter = SeparatedCounter(store, BATCH_B2)
    for v in store.vouchers_for_batch(BATCH_B2):
        deliver_voucher(store, v.voucher_id, "2026-12-05T18:05:00")
    pump_entrance(store, counter, "2026-12-05T18:10:00")
    counter.run_all("2026-12-06T09:35:00", step_prefix="b2-split")
    store.save()
    return store


def run_case_b2_reopen(data_dir: str | None = None) -> CaseResult:
    """构建 B2 并在“重开应用”（新 Store 实例读盘）后对照发券账与未售余额。"""
    case = CaseResult("b2", "情景五｜两名义户同余数、迟到交割，重开对照发券账与未售余额", True)
    root = data_dir or tempfile.mkdtemp(prefix="clearing-b2-")
    seed_b2(root)

    # 关键：用全新实例重开存档
    reopened = Store.open(root)
    case.store = reopened
    case.batch_no = BATCH_B2
    batch = reopened.get_batch(BATCH_B2)

    case.expect("迟到交易 T-LATE 被排除", ["T-LATE"], batch.excluded_trades)
    n1 = batch.nominee_for("N1")
    n2 = batch.nominee_for("N2")
    jia = batch.row_for("C-JIA")
    bing = batch.row_for("C-BING")
    wu = batch.row_for("C-WU")
    yi = batch.row_for("C-YI")
    ding = batch.row_for("C-DING")

    case.expect("N1 甲/丙余数同为 1/2", ("1/2", "1/2"), (jia.rem_text(), bing.rem_text()))
    case.expect("N1 平余数按登记序→甲顺位1", 1, jia.rank)
    case.expect("N1 丙顺位2未补到", 2, bing.rank)
    case.expect("N1 甲获1", 1, jia.allocated)
    case.expect("N1 丙获0", 0, bing.allocated)
    case.expect("N1 戊迟到交割未入簿-持股0", 0, wu.holding)
    case.expect("N1 补整池=1", 1, n1.rounding_pool)

    case.expect("N2 乙/丁余数同为 1/2", ("1/2", "1/2"), (yi.rem_text(), ding.rem_text()))
    case.expect("N2 平余数按登记序→乙顺位1", 1, yi.rank)
    case.expect("N2 丁顺位2", 2, ding.rank)
    case.expect("N2 乙获1", 1, yi.allocated)
    case.expect("N2 丁获0", 0, ding.allocated)

    rep = reconcile(reopened, BATCH_B2)
    case.expect("重开后关账核对平衡", True, rep["ok"])
    case.expect("发券账获派合计=2", 2, rep["voucher_allocated_total"])
    case.expect("已卖合计=1（甲@9）", 1, rep["sold_total"])
    case.expect("未售合计=1（乙底价7，6元券不合格）", 1, rep["unsold_total"])
    case.expect("收盘款合计=9", "9", str(rep["cash_total"]))

    jia_led = customer_ledger(reopened, BATCH_B2, "C-JIA")
    yi_led = customer_ledger(reopened, BATCH_B2, "C-YI")
    bing_led = customer_ledger(reopened, BATCH_B2, "C-BING")
    case.expect("重开-甲 新股1/已卖1/现金9", (1, 1, "9"),
                (jia_led.new_shares, jia_led.sold_shares, str(jia_led.cash)))
    case.expect("重开-乙 新股1/已卖0/未售1/现金0", (1, 0, 1, "0"),
                (yi_led.new_shares, yi_led.sold_shares, yi_led.unsold_shares, str(yi_led.cash)))
    case.expect("重开-丙 获派0委托被拒", "REJECTED",
                reopened.get_orders(BATCH_B2)[2].status)
    case.expect("重开-丁 获派0委托被拒", "REJECTED",
                reopened.get_orders(BATCH_B2)[3].status)
    k2 = [t for t in reopened.get_tickets(BATCH_B2) if t.ticket_id == "K-B2-2"][0]
    k3 = [t for t in reopened.get_tickets(BATCH_B2) if t.ticket_id == "K-B2-3"][0]
    case.expect("九元券被甲消耗至0", 0,
                 [t for t in reopened.get_tickets(BATCH_B2) if t.ticket_id == "K-B2-1"][0].remaining)
    case.expect("六元起卖2券余额2未动", 2, k2.remaining)
    case.expect("六元零散一股券余额1未动（价低不合格）", 1, k3.remaining)
    case.extra["reconcile"] = rep
    case.extra["root"] = root
    return case


def run_odd_lot_case() -> CaseResult:
    """补充：零散一股特批与整批最小量的直接对照（同一客户 1 股）。"""
    case = CaseResult("odd", "附加｜允许零散一股 vs 固定整批起卖量", True)
    for allow, min_qty, expect_fill, tag in [
        (True, 10, 1, "允许零散一股→1 股可成"),
        (False, 10, 0, "不允许且起卖量10→1 股不成"),
    ]:
        store = Store()
        store.add_nominee(Nominee("N1", "名义"))
        store.add_customer(Customer("C-X", "辛", 1, "N1"))
        store.add_trade(Trade("T-ODD-1", "2026-11-20", "2026-11-21",
                               [TradeLeg("C-X", 1)], "辛持仓 1 股已交割"))
        batch = build_batch("B-ODD", "2026-12-01", 1, 1,
                           list(store.customers.values()), list(store.nominees.values()),
                           store.trades, "t")
        approve_batch(batch, "t")
        store.put_batch(batch)
        store.set_tickets("B-ODD", [BuyTicket("K-O", 1, "5", 1, allow, min_qty)])
        store.add_order_for_batch("B-ODD", SellOrder("O-X", 1, "C-X", 1, "5"))
        SharedCounter(store, "B-ODD").run_all(T_TRADE)
        fills = store.get_fills("B-ODD")
        case.expect(tag, expect_fill, len(fills))
    return case


def run_all_cases(data_dir: str | None = None) -> list[CaseResult]:
    return [
        run_case_base(),
        run_case_transfer(),
        run_case_min_two(),
        run_case_dual(),
        run_odd_lot_case(),
        run_case_b2_reopen(data_dir),
    ]
