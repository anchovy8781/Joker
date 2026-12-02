"""스왑: exchange the return on one stock for a fixed rate (TRS) or for another stock's return.

* TRS (총수익스왑): receive stock A's return on the notional, pay FIXED_RATE_BPS a year on it.
* 수익률 교환: receive A's return, pay B's return — a pair trade on A beating B.
Margin is MARGIN_BPS of the notional (+0.05% fee), cash-settled like the futures: closing pays
back margin + P&L - fee (never below zero); a swap is liquidated when its loss reaches
MAINTENANCE of the margin (checked with the futures, every 10 seconds).
"""

import uuid
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.errors import AppError
from app.models import Channel, MarketAsset, SwapPosition, User
from app.security import utcnow
from app.services.ledger import lock_account, post_entry
from app.services.notify import notify

FIXED_RATE_BPS = 500  # 5% a year
MARGIN_BPS = 2_000  # 20% of the notional (5x)
FEE_BPS = 5
MAINTENANCE = 0.8
MAX_OPEN = 10


def _fee(notional: int) -> int:
    return -(-notional * FEE_BPS // 10_000)


def pnl(s: SwapPosition, receive_price: int, pay_price: int | None, now: datetime) -> int:
    got = s.notional * (receive_price / s.receive_entry - 1)
    if s.pay_asset_id is not None and pay_price and s.pay_entry:
        owed = s.notional * (pay_price / s.pay_entry - 1)
    else:
        owed = s.notional * (s.fixed_rate_bps or 0) / 10_000 * (now - s.opened_at).total_seconds() / (365 * 86_400)
    return int(round(got - owed))


def open_swap(db: Session, user: User, receive_id: int, pay_id: int | None, notional: int) -> SwapPosition:
    if user.status != "active":
        raise AppError(403, "ACCOUNT_RESTRICTED", "이 계정은 거래가 제한되어 있어요")
    if notional < 100_000:
        raise AppError(422, "INVALID_NOTIONAL", "명목금액은 100,000 크레딧 이상이에요")
    if pay_id is not None and pay_id == receive_id:
        raise AppError(422, "SAME_ASSET", "서로 다른 두 종목을 골라 주세요")
    a = db.get(MarketAsset, receive_id)
    b = db.get(MarketAsset, pay_id) if pay_id is not None else None
    if a is None or a.trading_status != "active" or (pay_id is not None and (b is None or b.trading_status != "active")):
        raise AppError(409, "NOT_TRADABLE", "지금은 스왑을 맺을 수 없는 종목이에요")
    acct = lock_account(db, user.id)
    if db.query(SwapPosition).filter_by(user_id=user.id, status="open").count() >= MAX_OPEN:
        raise AppError(409, "TOO_MANY_POSITIONS", f"스왑은 동시에 {MAX_OPEN}건까지예요")
    from app.config import get_settings
    from app.services import liquidity

    gs = get_settings()
    if gs.market_guards and user.role == "user":  # 시세조종 방지: the swap's notional vs the stock's market cap
        for asset in (a, b):
            if asset is not None and notional > liquidity.effective_cap(asset) * gs.derivative_cap_bps // 10_000:
                raise AppError(422, "POSITION_LIMIT", f"스왑 명목금액은 종목 시가총액의 {gs.derivative_cap_bps / 100:g}%까지예요")
    margin = -(-notional * MARGIN_BPS // 10_000)
    fee = _fee(notional)
    if acct.cash_balance - acct.reserved_cash < margin + fee:
        raise AppError(409, "INSUFFICIENT_FUNDS", "증거금이 부족해요", {"required": margin + fee})
    s = SwapPosition(user_id=user.id, receive_asset_id=a.id, pay_asset_id=b.id if b else None,
                     fixed_rate_bps=None if b else FIXED_RATE_BPS, notional=notional, receive_entry=a.current_price,
                     pay_entry=b.current_price if b else None, margin=margin)
    db.add(s)
    db.flush()
    post_entry(db, acct, entry_type="swap_margin", amount=-(margin + fee), transaction_id=uuid.uuid4(),
               reference_type="swap", reference_id=s.id,
               memo=f"스왑 {a.symbol} ↔ {b.symbol if b else f'고정 {FIXED_RATE_BPS / 100:.0f}%'} 증거금")
    return s


def _settle(db: Session, s: SwapPosition, now: datetime, status: str) -> int:
    a = db.get(MarketAsset, s.receive_asset_id)
    b = db.get(MarketAsset, s.pay_asset_id) if s.pay_asset_id else None
    gain = pnl(s, a.current_price, b.current_price if b else None, now)
    payout = max(0, s.margin + gain - _fee(s.notional))
    s.status, s.pnl, s.closed_at = status, payout - s.margin, now
    if payout:
        post_entry(db, lock_account(db, s.user_id), entry_type="swap_settle", amount=payout,
                   transaction_id=uuid.uuid4(), reference_type="swap", reference_id=s.id,
                   memo="스왑 정산" if status == "closed" else "스왑 강제청산 정산")
    db.flush()
    return payout


def close_swap(db: Session, user: User, swap_id: int) -> dict:
    s = db.execute(select(SwapPosition).where(SwapPosition.id == swap_id).with_for_update()).scalar_one_or_none()
    if s is None or s.user_id != user.id:
        raise AppError(404, "NOT_FOUND", "스왑을 찾을 수 없어요")
    if s.status != "open":
        raise AppError(409, "ALREADY_CLOSED", "이미 정리된 스왑이에요")
    payout = _settle(db, s, utcnow(), "closed")
    return {"id": s.id, "payout": payout, "pnl": s.pnl}


def liquidate_due(db: Session) -> int:
    now = utcnow()
    done = 0
    prices = dict(db.execute(select(MarketAsset.id, MarketAsset.current_price)).all())
    for s in db.execute(select(SwapPosition).where(SwapPosition.status == "open")).scalars().all():
        if -pnl(s, prices.get(s.receive_asset_id, s.receive_entry), prices.get(s.pay_asset_id) if s.pay_asset_id else None,
                now) < s.margin * MAINTENANCE:
            continue
        locked = db.execute(select(SwapPosition).where(SwapPosition.id == s.id, SwapPosition.status == "open")
                            .with_for_update(skip_locked=True)).scalar_one_or_none()
        if locked is None:
            continue
        payout = _settle(db, locked, now, "liquidated")
        notify(db, s.user_id, "swap_liquidated", "스왑 강제청산",
               f"손실이 증거금의 {int(MAINTENANCE * 100)}%에 닿아 정리됐어요. 돌려받은 증거금 {payout:,}", "/derivatives")
        done += 1
    return done


def mine(db: Session, user: User) -> list[dict]:
    rows = db.execute(select(SwapPosition).where(SwapPosition.user_id == user.id)
                      .order_by(SwapPosition.id.desc()).limit(50)).scalars().all()
    ids = {r.receive_asset_id for r in rows} | {r.pay_asset_id for r in rows if r.pay_asset_id}
    assets = {a.id: (a, c) for a, c in db.execute(select(MarketAsset, Channel).join(Channel, Channel.id == MarketAsset.channel_id)
                                                  .where(MarketAsset.id.in_(ids or {-1}))).all()}
    now = utcnow()
    out = []
    for s in rows:
        a, ca = assets[s.receive_asset_id]
        b = assets.get(s.pay_asset_id) if s.pay_asset_id else None
        live = pnl(s, a.current_price, b[0].current_price if b else None, now) if s.status == "open" else s.pnl
        out.append({"id": s.id, "receive": {"asset_id": a.id, "title": ca.title.replace("[DEMO] ", ""),
                                            "entry": s.receive_entry, "price": a.current_price},
                    "pay": ({"asset_id": b[0].id, "title": b[1].title.replace("[DEMO] ", ""), "entry": s.pay_entry,
                             "price": b[0].current_price} if b else {"fixed_rate_pct": (s.fixed_rate_bps or 0) / 100}),
                    "notional": s.notional, "margin": s.margin, "pnl": live,
                    "roe": round(live / s.margin * 100, 2) if s.margin else 0.0,
                    "status": s.status, "opened_at": s.opened_at, "closed_at": s.closed_at})
    return out


def open_value(db: Session, user_ids: list[int]) -> dict[int, int]:
    now = utcnow()
    prices = dict(db.execute(select(MarketAsset.id, MarketAsset.current_price)).all())
    out: dict[int, int] = {}
    for s in db.execute(select(SwapPosition).where(SwapPosition.user_id.in_(user_ids),
                                                   SwapPosition.status == "open")).scalars():
        v = s.margin + pnl(s, prices.get(s.receive_asset_id, s.receive_entry),
                           prices.get(s.pay_asset_id) if s.pay_asset_id else None, now)
        out[s.user_id] = out.get(s.user_id, 0) + max(0, v)
    return out


def settle_asset(db: Session, asset_id: int) -> int:
    """상장폐지 / 리셋: close every open swap that has this stock on either side, at the stock's
    current (settlement) price."""
    now = utcnow()
    n = 0
    for s in db.execute(select(SwapPosition).where(
            SwapPosition.status == "open",
            (SwapPosition.receive_asset_id == asset_id) | (SwapPosition.pay_asset_id == asset_id))
            .with_for_update()).scalars().all():
        payout = _settle(db, s, now, "closed")
        notify(db, s.user_id, "swap_settled", "스왑 정산 (종목 상장폐지)", f"정산액 {payout:,} 크레딧", "/derivatives")
        n += 1
    return n
