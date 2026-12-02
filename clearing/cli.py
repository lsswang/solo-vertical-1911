"""命令行柜面入口：``python run.py <command>``。

常用命令
--------
``demo``                 运行题目全部场景并打印中文验收报告
``test``                 运行单元测试
``seed-b2 [--data DIR]`` 建立“两名义户同余数+迟到交割”会次并完成分柜售股落盘
``reopen [--data DIR]``  新进程重开存档，对照发券账与未售余额
``batches``              列出存档中的关账批次
``show BATCH``           查看登记日名簿、名义总券与补整顺位表
``query CUSTOMER``       柜员重查某客户的新股/已卖/未售/实收盘款
``init-canonical``       播种题目基准名簿（甲2乙1，2/3）供手工柜台操作
``add-ticket / add-order`` 登记买券/卖单
``run-shared``           共用柜面按核准表处理委托
``issue-vouchers``       清分中心签发凭单
``entrance pause|resume`` 控制本地交件入口
``deliver --voucher V``  投递凭单到入口
``pump``                 售股柜签收入口凭单
``run-split``            分柜按来单序推进（队首缺凭单则阻塞）
"""
from __future__ import annotations

import argparse
import sys
import unittest
from datetime import datetime
from pathlib import Path

from . import scenarios as S
from .counter import SeparatedCounter, SharedCounter
from .demo import run_demo
from .ledger import customer_ledger
from .models import BuyTicket, SellOrder
from .report import render_batch_table, render_customer, render_reconcile
from .store import Store
from .vouchers import deliver_voucher, issue_vouchers, pause_entrance, pump_entrance, resume_entrance

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DATA = PROJECT_ROOT / "data" / "b2"
DEFAULT_CANONICAL = PROJECT_ROOT / "data" / "canonical"


def _now() -> str:
    return datetime.now().replace(microsecond=0).isoformat()


def _store(args: argparse.Namespace) -> Store:
    return Store.open(args.data)


# ---------------------------------------------------------------- 命令实现

def cmd_demo(args: argparse.Namespace) -> int:
    ok = run_demo(args.data)
    return 0 if ok else 1


def cmd_test(_args: argparse.Namespace) -> int:
    tests_dir = PROJECT_ROOT / "tests"
    suite = unittest.TestLoader().discover(str(tests_dir), pattern="test_*.py")
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if result.wasSuccessful() else 1


def cmd_seed_b2(args: argparse.Namespace) -> int:
    root = args.data or str(DEFAULT_DATA)
    store = S.seed_b2(root)
    print(f"已建立并完成 B2 会次，存档目录: {root}")
    print(render_reconcile(store, S.BATCH_B2))
    print("\n下一步可在新进程执行: python run.py reopen --data " + root)
    return 0


def cmd_reopen(args: argparse.Namespace) -> int:
    root = args.data or str(DEFAULT_DATA)
    store = Store.open(root)
    if not store.list_batches():
        print(f"存档 {root} 中没有批次；可先运行: python run.py seed-b2 --data {root}")
        return 1
    print(f"已重开存档: {root}（客户 {len(store.customers)}、名义户 {len(store.nominees)}、"
          f"归档交易 {len(store.trades)}、凭单 {len(store.vouchers)}）")
    for batch in store.list_batches():
        print(render_batch_table(batch))
        print()
        print(render_reconcile(store, batch.batch_no))
    return 0


def cmd_batches(args: argparse.Namespace) -> int:
    store = _store(args)
    for b in store.list_batches():
        print(f"{b.batch_no}  登记日 {b.record_date}  比例 {b.ratio_n}/{b.ratio_d}"
              f"  状态 {b.status}  子户 {len(b.all_rows())}  凭单 {len(store.vouchers_for_batch(b.batch_no))}")
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    store = _store(args)
    batch = store.get_batch(args.batch)
    if batch is None:
        print(f"批次不存在: {args.batch}")
        return 1
    print(render_batch_table(batch))
    return 0


def cmd_query(args: argparse.Namespace) -> int:
    store = _store(args)
    batch_no = args.batch or (store.list_batches()[-1].batch_no if store.list_batches() else None)
    if not batch_no:
        print("存档中没有批次")
        return 1
    print(render_customer(customer_ledger(store, batch_no, args.customer)))
    return 0


def cmd_init_canonical(args: argparse.Namespace) -> int:
    root = args.data or str(DEFAULT_CANONICAL)
    store = S.seed_canonical(root)
    print(f"已播种基准名簿批次 {S.BATCH_A} 到 {root}")
    print(render_batch_table(store.get_batch(S.BATCH_A)))
    print("\n可继续: add-order / add-ticket / run-shared，或直接 `python run.py demo` 看全流程。")
    return 0


def cmd_add_ticket(args: argparse.Namespace) -> int:
    store = _store(args)
    tickets = store.get_tickets(args.batch)
    seq = args.seq or (max((t.arrival_seq for t in tickets), default=0) + 1)
    tid = args.id or f"K-{seq:02d}"
    ticket = BuyTicket(
        ticket_id=tid, arrival_seq=seq, price=str(args.price),
        remaining=args.qty, allow_odd_one=args.odd, round_lot_min=args.min,
        memo=args.memo or "",
    )
    tickets.append(ticket)
    store.set_tickets(args.batch, tickets)
    store.save()
    print(f"已登记买券 {tid}: {args.price} 元 × {args.qty}，起卖量 {args.min}"
          f"，允许零散一股={'是' if args.odd else '否'}（到件序 {seq}）")
    return 0


def cmd_add_order(args: argparse.Namespace) -> int:
    store = _store(args)
    orders = store.get_orders(args.batch)
    seq = args.seq or (max((o.order_seq for o in orders), default=0) + 1)
    oid = args.id or f"O-{args.batch}-{seq:03d}"
    order = SellOrder(
        order_id=oid, order_seq=seq, customer_id=args.customer,
        cap=args.cap, min_price=str(args.min_price), note=args.note or "",
    )
    store.add_order_for_batch(args.batch, order)
    store.save()
    print(f"已登记委托 {oid}（来单序 {seq}）: 客户 {args.customer} 上限 {args.cap} 股，"
          f"最低含费到手价 {args.min_price} 元")
    return 0


def cmd_run_shared(args: argparse.Namespace) -> int:
    store = _store(args)
    counter = SharedCounter(store, args.batch)
    fills = counter.run_all(_now())
    print(f"共用柜面处理完成，成交 {len(fills)} 笔")
    print(render_reconcile(store, args.batch))
    return 0


def cmd_issue_vouchers(args: argparse.Namespace) -> int:
    store = _store(args)
    batch = store.get_batch(args.batch)
    vs = issue_vouchers(store, batch, _now())
    print(f"已签发 {len(vs)} 张凭单（批次 {args.batch}）:")
    for v in vs:
        print(f"  {v.voucher_id}  客户 {v.customer_id}  获派 {v.allocated}  顺位 #{v.rank}  封印 {v.seal[:16]}…")
    return 0


def cmd_entrance(args: argparse.Namespace) -> int:
    store = _store(args)
    if args.state == "pause":
        pause_entrance(store)
        print("本地发券交接入口已暂停：入口托盘凭单不得被签收")
    else:
        resume_entrance(store)
        print("本地发券交接入口已恢复")
    print(f"当前入口状态: {'暂停' if store.entrance_paused else '开放'}；托盘: {store.inbox}")
    return 0


def cmd_deliver(args: argparse.Namespace) -> int:
    store = _store(args)
    v = deliver_voucher(store, args.voucher, _now())
    print(f"凭单 {args.voucher} 已投递到本地交件入口（状态 {v.status}）")
    return 0


def cmd_pump(args: argparse.Namespace) -> int:
    store = _store(args)
    counter = SeparatedCounter(store, args.batch)
    accepted = pump_entrance(store, counter, _now())
    print(f"入口签收凭单 {len(accepted)} 张: {[v.voucher_id for v in accepted]}")
    print(f"柜面已认凭单客户: {sorted(counter.accepted_vouchers)}")
    return 0


def cmd_run_split(args: argparse.Namespace) -> int:
    store = _store(args)
    counter = SeparatedCounter(store, args.batch)
    fills = counter.run_all(_now())
    blocked = getattr(counter, "last_blocked", None)
    print(f"分柜推进完成，本轮成交 {len(fills)} 笔"
          + (f"；队首委托 {blocked.order_id}（客户 {blocked.customer_id}）凭单未到，整队等待"
             if blocked else ""))
    print(render_reconcile(store, args.batch))
    return 0


def cmd_vouchers(args: argparse.Namespace) -> int:
    store = _store(args)
    for v in store.vouchers_for_batch(args.batch):
        print(f"{v.voucher_id}  {v.customer_id} {v.customer_name}  名义户 {v.nominee_id}  "
              f"获派 {v.allocated}  顺位 #{v.rank}  状态 {v.status}  封印 {v.seal[:16]}…")
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    from .webapp import serve
    serve(host=args.host, port=args.port, root=args.data)
    return 0


# ---------------------------------------------------------------- 参数解析

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="run.py",
        description="模拟送股清分柜：登记日名簿、有理数补整、凭单交接与售股撮合",
    )
    p.add_argument("--data", help="存档目录（多数子命令也可用各自 --data）")
    sub = p.add_subparsers(dest="command", required=True)

    sp = sub.add_parser("demo", help="运行题目全部场景并打印验收报告")
    sp.add_argument("--data", default=None)
    sp.set_defaults(func=cmd_demo)

    sp = sub.add_parser("test", help="运行单元测试")
    sp.set_defaults(func=cmd_test)

    sp = sub.add_parser("seed-b2", help="建立两名义户同余数+迟到交割会次并落盘")
    sp.add_argument("--data", default=str(DEFAULT_DATA))
    sp.set_defaults(func=cmd_seed_b2)

    sp = sub.add_parser("reopen", help="重开存档并对照发券账/未售余额")
    sp.add_argument("--data", default=str(DEFAULT_DATA))
    sp.set_defaults(func=cmd_reopen)

    sp = sub.add_parser("batches", help="列出批次")
    sp.add_argument("--data", required=True)
    sp.set_defaults(func=cmd_batches)

    sp = sub.add_parser("show", help="查看批次名簿与补整表")
    sp.add_argument("batch")
    sp.add_argument("--data", required=True)
    sp.set_defaults(func=cmd_show)

    sp = sub.add_parser("query", help="柜员重查客户新股/已卖/现金")
    sp.add_argument("customer")
    sp.add_argument("--batch", default=None)
    sp.add_argument("--data", required=True)
    sp.set_defaults(func=cmd_query)

    sp = sub.add_parser("init-canonical", help="播种基准名簿供手工操作")
    sp.add_argument("--data", default=str(DEFAULT_CANONICAL))
    sp.set_defaults(func=cmd_init_canonical)

    sp = sub.add_parser("add-ticket", help="登记柜外实盘买券")
    sp.add_argument("--data", required=True)
    sp.add_argument("--batch", required=True)
    sp.add_argument("--id", default=None)
    sp.add_argument("--seq", type=int, default=None)
    sp.add_argument("--price", required=True)
    sp.add_argument("--qty", type=int, required=True)
    sp.add_argument("--min", type=int, required=True, help="固定整批起卖量（买券最小量）")
    sp.add_argument("--odd", action="store_true", help="是否允许零散一股")
    sp.add_argument("--memo", default="")
    sp.set_defaults(func=cmd_add_ticket)

    sp = sub.add_parser("add-order", help="登记客户卖出委托")
    sp.add_argument("--data", required=True)
    sp.add_argument("--batch", required=True)
    sp.add_argument("--customer", required=True)
    sp.add_argument("--cap", type=int, required=True)
    sp.add_argument("--min-price", required=True)
    sp.add_argument("--seq", type=int, default=None)
    sp.add_argument("--id", default=None)
    sp.add_argument("--note", default="")
    sp.set_defaults(func=cmd_add_order)

    sp = sub.add_parser("run-shared", help="共用柜面处理委托")
    sp.add_argument("--data", required=True)
    sp.add_argument("--batch", required=True)
    sp.set_defaults(func=cmd_run_shared)

    sp = sub.add_parser("issue-vouchers", help="签发批次发券凭单")
    sp.add_argument("--data", required=True)
    sp.add_argument("--batch", required=True)
    sp.set_defaults(func=cmd_issue_vouchers)

    sp = sub.add_parser("entrance", help="暂停/恢复本地交件入口")
    sp.add_argument("state", choices=["pause", "resume"])
    sp.add_argument("--data", required=True)
    sp.set_defaults(func=cmd_entrance)

    sp = sub.add_parser("deliver", help="投递凭单到入口")
    sp.add_argument("--data", required=True)
    sp.add_argument("--voucher", required=True)
    sp.set_defaults(func=cmd_deliver)

    sp = sub.add_parser("pump", help="售股柜签收入口凭单")
    sp.add_argument("--data", required=True)
    sp.add_argument("--batch", required=True)
    sp.set_defaults(func=cmd_pump)

    sp = sub.add_parser("run-split", help="分柜按序推进（凭单阻塞）")
    sp.add_argument("--data", required=True)
    sp.add_argument("--batch", required=True)
    sp.set_defaults(func=cmd_run_split)

    sp = sub.add_parser("vouchers", help="列出批次凭单")
    sp.add_argument("--data", required=True)
    sp.add_argument("--batch", required=True)
    sp.set_defaults(func=cmd_vouchers)

    sp = sub.add_parser("serve", help="启动零依赖 Web 柜面控制台")
    sp.add_argument("--host", default="127.0.0.1")
    sp.add_argument("--port", type=int, default=8000)
    sp.add_argument("--data", default=None, help="数据目录（默认 data/web，空目录自动播种 B2）")
    sp.set_defaults(func=cmd_serve)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
