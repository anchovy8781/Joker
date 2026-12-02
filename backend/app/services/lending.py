"""대차거래와 공매도.

* 대차(차입): a player borrows shares of a stock from the market maker's inventory against cash
  collateral (150% of the shares' value, taken out of cash like a futures margin) and pays a daily
  fee (LOAN_FEE_BPS_DAY of the value). The shares land in the player's account like any others.
* 공매도: borrow, then sell the borrowed shares at the market. To close, buy the shares back and
  return them (대차 상환): the collateral comes back, minus the fees.
* 강제상환: when the collateral falls under 120% of the shares' value (the price went up) the loan is
  closed at once: shares are returned if the player holds them, otherwise the shares' value is paid
  to the market maker out of the collateral and the rest comes back.
* 대차잔고: the open loans per stock (shares and % of the shares outstanding), capped at
  LEND_CAP_BPS of the shares outstanding, shown on every stock.
Shares only move between real accounts, so share conservation always holds.
"""

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import get_settings
from app.errors import AppError
from app.models import MarketAsset, Position, User
from app.security import utcnow
from app.services.ledger import lock_account, post_entry
from app.services.notify import notify

COLLATERAL = 1.5
MAINTENANCE = 1.2
LOAN_FEE_BPS_DAY = 5
LEND_CAP_BPS = 1_000  # at most 10% of a stock's shares can be out on loan
MAX_OPEN = 10


def _pos(db: Session, user_id: int, asset_id: int) -> Position:
    db.flush()
    p = db.get(Position, (user_id, asset_id), populate_existing=True)
    if p is None:
        p = Position(user_id=user_id, asset_id=asset_id, quantity=0, reserved_quantity=0,
                     average_cost=Decimal(0), realized_pnl=Decimal(0))
        db.add(p)
        db.flush()
    return p


def balance(db: Session, asset_id: int) -> dict:
    """대차잔고 of a stock."""
    a = db.get(MarketAsset, asset_id)
    if a is None:
        raise AppError(404, "ASSET_NOT_FOUND", "종목을 찾을 수 없어요")
    out = int(db.execute(text("SELECT COALESCE(SUM(quantity), 0) FROM share_loans WHERE asset_id = :a AND status = 'open'"),
                         {"a": asset_id}).scalar_one())
    cap = a.shares_outstanding * LEND_CAP_BPS // 10_000
    from app.services.listing import get_market_maker

    mm = get_market_maker(db)
    mp = db.get(Position, (mm.id, asset_id))
    free = max(0, (mp.quantity - mp.reserved_quantity) if mp else 0)
    return {"asset_id": asset_id, "on_loan": out, "on_loan_pct": round(out * 100 / a.shares_outstanding, 3),
            "lendable": max(0, min(free, cap - out)), "cap": cap, "fee_bps_day": LOAN_FEE_BPS_DAY,
            "collateral_pct": int(COLLATERAL * 100), "maintenance_pct": int(MAINTENANCE * 100)}


def borrow(db: Session, user: User, asset_id: int, quantity: int) -> dict:
    if user.status != "active":
        raise AppError(403, "ACCOUNT_RESTRICTED", "이 계정은 거래가 제한되어 있어요")
    if quantity < 1:
        raise AppError(422, "INVALID_QUANTITY", "수량을 확인해 주세요")
    from app.services.orders import lock_asset

    acct = lock_account(db, user.id)
    a = lock_asset(db, asset_id)
    if a.trading_status != "active" or a.vi_until is not None:
        raise AppError(409, "NOT_TRADABLE", "지금은 대차를 할 수 없는 종목이에요")
    if db.execute(text("SELECT count(*) FROM share_loans WHERE user_id = :u AND status = 'open'"), {"u": user.id}).scalar_one() >= MAX_OPEN:
        raise AppError(409, "TOO_MANY_LOANS", f"대차는 동시에 {MAX_OPEN}건까지예요")
    b = balance(db, asset_id)
    if quantity > b["lendable"]:
        raise AppError(409, "NOT_ENOUGH_TO_LEND", f"빌려줄 수 있는 주식이 부족해요 (대차 가능 {b['lendable']:,}주)")
    s = get_settings()
    me = _pos(db, user.id, asset_id)
    if s.market_guards and user.role == "user" and me.quantity + quantity > a.shares_outstanding * s.max_holding_bps // 10_000:
        raise AppError(422, "HOLDING_LIMIT", f"한 종목은 발행 주식의 {s.max_holding_bps / 100:g}%까지만 보유할 수 있어요")
    price = a.current_price
    collateral = -(-int(price * quantity * COLLATERAL * 100) // 100)
    if acct.cash_balance - acct.reserved_cash < collateral:
        raise AppError(409, "INSUFFICIENT_FUNDS", "담보금이 부족해요", {"required": collateral})
    from app.services.listing import get_market_maker

    mm = get_market_maker(db)
    mp = _pos(db, mm.id, asset_id)
    mp.quantity -= quantity
    total = me.average_cost * me.quantity + price * quantity
    me.quantity += quantity
    me.average_cost = (total / me.quantity).quantize(Decimal("0.000001"))
    loan_id = db.execute(text(
        "INSERT INTO share_loans (user_id, asset_id, quantity, open_price, collateral) "
        "VALUES (:u, :a, :q, :p, :c) RETURNING id"), {"u": user.id, "a": asset_id, "q": quantity, "p": price, "c": collateral}).scalar_one()
    post_entry(db, acct, entry_type="lending_settle", amount=-collateral, transaction_id=uuid.uuid4(),
               reference_type="loan", reference_id=loan_id, memo=f"{a.symbol} 대차 {quantity}주 담보 예치")
    return {"loan_id": loan_id, "quantity": quantity, "price": price, "collateral": collateral}


def _close(db: Session, loan: dict, status: str, price: int, now: datetime) -> dict:
    """Return the shares (in kind when the player holds them, else in cash at `price`) and the collateral."""
    from app.services.listing import get_market_maker

    mm = get_market_maker(db)
    me = _pos(db, loan["user_id"], loan["asset_id"])
    mp = _pos(db, mm.id, loan["asset_id"])
    q, collateral = loan["quantity"], loan["collateral"]
    refund, in_kind = collateral, False
    if me.quantity - me.reserved_quantity >= q:
        me.quantity -= q
        if me.quantity == 0:
            me.average_cost = Decimal(0)
        mp.quantity += q
        in_kind = True
        how = "주식 반환"
    else:  # cash settlement: the market maker is paid the shares' value out of the collateral
        owed = min(collateral, price * q)
        refund = collateral - owed
        post_entry(db, lock_account(db, mm.id), entry_type="lending_settle", amount=owed, transaction_id=uuid.uuid4(),
                   reference_type="loan", reference_id=loan["id"], memo="대차 현금 정산 (시장조성자 수취)") if owed > 0 else None
        how = f"현금 정산 {owed:,}"
    if refund > 0:
        post_entry(db, lock_account(db, loan["user_id"]), entry_type="lending_settle", amount=refund,
                   transaction_id=uuid.uuid4(), reference_type="loan", reference_id=loan["id"], memo=f"대차 상환 ({how})")
    db.execute(text("UPDATE share_loans SET status = :s, closed_at = :n, close_price = :p, in_kind = :k WHERE id = :i"),
               {"s": status, "n": now, "p": price, "i": loan["id"], "k": in_kind})
    return {"loan_id": loan["id"], "refund": refund, "how": how}


def _loan(db: Session, loan_id: int, lock: bool = True) -> dict | None:
    r = db.execute(text("SELECT id, user_id, asset_id, quantity, open_price, collateral, status, fee_through FROM share_loans "
                        f"WHERE id = :i {'FOR UPDATE' if lock else ''}"), {"i": loan_id}).mappings().first()
    return dict(r) if r else None


def repay(db: Session, user: User, loan_id: int) -> dict:
    lock_account(db, user.id)
    loan = _loan(db, loan_id)
    if loan is None or loan["user_id"] != user.id:
        raise AppError(404, "NOT_FOUND", "대차를 찾을 수 없어요")
    if loan["status"] != "open":
        raise AppError(409, "ALREADY_CLOSED", "이미 상환된 대차예요")
    a = db.get(MarketAsset, loan["asset_id"])
    me = _pos(db, user.id, loan["asset_id"])
    if me.quantity - me.reserved_quantity < loan["quantity"]:
        raise AppError(409, "NOT_ENOUGH_SHARES", f"갚을 주식이 부족해요. 먼저 {loan['quantity']:,}주를 사 주세요 (주문 중인 수량 제외)")
    accrue(db, loan, utcnow())
    loan = _loan(db, loan_id)
    return _close(db, loan, "repaid", a.current_price, utcnow())


def accrue(db: Session, loan: dict, now: datetime) -> int:
    """Charge the fee for the time since the last charge, from cash (or from the collateral when cash runs out)."""
    secs = (now - loan["fee_through"]).total_seconds()
    if secs < 60:
        return 0
    a = db.get(MarketAsset, loan["asset_id"])
    fee = int(a.current_price * loan["quantity"] * LOAN_FEE_BPS_DAY / 10_000 * secs / 86_400)
    db.execute(text("UPDATE share_loans SET fee_through = :n WHERE id = :i"), {"n": now, "i": loan["id"]})
    if fee < 1:
        return 0
    acct = lock_account(db, loan["user_id"])
    if acct.cash_balance - acct.reserved_cash >= fee:
        post_entry(db, acct, entry_type="lending_fee", amount=-fee, transaction_id=uuid.uuid4(),
                   reference_type="loan", reference_id=loan["id"], memo=f"{a.symbol} 대차 수수료")
    else:  # not enough cash: the fee shrinks the collateral
        db.execute(text("UPDATE share_loans SET collateral = GREATEST(0, collateral - :f) WHERE id = :i"), {"f": fee, "i": loan["id"]})
    return fee


def short_sell(db: Session, user: User, asset_id: int, quantity: int) -> dict:
    """공매도: borrow, then sell the borrowed shares at the market, in one step."""
    from app.services import orders as engine

    got = borrow(db, user, asset_id, quantity)
    res = engine.place_order(db, user, engine.OrderRequest(asset_id, "sell", "market", quantity, None, f"short:{uuid.uuid4().hex}"))
    sold = sum(t.quantity for t in res.trades)
    if sold < quantity:  # the book could not take it all: undo, nothing is left half-done
        raise AppError(409, "SHORT_NOT_FILLED", "호가가 부족해 공매도를 다 채우지 못했어요. 수량을 줄여 주세요")
    return {**got, "sold": sold}


def liquidate_due(db: Session) -> int:
    """강제상환: close every loan whose collateral fell under the maintenance ratio."""
    now = utcnow()
    n = 0
    rows = db.execute(text(
        "SELECT l.id FROM share_loans l JOIN market_assets a ON a.id = l.asset_id "
        "WHERE l.status = 'open' AND l.collateral < a.current_price * l.quantity * :m"), {"m": MAINTENANCE}).scalars().all()
    for lid in rows:
        loan = _loan(db, lid)
        if loan is None or loan["status"] != "open":
            continue
        a = db.get(MarketAsset, loan["asset_id"])
        accrue(db, loan, now)
        loan = _loan(db, lid)
        res = _close(db, loan, "liquidated", a.current_price, now)
        notify(db, loan["user_id"], "loan_liquidated", f"{a.symbol} 대차 강제상환",
               f"담보가 부족해 {a.current_price:,}에 정리됐어요 ({res['how']}). 돌려받은 담보 {res['refund']:,}", f"/assets/{a.id}")
        n += 1
    return n


def accrue_all(db: Session) -> int:
    now = utcnow()
    n = 0
    for lid in db.execute(text("SELECT id FROM share_loans WHERE status = 'open' AND fee_through < :t"),
                          {"t": now}).scalars().all():
        loan = _loan(db, lid)
        if loan and loan["status"] == "open":
            n += 1 if accrue(db, loan, now) else 0
    return n


def settle_asset(db: Session, asset_id: int, price: int) -> int:
    """상장폐지 / 리셋: every loan on the stock is settled in cash at the settlement price."""
    now = utcnow()
    n = 0
    for lid in db.execute(text("SELECT id FROM share_loans WHERE asset_id = :a AND status = 'open' FOR UPDATE"),
                          {"a": asset_id}).scalars().all():
        loan = _loan(db, lid)
        # at delisting everyone's shares were already bought back at `price`: settle in cash
        me = _pos(db, loan["user_id"], asset_id)
        me.reserved_quantity = max(0, min(me.reserved_quantity, me.quantity))
        res = _close(db, loan, "closed", price, now)
        notify(db, loan["user_id"], "loan_settled", "대차 정산 (종목 상장폐지)", f"{res['how']} · 돌려받은 담보 {res['refund']:,}", "/portfolio")
        n += 1
    return n


def mine(db: Session, user: User) -> list[dict]:
    rows = db.execute(text(
        "SELECT l.id, l.asset_id, a.symbol, a.current_price, l.quantity, l.open_price, l.collateral, l.status, l.opened_at "
        "FROM share_loans l JOIN market_assets a ON a.id = l.asset_id WHERE l.user_id = :u "
        "ORDER BY l.id DESC LIMIT 50"), {"u": user.id}).all()
    out = []
    for i, aid, sym, price, q, op, col, st, at in rows:
        val = price * q
        out.append({"id": i, "asset_id": aid, "symbol": sym, "quantity": q, "open_price": op, "price": price,
                    "collateral": col, "ratio_pct": round(col * 100 / val, 1) if val else 0, "status": st,
                    "opened_at": at, "liquidation_price": int(col / (q * MAINTENANCE)) if q else 0,
                    "pnl_vs_open": (op - price) * q})
    return out


def open_value(db: Session, user_ids: list[int]) -> dict[int, int]:
    """Collateral minus what the borrowed shares are worth now (a liability), for total equity."""
    out: dict[int, int] = {}
    for uid, v in db.execute(text(
            "SELECT l.user_id, SUM(l.collateral - a.current_price * l.quantity) FROM share_loans l "
            "JOIN market_assets a ON a.id = l.asset_id WHERE l.status = 'open' AND l.user_id = ANY(:u) GROUP BY l.user_id"),
            {"u": user_ids}).all():
        out[uid] = int(v)
    return out
