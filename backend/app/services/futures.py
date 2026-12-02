"""선물거래: cash-settled perpetual futures on listed stocks.

A position is a bet on a stock's price, long (up) or short (down), with 1-10x leverage:
  * opening puts up margin = entry price × quantity ÷ leverage (plus a 0.05% fee) from cash
    (ledger: futures_margin); no shares change hands, so the stock market itself is untouched;
  * profit/loss = (price − entry) × quantity, sign-flipped for a short, marked at the last price;
  * closing pays back margin + profit/loss − fee (ledger: futures_settle), never below zero;
  * 강제청산: once the loss eats MAINTENANCE of the margin (80%) the position is closed at the
    market — the liquidation price is shown in advance. The rest of the margin is returned.
There is no expiry; positions stay open until closed or liquidated.
"""

import uuid
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.errors import AppError
from app.models import Channel, FuturesPosition, MarketAsset, User
from app.security import utcnow
from app.services.ledger import lock_account, post_entry
from app.services.notify import notify

LEVERAGES = (1, 2, 3, 5, 10)
FEE_BPS = 5  # 0.05% of the notional, on opening and on closing
MAINTENANCE = 0.8  # liquidated when the loss reaches 80% of the margin
MAX_OPEN = 10


def _fee(notional: int) -> int:
    return -(-notional * FEE_BPS // 10_000)


def pnl(p: FuturesPosition, price: int) -> int:
    move = (price - p.entry_price) * p.qty
    return move if p.side == "long" else -move


def liquidation_price(side: str, entry: int, leverage: int) -> int:
    """The price at which the loss reaches MAINTENANCE of the margin."""
    move = entry * MAINTENANCE / leverage
    return max(1, int(entry - move)) if side == "long" else int(entry + move)


def _check_notional(db: Session, user: User, asset: MarketAsset, notional: int) -> None:
    """시세조종 방지: a player's open futures on one stock add up to at most 1% of its market cap."""
    s = get_settings()
    if not s.market_guards or user.role != "user":
        return
    from app.services import liquidity

    limit = liquidity.effective_cap(asset) * s.derivative_cap_bps // 10_000
    open_ = sum(p.entry_price * p.qty for p in db.execute(select(FuturesPosition).where(
        FuturesPosition.user_id == user.id, FuturesPosition.asset_id == asset.id,
        FuturesPosition.status == "open")).scalars())
    if open_ + notional > limit:
        raise AppError(422, "POSITION_LIMIT", f"한 종목의 선물은 시가총액의 {s.derivative_cap_bps / 100:g}%"
                                              f"({limit:,} 크레딧)까지예요")


def open_position(db: Session, user: User, asset_id: int, side: str, qty: int, leverage: int) -> FuturesPosition:
    if user.status != "active":
        raise AppError(403, "ACCOUNT_RESTRICTED", "이 계정은 거래가 제한되어 있어요")
    if side not in ("long", "short"):
        raise AppError(422, "INVALID_SIDE", "롱 또는 숏을 골라 주세요")
    if leverage not in LEVERAGES:
        raise AppError(422, "INVALID_LEVERAGE", f"레버리지는 {', '.join(f'{x}배' for x in LEVERAGES)} 중에서 골라요")
    if not 1 <= qty <= 100_000_000:
        raise AppError(422, "INVALID_QUANTITY", "수량을 확인해 주세요")
    asset = db.get(MarketAsset, asset_id)
    if asset is None or asset.trading_status != "active" or asset.vi_until is not None:
        raise AppError(409, "NOT_TRADABLE", "지금은 선물 거래를 할 수 없는 종목이에요")
    price = asset.current_price
    notional = price * qty
    acct = lock_account(db, user.id)  # serialize this user's opens before the count/cap checks
    if db.query(FuturesPosition).filter_by(user_id=user.id, status="open").count() >= MAX_OPEN:
        raise AppError(409, "TOO_MANY_POSITIONS", f"선물 포지션은 동시에 {MAX_OPEN}개까지예요")
    _check_notional(db, user, asset, notional)
    margin = -(-notional // leverage)
    fee = _fee(notional)
    if acct.cash_balance - acct.reserved_cash < margin + fee:
        raise AppError(409, "INSUFFICIENT_FUNDS", "증거금이 부족해요", {"required": margin + fee})
    p = FuturesPosition(user_id=user.id, asset_id=asset_id, side=side, qty=qty, leverage=leverage,
                        entry_price=price, margin=margin)
    db.add(p)
    db.flush()
    post_entry(db, acct, entry_type="futures_margin", amount=-(margin + fee), transaction_id=uuid.uuid4(),
               reference_type="futures", reference_id=p.id,
               memo=f"{asset.symbol} {'롱' if side == 'long' else '숏'} {qty}주 x{leverage} 증거금")
    return p


def _settle(db: Session, p: FuturesPosition, price: int, status: str, now: datetime) -> int:
    gain = pnl(p, price)
    payout = max(0, p.margin + gain - _fee(price * p.qty))
    p.status, p.exit_price, p.pnl, p.closed_at = status, price, payout - p.margin, now
    if payout > 0:
        post_entry(db, lock_account(db, p.user_id), entry_type="futures_settle", amount=payout,
                   transaction_id=uuid.uuid4(), reference_type="futures", reference_id=p.id,
                   memo=f"선물 {'청산' if status == 'closed' else '강제청산'} 정산")
    db.flush()
    return payout


def close_position(db: Session, user: User, position_id: int) -> dict:
    p = db.execute(select(FuturesPosition).where(FuturesPosition.id == position_id).with_for_update()).scalar_one_or_none()
    if p is None or p.user_id != user.id:
        raise AppError(404, "NOT_FOUND", "포지션을 찾을 수 없어요")
    if p.status != "open":
        raise AppError(409, "ALREADY_CLOSED", "이미 정리된 포지션이에요")
    price = db.get(MarketAsset, p.asset_id).current_price
    payout = _settle(db, p, price, "closed", utcnow())
    return {"id": p.id, "exit_price": price, "pnl": p.pnl, "payout": payout}


def liquidate_due(db: Session) -> int:
    """강제청산: close every position whose loss has reached MAINTENANCE of its margin."""
    rows = db.execute(select(FuturesPosition, MarketAsset).join(MarketAsset, MarketAsset.id == FuturesPosition.asset_id)
                      .where(FuturesPosition.status == "open")).all()
    now = utcnow()
    done = 0
    for p, a in rows:
        if -pnl(p, a.current_price) < p.margin * MAINTENANCE:
            continue
        locked = db.execute(select(FuturesPosition).where(FuturesPosition.id == p.id, FuturesPosition.status == "open")
                            .with_for_update(skip_locked=True)).scalar_one_or_none()
        if locked is None:
            continue
        payout = _settle(db, locked, a.current_price, "liquidated", now)
        notify(db, p.user_id, "futures_liquidated", f"{a.symbol} 선물 강제청산",
               f"손실이 증거금의 {int(MAINTENANCE * 100)}%에 닿아 {a.current_price:,}에 정리됐어요. 돌려받은 증거금 {payout:,}",
               f"/assets/{a.id}")
        done += 1
    return done


def mine(db: Session, user: User, asset_id: int | None = None) -> dict:
    q = (select(FuturesPosition, MarketAsset, Channel).join(MarketAsset, MarketAsset.id == FuturesPosition.asset_id)
         .join(Channel, Channel.id == MarketAsset.channel_id).where(FuturesPosition.user_id == user.id))
    if asset_id is not None:
        q = q.where(FuturesPosition.asset_id == asset_id)
    rows = db.execute(q.order_by(FuturesPosition.id.desc()).limit(50)).all()
    items = []
    for p, a, c in rows:
        live = pnl(p, a.current_price) if p.status == "open" else p.pnl
        items.append({"id": p.id, "asset_id": a.id, "symbol": a.symbol, "title": c.title.replace("[DEMO] ", ""),
                      "side": p.side, "qty": p.qty, "leverage": p.leverage, "entry_price": p.entry_price,
                      "price": a.current_price, "margin": p.margin, "pnl": live,
                      "roe": round(live / p.margin * 100, 2) if p.margin else 0.0,
                      "liquidation_price": liquidation_price(p.side, p.entry_price, p.leverage),
                      "status": p.status, "exit_price": p.exit_price, "opened_at": p.opened_at, "closed_at": p.closed_at})
    open_items = [i for i in items if i["status"] == "open"]
    return {"leverages": LEVERAGES, "fee_bps": FEE_BPS, "maintenance": MAINTENANCE,
            "open_value": sum(max(0, i["margin"] + i["pnl"]) for i in open_items), "items": items}


def open_value(db: Session, user_ids: list[int]) -> dict[int, int]:
    """What each user's open positions would pay back now (margin + P&L), for total equity."""
    out: dict[int, int] = {}
    for p, price in db.execute(select(FuturesPosition, MarketAsset.current_price)
                               .join(MarketAsset, MarketAsset.id == FuturesPosition.asset_id)
                               .where(FuturesPosition.user_id.in_(user_ids), FuturesPosition.status == "open")).all():
        out[p.user_id] = out.get(p.user_id, 0) + max(0, p.margin + pnl(p, price))
    return out


def settle_asset(db: Session, asset_id: int, price: int) -> int:
    """상장폐지 / 리셋: close every open futures position on a stock at the settlement price."""
    now = utcnow()
    n = 0
    for p in db.execute(select(FuturesPosition).where(FuturesPosition.asset_id == asset_id,
                                                      FuturesPosition.status == "open")
                        .with_for_update()).scalars().all():
        payout = _settle(db, p, price, "closed", now)
        notify(db, p.user_id, "futures_settled", "선물 포지션 정산", f"종목 상장폐지로 {price:,}에 정리됐어요. 정산액 {payout:,}",
               f"/assets/{asset_id}")
        n += 1
    return n
