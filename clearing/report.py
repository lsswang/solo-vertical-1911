"""面向柜员/研究室的中文文本报表。"""
from __future__ import annotations

import unicodedata
from decimal import Decimal

from .ledger import CustomerLedger, reconcile
from .models import Batch
from .store import Store


def disp_width(s: str) -> int:
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in str(s))


def pad(s: str, width: int, align: str = "l") -> str:
    s = str(s)
    gap = max(0, width - disp_width(s))
    if align == "r":
        return " " * gap + s
    if align == "c":
        left = gap // 2
        return " " * left + s + " " * (gap - left)
    return s + " " * gap


def rule(char: str = "─", width: int = 86) -> str:
    return char * width


def header(title: str, width: int = 86) -> str:
    return f"\n{'=' * width}\n{title}\n{'=' * width}"


def table(headers: list[str], widths: list[int], rows: list[list[str]],
          aligns: list[str] | None = None, gutter: int = 1) -> str:
    """按显示宽度对齐的纯文本表格；列间留 ``gutter`` 个空格沟槽。"""
    aligns = aligns or ["l"] * len(headers)
    sep = " " * gutter
    head = sep.join(pad(h, w, a) for h, w, a in zip(headers, widths, aligns))
    total_width = sum(widths) + gutter * (len(headers) - 1)
    out = [head, rule("─", total_width)]
    for row in rows:
        out.append(sep.join(pad(v, w, a) for v, w, a in zip(row, widths, aligns)))
    out.append(rule("─", total_width))
    return "\n".join(out)


def fmt_money(d: Decimal | str) -> str:
    d = d if isinstance(d, Decimal) else Decimal(str(d))
    if d == d.to_integral_value():
        return f"{int(d)} 元"
    return f"{d:.2f} 元"


def render_batch_table(batch: Batch) -> str:
    out: list[str] = []
    out.append(
        f"关账批次 {batch.batch_no}｜登记日（日末）{batch.record_date}"
        f"｜送股比例 每 {batch.ratio_d} 股派 {batch.ratio_n} 股"
        f"｜状态 {batch.status}"
    )
    if batch.approved_at:
        out.append(f"核准时间 {batch.approved_at}｜补整表哈希 {batch.table_hash[:16]}…")
    if batch.excluded_trades:
        out.append(
            "迟到交割、未进入本次名簿的归档交易: " + ", ".join(batch.excluded_trades)
        )
    for nom in batch.nominees:
        out.append("")
        out.append(
            f"【名义户 {nom.nominee_id} {nom.name}】"
            f"托管合计已交割 {nom.total_holding} 股；"
            f"精确获派合计 {str(nom.exact_total)}；"
            f"发行人按合计向下取整实收 {nom.issuer_new} 股；"
            f"名义小计碎额作废 {str(nom.voided)}；"
            f"各户整数部分落实 {nom.integer_total} 股；"
            f"尚余补整池 {nom.rounding_pool} 股"
        )
        out.append(table(
            ["顺位", "客户", "登记序", "名簿股", "精确获派", "整数", "分数余数", "补给", "实名获派", "计入交易"],
            [6, 12, 6, 7, 10, 5, 9, 6, 9, 20],
            [
                [
                    str(r.rank),
                    f"{r.customer_id} {r.name}",
                    str(r.reg_seq),
                    str(r.holding),
                    r.exact_text(),
                    str(r.integer_part),
                    r.rem_text(),
                    "+1" if r.rounding_share else "—",
                    str(r.allocated),
                    ",".join(r.settled_trades) or "—",
                ]
                for r in sorted(nom.rows, key=lambda x: x.rank)
            ],
            aligns=["r", "l", "r", "r", "r", "r", "r", "r", "r", "l"],
        ))
        ranks = " > ".join(
            f"#{r.rank} {r.name}({r.rem_text()})"
            for r in sorted(nom.rows, key=lambda x: x.rank)
        )
        out.append(f"补整顺位（余数降序，平余数按事前登记顺序）: {ranks}")
    return "\n".join(out)


def render_customer(led: CustomerLedger) -> str:
    out = [
        f"客户 {led.customer_id} {led.name}｜批次 {led.batch_no}",
        f"  本次获派新股 : {led.new_shares} 股"
        + (f"（补整顺位第 {led.rank} 位）" if led.rank is not None else ""),
        f"  已卖股       : {led.sold_shares} 股",
        f"  未售余额     : {led.unsold_shares} 股（仍归该户）",
        f"  实收盘款     : {fmt_money(led.cash)}（手续费 0）",
    ]
    if led.fills:
        out.append("  成交明细:")
        for f in led.fills:
            out.append(
                f"    - {f.fill_id} 买券 {f.ticket_id}: {f.qty} 股 × {f.price} 元"
                f" = {fmt_money(f.net_cash)}（{f.mode}，{f.step}）"
            )
    else:
        out.append("  成交明细: 无")
    return "\n".join(out)


def render_reconcile(store: Store, batch_no: str) -> str:
    rep = reconcile(store, batch_no)
    out = [header(f"关账核对 / 发券账对照 —— 批次 {batch_no}")]
    out.append(
        f"补整表状态: {store.get_batch(batch_no).status}；"
        f"发券账: {'有（分柜路径）' if rep['expect_vouchers'] else '无（共用柜面路径）'}；"
        f"核对结论: {'✅ 全部平衡' if rep['ok'] else '❌ 存在不平'}"
    )

    if rep["vouchers"]:
        out.append("")
        out.append("一、发券账（带批次号、HMAC 签名凭单）")
        out.append(table(
            ["凭单号", "客户", "名义户", "获派", "顺位", "封印(前12)", "状态"],
            [24, 14, 12, 6, 6, 14, 12],
            [
                [v.voucher_id, f"{v.customer_id} {v.customer_name}", v.nominee_id,
                 str(v.allocated), str(v.rank), v.seal[:12], v.status]
                for v in rep["vouchers"]
            ],
            aligns=["l", "l", "l", "r", "r", "l", "l"],
        ))
    else:
        out.append("")
        out.append("一、发券账：本批次为共用柜面路径，柜面直接依据已核准补整表办理，不另发凭单。")

    out.append("")
    out.append("二、客户新股 / 已卖 / 未售 / 实收盘款")
    out.append(table(
        ["客户", "新股", "已卖", "未售", "实收盘款"],
        [16, 8, 8, 8, 14],
        [
            [f"{led.customer_id} {led.name}", str(led.new_shares), str(led.sold_shares),
             str(led.unsold_shares), fmt_money(led.cash)]
            for led in rep["ledgers"]
        ],
        aligns=["l", "r", "r", "r", "r"],
    ))
    out.append(
        f"合计: 补整表获派 {rep['allocated_total']} 股"
        + (f"｜发券账 {rep['voucher_allocated_total']} 股" if rep["expect_vouchers"] else "")
        + f"｜已卖 {rep['sold_total']} 股｜未售 {rep['unsold_total']} 股"
        + f"｜收盘款合计 {fmt_money(rep['cash_total'])}"
    )

    out.append("")
    out.append("三、权威买券余额守恒（到件量 = 剩余 + 已成交消耗）")
    for t in rep["ticket_checks"]:
        flag = "✓" if t["ok"] else "✗"
        out.append(
            f"  {flag} 买券 {t['ticket_id']} 单价 {t['price']} 元: "
            f"到件 {t['initial_qty']} → 剩余 {t['remaining']}，成交消耗 {t['consumed']}"
        )

    out.append("")
    out.append("四、委托台账")
    orders = store.get_orders(batch_no)
    if orders:
        out.append(table(
            ["来单序", "委托号", "客户", "上限", "最低到手价", "状态", "已成交"],
            [7, 14, 12, 6, 12, 14, 8],
            [
                [str(o.order_seq), o.order_id, o.customer_id, str(o.cap),
                 o.min_price, o.status, str(o.filled)]
                for o in orders
            ],
            aligns=["r", "l", "l", "r", "r", "l", "r"],
        ))
    if rep["problems"]:
        out.append("")
        out.append("❌ 问题:")
        out.extend(f"  - {p}" for p in rep["problems"])
    return "\n".join(out)
