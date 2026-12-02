"""JSON 文件存档仓库。

- 根目录为 ``None`` 时纯内存运行（演练/测试）。
- 给定目录时写入 ``db.json``（临时文件 + 原子替换），可用 :meth:`Store.open`
  在新进程中“重开应用”并完整恢复名簿、补整表、发券账与未售余额。
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from .models import Batch, BuyTicket, Customer, Fill, Nominee, SellOrder, Trade, Voucher

DB_NAME = "db.json"
SCHEMA = 1


class Store:
    def __init__(self, root: str | os.PathLike[str] | None = None) -> None:
        self.root: Path | None = Path(root) if root is not None else None
        self.customers: dict[str, Customer] = {}
        self.nominees: dict[str, Nominee] = {}
        self.trades: list[Trade] = []
        self.batches: dict[str, Batch] = {}
        self.vouchers: list[Voucher] = []
        self.tickets: dict[str, list[BuyTicket]] = {}
        self.orders: dict[str, list[SellOrder]] = {}
        self.fills: dict[str, list[Fill]] = {}
        self.entrance_paused: bool = False
        self.inbox: list[str] = []  # 已到本地交件入口、尚未被售股柜签收的凭单号
        if self.root is not None and (self.root / DB_NAME).exists():
            self._load()

    # ------------------------------------------------------------ 持久化
    @classmethod
    def open(cls, root: str | os.PathLike[str]) -> "Store":
        """在新进程/新实例中重开存档。"""
        return cls(root)

    def _load(self) -> None:
        assert self.root is not None
        data = json.loads((self.root / DB_NAME).read_text(encoding="utf-8"))
        self.customers = {c["customer_id"]: Customer(**c) for c in data.get("customers", [])}
        self.nominees = {n["nominee_id"]: Nominee(**n) for n in data.get("nominees", [])}
        self.trades = [Trade.from_dict(t) for t in data.get("trades", [])]
        self.batches = {b["batch_no"]: Batch.from_dict(b) for b in data.get("batches", [])}
        self.vouchers = [Voucher.from_dict(v) for v in data.get("vouchers", [])]
        self.tickets = {
            bn: [BuyTicket.from_dict(t) for t in ts]
            for bn, ts in data.get("tickets", {}).items()
        }
        self.orders = {
            bn: [SellOrder.from_dict(o) for o in os]
            for bn, os in data.get("orders", {}).items()
        }
        self.fills = {
            bn: [Fill.from_dict(f) for f in fs]
            for bn, fs in data.get("fills", {}).items()
        }
        ent = data.get("entrance", {})
        self.entrance_paused = bool(ent.get("paused", False))
        self.inbox = list(ent.get("inbox", []))

    def save(self) -> None:
        if self.root is None:
            return
        self.root.mkdir(parents=True, exist_ok=True)
        data: dict[str, Any] = {
            "schema": SCHEMA,
            "customers": [c.__dict__ for c in self.customers.values()],
            "nominees": [n.__dict__ for n in self.nominees.values()],
            "trades": [t.to_dict() for t in self.trades],
            "batches": [b.to_dict() for b in self.batches.values()],
            "vouchers": [v.to_dict() for v in self.vouchers],
            "tickets": {bn: [t.to_dict() for t in ts] for bn, ts in self.tickets.items()},
            "orders": {bn: [o.to_dict() for o in os] for bn, os in self.orders.items()},
            "fills": {bn: [f.to_dict() for f in fs] for bn, fs in self.fills.items()},
            "entrance": {"paused": self.entrance_paused, "inbox": list(self.inbox)},
        }
        tmp = self.root / f"{DB_NAME}.tmp"
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=False), encoding="utf-8")
        os.replace(tmp, self.root / DB_NAME)

    # ------------------------------------------------------------ 基础登记
    def add_customer(self, c: Customer) -> None:
        """登记客户；同号重复登记按 upsert 处理（便于重新播种/重开）。"""
        self.customers[c.customer_id] = c

    def add_nominee(self, n: Nominee) -> None:
        self.nominees[n.nominee_id] = n

    def add_trade(self, t: Trade) -> None:
        if any(x.trade_id == t.trade_id for x in self.trades):
            return  # 归档交易按号去重
        self.trades.append(t)

    def customer(self, cid: str) -> Customer:
        return self.customers[cid]

    def nominee(self, nid: str) -> Nominee:
        return self.nominees[nid]

    # ------------------------------------------------------------ 批次/凭单
    def put_batch(self, b: Batch) -> None:
        self.batches[b.batch_no] = b

    def get_batch(self, batch_no: str) -> Batch:
        return self.batches[batch_no]

    def list_batches(self) -> list[Batch]:
        return sorted(self.batches.values(), key=lambda b: b.batch_no)

    def add_voucher(self, v: Voucher) -> None:
        if self.get_voucher(v.voucher_id) is not None:
            raise ValueError(f"凭单已存在: {v.voucher_id}")
        self.vouchers.append(v)

    def get_voucher(self, voucher_id: str) -> Voucher | None:
        for v in self.vouchers:
            if v.voucher_id == voucher_id:
                return v
        return None

    def voucher_for_customer_batch(self, customer_id: str, batch_no: str) -> Voucher | None:
        for v in self.vouchers:
            if v.customer_id == customer_id and v.batch_no == batch_no:
                return v
        return None

    def vouchers_for_batch(self, batch_no: str) -> list[Voucher]:
        return [v for v in self.vouchers if v.batch_no == batch_no]

    # ------------------------------------------------------------ 行情/委托/成交
    def set_tickets(self, batch_no: str, tickets: list[BuyTicket]) -> None:
        self.tickets[batch_no] = sorted(tickets, key=lambda t: t.arrival_seq)

    def get_tickets(self, batch_no: str) -> list[BuyTicket]:
        return self.tickets.get(batch_no, [])

    def add_order_for_batch(self, batch_no: str, order: SellOrder) -> None:
        os_ = self.orders.setdefault(batch_no, [])
        for i, existing in enumerate(os_):
            if existing.order_id == order.order_id:
                os_[i] = order  # 同号重登：覆盖为新委托
                break
        else:
            os_.append(order)
        os_.sort(key=lambda o: o.order_seq)

    def get_orders(self, batch_no: str) -> list[SellOrder]:
        return sorted(self.orders.get(batch_no, []), key=lambda o: o.order_seq)

    def add_fill(self, batch_no: str, fill: Fill) -> None:
        self.fills.setdefault(batch_no, []).append(fill)

    def get_fills(self, batch_no: str) -> list[Fill]:
        return list(self.fills.get(batch_no, []))
