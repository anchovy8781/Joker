"""Extra game features: 주간 시즌 리그 and 배당 (services/season.py)."""

from fastapi import APIRouter, Depends
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.db import get_db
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
    return {"yields": {a.id: season.dividend_bps(a) / 100 for a, _ in rows},
            "received": [{"at": t, "amount": int(x), "memo": m} for t, x, m in mine],
            "total": int(sum(x for _, x, _ in mine))}
