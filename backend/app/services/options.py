"""옵션: buy calls and puts on listed stocks; cash-settled at expiry.

* Series: 1시간물 (the next full hour + 1), 당일물 (next midnight KST), 주간물 (next Sunday midnight KST).
* Strikes: 90 / 95 / 100 / 105 / 110% of the current price, on the 호가단위 grid.
* One contract = CONTRACT_SIZE shares. The price is Black-Scholes (no rates, no dividends) with
  the stock's own volatility measured from its last six hours of minute bars (2%-15% a day),
  plus a 2% spread when buying and minus it when selling back before expiry.
* At expiry: a call pays (price - strike) x shares, a put (strike - price) x shares, if positive.
Players only buy options (their loss is the premium); writing them is what the 커버드콜 ETF does.
"""

import math
import uuid
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.errors import AppError
from app.models import Channel, MarketAsset, MarketBar, OptionPosition, User
from app.security import utcnow
from app.services import krx
from app.services.ledger import lock_account, post_entry
from app.services.notify import notify

KST = ZoneInfo("Asia/Seoul")
CONTRACT_SIZE = 10
SPREAD = 0.02
MONEYNESS = (0.90, 0.95, 1.00, 1.05, 1.10)
MAX_OPEN = 50


def _ncdf(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def bs_price(kind: str, spot: float, strike: float, days: float, vol_day: float) -> float:
    """Black-Scholes per share, time in days and volatility per day (zero rate)."""
    intrinsic = max(0.0, spot - strike) if kind == "call" else max(0.0, strike - spot)
    if days <= 0 or vol_day <= 0:
        return intrinsic
    sd = vol_day * math.sqrt(days)
    d1 = (math.log(spot / strike) + 0.5 * sd * sd) / sd
    d2 = d1 - sd
    if kind == "call":
        return spot * _ncdf(d1) - strike * _ncdf(d2)
    return strike * _ncdf(-d2) - spot * _ncdf(-d1)


def daily_vol(db: Session, asset_id: int) -> float:
    closes = db.execute(select(MarketBar.close_price).where(
        MarketBar.asset_id == asset_id, MarketBar.interval == "1m",
        MarketBar.timestamp >= utcnow() - timedelta(hours=6)).order_by(MarketBar.timestamp)).scalars().all()
    rets = [math.log(b / a) for a, b in zip(closes, closes[1:]) if a and b]
    if len(rets) < 20:
        return 0.04
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / (len(rets) - 1)
    return max(0.02, min(0.15, math.sqrt(var * 1440)))  # minute bars → per day


def expiries(now: datetime) -> list[tuple[str, datetime]]:
    k = now.astimezone(KST)
    hour = (k.replace(minute=0, second=0, microsecond=0) + timedelta(hours=2)).astimezone(now.tzinfo)
    midnight = (k.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1))
    sunday = midnight + timedelta(days=((6 - k.weekday()) % 7) or 7)  # on a Sunday: next week's
    return [("1시간물", hour), ("당일물", midnight.astimezone(now.tzinfo)), ("주간물", sunday.astimezone(now.tzinfo))]


def _days(expiry: datetime, now: datetime) -> float:
    return max(0.0, (expiry - now).total_seconds() / 86_400)


def chain(db: Session, asset_id: int) -> dict:
    a = db.get(MarketAsset, asset_id)
    if a is None:
        raise AppError(404, "ASSET_NOT_FOUND", "종목을 찾을 수 없어요")
    now = utcnow()
    vol = daily_vol(db, asset_id)
    spot = a.current_price
    series = []
    for label, exp in expiries(now):
        rows = []
        for m in MONEYNESS:
            k = krx.floor_tick(int(spot * m)) if m < 1 else krx.ceil_tick(int(spot * m))
            rows.append({"strike": k,
                         "call": round(bs_price("call", spot, k, _days(exp, now), vol) * (1 + SPREAD), 1),
                         "put": round(bs_price("put", spot, k, _days(exp, now), vol) * (1 + SPREAD), 1)})
        series.append({"label": label, "expiry": exp, "strikes": rows})
    return {"spot": spot, "vol_day_pct": round(vol * 100, 2), "contract_size": CONTRACT_SIZE, "series": series}


def buy(db: Session, user: User, asset_id: int, kind: str, strike: int, expiry_label: str, contracts: int) -> OptionPosition:
    if user.status != "active":
        raise AppError(403, "ACCOUNT_RESTRICTED", "이 계정은 거래가 제한되어 있어요")
    if kind not in ("call", "put") or contracts < 1:
        raise AppError(422, "INVALID_ORDER", "콜/풋과 계약 수를 확인해 주세요")
    a = db.get(MarketAsset, asset_id)
    if a is None or a.trading_status != "active":
        raise AppError(409, "NOT_TRADABLE", "지금은 옵션을 살 수 없는 종목이에요")
    now = utcnow()
    exp = dict(expiries(now)).get(expiry_label)
    # any on-tick strike near the money (the chain moves with the price while a player decides)
    if exp is None or not krx.on_tick(strike) or not 0.8 * a.current_price <= strike <= 1.2 * a.current_price:
        raise AppError(422, "INVALID_SERIES", "지금 열려 있는 만기·행사가가 아니에요")
    acct = lock_account(db, user.id)
    if db.query(OptionPosition).filter_by(user_id=user.id, status="open").count() >= MAX_OPEN:
        raise AppError(409, "TOO_MANY_POSITIONS", f"옵션은 동시에 {MAX_OPEN}건까지예요")
    per_share = bs_price(kind, a.current_price, strike, _days(exp, now), daily_vol(db, asset_id)) * (1 + SPREAD)
    premium = max(1, math.ceil(per_share * CONTRACT_SIZE * contracts))
    if acct.cash_balance - acct.reserved_cash < premium:
        raise AppError(409, "INSUFFICIENT_FUNDS", "프리미엄을 낼 현금이 부족해요", {"required": premium})
    p = OptionPosition(user_id=user.id, asset_id=asset_id, kind=kind, strike=strike, expiry=exp,
                       contracts=contracts, premium_paid=premium)
    db.add(p)
    db.flush()
    post_entry(db, acct, entry_type="option_premium", amount=-premium, transaction_id=uuid.uuid4(),
               reference_type="option", reference_id=p.id,
               memo=f"{a.symbol} {'콜' if kind == 'call' else '풋'} {strike:,} {expiry_label} {contracts}계약")
    return p


def _value(db: Session, p: OptionPosition, spot: int, now: datetime, vol: float | None = None) -> int:
    v = bs_price(p.kind, spot, p.strike, _days(p.expiry, now), vol if vol is not None else daily_vol(db, p.asset_id))
    return int(v * (1 - SPREAD) * CONTRACT_SIZE * p.contracts)


def _pay(db: Session, p: OptionPosition, amount: int, status: str, now: datetime) -> None:
    p.status, p.payout, p.closed_at = status, amount, now
    if amount > 0:
        post_entry(db, lock_account(db, p.user_id), entry_type="option_payout", amount=amount,
                   transaction_id=uuid.uuid4(), reference_type="option", reference_id=p.id,
                   memo="옵션 만기 정산" if status == "expired" else "옵션 매도")
    db.flush()


def sell(db: Session, user: User, position_id: int) -> dict:
    p = db.execute(select(OptionPosition).where(OptionPosition.id == position_id).with_for_update()).scalar_one_or_none()
    if p is None or p.user_id != user.id:
        raise AppError(404, "NOT_FOUND", "옵션을 찾을 수 없어요")
    if p.status != "open":
        raise AppError(409, "ALREADY_CLOSED", "이미 정리된 옵션이에요")
    now = utcnow()
    if p.expiry <= now:
        raise AppError(409, "EXPIRED", "이미 만기가 지난 옵션이에요. 곧 자동 정산돼요")
    amount = _value(db, p, db.get(MarketAsset, p.asset_id).current_price, now)
    _pay(db, p, amount, "closed", now)
    return {"id": p.id, "payout": amount, "pnl": amount - p.premium_paid}


def settle_due(db: Session, now: datetime | None = None) -> int:
    now = now or utcnow()
    done = 0
    for p in db.execute(select(OptionPosition).where(OptionPosition.status == "open", OptionPosition.expiry <= now)
                        .with_for_update(skip_locked=True)).scalars().all():
        a = db.get(MarketAsset, p.asset_id)
        spot = db.execute(select(MarketBar.close_price).where(
            MarketBar.asset_id == p.asset_id, MarketBar.interval == "1m", MarketBar.timestamp <= p.expiry)
            .order_by(MarketBar.timestamp.desc()).limit(1)).scalar() or a.current_price
        intrinsic = max(0, spot - p.strike) if p.kind == "call" else max(0, p.strike - spot)
        amount = intrinsic * CONTRACT_SIZE * p.contracts
        _pay(db, p, amount, "expired", now)
        notify(db, p.user_id, "option_expired", f"{a.symbol} 옵션 만기",
               f"{'콜' if p.kind == 'call' else '풋'} {p.strike:,} · 만기 가격 {spot:,} · "
               + (f"{amount:,} 크레딧 정산" if amount else "가치 없이 소멸했어요"), f"/assets/{a.id}")
        done += 1
    return done


def mine(db: Session, user: User, asset_id: int | None = None) -> list[dict]:
    q = (select(OptionPosition, MarketAsset, Channel).join(MarketAsset, MarketAsset.id == OptionPosition.asset_id)
         .join(Channel, Channel.id == MarketAsset.channel_id).where(OptionPosition.user_id == user.id))
    if asset_id is not None:
        q = q.where(OptionPosition.asset_id == asset_id)
    now = utcnow()
    out = []
    vols: dict[int, float] = {}
    for p, a, c in db.execute(q.order_by(OptionPosition.id.desc()).limit(50)).all():
        if p.status == "open":
            vols.setdefault(a.id, daily_vol(db, a.id))
            value = _value(db, p, a.current_price, now, vols[a.id])
        else:
            value = p.payout or 0
        out.append({"id": p.id, "asset_id": a.id, "symbol": a.symbol, "title": c.title.replace("[DEMO] ", ""),
                    "kind": p.kind, "strike": p.strike, "expiry": p.expiry, "contracts": p.contracts,
                    "premium_paid": p.premium_paid, "value": value, "pnl": value - p.premium_paid,
                    "status": p.status, "spot": a.current_price})
    return out


def open_value(db: Session, user_ids: list[int]) -> dict[int, int]:
    now = utcnow()
    out: dict[int, int] = {}
    for p, spot in db.execute(select(OptionPosition, MarketAsset.current_price)
                              .join(MarketAsset, MarketAsset.id == OptionPosition.asset_id)
                              .where(OptionPosition.user_id.in_(user_ids), OptionPosition.status == "open")).all():
        out[p.user_id] = out.get(p.user_id, 0) + _value(db, p, spot, now, 0.04)
    return out


def count_open(db: Session) -> int:
    return int(db.execute(select(func.count(OptionPosition.id)).where(OptionPosition.status == "open")).scalar_one())


def settle_asset(db: Session, asset_id: int, price: int) -> int:
    """상장폐지 / 리셋: every open option on a stock expires now at its intrinsic value."""
    now = utcnow()
    n = 0
    for p in db.execute(select(OptionPosition).where(OptionPosition.asset_id == asset_id,
                                                     OptionPosition.status == "open").with_for_update()).scalars().all():
        intrinsic = max(0, price - p.strike) if p.kind == "call" else max(0, p.strike - price)
        amount = intrinsic * CONTRACT_SIZE * p.contracts
        _pay(db, p, amount, "expired", now)
        notify(db, p.user_id, "option_expired", "옵션 만기 (종목 상장폐지)",
               f"{'콜' if p.kind == 'call' else '풋'} {p.strike:,} · 정산가 {price:,} · "
               + (f"{amount:,} 크레딧 정산" if amount else "가치 없이 소멸했어요"), f"/assets/{asset_id}")
        n += 1
    return n
