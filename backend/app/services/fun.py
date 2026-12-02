"""재미 요소: 닉네임, 출석 룰렛, 주가 예측 게임, 시장 뉴스.

* 닉네임 — shown instead of the login name in chat, rankings and as a stock's 상장자.
* 출석 룰렛 — one spin per Korean day: credits (mostly small, rarely big) or a 상장요청권.
* 주가 예측 — "higher or lower in 30 minutes?" on any stock. A right call pays 2,000 credits
  times the current winning streak (up to ×5); judged on the last price at the deadline.
* 시장 뉴스 — headlines made from what actually happened: new listings (with the lister's
  nickname), new videos, VI, 상한가/하한가, the day's biggest movers, data events.
Rewards are ledger entries (mission_reward), so balances and reconciliation stay exact.
"""

import re
import secrets
import uuid
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.errors import AppError
from app.models import Channel, MarketAsset, MarketEvent, Prediction, RouletteSpin, User
from app.security import utcnow
from app.services.ledger import lock_account, post_entry
from app.services.notify import notify

KST = ZoneInfo("Asia/Seoul")
_rand = secrets.SystemRandom()


def display_name(user: User | None) -> str:
    return (user.nickname or user.username) if user else "운영자"


# ---------------------------------------------------------------- 닉네임
NICK_RE = re.compile(r"^[0-9A-Za-z가-힣_]{2,12}$")
RESERVED = ("운영자", "관리자", "admin", "system", "세력", "기관", "외국인", "market_maker", "ytx")


def set_nickname(db: Session, user: User, nickname: str) -> str:
    nick = nickname.strip()
    if not NICK_RE.match(nick):
        raise AppError(422, "INVALID_NICKNAME", "닉네임은 한글·영문·숫자·_ 2~12자예요")
    low = nick.lower()
    if any(low.startswith(r.lower()) for r in RESERVED):
        raise AppError(422, "RESERVED_NICKNAME", "쓸 수 없는 닉네임이에요")
    taken = db.execute(select(User.id).where(
        (func.lower(User.nickname) == low) | (User.normalized_username == low), User.id != user.id)).first()
    if taken:
        raise AppError(409, "NICKNAME_TAKEN", "이미 쓰이는 닉네임이에요")
    user.nickname = nick
    try:
        with db.begin_nested():
            db.flush()
    except IntegrityError:
        raise AppError(409, "NICKNAME_TAKEN", "이미 쓰이는 닉네임이에요")
    return nick


# ---------------------------------------------------------------- 프로필
COLORS = ("blue", "violet", "pink", "orange", "green", "teal", "gold", "slate")


def update_profile(db: Session, user: User, color: str | None, bio: str | None) -> dict:
    if color is not None:
        if color not in COLORS:
            raise AppError(422, "INVALID_COLOR", "고를 수 있는 색이 아니에요")
        user.profile_color = color
    if bio is not None:
        bio = " ".join(bio.split())[:80]
        user.bio = bio or None
    db.flush()
    return {"profile_color": user.profile_color, "bio": user.bio}


def profile(db: Session, name: str) -> dict:
    """Public profile: who they are, how they invest, what they achieved (never their cash)."""
    from app.models import Account, Position
    from app.services import products
    from app.services.progress import progress, tier_for

    low = name.strip().lower()
    u = db.execute(select(User).where(((func.lower(User.nickname) == low) | (User.normalized_username == low)),
                                      User.role.in_(("user", "admin")))).scalars().first()
    if u is None:
        raise AppError(404, "NOT_FOUND", "사용자를 찾을 수 없어요")
    acct = db.get(Account, u.id)
    holdings = db.execute(select(Position, MarketAsset, Channel).join(MarketAsset, MarketAsset.id == Position.asset_id)
                          .join(Channel, Channel.id == MarketAsset.channel_id)
                          .where(Position.user_id == u.id, Position.quantity > 0)).all()
    pv = sum(p.quantity * a.current_price for p, a, _ in holdings) + products.holdings_value(db, [u.id]).get(u.id, 0)
    equity = acct.cash_balance + pv
    prog = progress(db, u.id, equity)
    from app.config import get_settings

    grant = get_settings().signup_grant
    listed = db.execute(select(MarketAsset, Channel).join(Channel, Channel.id == MarketAsset.channel_id)
                        .where(Channel.requested_by == u.id, Channel.listing_status == "listed")).all()
    preds = dict(db.execute(select(Prediction.status, func.count(Prediction.id)).where(
        Prediction.user_id == u.id).group_by(Prediction.status)).all())
    spins = db.execute(select(RouletteSpin).where(RouletteSpin.user_id == u.id)).scalars().all()
    badges = []
    if listed:
        badges.append({"key": "lister", "label": "상장 개척자", "desc": f"채널 {len(listed)}개를 상장시켰어요"})
    if _streak(db, u.id) >= 3 or preds.get("won", 0) >= 10:
        badges.append({"key": "oracle", "label": "예언가", "desc": "주가 예측 3연승 또는 10회 적중"})
    if equity >= grant * 2:
        badges.append({"key": "doubler", "label": "자산 2배", "desc": "시작 자산의 두 배를 넘겼어요"})
    if len(holdings) >= 5:
        badges.append({"key": "diversified", "label": "분산 투자자", "desc": "5개 이상 종목 보유"})
    if any(s.prize in ("c100k", "ticket") for s in spins):
        badges.append({"key": "lucky", "label": "럭키", "desc": "룰렛 대박 당첨"})
    if len(spins) >= 7:
        badges.append({"key": "regular", "label": "개근", "desc": "룰렛 7일 이상"})
    top = sorted(holdings, key=lambda r: r[0].quantity * r[1].current_price, reverse=True)[:3]
    return {
        "name": u.nickname or u.username, "color": u.profile_color or "blue", "bio": u.bio,
        "joined_at": u.created_at, "tier": tier_for(equity)[0], "level": prog["level"],
        "return_pct": round((equity - grant) / grant * 100, 2),
        "listed": [{"asset_id": a.id, "symbol": a.symbol, "title": c.title.replace("[DEMO] ", ""), "price": a.current_price}
                   for a, c in listed],
        "top_holdings": [{"asset_id": a.id, "title": c.title.replace("[DEMO] ", ""),
                          "weight": round(p.quantity * a.current_price / pv * 100, 1) if pv else 0}
                         for p, a, c in top],
        "predictions": {"won": preds.get("won", 0), "lost": preds.get("lost", 0), "streak": _streak(db, u.id)},
        "badges": badges,
    }


# ---------------------------------------------------------------- 출석 룰렛
# (prize key, label, credits, weight) — about 7,700 credits on average
PRIZES = [
    ("c1k", "1,000 크레딧", 1_000, 40), ("c3k", "3,000 크레딧", 3_000, 25), ("c5k", "5,000 크레딧", 5_000, 15),
    ("c10k", "10,000 크레딧", 10_000, 10), ("c30k", "30,000 크레딧", 30_000, 6), ("c100k", "100,000 크레딧", 100_000, 3),
    ("ticket", "상장요청권 1장", 0, 1),
]


def _today() -> datetime:
    return utcnow().astimezone(KST).date()


def _reward(db: Session, user: User, amount: int, ref_type: str, ref_id: str, memo: str) -> None:
    post_entry(db, lock_account(db, user.id), entry_type="mission_reward", amount=amount,
               transaction_id=uuid.uuid4(), reference_type=ref_type, reference_id=ref_id, memo=memo)


def roulette_status(db: Session, user: User) -> dict:
    spin = db.get(RouletteSpin, (user.id, _today()))
    return {"spun_today": spin is not None, "prize": spin.prize if spin else None,
            "amount": spin.amount if spin else 0,
            "prizes": [{"key": k, "label": label, "weight": w} for k, label, _, w in PRIZES]}


def spin_roulette(db: Session, user: User) -> dict:
    if user.status != "active":
        raise AppError(403, "ACCOUNT_RESTRICTED", "이용이 제한된 계정이에요")
    day = _today()
    lock_account(db, user.id)  # one spin at a time per account
    if db.get(RouletteSpin, (user.id, day)) is not None:
        raise AppError(409, "ALREADY_SPUN", "오늘은 이미 돌렸어요. 내일 다시 도전하세요!")
    key, label, amount, _ = _rand.choices(PRIZES, weights=[p[3] for p in PRIZES])[0]
    db.add(RouletteSpin(user_id=user.id, day=day, prize=key, amount=amount))
    db.flush()
    if amount:
        _reward(db, user, amount, "roulette", f"{user.id}:{day.isoformat()}", f"출석 룰렛: {label}")
    else:  # the rare 상장요청권
        lock_account(db, user.id).listing_tickets += 1
    return {"prize": key, "label": label, "amount": amount, "index": [p[0] for p in PRIZES].index(key)}


# ---------------------------------------------------------------- 주가 예측
PREDICTION_MINUTES = 30
BASE_REWARD = 2_000
MAX_STREAK = 5
DAILY_LIMIT = 20


def _price_at(db: Session, asset_id: int, at: datetime) -> int | None:
    """The last traded price at or before `at` (minute bars)."""
    return db.execute(text(
        "SELECT close_price FROM market_bars WHERE asset_id = :a AND interval = '1m' AND timestamp <= :t "
        "ORDER BY timestamp DESC LIMIT 1"), {"a": asset_id, "t": at}).scalar()


def _streak(db: Session, user_id: int) -> int:
    n = 0
    for st in db.execute(select(Prediction.status).where(
            Prediction.user_id == user_id, Prediction.status.in_(("won", "lost")))
            .order_by(Prediction.resolved_at.desc(), Prediction.id.desc()).limit(MAX_STREAK)).scalars():
        if st != "won":
            break
        n += 1
    return n


def predict(db: Session, user: User, asset_id: int, direction: str) -> Prediction:
    if user.status != "active":
        raise AppError(403, "ACCOUNT_RESTRICTED", "이용이 제한된 계정이에요")
    if direction not in ("up", "down"):
        raise AppError(422, "INVALID_DIRECTION", "up 또는 down")
    asset = db.get(MarketAsset, asset_id)
    if asset is None or asset.trading_status != "active":
        raise AppError(409, "NOT_TRADABLE", "지금은 예측할 수 없는 종목이에요")
    lock_account(db, user.id)  # serialize concurrent predictions per user
    resolve_due(db, user_id=user.id)
    if db.execute(select(Prediction.id).where(Prediction.user_id == user.id, Prediction.asset_id == asset_id,
                                              Prediction.status == "open")).first():
        raise AppError(409, "ALREADY_PREDICTING", "이 종목은 이미 예측 중이에요. 결과를 기다려 주세요")
    since = datetime.combine(_today(), datetime.min.time(), KST)
    if db.execute(select(func.count(Prediction.id)).where(Prediction.user_id == user.id,
                                                          Prediction.created_at >= since)).scalar_one() >= DAILY_LIMIT:
        raise AppError(429, "PREDICTION_LIMIT", f"예측은 하루 {DAILY_LIMIT}번까지예요")
    now = utcnow()
    p = Prediction(user_id=user.id, asset_id=asset_id, direction=direction, start_price=asset.current_price,
                   resolve_at=now + timedelta(minutes=PREDICTION_MINUTES))
    db.add(p)
    db.flush()
    return p


def resolve_due(db: Session, user_id: int | None = None, now: datetime | None = None) -> int:
    """Judge every prediction whose time is up (for one user, or for everyone)."""
    now = now or utcnow()
    q = select(Prediction).where(Prediction.status == "open", Prediction.resolve_at <= now)
    if user_id is not None:
        q = q.where(Prediction.user_id == user_id)
    done = 0
    for p in db.execute(q.order_by(Prediction.resolve_at).with_for_update(skip_locked=True)).scalars().all():
        end = _price_at(db, p.asset_id, p.resolve_at)
        if end is None:
            end = db.get(MarketAsset, p.asset_id).current_price
        p.end_price, p.resolved_at = end, now
        moved = (end > p.start_price) - (end < p.start_price)
        asset = db.get(MarketAsset, p.asset_id)
        if moved == 0:
            p.status = "draw"
            msg = f"{asset.symbol} 가격이 그대로예요 ({end:,}). 무승부!"
        elif (moved > 0) == (p.direction == "up"):
            streak = min(MAX_STREAK, _streak(db, p.user_id) + 1)
            p.status, p.reward = "won", BASE_REWARD * streak
            db.flush()
            _reward(db, db.get(User, p.user_id), p.reward, "prediction", str(p.id),
                    f"주가 예측 적중 ({streak}연승)")
            msg = f"{asset.symbol} {p.start_price:,} → {end:,} 적중! +{p.reward:,} 크레딧" + (f" {streak}연승" if streak > 1 else "")
        else:
            p.status = "lost"
            msg = f"{asset.symbol} {p.start_price:,} → {end:,} 아쉽게 빗나갔어요"
        notify(db, p.user_id, "prediction", "주가 예측 결과", msg, f"/assets/{p.asset_id}")
        done += 1
    db.flush()
    return done


def my_predictions(db: Session, user: User, limit: int = 30) -> dict:
    resolve_due(db, user_id=user.id)
    rows = db.execute(select(Prediction, MarketAsset.symbol, Channel.title)
                      .join(MarketAsset, MarketAsset.id == Prediction.asset_id)
                      .join(Channel, Channel.id == MarketAsset.channel_id)
                      .where(Prediction.user_id == user.id).order_by(Prediction.id.desc()).limit(limit)).all()
    stats = dict(db.execute(select(Prediction.status, func.count(Prediction.id)).where(
        Prediction.user_id == user.id).group_by(Prediction.status)).all())
    won, lost = stats.get("won", 0), stats.get("lost", 0)
    return {"streak": _streak(db, user.id), "won": won, "lost": lost,
            "hit_rate": round(won / (won + lost), 3) if won + lost else None,
            "next_reward": BASE_REWARD * min(MAX_STREAK, _streak(db, user.id) + 1),
            "minutes": PREDICTION_MINUTES,
            "items": [{"id": p.id, "asset_id": p.asset_id, "symbol": sym, "title": title, "direction": p.direction,
                       "start_price": p.start_price, "end_price": p.end_price, "status": p.status,
                       "reward": p.reward, "created_at": p.created_at, "resolve_at": p.resolve_at}
                      for p, sym, title in rows]}


# ---------------------------------------------------------------- 시장 뉴스
EVENT_NEWS = {
    "new_long_video": ("", "{t}, 새 롱폼 영상 공개 — 기대감 반영"),
    "new_short_video": ("", "{t}, 새 쇼츠 업로드"),
    "trending": ("", "{t}, YouTube 인기 급상승 진입"),
    "growth_acceleration": ("", "{t}, 구독자 증가 속도 빨라져"),
    "subscriber_loss": ("", "{t}, 구독자 감소세"),
    "sustained_view_decline": ("", "{t}, 조회수 2주 연속 부진"),
}


def news(db: Session, limit: int = 30) -> list[dict]:
    now = utcnow()
    out: list[dict] = []
    assets = db.execute(select(MarketAsset, Channel).join(Channel, Channel.id == MarketAsset.channel_id)
                        .where(Channel.listing_status == "listed")).all()
    by_id = {a.id: (a, c) for a, c in assets}

    def title(c: Channel) -> str:
        return c.title.replace("[DEMO] ", "")

    listers = {u.id: u for u in db.execute(select(User).where(
        User.id.in_({c.requested_by for _, c in assets if c.requested_by}))).scalars()} if assets else {}
    for a, c in assets:
        if c.listed_at and now - c.listed_at <= timedelta(days=3):
            who = display_name(listers.get(c.requested_by)) if c.requested_by else "운영자"
            out.append({"at": c.listed_at, "icon": "", "asset_id": a.id, "kind": "listing",
                        "text": f"[신규 상장] {title(c)} — 공모가 {a.reference_price:,} · {a.shares_outstanding:,}주 · 상장자 {who}"})
        if a.vi_until and a.vi_until > now:
            out.append({"at": a.vi_last_at or now, "icon": "", "asset_id": a.id, "kind": "vi",
                        "text": f"{title(c)} {'정적' if a.vi_kind == 'static' else '동적'} VI 발동 — 단일가 매매 중"})
        elif a.vi_last_at and now - a.vi_last_at <= timedelta(hours=2):
            out.append({"at": a.vi_last_at, "icon": "", "asset_id": a.id, "kind": "vi",
                        "text": f"{title(c)} 급변동으로 VI 발동했었어요"})
        if a.previous_price:
            ch = (a.current_price - a.previous_price) / a.previous_price * 100
            if ch >= 25:
                out.append({"at": a.last_trade_at or now, "icon": "", "asset_id": a.id, "kind": "limit",
                            "text": f"{title(c)} 상한가 근접 {ch:+.1f}%"})
            elif ch <= -25:
                out.append({"at": a.last_trade_at or now, "icon": "", "asset_id": a.id, "kind": "limit",
                            "text": f"{title(c)} 하한가 근접 {ch:+.1f}%"})
    movers = sorted((a for a, _ in assets if a.previous_price), key=lambda a: (a.current_price - a.previous_price) / a.previous_price)
    for a in movers[-2:][::-1]:
        ch = (a.current_price - a.previous_price) / a.previous_price * 100
        if ch >= 3:
            out.append({"at": a.last_trade_at or now, "icon": "", "asset_id": a.id, "kind": "mover",
                        "text": f"오늘의 급등주: {title(by_id[a.id][1])} {ch:+.1f}%"})
    for a in movers[:2]:
        ch = (a.current_price - a.previous_price) / a.previous_price * 100
        if ch <= -3:
            out.append({"at": a.last_trade_at or now, "icon": "", "asset_id": a.id, "kind": "mover",
                        "text": f"오늘의 급락주: {title(by_id[a.id][1])} {ch:+.1f}%"})
    for e in db.execute(select(MarketEvent).where(MarketEvent.observed_at >= now - timedelta(days=2))
                        .order_by(MarketEvent.observed_at.desc()).limit(40)).scalars():
        if e.asset_id in by_id and e.event_type == "ipo_result":
            d = e.details_json or {}
            comp = f" · 경쟁률 {d['competition']}:1" if d.get("competition") else ""
            out.append({"at": e.observed_at, "icon": "", "asset_id": e.asset_id, "kind": "listing",
                        "text": f"{title(by_id[e.asset_id][1])} 공모 경매 마감 — 확정 공모가 {d.get('price', 0):,}{comp}"})
        elif e.asset_id in by_id and e.event_type in EVENT_NEWS:
            icon, tpl = EVENT_NEWS[e.event_type]
            out.append({"at": e.observed_at, "icon": icon, "asset_id": e.asset_id, "kind": "event",
                        "text": tpl.format(t=title(by_id[e.asset_id][1]))})
    from app.models import Product

    for p in db.execute(select(Product).where(Product.created_at >= now - timedelta(days=3))).scalars():
        out.append({"at": p.created_at, "icon": "", "asset_id": None, "kind": "product",
                    "text": f"[신상품] {p.name} 출시 — {p.description}"})
    out.sort(key=lambda n: n["at"], reverse=True)
    return out[:limit]
