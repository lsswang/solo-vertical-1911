"""送股清分核心算法。

规则（本演练口径）
------------------
1. 登记日为某日末；只有 ``settle_date <= record_date`` 的已交割整数股进入名簿，
   交易日/交割日在归档交易中双双留存；迟到交割的交易排除在本批次名簿之外。
2. 同一名义户下各子户按有理数比例 ``ratio_n/ratio_d`` 计算精确获派额
   ``e_i = holding_i * ratio_n / ratio_d``（不提前舍入）。
3. 发行人只按名义户合计 ``H`` 派发：``issuer_new = floor(H * ratio)``，
   名义户小计的碎额 ``H*ratio - issuer_new`` 依演练作废。
4. 柜台先给每户落实整数部分 ``q_i = floor(e_i``；名义户实收尚余
   ``pool = issuer_new - Σ q_i`` 股，按各户分数余数 ``r_i = e_i - q_i``
   从大到小逐股补给（每户至多 1 股）；余数相同则按事前登记的客户顺序
   ``reg_seq`` 定顺位。
5. 结果即最大余数法（Hamilton） apportionment；严禁各户各自舍去后直接关账。
"""
from __future__ import annotations

import hashlib
import json
from fractions import Fraction

from .models import AllocRow, Batch, Customer, NomineeAlloc, Trade


def settled_holdings(
    customers: list[Customer], trades: list[Trade], record_date: str
) -> tuple[dict[str, int], dict[str, list[str]], list[str]]:
    """按交割日过滤，返回各子户登记日末已交割整数股、来源交易与迟到交割清单。"""
    holdings = {c.customer_id: 0 for c in customers}
    sources: dict[str, list[str]] = {c.customer_id: [] for c in customers}
    excluded: list[str] = []

    for trade in sorted(trades, key=lambda t: (t.settle_date, t.trade_date, t.trade_id)):
        if trade.settle_date <= record_date:
            for leg in trade.legs:
                if leg.account_id not in holdings:
                    raise ValueError(
                        f"交易 {trade.trade_id} 涉及未登记子户 {leg.account_id}"
                    )
                holdings[leg.account_id] = holdings.get(leg.account_id, 0) + leg.delta
                sources[leg.account_id].append(trade.trade_id)
        else:
            excluded.append(trade.trade_id)
    return holdings, sources, excluded


def table_canonical(batch: Batch) -> str:
    """补整表的规范 JSON（用于核准哈希与凭单签章比对）。"""
    payload = {
        "batch_no": batch.batch_no,
        "record_date": batch.record_date,
        "ratio": [batch.ratio_n, batch.ratio_d],
        "nominees": [
            {
                "nominee_id": nom.nominee_id,
                "rows": [
                    {
                        "customer_id": row.customer_id,
                        "holding": row.holding,
                        "exact": [row.exact_n, row.exact_d],
                        "integer_part": row.integer_part,
                        "remainder": [row.rem_n, row.rem_d],
                        "rank": row.rank,
                        "rounding_share": row.rounding_share,
                        "allocated": row.allocated,
                    }
                    for row in sorted(nom.rows, key=lambda r: r.reg_seq)
                ],
            }
            for nom in sorted(batch.nominees, key=lambda n: n.nominee_id)
        ],
    }
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def hash_table(batch: Batch) -> str:
    return hashlib.sha256(table_canonical(batch).encode("utf-8")).hexdigest()


def build_batch(
    batch_no: str,
    record_date: str,
    ratio_n: int,
    ratio_d: int,
    customers: list[Customer],
    nominees: list,
    trades: list[Trade],
    created_at: str,
    note: str = "",
) -> Batch:
    """从归档交易构建登记日名簿并完成全量清分，返回 GENERATED 批次（尚未核准）。"""
    if ratio_n <= 0 or ratio_d <= 0:
        raise ValueError("送股比例必须为正有理数")
    ratio = Fraction(ratio_n, ratio_d)
    holdings, sources, excluded = settled_holdings(customers, trades, record_date)

    batch = Batch(
        batch_no=batch_no,
        record_date=record_date,
        ratio_n=ratio.numerator,
        ratio_d=ratio.denominator,
        created_at=created_at,
        note=note,
        excluded_trades=excluded,
    )

    for nom in sorted(nominees, key=lambda n: n.nominee_id):
        members = sorted(
            [c for c in customers if c.nominee_id == nom.nominee_id],
            key=lambda c: c.reg_seq,
        )
        if not members:
            continue

        raw_rows: list[dict] = []
        total_holding = 0
        for c in members:
            h = int(holdings.get(c.customer_id, 0))
            if h < 0:
                raise ValueError(f"子户 {c.customer_id} 登记日持仓为负: {h}")
            total_holding += h
            exact = Fraction(h * ratio.numerator, ratio.denominator)
            q = exact.numerator // exact.denominator  # 非负，即 floor
            rem = exact - q
            raw_rows.append(
                {
                    "customer": c,
                    "holding": h,
                    "exact": exact,
                    "q": q,
                    "rem": rem,
                    "sources": sources.get(c.customer_id, []),
                }
            )

        exact_total = Fraction(total_holding * ratio.numerator, ratio.denominator)
        issuer_new = exact_total.numerator // exact_total.denominator  # 名义户合计向下取整
        integer_total = sum(r["q"] for r in raw_rows)
        pool = issuer_new - integer_total
        if pool < 0:
            raise RuntimeError("整数部分之和超过发行人实收，清分不变量被破坏")
        if pool > len(raw_rows):
            raise RuntimeError("补整股数超过子户数，算法口径异常")
        voided = exact_total - issuer_new

        # 余数自大到小；平余数看事前登记客户顺序
        ranked = sorted(
            raw_rows,
            key=lambda r: (-r["rem"], r["customer"].reg_seq),
        )
        rows: list[AllocRow] = []
        for idx, r in enumerate(ranked, start=1):
            gets_rounding = 1 if idx <= pool else 0
            c: Customer = r["customer"]
            rows.append(
                AllocRow(
                    customer_id=c.customer_id,
                    name=c.name,
                    nominee_id=nom.nominee_id,
                    reg_seq=c.reg_seq,
                    holding=r["holding"],
                    exact_n=r["exact"].numerator,
                    exact_d=r["exact"].denominator,
                    integer_part=r["q"],
                    rem_n=r["rem"].numerator,
                    rem_d=r["rem"].denominator,
                    rank=idx,
                    rounding_share=gets_rounding,
                    allocated=r["q"] + gets_rounding,
                    settled_trades=list(r["sources"]),
                )
            )

        batch.nominees.append(
            NomineeAlloc(
                nominee_id=nom.nominee_id,
                name=nom.name,
                total_holding=total_holding,
                ratio_n=ratio.numerator,
                ratio_d=ratio.denominator,
                exact_total_n=exact_total.numerator,
                exact_total_d=exact_total.denominator,
                issuer_new=issuer_new,
                integer_total=integer_total,
                rounding_pool=pool,
                voided_n=voided.numerator,
                voided_d=voided.denominator,
                rows=rows,
            )
        )

    batch.table_hash = hash_table(batch)
    return batch


def approve_batch(batch: Batch, approved_at: str) -> Batch:
    """关账：凭整份交割日名簿生成补整表后核准，核准后表哈希封档。"""
    if not batch.table_hash:
        batch.table_hash = hash_table(batch)
    batch.status = "APPROVED"
    batch.approved_at = approved_at
    return batch


def check_table_hash(batch: Batch) -> bool:
    return hash_table(batch) == batch.table_hash
