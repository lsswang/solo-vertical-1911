"""带批次号的实名发券凭单：签发、验签与本地交件入口。

清分中心为全体子户（含获派 0 股者）各签一张凭单，凭单记载实名获派数、
补整顺位与补整表哈希，并用教学固定密钥做 HMAC-SHA256 封印。
售股柜只签收验签通过且与已核准表哈希一致的凭单。
"""
from __future__ import annotations

import hashlib
import hmac

from .models import Batch, Voucher
from .store import Store

# 教学案固定密钥（行情虚构、费用为零；签名仅用于演练交接防篡改）
TEACHING_SECRET = b"clearing-lab-teaching-secret-2026"


class VoucherError(RuntimeError):
    pass


def sign_voucher(v: Voucher, secret: bytes = TEACHING_SECRET) -> str:
    msg = "|".join(
        [
            v.voucher_id,
            v.batch_no,
            v.customer_id,
            v.nominee_id,
            str(v.allocated),
            str(v.rank),
            v.table_hash,
            v.issued_at,
        ]
    ).encode("utf-8")
    return hmac.new(secret, msg, hashlib.sha256).hexdigest()


def verify_voucher(v: Voucher, secret: bytes = TEACHING_SECRET) -> bool:
    if not v.seal:
        return False
    expected = sign_voucher(v, secret)
    return hmac.compare_digest(expected, v.seal)


def issue_vouchers(store: Store, batch: Batch, issued_at: str) -> list[Voucher]:
    """清分中心保存补整表，并为全体子户签发带批次号的发券凭单。"""
    if batch.status != "APPROVED":
        raise VoucherError("补整表尚未核准，不能签发凭单")
    issued: list[Voucher] = []
    for nom in batch.nominees:
        for row in sorted(nom.rows, key=lambda r: r.reg_seq):
            vid = f"V-{batch.batch_no}-{row.customer_id}"
            existing = store.get_voucher(vid)
            if existing is not None:
                issued.append(existing)
                continue
            v = Voucher(
                voucher_id=vid,
                batch_no=batch.batch_no,
                customer_id=row.customer_id,
                customer_name=row.name,
                nominee_id=row.nominee_id,
                allocated=row.allocated,
                rank=row.rank,
                table_hash=batch.table_hash,
                issued_at=issued_at,
            )
            v.seal = sign_voucher(v)
            store.add_voucher(v)
            issued.append(v)
    store.save()
    return issued


# ---------------------------------------------------------------- 本地交件入口

def pause_entrance(store: Store) -> None:
    """首次（或演练控制下）暂停本地发券交接入口：已到入口的凭单不得签收。"""
    store.entrance_paused = True
    store.save()


def resume_entrance(store: Store) -> None:
    store.entrance_paused = False
    store.save()


def deliver_voucher(store: Store, voucher_id: str, delivered_at: str) -> Voucher:
    """清分中心经本地交件入口投递一张凭单（入口托盘状态）。"""
    v = store.get_voucher(voucher_id)
    if v is None:
        raise VoucherError(f"凭单不存在: {voucher_id}")
    if v.status == "ACCEPTED":
        return v
    v.status = "AT_ENTRANCE"
    v.delivered_at = delivered_at
    if voucher_id not in store.inbox:
        store.inbox.append(voucher_id)
    store.save()
    return v


def pump_entrance(store: Store, counter: "SeparatedCounter", now: str) -> list[Voucher]:
    """售股柜从入口签收凭单。入口暂停时一张也不能签收。"""
    from .counter import SeparatedCounter  # 避免循环导入

    if store.entrance_paused:
        return []
    accepted: list[Voucher] = []
    for vid in list(store.inbox):
        v = store.get_voucher(vid)
        if v is None:
            store.inbox.remove(vid)
            continue
        if v.status == "ACCEPTED":
            if vid in store.inbox:
                store.inbox.remove(vid)
            continue
        if not verify_voucher(v):
            raise VoucherError(f"凭单验签失败: {vid}")
        batch = store.get_batch(v.batch_no)
        if batch is None or batch.status != "APPROVED":
            raise VoucherError(f"凭单 {vid} 对应批次未核准")
        if v.table_hash != batch.table_hash:
            raise VoucherError(f"凭单 {vid} 与已核准补整表哈希不一致")
        v.status = "ACCEPTED"
        v.accepted_at = now
        store.inbox.remove(vid)
        counter.accept_voucher(v)
        accepted.append(v)
    counter.sync_acceptances()
    store.save()
    return accepted
