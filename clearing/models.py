"""模拟送股清分柜 —— 领域模型。

所有金额以十进制字符串存储（教学案费率固定为 0，行情虚构），
精确获派额使用 ``fractions.Fraction`` 在分配阶段计算，落盘时拆成分子/分母。
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from decimal import Decimal
from fractions import Fraction
from typing import Any


def D(value: Any) -> Decimal:
    """把 int/str/Decimal 统一成 Decimal。"""
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def money(value: Any) -> str:
    """金额的规范字符串（整数元不带小数点）。"""
    return format(D(value), "f")


# ---------------------------------------------------------------- 存档要素

@dataclass
class TradeLeg:
    """一笔交易日/交割日归档交易的一条过户腿。"""

    account_id: str
    delta: int  # 整数股变动，买入/划入为正，卖出/划出为负


@dataclass
class Trade:
    """归档的交易（同时保存交易日与交割日）。"""

    trade_id: str
    trade_date: str   # 交易日 YYYY-MM-DD
    settle_date: str  # 交割日 YYYY-MM-DD
    legs: list[TradeLeg] = field(default_factory=list)
    memo: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Trade":
        return cls(
            trade_id=d["trade_id"],
            trade_date=d["trade_date"],
            settle_date=d["settle_date"],
            legs=[TradeLeg(**leg) for leg in d.get("legs", [])],
            memo=d.get("memo", ""),
        )


@dataclass
class Nominee:
    """名义户（名义持有人）。"""

    nominee_id: str
    name: str


@dataclass
class Customer:
    """名义户托管下的子户客户。"""

    customer_id: str
    name: str
    reg_seq: int       # 事前登记的客户顺序，平余数时按此定补整顺位
    nominee_id: str


# ---------------------------------------------------------------- 行情与委托

@dataclass
class BuyTicket:
    """柜外已到的实盘买券（权威买券余额随成交逐笔扣减）。"""

    ticket_id: str
    arrival_seq: int          # 到件顺序；同价时按此优先
    price: str                # 单价（元/股）
    remaining: int            # 剩余量（股）
    allow_odd_one: bool       # 是否允许零散一股（1 股特批）
    round_lot_min: int        # 固定整批起卖量（一次成交的买券最小量）
    initial_qty: int = 0      # 到件时原始量，用于守恒核对
    memo: str = ""

    def __post_init__(self) -> None:
        if self.initial_qty == 0:
            self.initial_qty = self.remaining

    @property
    def price_dec(self) -> Decimal:
        return D(self.price)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "BuyTicket":
        return cls(
            ticket_id=d["ticket_id"],
            arrival_seq=int(d["arrival_seq"]),
            price=str(d["price"]),
            remaining=int(d["remaining"]),
            allow_odd_one=bool(d.get("allow_odd_one", False)),
            round_lot_min=int(d["round_lot_min"]),
            initial_qty=int(d.get("initial_qty", d["remaining"])),
            memo=d.get("memo", ""),
        )


@dataclass
class SellOrder:
    """客户对本次获派新股的卖出委托。"""

    order_id: str
    order_seq: int       # 客户来单序（柜面正式来单顺序）
    customer_id: str
    cap: int             # 出售上限（股，针对本次获派股）
    min_price: str       # 最低含费到手价（元/股；教学案费率为 0）
    status: str = "PENDING"
    # PENDING 已登记待处理 / WAIT_VOUCHER 分柜等凭单 / PROCESSED 已按序处理
    # / REJECTED 归属或余量不成立
    filled: int = 0
    reject_reason: str = ""
    note: str = ""

    @property
    def min_price_dec(self) -> Decimal:
        return D(self.min_price)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "SellOrder":
        return cls(
            order_id=d["order_id"],
            order_seq=int(d["order_seq"]),
            customer_id=d["customer_id"],
            cap=int(d["cap"]),
            min_price=str(d["min_price"]),
            status=d.get("status", "PENDING"),
            filled=int(d.get("filled", 0)),
            reject_reason=d.get("reject_reason", ""),
            note=d.get("note", ""),
        )


@dataclass
class Fill:
    """一笔实际成交（逐笔登记）。"""

    fill_id: str
    batch_no: str
    order_id: str
    order_seq: int
    customer_id: str
    ticket_id: str
    qty: int
    price: str
    gross: str
    fee: str = "0"
    net_cash: str = "0"
    step: str = ""        # 发生步骤/时刻标签，便于演练回放
    mode: str = "SHARED"  # SHARED 共用柜面 / SPLIT 分柜凭单

    @property
    def net_dec(self) -> Decimal:
        return D(self.net_cash)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Fill":
        return cls(**d)


# ---------------------------------------------------------------- 清分结果

@dataclass
class AllocRow:
    """单个子户在补整表中的一行。"""

    customer_id: str
    name: str
    nominee_id: str
    reg_seq: int
    holding: int                 # 登记日闭市已交割的整数股
    exact_n: int                 # 有理数精确获派额分子
    exact_d: int                 # 分母
    integer_part: int            # 先落实的整数部分
    rem_n: int                   # 分数余数分子（已约分）
    rem_d: int
    rank: int                    # 补整顺位：1 为余数最大、最优先
    rounding_share: int          # 本次逐股补给得到的新股（0/1）
    allocated: int               # 实名获派数 = integer_part + rounding_share
    settled_trades: list[str] = field(default_factory=list)  # 计入名簿的归档交易

    @property
    def exact(self) -> Fraction:
        return Fraction(self.exact_n, self.exact_d)

    @property
    def remainder(self) -> Fraction:
        return Fraction(self.rem_n, self.rem_d)

    def exact_text(self) -> str:
        f = self.exact
        return str(f) if f.denominator != 1 else str(f.numerator)

    def rem_text(self) -> str:
        return f"{self.rem_n}/{self.rem_d}" if self.rem_d != 1 else "0"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "AllocRow":
        return cls(**d)


@dataclass
class NomineeAlloc:
    """一个名义户的合计清分结果。"""

    nominee_id: str
    name: str
    total_holding: int
    ratio_n: int
    ratio_d: int
    exact_total_n: int
    exact_total_d: int
    issuer_new: int        # 发行人按名义户合计向下取整实际给的新股
    integer_total: int     # 各户整数部分之和
    rounding_pool: int     # 名义户实收尚余、待按余数逐股补给的股数
    voided_n: int          # 小计碎额（本演练作废）分子
    voided_d: int
    rows: list[AllocRow] = field(default_factory=list)

    @property
    def exact_total(self) -> Fraction:
        return Fraction(self.exact_total_n, self.exact_total_d)

    @property
    def voided(self) -> Fraction:
        return Fraction(self.voided_n, self.voided_d)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["rows"] = [r.to_dict() for r in self.rows]
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "NomineeAlloc":
        return cls(
            nominee_id=d["nominee_id"],
            name=d["name"],
            total_holding=int(d["total_holding"]),
            ratio_n=int(d["ratio_n"]),
            ratio_d=int(d["ratio_d"]),
            exact_total_n=int(d["exact_total_n"]),
            exact_total_d=int(d["exact_total_d"]),
            issuer_new=int(d["issuer_new"]),
            integer_total=int(d["integer_total"]),
            rounding_pool=int(d["rounding_pool"]),
            voided_n=int(d["voided_n"]),
            voided_d=int(d["voided_d"]),
            rows=[AllocRow.from_dict(r) for r in d.get("rows", [])],
        )


@dataclass
class Batch:
    """一个关账批次（会次）：登记日名簿 + 补整表。"""

    batch_no: str
    record_date: str
    ratio_n: int
    ratio_d: int
    created_at: str
    status: str = "GENERATED"   # GENERATED 已生成 / APPROVED 已核准
    approved_at: str = ""
    table_hash: str = ""
    nominees: list[NomineeAlloc] = field(default_factory=list)
    excluded_trades: list[str] = field(default_factory=list)  # 迟到交割、未入名簿
    note: str = ""

    def all_rows(self) -> list[AllocRow]:
        return [row for nom in self.nominees for row in nom.rows]

    def row_for(self, customer_id: str) -> AllocRow | None:
        for row in self.all_rows():
            if row.customer_id == customer_id:
                return row
        return None

    def nominee_for(self, nominee_id: str) -> NomineeAlloc | None:
        for nom in self.nominees:
            if nom.nominee_id == nominee_id:
                return nom
        return None

    def to_dict(self) -> dict[str, Any]:
        return {
            "batch_no": self.batch_no,
            "record_date": self.record_date,
            "ratio_n": self.ratio_n,
            "ratio_d": self.ratio_d,
            "created_at": self.created_at,
            "status": self.status,
            "approved_at": self.approved_at,
            "table_hash": self.table_hash,
            "nominees": [n.to_dict() for n in self.nominees],
            "excluded_trades": list(self.excluded_trades),
            "note": self.note,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Batch":
        return cls(
            batch_no=d["batch_no"],
            record_date=d["record_date"],
            ratio_n=int(d["ratio_n"]),
            ratio_d=int(d["ratio_d"]),
            created_at=d["created_at"],
            status=d.get("status", "GENERATED"),
            approved_at=d.get("approved_at", ""),
            table_hash=d.get("table_hash", ""),
            nominees=[NomineeAlloc.from_dict(n) for n in d.get("nominees", [])],
            excluded_trades=list(d.get("excluded_trades", [])),
            note=d.get("note", ""),
        )


@dataclass
class Voucher:
    """带批次号、经签名的实名发券凭单（分柜路径的交接凭证）。"""

    voucher_id: str
    batch_no: str
    customer_id: str
    customer_name: str
    nominee_id: str
    allocated: int
    rank: int
    table_hash: str
    issued_at: str
    seal: str = ""
    status: str = "ISSUED"   # ISSUED 清分中心已签 / AT_ENTRANCE 已到交件入口 / ACCEPTED 售股柜已签收
    delivered_at: str = ""
    accepted_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Voucher":
        return cls(**d)
