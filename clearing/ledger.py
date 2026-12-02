"""柜员重查、关账核对与两条柜面路径的结果对照。"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from .matching import cash_by_customer, sold_by_customer_map
from .models import Batch, Fill
from .store import Store
from .vouchers import verify_voucher


@dataclass
class CustomerLedger:
    customer_id: str
    name: str
    batch_no: str
    new_shares: int          # 本次获派（实名）
    rank: int | None         # 补整顺位
    sold_shares: int         # 已卖
    unsold_shares: int       # 未售（仍归该户）
    cash: Decimal            # 实收盘款（费 0）
    fills: list[Fill]


def customer_ledger(store: Store, batch_no: str, customer_id: str) -> CustomerLedger:
    batch = store.get_batch(batch_no)
    row = batch.row_for(customer_id)
    cust = store.customers.get(customer_id)
    fills = [f for f in store.get_fills(batch_no) if f.customer_id == customer_id]
    sold = sum(f.qty for f in fills)
    cash = cash_by_customer(fills).get(customer_id, Decimal("0"))
    allocated = row.allocated if row else 0
    return CustomerLedger(
        customer_id=customer_id,
        name=(cust.name if cust else customer_id),
        batch_no=batch_no,
        new_shares=allocated,
        rank=row.rank if row else None,
        sold_shares=sold,
        unsold_shares=allocated - sold,
        cash=cash,
        fills=fills,
    )


def all_customer_ledgers(store: Store, batch_no: str) -> list[CustomerLedger]:
    batch = store.get_batch(batch_no)
    return [customer_ledger(store, batch_no, r.customer_id) for r in batch.all_rows()]


def reconcile(store: Store, batch_no: str, expect_vouchers: bool | None = None) -> dict:
    """关账凭整份名簿生成的全套核对：发券账 ↔ 补整表 ↔ 成交 ↔ 余额 ↔ 买券守恒。

    ``expect_vouchers`` 为 None 时按本批次是否存在凭单自动判断：
    共用柜面路径不产生凭单，跳过发券账核对；分柜路径必须账表一致。
    """
    batch = store.get_batch(batch_no)
    problems: list[str] = []

    # 1) 补整表哈希
    from .allocation import check_table_hash
    if not check_table_hash(batch):
        problems.append("补整表哈希与内容不一致")
    if batch.status != "APPROVED":
        problems.append("补整表尚未核准")

    # 2) 凭单：每子户一张、验签通过、记载与表一致（仅分柜路径要求）
    vouchers = store.vouchers_for_batch(batch_no)
    if expect_vouchers is None:
        expect_vouchers = len(vouchers) > 0
    rows = batch.all_rows()
    if expect_vouchers:
        if len(vouchers) != len(rows):
            problems.append(f"凭单数 {len(vouchers)} ≠ 子户数 {len(rows)}")
        for v in vouchers:
            if not verify_voucher(v):
                problems.append(f"凭单 {v.voucher_id} 验签失败")
            row = batch.row_for(v.customer_id)
            if row is None:
                problems.append(f"凭单 {v.voucher_id} 对应客户不在名簿")
                continue
            if v.allocated != row.allocated or v.rank != row.rank or v.table_hash != batch.table_hash:
                problems.append(f"凭单 {v.voucher_id} 记载与补整表不一致")
    else:
        vouchers = []

    # 3) 每户：获派 = 已卖 + 未售；现金 = 成交净额合计
    ledgers = all_customer_ledgers(store, batch_no)
    for led in ledgers:
        if led.new_shares != led.sold_shares + led.unsold_shares:
            problems.append(
                f"客户 {led.name} 余额不平: 获派 {led.new_shares} != "
                f"已卖 {led.sold_shares} + 未售 {led.unsold_shares}"
            )
        expect_cash = sum((f.net_dec for f in led.fills), Decimal("0"))
        if led.cash != expect_cash:
            problems.append(f"客户 {led.name} 现金台账不平")

    # 4) 委托状态与成交数量
    for o in store.get_orders(batch_no):
        order_fills = [f for f in store.get_fills(batch_no) if f.order_id == o.order_id]
        if o.filled != sum(f.qty for f in order_fills):
            problems.append(f"委托 {o.order_id} 成交数与成交台账不一致")

    # 5) 权威买券守恒：原始量 = 当前剩余 + 本批次成交消耗
    fills = store.get_fills(batch_no)
    consumed: dict[str, int] = {}
    cash_total = Decimal("0")
    for f in fills:
        consumed[f.ticket_id] = consumed.get(f.ticket_id, 0) + f.qty
        cash_total += f.net_dec
    ticket_checks = []
    for t in store.get_tickets(batch_no):
        used = consumed.get(t.ticket_id, 0)
        ok = t.initial_qty == t.remaining + used
        ticket_checks.append(
            {
                "ticket_id": t.ticket_id,
                "price": t.price,
                "initial_qty": t.initial_qty,
                "remaining": t.remaining,
                "consumed": used,
                "ok": ok,
            }
        )
        if not ok:
            problems.append(
                f"买券 {t.ticket_id} 不守恒: 原始 {t.initial_qty} != "
                f"剩余 {t.remaining} + 成交 {used}"
            )

    sold_total = sum(led.sold_shares for led in ledgers)
    unsold_total = sum(led.unsold_shares for led in ledgers)
    allocated_total = sum(led.new_shares for led in ledgers)
    voucher_allocated_total = sum(v.allocated for v in vouchers)

    if allocated_total != sold_total + unsold_total:
        problems.append("全局：获派合计 ≠ 已卖合计 + 未售合计")
    if expect_vouchers and allocated_total != voucher_allocated_total:
        problems.append("发券账获派合计与补整表不一致")

    return {
        "batch_no": batch_no,
        "ok": not problems,
        "problems": problems,
        "expect_vouchers": expect_vouchers,
        "allocated_total": allocated_total,
        "voucher_allocated_total": voucher_allocated_total,
        "sold_total": sold_total,
        "unsold_total": unsold_total,
        "cash_total": cash_total,
        "ledgers": ledgers,
        "vouchers": vouchers,
        "ticket_checks": ticket_checks,
        "fills": fills,
    }


def path_report(store: Store, batch_no: str, mode: str) -> dict:
    """抽取一条柜面路径的标准化结果，用于两路径等价对照。"""
    batch = store.get_batch(batch_no)
    customers = []
    for row in sorted(batch.all_rows(), key=lambda r: r.reg_seq):
        led = customer_ledger(store, batch_no, row.customer_id)
        customers.append(
            {
                "customer_id": row.customer_id,
                "name": row.name,
                "allocated": row.allocated,
                "rank": row.rank,
                "sold": led.sold_shares,
                "unsold": led.unsold_shares,
                "cash": str(led.cash),
            }
        )
    fills = [
        {
            "fill_id": f.fill_id,
            "order_seq": f.order_seq,
            "customer_id": f.customer_id,
            "ticket_id": f.ticket_id,
            "qty": f.qty,
            "price": f.price,
            "net_cash": f.net_cash,
            "mode": f.mode,
        }
        for f in sorted(store.get_fills(batch_no), key=lambda f: f.fill_id)
    ]
    tickets = [
        {"ticket_id": t.ticket_id, "remaining": t.remaining}
        for t in sorted(store.get_tickets(batch_no), key=lambda t: t.ticket_id)
    ]
    orders = [
        {"order_id": o.order_id, "order_seq": o.order_seq, "status": o.status, "filled": o.filled}
        for o in store.get_orders(batch_no)
    ]
    return {"mode": mode, "customers": customers, "fills": fills, "tickets": tickets, "orders": orders}


def compare_paths(shared: dict, split: dict) -> list[str]:
    """逐字段比较两条路径，返回差异说明列表（空列表即完全一致）。"""
    diffs: list[str] = []
    s_cust = {c["customer_id"]: c for c in shared["customers"]}
    d_cust = {c["customer_id"]: c for c in split["customers"]}
    if set(s_cust) != set(d_cust):
        diffs.append(f"客户集合不同: {set(s_cust)} vs {set(d_cust)}")
    for cid in sorted(set(s_cust) & set(d_cust)):
        for key in ("allocated", "rank", "sold", "unsold", "cash"):
            if s_cust[cid][key] != d_cust[cid][key]:
                diffs.append(
                    f"客户 {cid} 字段 {key} 不一致: 共用={s_cust[cid][key]} "
                    f"分柜={d_cust[cid][key]}"
                )
    s_fills = [(f["order_seq"], f["customer_id"], f["ticket_id"], f["qty"], f["price"], f["net_cash"]) for f in shared["fills"]]
    d_fills = [(f["order_seq"], f["customer_id"], f["ticket_id"], f["qty"], f["price"], f["net_cash"]) for f in split["fills"]]
    if s_fills != d_fills:
        diffs.append(f"成交序列不一致:\n  共用={s_fills}\n  分柜={d_fills}")
    s_tk = {t["ticket_id"]: t["remaining"] for t in shared["tickets"]}
    d_tk = {t["ticket_id"]: t["remaining"] for t in split["tickets"]}
    if s_tk != d_tk:
        diffs.append(f"买券余额不一致: {s_tk} vs {d_tk}")
    return diffs
