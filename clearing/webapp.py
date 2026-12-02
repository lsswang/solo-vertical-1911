"""零依赖 Web 柜面控制台（Python 标准库 http.server + 原生 JS 单页）。

启动: ``python run.py serve --port 8000``
默认数据目录 ``data/web``；首次打开若为空会自动播种并跑完 B2 会次
（两名义户同余数 + 迟到交割 + 分柜售股），也可在页面上重置为基准柜并
手工操作共用柜面/分柜凭单全流程。
"""
from __future__ import annotations

import io
import json
import shutil
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import scenarios as S
from .demo import run_demo
from .counter import SeparatedCounter, SharedCounter
from .ledger import reconcile
from .models import BuyTicket, SellOrder
from .store import Store
from .vouchers import deliver_voucher, issue_vouchers, pause_entrance, pump_entrance, resume_entrance


class ActionError(RuntimeError):
    pass


class WebCounter:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.store = Store.open(self.root)
        if not self.store.list_batches():
            S.seed_b2(self.root)
            self.store = Store.open(self.root)

    # ------------------------------------------------------------ 视图
    def state_view(self) -> dict:
        with self.lock:
            st = self.store
            return {
                "root": str(self.root),
                "entrance": {"paused": st.entrance_paused, "inbox": list(st.inbox)},
                "batches": [
                    {
                        "batch_no": b.batch_no,
                        "record_date": b.record_date,
                        "status": b.status,
                        "ratio": f"{b.ratio_n}/{b.ratio_d}",
                        "note": b.note,
                        "customers": len(b.all_rows()),
                        "vouchers": len(st.vouchers_for_batch(b.batch_no)),
                    }
                    for b in st.list_batches()
                ],
                "customers": [c.__dict__ for c in st.customers.values()],
                "nominees": [n.__dict__ for n in st.nominees.values()],
            }

    def batch_view(self, bn: str) -> dict:
        with self.lock:
            st = self.store
            if bn not in st.batches:
                raise ActionError(f"批次不存在: {bn}")
            rep = reconcile(st, bn)
            ledgers = [
                {
                    "customer_id": l.customer_id,
                    "name": l.name,
                    "new_shares": l.new_shares,
                    "rank": l.rank,
                    "sold": l.sold_shares,
                    "unsold": l.unsold_shares,
                    "cash": str(l.cash),
                    "fills": [f.to_dict() for f in l.fills],
                }
                for l in rep["ledgers"]
            ]
            return {
                "batch": st.get_batch(bn).to_dict(),
                "orders": [o.to_dict() for o in st.get_orders(bn)],
                "tickets": [t.to_dict() for t in st.get_tickets(bn)],
                "vouchers": [v.to_dict() for v in st.vouchers_for_batch(bn)],
                "fills": [f.to_dict() for f in st.get_fills(bn)],
                "reconcile": {
                    "ok": rep["ok"],
                    "problems": rep["problems"],
                    "expect_vouchers": rep["expect_vouchers"],
                    "allocated_total": rep["allocated_total"],
                    "voucher_allocated_total": rep["voucher_allocated_total"],
                    "sold_total": rep["sold_total"],
                    "unsold_total": rep["unsold_total"],
                    "cash_total": str(rep["cash_total"]),
                    "ledgers": ledgers,
                    "ticket_checks": rep["ticket_checks"],
                },
                "entrance": {"paused": st.entrance_paused, "inbox": list(st.inbox)},
            }

    def demo_report(self) -> dict:
        buf = io.StringIO()
        ok = run_demo(out=buf)
        return {"ok": ok, "text": buf.getvalue()}

    # ------------------------------------------------------------ 动作
    def reset(self, scenario: str) -> dict:
        with self.lock:
            shutil.rmtree(self.root, ignore_errors=True)
            self.root.mkdir(parents=True, exist_ok=True)
            if scenario == "b2":
                S.seed_b2(self.root)
            elif scenario == "canonical":
                S.seed_canonical(self.root)
            else:
                raise ActionError(f"未知重置场景: {scenario}")
            self.store = Store.open(self.root)
            return self.state_view()

    def action(self, payload: dict) -> dict:
        act = payload.get("action")
        with self.lock:
            st = self.store
            bn = payload.get("batch")
            if act == "seed_canonical":
                S.seed_canonical(self.root)
                self.store = Store.open(self.root)
                return {"ok": True, "message": "已播种基准名簿 B-20261201-01（甲2乙1，2/3，含七元买券）"}
            if act == "reset_b2":
                return self.reset("b2")
            if act == "reset_canonical":
                return self.reset("canonical")

            if act == "add_order":
                b = st.get_batch(bn)
                if b is None:
                    raise ActionError(f"批次不存在: {bn}")
                cid = payload["customer"]
                if b.row_for(cid) is None:
                    raise ActionError(f"客户 {cid} 不在该批次名簿")
                orders = st.get_orders(bn)
                seq = int(payload.get("seq") or (max((o.order_seq for o in orders), default=0) + 1))
                oid = payload.get("id") or f"O-{bn}-{seq:03d}"
                order = SellOrder(oid, seq, cid, int(payload["cap"]), str(payload["min_price"]),
                                  note=payload.get("note", ""))
                st.add_order_for_batch(bn, order)
                st.save()
                return {"ok": True, "message": f"已登记委托 {oid}（来单序 {seq}）"}

            if act == "add_ticket":
                if st.get_batch(bn) is None:
                    raise ActionError(f"批次不存在: {bn}")
                tickets = st.get_tickets(bn)
                seq = int(payload.get("seq") or (max((t.arrival_seq for t in tickets), default=0) + 1))
                tid = payload.get("id") or f"K-{seq:02d}"
                ticket = BuyTicket(tid, seq, str(payload["price"]), int(payload["qty"]),
                                   bool(payload.get("odd", False)), int(payload["min"]),
                                   memo=payload.get("memo", ""))
                tickets.append(ticket)
                st.set_tickets(bn, tickets)
                st.save()
                return {"ok": True, "message": f"已登记买券 {tid}：{ticket.price} 元 × {ticket.remaining}"}

            if act == "run_shared":
                counter = SharedCounter(st, bn)
                fills = counter.run_all(_now())
                return {"ok": True, "message": f"共用柜面办理完成，成交 {len(fills)} 笔"}

            if act == "issue_vouchers":
                batch = st.get_batch(bn)
                vs = issue_vouchers(st, batch, _now())
                return {"ok": True, "message": f"已签发 {len(vs)} 张带批次号凭单"}

            if act == "entrance":
                if payload.get("state") == "pause":
                    pause_entrance(st)
                    msg = "本地发券交接入口已暂停"
                else:
                    resume_entrance(st)
                    msg = "本地发券交接入口已恢复"
                return {"ok": True, "message": msg, "entrance": {"paused": st.entrance_paused, "inbox": list(st.inbox)}}

            if act == "deliver":
                v = deliver_voucher(st, payload["voucher"], _now())
                return {"ok": True, "message": f"凭单 {v.voucher_id} 已到交件入口（{v.status}）"}

            if act == "pump":
                counter = SeparatedCounter(st, bn)
                accepted = pump_entrance(st, counter, _now())
                return {"ok": True, "message": f"售股柜签收凭单 {len(accepted)} 张"}

            if act == "run_split":
                counter = SeparatedCounter(st, bn)
                fills = counter.run_all(_now())
                blocked = getattr(counter, "last_blocked", None)
                msg = f"分柜推进完成，本轮成交 {len(fills)} 笔"
                if blocked is not None:
                    msg += f"；队首 {blocked.order_id}（{blocked.customer_id}）凭单未到，整队等待"
                return {"ok": True, "message": msg}

            raise ActionError(f"未知动作: {act}")


def _now() -> str:
    from datetime import datetime
    return datetime.now().replace(microsecond=0).isoformat()


# ---------------------------------------------------------------- HTTP

INDEX_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>模拟送股清分柜 · 托管研究室</title>
<style>
:root{--bg:#f4f6fa;--panel:#fff;--ink:#1f2733;--muted:#6b7686;--line:#dce2ec;--brand:#1f4e79;--brand2:#2e75b6;--ok:#1e7d32;--warn:#b26a00;--bad:#c62828;--chip:#eef3fb;}
*{box-sizing:border-box} body{margin:0;font-family:"PingFang SC","Microsoft YaHei","Noto Sans CJK SC",sans-serif;background:var(--bg);color:var(--ink);font-size:14px}
header{background:linear-gradient(120deg,#163d5f,#1f4e79 60%,#2e75b6);color:#fff;padding:14px 22px;display:flex;align-items:center;gap:16px;flex-wrap:wrap}
header h1{font-size:18px;margin:0;font-weight:700;letter-spacing:1px} header .sub{font-size:12px;opacity:.85}
header .spacer{flex:1}
button{font:inherit;border:1px solid var(--brand2);background:#fff;color:var(--brand);border-radius:6px;padding:6px 12px;cursor:pointer;transition:.12s}
button:hover{background:var(--chip)} button.primary{background:var(--brand);color:#fff;border-color:var(--brand)}
button.primary:hover{background:#2a6396} button.danger{border-color:var(--bad);color:var(--bad)}
button.ghost{border-color:var(--line);color:var(--muted)}
button:disabled{opacity:.5;cursor:not-allowed}
.layout{display:grid;grid-template-columns:260px 1fr;gap:16px;padding:16px 22px;max-width:1280px;margin:0 auto}
.side,.main{display:flex;flex-direction:column;gap:14px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:14px 16px;box-shadow:0 1px 2px rgba(20,40,80,.04)}
.card h2{font-size:15px;margin:0 0 10px;color:var(--brand);border-left:4px solid var(--brand2);padding-left:8px}
.card h3{font-size:13px;margin:14px 0 6px;color:#33415c}
.batch-item{display:block;width:100%;text-align:left;margin-bottom:8px;padding:10px;border:1px solid var(--line);border-radius:8px;background:#fbfdff;cursor:pointer}
.batch-item.active{border-color:var(--brand2);box-shadow:0 0 0 2px rgba(46,117,182,.18);background:var(--chip)}
.batch-item .bn{font-weight:700;font-size:13px} .batch-item .meta{color:var(--muted);font-size:12px;margin-top:3px}
.badge{display:inline-block;padding:1px 8px;border-radius:999px;font-size:11px;background:#e7f4ea;color:var(--ok);border:1px solid #bfe3c8}
.badge.gray{background:#eef1f5;color:var(--muted);border-color:var(--line)} .badge.red{background:#fdecea;color:var(--bad);border-color:#f5c6c2}
.badge.amber{background:#fff4e0;color:var(--warn);border-color:#f3d9a6}
table{border-collapse:collapse;width:100%;font-size:12.5px;margin:6px 0} th,td{border:1px solid var(--line);padding:5px 7px;text-align:left;white-space:nowrap}
th{background:#f0f4fa;color:#33415c;font-weight:600} td.num,th.num{text-align:right;font-variant-numeric:tabular-nums}
tr:nth-child(even) td{background:#fafbfd}
.forms{display:flex;gap:10px;flex-wrap:wrap;align-items:flex-end}
.field{display:flex;flex-direction:column;gap:3px} .field label{font-size:11.5px;color:var(--muted)}
input,select{font:inherit;padding:6px 8px;border:1px solid var(--line);border-radius:6px;background:#fff;min-width:90px}
input[type=checkbox]{min-width:auto;width:16px;height:16px}
.row-actions{display:flex;gap:8px;flex-wrap:wrap;margin-top:10px}
.toast{position:fixed;right:18px;bottom:18px;max-width:420px;background:#1f2733;color:#fff;padding:10px 14px;border-radius:8px;font-size:13px;opacity:0;transform:translateY(8px);transition:.2s;pointer-events:none;z-index:50}
.toast.show{opacity:.96;transform:none} .toast.err{background:var(--bad)}
.modal{position:fixed;inset:0;background:rgba(20,30,50,.45);display:none;align-items:center;justify-content:center;z-index:40;padding:24px}
.modal.open{display:flex} .modal .box{background:#fff;border-radius:10px;width:min(1100px,96vw);max-height:88vh;display:flex;flex-direction:column;overflow:hidden}
.modal .bar{display:flex;align-items:center;gap:10px;padding:12px 16px;border-bottom:1px solid var(--line)}
.modal pre{overflow:auto;padding:14px 16px;margin:0;font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:12px;line-height:1.55;white-space:pre}
.ok-line{color:var(--ok);font-weight:700} .bad-line{color:var(--bad);font-weight:700}
.muted{color:var(--muted)} .pill{font-size:11px;color:var(--muted)}
.ledger-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:8px}
.ledger-cell{border:1px solid var(--line);border-radius:8px;padding:8px 10px;background:#fbfdff}
.ledger-cell .k{font-size:11px;color:var(--muted)} .ledger-cell .v{font-size:17px;font-weight:700;color:var(--brand);margin-top:2px}
.problem{background:#fdecea;border:1px solid #f5c6c2;color:var(--bad);border-radius:8px;padding:8px 12px;margin:8px 0;font-size:13px}
.entrance{font-size:12px;margin-left:auto}
@media(max-width:900px){.layout{grid-template-columns:1fr}}
</style>
</head>
<body>
<header>
  <h1>🏛️ 模拟送股清分柜</h1>
  <span class="sub">托管研究室 · 登记日名簿 / 有理数补整 / 凭单交接 / 逐笔售股（教学案，费用 0，行情虚构）</span>
  <span class="spacer"></span>
  <span class="entrance" id="entranceBadge"></span>
  <button class="ghost" onclick="loadState()">刷新</button>
  <button class="primary" onclick="runDemoReport()">运行脚本化验收演示</button>
</header>
<div class="layout">
  <aside class="side">
    <div class="card">
      <h2>关账批次</h2>
      <div id="batchList"><span class="muted">加载中…</span></div>
    </div>
    <div class="card">
      <h2>场景重置</h2>
      <p class="pill" style="margin-top:0">重置会清空本控制台数据目录并重新播种。</p>
      <div class="row-actions" style="margin-top:4px">
        <button onclick="resetScenario('b2')">重置为 B2 会次<br><span class="pill">两名义户同余数+迟到交割</span></button>
        <button onclick="resetScenario('canonical')">重置为基准柜<br><span class="pill">甲2乙1 · 每3股派2</span></button>
      </div>
    </div>
    <div class="card"><h2>口径速记</h2>
      <div class="pill">
        ① 仅交割日≤登记日的整数股入名簿；<br>
        ② 子户按 比例×持股 算精确额，不提前舍入；<br>
        ③ 发行人按名义户合计向下取整，碎额作废；<br>
        ④ 先落实整数部分，余量按余数降序逐股补，<br>
        　平余数按事前登记顺序；<br>
        ⑤ 卖单按来单序、价优同价到件序，<br>
        　每笔同时满足买券最小量与客户余量。
      </div>
    </div>
  </aside>
  <main class="main" id="main"><div class="card"><span class="muted">请选择左侧批次。</span></div></main>
</div>
<div class="toast" id="toast"></div>
<div class="modal" id="modal"><div class="box">
  <div class="bar"><strong>全流程验收演示报告</strong><span class="spacer" style="flex:1"></span>
    <span id="demoStatus" class="badge"></span>
    <button onclick="closeModal()">关闭</button></div>
  <pre id="demoPre">运行中…</pre>
</div></div>

<script>
let STATE=null, CURRENT=null, VIEW=null;
const $=s=>document.querySelector(s);
function toast(msg,err){const t=$('#toast');t.textContent=msg;t.className='toast show'+(err?' err':'');clearTimeout(t._t);t._t=setTimeout(()=>t.className='toast',3600);}
async function api(path,opts){const r=await fetch(path,opts);const ct=r.headers.get('content-type')||'';const data=ct.includes('application/json')?await r.json():await r.text();if(!r.ok||(data&&data.ok===false)){throw new Error((data&&data.error)||('HTTP '+r.status));}return data;}
async function postAction(p){return api('/api/action',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(p)});}
function esc(s){return String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));}
function badge(text,cls){return `<span class="badge ${cls||''}">${esc(text)}</span>`;}

async function loadState(selectBn){
  STATE=await api('/api/state');
  const eb=$('#entranceBadge');
  eb.innerHTML='数据目录 '+esc(STATE.root)+' ｜ 交件入口：'+(STATE.entrance.paused?'<span class="badge amber">已暂停</span>':'<span class="badge">开放</span>')
    +(STATE.entrance.inbox.length?' 托盘 '+STATE.entrance.inbox.length+' 张':'');
  $('#batchList').innerHTML=STATE.batches.map(b=>`
    <button class="batch-item ${b.batch_no===CURRENT?'active':''}" onclick="selectBatch('${b.batch_no}')">
      <div class="bn">${esc(b.batch_no)} ${badge(b.status,b.status==='APPROVED'?'':'gray')}</div>
      <div class="meta">登记日 ${esc(b.record_date)} ｜ 比例 ${esc(b.ratio)} ｜ 子户 ${b.customers} ｜ 凭单 ${b.vouchers}</div>
      <div class="meta">${esc(b.note||'')}</div>
    </button>`).join('')||'<span class="muted">无批次</span>';
  if(selectBn) CURRENT=selectBn;
  if(!CURRENT && STATE.batches.length) CURRENT=STATE.batches[0].batch_no;
  if(CURRENT) await loadBatch();
}
async function selectBatch(bn){CURRENT=bn;await loadState();}
async function loadBatch(){
  VIEW=await api('/api/batch?bn='+encodeURIComponent(CURRENT));
  renderMain();
}
function rowsOf(b){return b.nominees.flatMap(n=>n.rows.map(r=>({...r,nominee_name:n.name,nominee_id:n.nominee_id,total:n.total_holding,issuer:n.issuer_new,pool:n.rounding_pool,voided:String(n.voided)})));}
function renderMain(){
  const b=VIEW.batch, rec=VIEW.reconcile, rows=rowsOf(b);
  const custOpts=rows.map(r=>`<option value="${r.customer_id}">${r.customer_id} ${esc(r.name)}（获派 ${r.allocated}，顺位 #${r.rank}）</option>`).join('');
  const voucherOpts=VIEW.vouchers.filter(v=>v.status!=='ACCEPTED')
    .map(v=>`<option value="${v.voucher_id}">${v.voucher_id} · ${esc(v.customer_name)} · ${v.status}</option>`).join('');
  let allocHtml='';
  for(const n of b.nominees){
    allocHtml+=`<h3>名义户 ${esc(n.nominee_id)} ${esc(n.name)} ｜ 合计已交割 ${n.total_holding} 股 ｜ 精确合计 ${n.exact_total_n}/${n.exact_total_d} ｜ 发行人实收 ${n.issuer_new} ｜ 碎额作废 ${n.voided_n}/${n.voided_d} ｜ 补整池 ${n.rounding_pool}</h3>`;
    allocHtml+=`<table><thead><tr><th>顺位</th><th>客户</th><th>登记序</th><th class="num">名簿股</th><th class="num">精确获派</th><th class="num">整数</th><th class="num">余数</th><th class="num">补给</th><th class="num">实名获派</th><th>计入交易</th></tr></thead><tbody>`;
    for(const r of [...n.rows].sort((x,y)=>x.rank-y.rank)){
      allocHtml+=`<tr><td class="num">${r.rank}</td><td>${r.customer_id} ${esc(r.name)}</td><td class="num">${r.reg_seq}</td>
        <td class="num">${r.holding}</td><td class="num">${r.exact_n}/${r.exact_d}${r.exact_d===1?'(='+r.exact_n+')':''}</td>
        <td class="num">${r.integer_part}</td><td class="num">${r.rem_n}/${r.rem_d}</td>
        <td class="num">${r.rounding_share?'+1':'—'}</td><td class="num"><b>${r.allocated}</b></td>
        <td class="pill">${esc((r.settled_trades||[]).join(',')||'—')}</td></tr>`;
    }
    allocHtml+='</tbody></table>';
  }
  const voucherHtml=VIEW.vouchers.length?`<table><thead><tr><th>凭单号</th><th>客户</th><th>名义户</th><th class="num">获派</th><th class="num">顺位</th><th>封印</th><th>状态</th></tr></thead><tbody>`+
    VIEW.vouchers.map(v=>`<tr><td class="pill">${esc(v.voucher_id)}</td><td>${v.customer_id} ${esc(v.customer_name)}</td><td>${v.nominee_id}</td>
      <td class="num">${v.allocated}</td><td class="num">#${v.rank}</td><td class="pill">${esc(v.seal.slice(0,16))}…</td>
      <td>${badge(v.status,v.status==='ACCEPTED'?'':v.status==='AT_ENTRANCE'?'amber':'gray')}</td></tr>`).join('')+'</tbody></table>'
    :'<p class="muted">本批次为共用柜面路径，未签发凭单（柜面直接依据已核准表办理）。</p>';
  const ticketHtml=`<table><thead><tr><th>买券</th><th class="num">到件序</th><th class="num">单价</th><th class="num">到件量</th><th class="num">剩余量</th><th class="num">整批起卖</th><th>允许零散一股</th></tr></thead><tbody>`+
    VIEW.tickets.map(t=>`<tr><td>${esc(t.ticket_id)}</td><td class="num">${t.arrival_seq}</td><td class="num">${esc(t.price)}</td>
      <td class="num">${t.initial_qty}</td><td class="num"><b>${t.remaining}</b></td><td class="num">${t.round_lot_min}</td>
      <td>${t.allow_odd_one?'是':'否'}</td></tr>`).join('')+'</tbody></table>';
  const orderHtml=`<table><thead><tr><th class="num">来单序</th><th>委托号</th><th>客户</th><th class="num">上限</th><th class="num">最低到手价</th><th>状态</th><th class="num">已成交</th><th>备注</th></tr></thead><tbody>`+
    VIEW.orders.map(o=>`<tr><td class="num">${o.order_seq}</td><td class="pill">${esc(o.order_id)}</td><td>${o.customer_id}</td>
      <td class="num">${o.cap}</td><td class="num">${esc(o.min_price)}</td>
      <td>${badge(o.status,o.status==='PROCESSED'?'':o.status==='REJECTED'?'red':o.status==='WAIT_VOUCHER'?'amber':'gray')}${o.reject_reason?`<div class="pill">${esc(o.reject_reason)}</div>`:''}</td>
      <td class="num">${o.filled}</td><td class="pill">${esc(o.note||'')}</td></tr>`).join('')+'</tbody></table>';
  const ledgerCards=rec.ledgers.map(l=>`<div class="ledger-cell"><div class="k">${l.customer_id} ${esc(l.name)}</div>
    <div class="v">${l.new_shares} 股</div><div class="pill">已卖 ${l.sold} ｜ 未售 ${l.unsold} ｜ 收盘 ${l.cash} 元</div></div>`).join('');
  const problems=rec.ok?'':`<div class="problem">核对不平：${rec.problems.map(esc).join('；')}</div>`;
  $('#main').innerHTML=`
    <div class="card">
      <h2>${esc(b.batch_no)} ｜ ${esc(b.record_date)} 登记日末 ｜ 每 ${b.ratio_d} 股派 ${b.ratio_n} 股 ${badge(b.status,b.status==='APPROVED'?'':'gray')}</h2>
      ${b.excluded_trades&&b.excluded_trades.length?`<div class="problem" style="background:#fff4e0;border-color:#f3d9a6;color:var(--warn)">迟到交割已排除名簿：${b.excluded_trades.map(esc).join(', ')}</div>`:''}
      ${problems}
      ${allocHtml}
    </div>
    <div class="card"><h2>客户台账（新股 / 已卖 / 未售 / 实收盘款）</h2><div class="ledger-grid">${ledgerCards}</div>
      <div class="forms" style="margin-top:12px">
        <div class="field"><label>柜员查询客户</label><select id="qCust">${custOpts}</select></div>
        <button onclick="showQuery()">查询</button>
        <div id="qResult" style="flex-basis:100%"></div>
      </div>
    </div>
    <div class="card"><h2>办理动作（共用柜面 / 分柜凭单共用同一撮合内核）</h2>
      <div class="forms">
        <div class="field"><label>客户</label><select id="fCust">${custOpts}</select></div>
        <div class="field"><label>出售上限(股)</label><input id="fCap" type="number" value="1" min="0" style="width:80px"></div>
        <div class="field"><label>最低含费到手价(元)</label><input id="fMin" type="text" value="0" style="width:90px"></div>
        <button class="primary" onclick="addOrder()">登记卖单</button>
      </div>
      <div class="forms" style="margin-top:10px">
        <div class="field"><label>买券号(可空)</label><input id="tId" placeholder="K-09" style="width:100px"></div>
        <div class="field"><label>单价</label><input id="tPrice" type="text" value="7" style="width:80px"></div>
        <div class="field"><label>剩余量</label><input id="tQty" type="number" value="1" min="1" style="width:80px"></div>
        <div class="field"><label>整批起卖量</label><input id="tMin" type="number" value="1" min="1" style="width:80px"></div>
        <div class="field"><label><input type="checkbox" id="tOdd"> 允许零散一股</label></div>
        <button onclick="addTicket()">登记买券</button>
      </div>
      <div class="row-actions">
        <button class="primary" onclick="doAction({action:'run_shared',batch:CURRENT})">① 共用柜面办理（按核准表）</button>
        <button onclick="doAction({action:'issue_vouchers',batch:CURRENT})">② 签发发券凭单</button>
        <button onclick="doAction({action:'entrance',state:'pause'})">③ 暂停交件入口</button>
        <button onclick="doAction({action:'entrance',state:'resume'})">恢复入口</button>
        <div class="field"><label>投递凭单到入口</label><select id="vSel">${voucherOpts||'<option value="">无待投递凭单</option>'}</select></div>
        <button onclick="deliverVoucher()">投递</button>
        <button onclick="doAction({action:'pump',batch:CURRENT})">④ 售股柜签收(pump)</button>
        <button class="primary" onclick="doAction({action:'run_split',batch:CURRENT})">⑤ 分柜按序推进（缺单阻塞）</button>
      </div>
    </div>
    <div class="card"><h2>发券账 / 凭单</h2>${voucherHtml}</div>
    <div class="card"><h2>柜外实盘买券（权威余额）</h2>${ticketHtml}</div>
    <div class="card"><h2>客户委托台账</h2>${orderHtml}</div>
    <div class="card"><h2>关账核对</h2>
      <p>${rec.ok?'<span class="ok-line">✅ 全部平衡</span>':'<span class="bad-line">❌ 存在不平</span>'}
      ｜ 补整表获派 ${rec.allocated_total} 股${rec.expect_vouchers?` ｜ 发券账 ${rec.voucher_allocated_total} 股`:''}
      ｜ 已卖 ${rec.sold_total} ｜ 未售 ${rec.unsold_total} ｜ 收盘款 ${rec.cash_total} 元</p>
      <table><thead><tr><th>买券</th><th class="num">到件量</th><th class="num">剩余</th><th class="num">消耗</th><th>守恒</th></tr></thead><tbody>
      ${rec.ticket_checks.map(t=>`<tr><td>${esc(t.ticket_id)} @ ${esc(t.price)}</td><td class="num">${t.initial_qty}</td><td class="num">${t.remaining}</td><td class="num">${t.consumed}</td><td>${t.ok?'✅':'❌'}</td></tr>`).join('')}
      </tbody></table>
    </div>`;
}
async function doAction(p){try{const r=await postAction(p);toast(r.message||'完成');await loadState();}catch(e){toast(e.message,true);}}
async function addOrder(){const p={action:'add_order',batch:CURRENT,customer:$('#fCust').value,cap:Number($('#fCap').value),min_price:$('#fMin').value};await doAction(p);}
async function addTicket(){const p={action:'add_ticket',batch:CURRENT,id:$('#tId').value.trim()||null,price:$('#tPrice').value,qty:Number($('#tQty').value),min:Number($('#tMin').value),odd:$('#tOdd').checked};await doAction(p);}
async function deliverVoucher(){const v=$('#vSel').value;if(!v){toast('没有待投递凭单',true);return;}await doAction({action:'deliver',voucher:v});}
function showQuery(){
  const cid=$('#qCust').value; const l=VIEW.reconcile.ledgers.find(x=>x.customer_id===cid);
  if(!l)return;
  $('#qResult').innerHTML=`<div class="ledger-cell" style="margin-top:8px">
    <div class="k">${l.customer_id} ${esc(l.name)} 的柜员重查</div>
    <div style="margin-top:6px">本次新股 <b>${l.new_shares}</b> 股（补整顺位 #${l.rank}）｜已卖 <b>${l.sold}</b> 股｜未售 <b>${l.unsold}</b> 股｜实收盘款 <b>${l.cash}</b> 元</div>
    ${l.fills.length?'<table style="margin-top:6px"><thead><tr><th>成交号</th><th>买券</th><th class="num">数量</th><th class="num">单价</th><th class="num">收款</th><th>路径</th></tr></thead><tbody>'+
      l.fills.map(f=>`<tr><td class="pill">${esc(f.fill_id)}</td><td>${esc(f.ticket_id)}</td><td class="num">${f.qty}</td><td class="num">${esc(f.price)}</td><td class="num">${esc(f.net_cash)}</td><td>${esc(f.mode)}</td></tr>`).join('')+'</tbody></table>'
      :'<div class="muted" style="margin-top:4px">无成交</div>'}
  </div>`;
}
async function resetScenario(s){if(!confirm('确认清空当前控制台数据并重置为「'+s+'」场景？'))return;try{const r=await postAction({action:'reset_'+s});CURRENT=r.batches[0]?r.batches[0].batch_no:null;toast('已重置为 '+s);await loadState(CURRENT);}catch(e){toast(e.message,true);}}
function closeModal(){$('#modal').classList.remove('open');}
async function runDemoReport(){$('#modal').classList.add('open');$('#demoPre').textContent='运行中…';$('#demoStatus').textContent='';try{const r=await api('/api/demo');$('#demoPre').textContent=r.text;const st=$('#demoStatus');st.textContent=r.ok?'全部通过':'有失败';st.className='badge '+(r.ok?'':'red');}catch(e){$('#demoPre').textContent='演示运行失败: '+e.message;}}
$('#modal').addEventListener('click',e=>{if(e.target.id==='modal')closeModal();});
loadState();
</script>
</body></html>
"""


def make_server(host: str, port: int, root: str | Path) -> ThreadingHTTPServer:
    web = WebCounter(root)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):  # 安静模式
            return

        def _json(self, obj, status: int = 200) -> None:
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _html(self, html: str) -> None:
            body = html.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path
            if path in ("/", "/index.html"):
                self._html(INDEX_HTML)
                return
            if path == "/api/state":
                self._json(web.state_view())
                return
            if path == "/api/batch":
                bn = parse_qs(parsed.query).get("bn", [""])[0]
                try:
                    self._json(web.batch_view(bn))
                except ActionError as e:
                    self._json({"ok": False, "error": str(e)}, 400)
                return
            if path == "/api/demo":
                self._json(web.demo_report())
                return
            self._json({"ok": False, "error": "not found"}, 404)

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            if parsed.path != "/api/action":
                self._json({"ok": False, "error": "not found"}, 404)
                return
            length = int(self.headers.get("Content-Length", 0))
            raw = self.rfile.read(length) if length else b"{}"
            try:
                payload = json.loads(raw.decode("utf-8") or "{}")
                result = web.action(payload)
                self._json(result)
            except ActionError as e:
                self._json({"ok": False, "error": str(e)}, 400)
            except (KeyError, ValueError, TypeError) as e:
                self._json({"ok": False, "error": f"请求参数错误: {e}"}, 400)

    httpd = ThreadingHTTPServer((host, port), Handler)
    httpd.daemon_threads = True
    return httpd


def serve(host: str = "127.0.0.1", port: int = 8000, root: str | Path | None = None) -> None:
    root = root or Path(__file__).resolve().parent.parent / "data" / "web"
    httpd = make_server(host, port, root)
    print(f"模拟送股清分柜 Web 柜面已启动: http://{host}:{port}/")
    print(f"数据目录: {root}（首次为空时自动播种 B2 会次）")
    print("按 Ctrl+C 停止。")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。")
    finally:
        httpd.server_close()
