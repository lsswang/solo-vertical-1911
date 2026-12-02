"""客户卖单与柜外实盘买券的逐笔撮合引擎（两条柜面路径共用同一内核）。

撮合口径
--------
* 客户委托按正式来单序（``order_seq``）逐户处理；
* 只在“合格”买券上成交：买券单价 >= 客户最低含费到手价（教学案费率 0）；
* 合格买券按单价最优（价高者得）排序，同价按买券到件顺序 ``arrival_seq``；
* 每笔成交数量 ``f = min(客户当前可卖余量, 买券剩余量)``，且必须同时满足
  买券最小量约束：
    - 普通情形 ``f >= ticket.round_lot_min``（固定整批起卖量）；
    - 若买券 ``allow_odd_one`` 且 ``f == 1``，允许“零散一股”特批，
      即使 1 < 整批起卖量；
* 任一买券无法满足最小量则跳过该券，继续下一最优券；
* 未成交的本次新股仍归该户；成交即扣减权威买券余额与该户余额。
"""
from __future__ import annotations

from decimal import Decimal

from .models import BuyTicket, Fill, SellOrder
from .models import D, money


def ticket_fill_feasible(ticket: BuyTicket, qty: int) -> bool:
    """判断一笔数量为 qty 的成交是否满足该买券的最小量约定。"""
    if qty <= 0 or qty > ticket.remaining:
        return False
    if qty == 1 and ticket.allow_odd_one:
        return True  # 允许零散一股
    return qty >= ticket.round_lot_min


def rank_candidates(tickets: list[BuyTicket], min_price: str) -> list[BuyTicket]:
    """合格买券：仍有余额且报价不低于客户最低到手价；价优优先，同价到件优先。"""
    floor = D(min_price)
    qualified = [
        t for t in tickets
        if t.remaining > 0 and t.price_dec >= floor
    ]
    qualified.sort(key=lambda t: (-t.price_dec, t.arrival_seq, t.ticket_id))
    return qualified


def next_fill_id(batch_no: str, fills: list[Fill]) -> str:
    return f"F-{batch_no}-{len(fills) + 1:03d}"


def process_order(
    order: SellOrder,
    tickets: list[BuyTicket],
    fills: list[Fill],
    sold_by_customer: dict[str, int],
    allocated: int,
    batch_no: str,
    now: str,
    mode: str,
    step: str = "",
) -> list[Fill]:
    """处理一张客户委托（原地修改委托/买券/成交台账），返回本单产生的成交。"""
    already_sold = sold_by_customer.get(order.customer_id, 0)
    available = allocated - already_sold  # 本次获派中尚未卖出的股
    want = min(order.cap, available)

    if want <= 0:
        order.status = "REJECTED"
        order.reject_reason = (
            f"客户本次获派 {allocated} 股、已卖 {already_sold} 股，"
            f"委托上限 {order.cap} 无可用本次新股"
        )
        return []

    order.status = "PROCESSED"
    produced: list[Fill] = []
    left = want

    for ticket in rank_candidates(tickets, order.min_price):
        if left <= 0:
            break
        qty = min(left, ticket.remaining)
        if not ticket_fill_feasible(ticket, qty):
            # 该券的最小量无法与客户余量同时满足（如起卖量 2 而客户仅 1 股）
            continue

        price = ticket.price_dec
        gross = price * qty
        fee = Decimal("0")  # 教学案手续费固定为零
        net = gross - fee
        fill = Fill(
            fill_id=next_fill_id(batch_no, fills),
            batch_no=batch_no,
            order_id=order.order_id,
            order_seq=order.order_seq,
            customer_id=order.customer_id,
            ticket_id=ticket.ticket_id,
            qty=qty,
            price=money(price),
            gross=money(gross),
            fee=money(fee),
            net_cash=money(net),
            step=step or now,
            mode=mode,
        )
        fills.append(fill)
        produced.append(fill)

        ticket.remaining -= qty
        order.filled += qty
        sold_by_customer[order.customer_id] = already_sold + sum(
            f.qty for f in produced if f.customer_id == order.customer_id
        )
        left -= qty

    return produced


def cash_by_customer(fills: list[Fill]) -> dict[str, Decimal]:
    out: dict[str, Decimal] = {}
    for f in fills:
        out[f.customer_id] = out.get(f.customer_id, Decimal("0")) + f.net_dec
    return out


def sold_by_customer_map(fills: list[Fill]) -> dict[str, int]:
    out: dict[str, int] = {}
    for f in fills:
        out[f.customer_id] = out.get(f.customer_id, 0) + f.qty
    return out
