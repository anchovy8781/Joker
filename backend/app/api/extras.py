"""Extra game features: 주간 시즌 리그 and 배당 (services/season.py)."""

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.db import get_db, run_in_transaction
from app.models import Channel, MarketAsset, User
from app.security import optional_user, require_user
from app.services import season

router = APIRouter(prefix="/api", tags=["extras"])


@router.get("/season")
def get_season(user: User | None = Depends(optional_user), db: Session = Depends(get_db)):
    out = season.view(db, user)
    db.commit()  # snapshots of players new to the season
    return out


@router.get("/dividends")
def get_dividends(user: User = Depends(require_user), db: Session = Depends(get_db)):
    """What each stock pays per week, and what I have received."""
    rows = db.execute(select(MarketAsset, Channel).join(Channel, Channel.id == MarketAsset.channel_id)
                      .where(Channel.listing_status == "listed")).all()
    mine = db.execute(text(
        "SELECT created_at, amount, memo FROM ledger_entries WHERE user_id = :u AND entry_type = 'dividend' "
        "ORDER BY id DESC LIMIT 30"), {"u": user.id}).all()
    decl = {aid: {"per_share": p, "ex_at": x, "ex_done": d, "paid": pd} for aid, p, x, d, pd in db.execute(text(
        "SELECT asset_id, per_share, ex_at, ex_done, paid FROM dividend_declarations WHERE week = :w"),
        {"w": season.season_key(season.utcnow())}).all()}
    return {"yields": {a.id: season.dividend_bps(a) / 100 for a, _ in rows}, "declared": decl,
            "received": [{"at": t, "amount": int(x), "memo": m} for t, x, m in mine],
            "total": int(sum(x for _, x, _ in mine))}


# ------------------------------------------------------------------ 지분율
@router.get("/assets/{asset_id}/ownership")
def ownership(asset_id: int, user: User | None = Depends(optional_user), db: Session = Depends(get_db)):
    """지분율: who holds how much of a stock (players by nickname, the market maker and the bots as groups),
    the 대차잔고, the lister and a 복귀 프리미엄 badge."""
    from app.services import lending
    from app.services.fun import display_name

    a = db.get(MarketAsset, asset_id)
    if a is None:
        from app.errors import AppError

        raise AppError(404, "ASSET_NOT_FOUND", "종목을 찾을 수 없어요")
    total = a.shares_outstanding
    rows = db.execute(text(
        "SELECT p.user_id, p.quantity, u.role, COALESCE(u.nickname, u.username) FROM positions p JOIN users u ON u.id = p.user_id "
        "WHERE p.asset_id = :a AND p.quantity > 0 ORDER BY p.quantity DESC"), {"a": asset_id}).all()
    players = [(uid, q, n) for uid, q, role, n in rows if role == "user"]
    mm = sum(q for _, q, role, _ in rows if role == "system")
    bots = sum(q for _, q, role, _ in rows if role == "bot")
    mine = next((q for uid, q, _ in players if user is not None and uid == user.id), 0)
    ch = db.get(Channel, a.channel_id)
    lister = db.get(User, ch.requested_by) if ch.requested_by else None
    comeback = db.execute(text("SELECT expires_at FROM market_events WHERE asset_id = :a AND event_type = 'comeback' AND expires_at > now() "
                               "ORDER BY id DESC LIMIT 1"), {"a": asset_id}).scalar()
    return {"shares_outstanding": total,
            "top": [{"name": n, "quantity": int(q), "pct": round(q * 100 / total, 3), "me": user is not None and uid == user.id}
                    for uid, q, n in players[:10]],
            "players_pct": round(sum(q for _, q, _ in players) * 100 / total, 3), "market_maker_pct": round(mm * 100 / total, 3),
            "bots_pct": round(bots * 100 / total, 3), "my_quantity": int(mine), "my_pct": round(mine * 100 / total, 4),
            "lending": lending.balance(db, asset_id), "lister": display_name(lister) if lister else "운영자",
            "comeback_until": comeback}


# ------------------------------------------------------------------ 대차 / 공매도
class LoanIn(BaseModel):
    asset_id: int
    quantity: int = Field(ge=1, le=10**9)


@router.get("/assets/{asset_id}/lending")
def lending_balance(asset_id: int, db: Session = Depends(get_db)):
    from app.services import lending

    return lending.balance(db, asset_id)


@router.get("/lending")
def my_loans(user: User = Depends(require_user), db: Session = Depends(get_db)):
    from app.services import lending

    return lending.mine(db, user)


@router.post("/lending/borrow", status_code=201)
def borrow(body: LoanIn, user: User = Depends(require_user), db: Session = Depends(get_db)):
    from app.services import lending

    uid = user.id
    return run_in_transaction(db, lambda s: lending.borrow(s, s.get(User, uid), body.asset_id, body.quantity))


@router.post("/lending/short", status_code=201)
def short(body: LoanIn, user: User = Depends(require_user), db: Session = Depends(get_db)):
    from app.services import lending

    uid = user.id
    return run_in_transaction(db, lambda s: lending.short_sell(s, s.get(User, uid), body.asset_id, body.quantity))


@router.post("/lending/{loan_id}/repay")
def repay(loan_id: int, user: User = Depends(require_user), db: Session = Depends(get_db)):
    from app.services import lending

    uid = user.id
    return run_in_transaction(db, lambda s: lending.repay(s, s.get(User, uid), loan_id))


# ------------------------------------------------------------------ 친구 / DM
class NameIn(BaseModel):
    name: str = Field(min_length=1, max_length=40)


class DmIn(BaseModel):
    body: str = Field(min_length=1, max_length=600)


@router.get("/friends")
def friends_overview(user: User = Depends(require_user), db: Session = Depends(get_db)):
    from app.services import friends

    return friends.overview(db, user)


@router.post("/friends/request")
def friend_request(body: NameIn, user: User = Depends(require_user), db: Session = Depends(get_db)):
    from app.services import friends

    uid = user.id
    return run_in_transaction(db, lambda s: friends.request(s, s.get(User, uid), body.name))


@router.post("/friends/{other_id}/accept")
def friend_accept(other_id: int, user: User = Depends(require_user), db: Session = Depends(get_db)):
    from app.services import friends

    uid = user.id
    return run_in_transaction(db, lambda s: friends.accept(s, s.get(User, uid), other_id))


@router.post("/friends/{other_id}/remove")
def friend_remove(other_id: int, user: User = Depends(require_user), db: Session = Depends(get_db)):
    from app.services import friends

    uid = user.id
    return run_in_transaction(db, lambda s: friends.decline_or_remove(s, s.get(User, uid), other_id))


@router.get("/dm/unread")
def dm_unread(user: User = Depends(require_user), db: Session = Depends(get_db)):
    from app.services import friends

    return {"unread": friends.unread_count(db, user)}


@router.get("/dm/{other_id}")
def dm_thread(other_id: int, after_id: int = 0, user: User = Depends(require_user), db: Session = Depends(get_db)):
    from app.services import friends

    uid = user.id
    return run_in_transaction(db, lambda s: friends.thread(s, s.get(User, uid), other_id, after_id))


@router.post("/dm/{other_id}", status_code=201)
def dm_send(other_id: int, body: DmIn, user: User = Depends(require_user), db: Session = Depends(get_db)):
    from app.services import friends

    uid = user.id
    return run_in_transaction(db, lambda s: friends.send(s, s.get(User, uid), other_id, body.body))


# ------------------------------------------------------------------ 장르 지수
@router.get("/indices")
def indices(db: Session = Depends(get_db)):
    from app.services import genre

    out = genre.overview(db)
    db.commit()
    return out


# ------------------------------------------------------------------ 채널 인수 경매
class TakeoverIn(BaseModel):
    asset_id: int
    min_bid: int = Field(ge=1_000, le=10**12)
    hours: float = Field(default=24, gt=0, le=72)


class BidIn(BaseModel):
    amount: int = Field(ge=1, le=10**12)


@router.get("/takeovers")
def takeovers(asset_id: int | None = None, db: Session = Depends(get_db)):
    from app.services import takeover

    return takeover.listing(db, asset_id)


@router.post("/takeovers", status_code=201)
def takeover_start(body: TakeoverIn, user: User = Depends(require_user), db: Session = Depends(get_db)):
    from app.services import takeover

    uid = user.id
    return run_in_transaction(db, lambda s: takeover.start(s, s.get(User, uid), body.asset_id, body.min_bid, body.hours))


@router.post("/takeovers/{auction_id}/bid")
def takeover_bid(auction_id: int, body: BidIn, user: User = Depends(require_user), db: Session = Depends(get_db)):
    from app.services import takeover

    uid = user.id
    return run_in_transaction(db, lambda s: takeover.bid(s, s.get(User, uid), auction_id, body.amount))


@router.post("/takeovers/{auction_id}/cancel")
def takeover_cancel(auction_id: int, user: User = Depends(require_user), db: Session = Depends(get_db)):
    from app.services import takeover

    uid = user.id
    return run_in_transaction(db, lambda s: takeover.cancel(s, s.get(User, uid), auction_id))
