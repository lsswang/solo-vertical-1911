"""柜面：共用柜面 与 分柜（凭单交接）两种运行方式。

两条路径共用 :mod:`clearing.matching` 同一撮合内核与同一正式来单顺序。

* :class:`SharedCounter` —— 清分与售股共用一个柜面：批次补整表核准后，
  柜面直接按已核准表确认归属并扣减余额。
* :class:`SeparatedCounter` —— 清分中心签发作废凭单，经本地交件入口到柜；
  柜面只承认已签收（验签+哈希一致）的凭单。按来单序推进，**队首委托的
  凭单未到柜时整队暂停**（head-of-line blocking），后来的委托不得越过它
  先消耗会竞争的权威买券；凭单到柜后继续按同一顺序成交。
"""
from __future__ import annotations

from .matching import process_order, sold_by_customer_map
from .models import SellOrder, Voucher
from .store import Store


class BaseCounter:
    mode = "BASE"

    def __init__(self, store: Store, batch_no: str) -> None:
        self.store = store
        self.batch_no = batch_no
        self.batch = store.get_batch(batch_no)
        if self.batch is None:
            raise KeyError(f"批次不存在: {batch_no}")
        if self.batch.status != "APPROVED":
            raise RuntimeError(f"批次 {batch_no} 补整表尚未核准，柜面不能办理")
        self.tickets = store.get_tickets(batch_no)
        self.orders = store.get_orders(batch_no)
        # 直接持有 Store 中的活台账列表，成交追加后随 store.save() 落盘/可重查
        self.fills = store.fills.setdefault(batch_no, [])
        # 以台账重算已卖量，保证重开后状态一致
        self.sold = sold_by_customer_map(self.fills)

    def _persist(self) -> None:
        self.store.save()

    def pending_orders(self) -> list[SellOrder]:
        return [o for o in self.orders if o.status not in ("PROCESSED", "REJECTED")]

    def run_all(self, now: str, step_prefix: str = "run") -> list:
        """按来单序处理当前可办委托，返回本轮产生的全部成交。"""
        raise NotImplementedError


class SharedCounter(BaseCounter):
    """路径一：清分与售股共用柜面，按已核准补整表办理。"""

    mode = "SHARED"

    def allocated_for(self, customer_id: str) -> int:
        row = self.batch.row_for(customer_id)
        if row is None:
            raise KeyError(f"已核准名簿中无客户 {customer_id}")
        return row.allocated

    def run_all(self, now: str, step_prefix: str = "shared") -> list:
        produced_all = []
        for order in sorted(self.orders, key=lambda o: o.order_seq):
            if order.status in ("PROCESSED", "REJECTED"):
                continue
            allocated = self.allocated_for(order.customer_id)
            produced = process_order(
                order=order,
                tickets=self.tickets,
                fills=self.fills,
                sold_by_customer=self.sold,
                allocated=allocated,
                batch_no=self.batch_no,
                now=now,
                mode=self.mode,
                step=f"{step_prefix}:{now}",
            )
            produced_all.extend(produced)
        self._persist()
        return produced_all


class SeparatedCounter(BaseCounter):
    """路径二：分柜，凭单到柜才确认归属；队首缺凭单则整队等待。"""

    mode = "SPLIT"

    def __init__(self, store: Store, batch_no: str) -> None:
        super().__init__(store, batch_no)
        self.accepted_vouchers: dict[str, Voucher] = {}
        self.sync_acceptances()

    def sync_acceptances(self) -> None:
        self.accepted_vouchers = {
            v.customer_id: v
            for v in self.store.vouchers
            if v.batch_no == self.batch_no and v.status == "ACCEPTED"
        }

    def accept_voucher(self, v: Voucher) -> None:
        self.accepted_vouchers[v.customer_id] = v

    def allocated_for(self, customer_id: str) -> int | None:
        v = self.accepted_vouchers.get(customer_id)
        return v.allocated if v is not None else None

    def run_all(self, now: str, step_prefix: str = "split") -> list:
        """推进队列；遇到第一张凭单未到柜的队首委托即停止，不越位。"""
        self.sync_acceptances()
        produced_all = []
        blocked: SellOrder | None = None
        for order in sorted(self.orders, key=lambda o: o.order_seq):
            if order.status in ("PROCESSED", "REJECTED"):
                continue
            voucher = self.accepted_vouchers.get(order.customer_id)
            if voucher is None:
                order.status = "WAIT_VOUCHER"
                order.reject_reason = ""
                blocked = order
                break  # 队首阻塞：后来的委托不得越过
            allocated = voucher.allocated
            # 凭单记载与已核准表必须一致（入口签收时已验，这里再兜底）
            row = self.batch.row_for(order.customer_id)
            if row is None or row.allocated != allocated or row.rank != voucher.rank:
                raise RuntimeError(
                    f"凭单 {voucher.voucher_id} 与核准补整表不一致，拒绝办理"
                )
            produced = process_order(
                order=order,
                tickets=self.tickets,
                fills=self.fills,
                sold_by_customer=self.sold,
                allocated=allocated,
                batch_no=self.batch_no,
                now=now,
                mode=self.mode,
                step=f"{step_prefix}:{now}",
            )
            produced_all.extend(produced)
        self._persist()
        self.last_blocked = blocked
        return produced_all
