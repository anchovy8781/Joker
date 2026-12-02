"""채널 인수: a public auction for a stock's 상장자 (the name shown as who listed it).

The current 상장자 (or an operator, for a stock with no owner) puts the stock up with a minimum bid. Anyone can
outbid the top bid by at least MIN_STEP_BPS; the bid is taken out of the bidder's cash at once and given
back when they are outbid. A bid in the last EXTEND_MINUTES extends the auction by as much. When it ends
the highest bidder becomes the 상장자 (the name moves over) and the seller is paid the bid minus a
FEE_BPS fee. Shares, prices and the market are not touched by the transfer."""

import uuid
from datetime import datetime, timedelta

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.errors import AppError
from app.models import Channel, MarketAsset, User
from app.security import utcnow
from app.services.ledger import lock_account, post_entry
from app.services.notify import notify

MIN_STEP_BPS = 500
EXTEND_MINUTES = 2
FEE_BPS = 500
MAX_HOURS = 72


def _name(db: Session, uid: int | None) -> str:
    u = db.get(User, uid) if uid else None
    return (u.nickname or u.username) if u else "운영자"


def start(db: Session, user: User, asset_id: int, min_bid: int, hours: float = 24) -> dict:
    if user.status != "active":
        raise AppError(403, "ACCOUNT_RESTRICTED", "이용이 제한된 계정이에요")
    a = db.get(MarketAsset, asset_id)
    c = db.get(Channel, a.channel_id) if a else None
    if a is None or c is None or c.listing_status != "listed":
        raise AppError(404, "ASSET_NOT_FOUND", "상장된 종목이 아니에요")
    if user.role != "admin" and c.requested_by != user.id:
        raise AppError(403, "NOT_OWNER", "상장자만 인수 경매를 열 수 있어요")
    if user.role == "admin" and c.requested_by is not None and c.requested_by != user.id:
        pass  # operators may open an auction for any stock
    if not 0 < hours <= MAX_HOURS:
        raise AppError(422, "INVALID_HOURS", f"경매 기간은 {MAX_HOURS}시간 이내예요")
    if min_bid < 1_000:
        raise AppError(422, "INVALID_BID", "최저 입찰가는 1,000 크레딧 이상이에요")
    if db.execute(text("SELECT 1 FROM takeover_auctions WHERE asset_id = :a AND status = 'open'"), {"a": asset_id}).first():
        raise AppError(409, "ALREADY_OPEN", "이미 인수 경매가 열려 있어요")
    seller = c.requested_by
    aid = db.execute(text("INSERT INTO takeover_auctions (asset_id, seller_id, min_bid, ends_at) VALUES (:a, :s, :m, :e) RETURNING id"),
                     {"a": asset_id, "s": seller, "m": min_bid, "e": utcnow() + timedelta(hours=hours)}).scalar_one()
    return {"id": aid, "asset_id": asset_id, "min_bid": min_bid}


def _row(db: Session, auction_id: int, lock: bool = False):
    return db.execute(text("SELECT id, asset_id, seller_id, min_bid, highest_bid, highest_bidder, bids, ends_at, status "
                           f"FROM takeover_auctions WHERE id = :i {'FOR UPDATE' if lock else ''}"), {"i": auction_id}).first()


def bid(db: Session, user: User, auction_id: int, amount: int) -> dict:
    if user.status != "active" or user.role != "user":
        raise AppError(403, "ACCOUNT_RESTRICTED", "이 계정은 입찰할 수 없어요")
    lock_account(db, user.id)
    r = _row(db, auction_id, lock=True)
    if r is None or r.status != "open" or r.ends_at <= utcnow():
        raise AppError(409, "AUCTION_CLOSED", "끝난 경매예요")
    if r.seller_id == user.id:
        raise AppError(403, "OWN_AUCTION", "내 경매에는 입찰할 수 없어요")
    if r.highest_bidder == user.id:
        raise AppError(409, "ALREADY_HIGHEST", "이미 최고 입찰자예요")
    need = r.min_bid if r.highest_bid is None else r.highest_bid + max(1, r.highest_bid * MIN_STEP_BPS // 10_000)
    if amount < need:
        raise AppError(422, "BID_TOO_LOW", f"{need:,} 크레딧 이상으로 입찰해 주세요", {"required": need})
    acct = lock_account(db, user.id)
    if acct.cash_balance - acct.reserved_cash < amount:
        raise AppError(409, "INSUFFICIENT_FUNDS", "입찰금이 부족해요", {"required": amount})
    sym = db.get(MarketAsset, r.asset_id).symbol
    if r.highest_bidder:  # give the outbid bidder their money back
        post_entry(db, lock_account(db, r.highest_bidder), entry_type="takeover_pay", amount=r.highest_bid,
                   transaction_id=uuid.uuid4(), reference_type="takeover", reference_id=r.id, memo=f"{sym} 인수 경매 입찰금 반환")
        notify(db, r.highest_bidder, "takeover_outbid", f"{sym} 인수 경매", "더 높은 입찰이 들어왔어요. 입찰금은 돌려받았어요", f"/assets/{r.asset_id}")
    acct = lock_account(db, user.id)
    post_entry(db, acct, entry_type="takeover_pay", amount=-amount, transaction_id=uuid.uuid4(),
               reference_type="takeover", reference_id=r.id, memo=f"{sym} 인수 경매 입찰")
    now = utcnow()
    ends = r.ends_at if r.ends_at - now > timedelta(minutes=EXTEND_MINUTES) else now + timedelta(minutes=EXTEND_MINUTES)
    db.execute(text("UPDATE takeover_auctions SET highest_bid = :b, highest_bidder = :u, bids = bids + 1, ends_at = :e WHERE id = :i"),
               {"b": amount, "u": user.id, "e": ends, "i": r.id})
    return {"id": r.id, "highest_bid": amount, "ends_at": ends}


def _close(db: Session, r, now: datetime) -> str:
    sym = db.get(MarketAsset, r.asset_id).symbol
    ch = db.get(Channel, db.get(MarketAsset, r.asset_id).channel_id)
    if r.highest_bidder is None or ch.listing_status != "listed":
        if r.highest_bidder:  # the channel was delisted meanwhile: give the money back
            post_entry(db, lock_account(db, r.highest_bidder), entry_type="takeover_pay", amount=r.highest_bid,
                       transaction_id=uuid.uuid4(), reference_type="takeover", reference_id=r.id, memo=f"{sym} 인수 경매 취소 반환")
        db.execute(text("UPDATE takeover_auctions SET status = 'canceled', closed_at = :n WHERE id = :i"), {"n": now, "i": r.id})
        if r.seller_id:
            notify(db, r.seller_id, "takeover_ended", f"{sym} 인수 경매 종료", "입찰자가 없어 경매가 끝났어요", f"/assets/{r.asset_id}")
        return "canceled"
    fee = r.highest_bid * FEE_BPS // 10_000
    if r.seller_id:
        post_entry(db, lock_account(db, r.seller_id), entry_type="takeover_receive", amount=r.highest_bid - fee,
                   transaction_id=uuid.uuid4(), reference_type="takeover", reference_id=r.id, memo=f"{sym} 인수 경매 대금")
        notify(db, r.seller_id, "takeover_sold", f"{sym} 인수 완료", f"{_name(db, r.highest_bidder)}님이 {r.highest_bid:,} 크레딧에 인수했어요 (수수료 {fee:,})", f"/assets/{r.asset_id}")
    ch.requested_by = r.highest_bidder  # the name moves over
    db.execute(text("UPDATE takeover_auctions SET status = 'closed', closed_at = :n WHERE id = :i"), {"n": now, "i": r.id})
    notify(db, r.highest_bidder, "takeover_won", f"{sym} 인수 성공", f"이제 {sym}의 상장자는 회원님이에요", f"/assets/{r.asset_id}")
    return "closed"


def settle_due(db: Session, now: datetime | None = None) -> int:
    now = now or utcnow()
    n = 0
    for aid in db.execute(text("SELECT id FROM takeover_auctions WHERE status = 'open' AND ends_at <= :n"), {"n": now}).scalars().all():
        r = _row(db, aid, lock=True)
        if r is not None and r.status == "open":
            _close(db, r, now)
            n += 1
    return n


def cancel(db: Session, user: User, auction_id: int) -> dict:
    r = _row(db, auction_id, lock=True)
    if r is None or r.status != "open":
        raise AppError(404, "NOT_FOUND", "열린 경매가 아니에요")
    if user.role != "admin" and r.seller_id != user.id:
        raise AppError(403, "NOT_OWNER", "경매를 연 사람만 취소할 수 있어요")
    if r.highest_bidder:
        raise AppError(409, "HAS_BIDS", "입찰이 들어온 경매는 취소할 수 없어요")
    db.execute(text("UPDATE takeover_auctions SET status = 'canceled', closed_at = now() WHERE id = :i"), {"i": r.id})
    return {"id": r.id, "status": "canceled"}


def listing(db: Session, asset_id: int | None = None) -> list[dict]:
    q = ("SELECT t.id, t.asset_id, a.symbol, c.title, t.seller_id, t.min_bid, t.highest_bid, t.highest_bidder, t.bids, t.ends_at, t.status, c.requested_by "
         "FROM takeover_auctions t JOIN market_assets a ON a.id = t.asset_id JOIN channels c ON c.id = a.channel_id "
         "WHERE (t.status = 'open' OR t.closed_at > now() - interval '3 days') ")
    if asset_id:
        q += "AND t.asset_id = :a "
    q += "ORDER BY (t.status = 'open') DESC, t.ends_at ASC LIMIT 50"
    rows = db.execute(text(q), {"a": asset_id}).all()
    return [{"id": i, "asset_id": aid, "symbol": sym, "title": title.replace("[DEMO] ", ""), "seller": _name(db, s) if s else "운영자",
             "min_bid": mb, "highest_bid": hb, "highest_bidder": _name(db, hu) if hu else None, "bids": bids, "ends_at": ends,
             "status": st, "owner": _name(db, owner) if owner else "운영자",
             "next_min": mb if hb is None else hb + max(1, hb * MIN_STEP_BPS // 10_000)}
            for i, aid, sym, title, s, mb, hb, hu, bids, ends, st, owner in rows]
