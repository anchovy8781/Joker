"""주간 시즌 리그와 주간 배당.

시즌: every week (Monday 00:00 KST to the next Monday) is a season. Each player's total equity is
recorded when the season starts (or when they first show up in it); the ranking is the return since
then, and only players who traded during the season can win. When the season ends the top ten are paid
(credits, as mission_reward ledger entries) and the result is kept.

배당: once a week every stock whose channel is popular enough pays its holders a dividend per share —
0.1% of the price at popularity 20+ rising to 1% at 50 (the top of the scale) (bigger channels pay more), recorded at the Saturday ex-dividend date — as 'dividend' ledger entries funded by the
system. Bots and the market maker do not collect it.
"""

import uuid
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.models import Account, Channel, MarketAsset, Position, Trade, User
from app.security import utcnow
from app.services.holdings import extra_value
from app.services.ledger import lock_account, post_entry
from app.services.notify import notify

KST = ZoneInfo("Asia/Seoul")
REWARDS = [300_000, 200_000, 100_000] + [30_000] * 7  # ranks 1..10
YIELD_TIERS = ((50, 100), (45, 60), (40, 40), (35, 30), (30, 20), (25, 15), (20, 10))  # (popularity at least, bps per week): bigger channels pay more


def season_key(now: datetime) -> str:
    iso = now.astimezone(KST).isocalendar()
    return f"{iso.year}W{iso.week:02d}"


def season_span(now: datetime) -> tuple[datetime, datetime]:
    k = now.astimezone(KST)
    start = (k - timedelta(days=k.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    return start, start + timedelta(days=7)


def equities(db: Session, user_ids: list[int]) -> dict[int, int]:
    """Total equity (cash + shares + derivatives and products) for the given users."""
    if not user_ids:
        return {}
    out = {a.user_id: int(a.cash_balance) for a in db.execute(select(Account).where(Account.user_id.in_(user_ids))).scalars()}
    for uid, v in db.execute(select(Position.user_id, func.sum(Position.quantity * MarketAsset.current_price))
                             .join(MarketAsset, MarketAsset.id == Position.asset_id)
                             .where(Position.user_id.in_(user_ids), Position.quantity > 0).group_by(Position.user_id)):
        out[uid] = out.get(uid, 0) + int(v or 0)
    for uid, v in extra_value(db, user_ids).items():
        out[uid] = out.get(uid, 0) + v
    return out


def ensure_snapshots(db: Session, now: datetime | None = None) -> int:
    """Record the starting equity of every player who is not in this season yet."""
    now = now or utcnow()
    key = season_key(now)
    have = set(db.execute(text("SELECT user_id FROM season_snapshots WHERE season = :s"), {"s": key}).scalars())
    users = [u for u in db.execute(select(User.id).where(User.role == "user", User.status != "suspended")).scalars()
             if u not in have]
    eq = equities(db, users)
    for uid in users:
        db.execute(text("INSERT INTO season_snapshots (season, user_id, start_equity) VALUES (:s, :u, :e) "
                        "ON CONFLICT DO NOTHING"), {"s": key, "u": uid, "e": max(1, eq.get(uid, 0))})
    return len(users)


def standings(db: Session, now: datetime | None = None, key: str | None = None) -> list[dict]:
    """Players who traded this season, ranked by the return since the season began."""
    now = now or utcnow()
    key = key or season_key(now)
    start, end = season_span(now)
    rows = db.execute(text(
        "SELECT s.user_id, s.start_equity, COALESCE(u.nickname, u.username) FROM season_snapshots s "
        "JOIN users u ON u.id = s.user_id WHERE s.season = :s AND u.role = 'user' AND u.status <> 'suspended'"),
        {"s": key}).all()
    traders = set(db.execute(select(Trade.buyer_id).where(Trade.executed_at >= start, Trade.executed_at < end)).scalars()) | \
        set(db.execute(select(Trade.seller_id).where(Trade.executed_at >= start, Trade.executed_at < end)).scalars())
    eq = equities(db, [r[0] for r in rows])
    out = []
    for uid, base, name in rows:
        bps = int((eq.get(uid, base) - base) * 10_000 // max(1, base))
        out.append({"user_id": uid, "name": name, "return_bps": bps, "traded": uid in traders})
    out.sort(key=lambda r: (not r["traded"], -r["return_bps"], r["user_id"]))
    for i, r in enumerate(out):
        r["rank"] = i + 1
    return out


def settle_finished(db: Session, now: datetime | None = None) -> list[str]:
    """Pay out every season that has ended and is not settled yet (idempotent)."""
    now = now or utcnow()
    current = season_key(now)
    pending = [s for s in db.execute(text("SELECT DISTINCT season FROM season_snapshots WHERE season < :c "
                                          "AND season NOT IN (SELECT season FROM season_results) ORDER BY season"),
                                     {"c": current}).scalars()]
    for key in pending:
        year, week = int(key[:4]), int(key[5:])
        start = datetime.fromisocalendar(year, week, 1).replace(tzinfo=KST)
        ranked = [r for r in standings(db, start + timedelta(days=3), key) if r["traded"]]
        for r in ranked[:len(REWARDS)]:
            reward = REWARDS[r["rank"] - 1]
            ref = f"{key}:{r['user_id']}"
            if reward and not db.execute(text("SELECT 1 FROM ledger_entries WHERE reference_type = 'season' AND reference_id = :r"),
                                         {"r": ref}).first():
                post_entry(db, lock_account(db, r["user_id"]), entry_type="mission_reward", amount=reward,
                           transaction_id=uuid.uuid4(), reference_type="season", reference_id=ref,
                           memo=f"주간 시즌 리그 {r['rank']}위 보상")
                notify(db, r["user_id"], "season_reward", f"시즌 리그 {r['rank']}위",
                       f"지난주 수익률 {r['return_bps'] / 100:+.2f}% · 보상 {reward:,} 크레딧", "/season")
            db.execute(text("INSERT INTO season_results (season, user_id, rank, return_bps, reward) "
                            "VALUES (:s, :u, :k, :b, :w) ON CONFLICT DO NOTHING"),
                       {"s": key, "u": r["user_id"], "k": r["rank"], "b": r["return_bps"], "w": reward})
        if not ranked:  # a quiet week: mark it done so it is not looked at again
            db.execute(text("INSERT INTO season_results (season, user_id, rank, return_bps, reward) "
                            "SELECT :s, user_id, 0, 0, 0 FROM season_snapshots WHERE season = :s LIMIT 1 ON CONFLICT DO NOTHING"),
                       {"s": key})
    return pending


def view(db: Session, user: User | None) -> dict:
    now = utcnow()
    ensure_snapshots(db, now)
    key = season_key(now)
    start, end = season_span(now)
    rows = standings(db, now)
    mine = next((r for r in rows if user is not None and r["user_id"] == user.id), None)
    last = db.execute(text(
        "SELECT r.season, r.rank, r.return_bps, r.reward, COALESCE(u.nickname, u.username) FROM season_results r "
        "JOIN users u ON u.id = r.user_id WHERE r.rank BETWEEN 1 AND 3 AND r.season = "
        "(SELECT MAX(season) FROM season_results WHERE rank > 0) ORDER BY r.rank")).all()
    return {"season": key, "starts_at": start, "ends_at": end, "rewards": REWARDS,
            "top": [{"rank": r["rank"], "name": r["name"], "return_pct": r["return_bps"] / 100, "traded": r["traded"]} for r in rows[:20]],
            "me": None if mine is None else {"rank": mine["rank"], "return_pct": mine["return_bps"] / 100, "traded": mine["traded"],
                                             "of": len(rows)},
            "last_winners": [{"season": s, "rank": k, "return_pct": b / 100, "reward": w, "name": n} for s, k, b, w, n in last]}


# ---------------------------------------------------------------- 배당 / 배당락
def dividend_bps(asset: MarketAsset) -> int:
    for pop, bps in YIELD_TIERS:
        if (asset.popularity_score or 0) >= pop:
            return bps
    return 0


def ex_date(now: datetime) -> datetime:
    """배당락일: Saturday 00:00 KST of the week. Whoever holds the stock at that moment is paid on Sunday
    evening; buying after it earns nothing this week, and the price drops by the dividend."""
    start, _ = season_span(now)
    return start + timedelta(days=5)


def declare(db: Session, now: datetime | None = None) -> int:
    """Every stock with a dividend declares this week's amount (once)."""
    now = now or utcnow()
    week, ex_at = season_key(now), ex_date(now)
    n = 0
    rows = db.execute(select(MarketAsset).join(Channel, Channel.id == MarketAsset.channel_id).where(
        Channel.listing_status == "listed", MarketAsset.trading_status == "active")).scalars().all()
    for a in rows:
        bps = dividend_bps(a)
        if not bps:
            continue
        per_share = max(1, int(a.current_price * bps / 10_000))
        n += db.execute(text("INSERT INTO dividend_declarations (week, asset_id, per_share, bps, ex_at) "
                             "VALUES (:w, :a, :p, :b, :x) ON CONFLICT DO NOTHING"),
                        {"w": week, "a": a.id, "p": per_share, "b": bps, "x": ex_at}).rowcount
    return n


def _apply_ex(db: Session, week: str, asset_id: int, per_share: int) -> bool:
    """Snapshot the holders and take the dividend off the price. False when it has to wait (call auction)."""
    from app.services import krx
    from app.services.orders import lock_asset

    a = lock_asset(db, asset_id)
    if a.vi_until is not None:
        return False
    db.execute(text("INSERT INTO dividend_snapshots (week, asset_id, user_id, quantity) "
                    "SELECT :w, p.asset_id, p.user_id, p.quantity FROM positions p JOIN users u ON u.id = p.user_id "
                    "WHERE p.asset_id = :a AND p.quantity > 0 AND u.role = 'user' AND u.status <> 'suspended' "
                    "ON CONFLICT DO NOTHING"), {"w": week, "a": asset_id})
    new = krx.floor_tick(max(1, a.current_price - per_share))
    drop = a.current_price - new
    if drop > 0 and new >= 1:
        a.current_price = new
        a.reference_price = max(1, a.reference_price - drop)
        a.previous_price = max(1, a.previous_price - drop)
        # open futures / swaps keep their profit and loss: their entry prices drop with the stock
        db.execute(text("UPDATE futures_positions SET entry_price = GREATEST(1, entry_price - :d) "
                        "WHERE asset_id = :a AND status = 'open'"), {"d": drop, "a": asset_id})
        db.execute(text("UPDATE swap_positions SET receive_entry = GREATEST(1, receive_entry - :d) "
                        "WHERE receive_asset_id = :a AND status = 'open'"), {"d": drop, "a": asset_id})
        db.execute(text("UPDATE swap_positions SET pay_entry = GREATEST(1, pay_entry - :d) "
                        "WHERE pay_asset_id = :a AND status = 'open'"), {"d": drop, "a": asset_id})
        a.version += 1
    return True


def apply_ex_dividends(db: Session, now: datetime | None = None, force: bool = False) -> int:
    from app.services.listing import requote_market_maker

    now = now or utcnow()
    rows = db.execute(text("SELECT week, asset_id, per_share FROM dividend_declarations "
                           "WHERE NOT ex_done AND (ex_at <= :n OR :f)"), {"n": now, "f": force}).all()
    done = []
    for week, aid, per in rows:
        if _apply_ex(db, week, aid, per):
            db.execute(text("UPDATE dividend_declarations SET ex_done = true WHERE week = :w AND asset_id = :a"),
                       {"w": week, "a": aid})
            done.append(aid)
    db.commit()
    for aid in done:  # the ladder follows the new price
        try:
            requote_market_maker(db, aid)
            db.commit()
        except Exception:
            db.rollback()
    return len(done)


def pay_dividends(db: Session, now: datetime | None = None) -> int:
    """Pay every declared dividend to the holders recorded at the ex-date (a rerun is a no-op: the
    ledger reference is unique per week, stock and holder). Declares and records the ex-date first
    when that has not happened yet."""
    now = now or utcnow()
    declare(db, now)
    apply_ex_dividends(db, now, force=True)
    paid = 0
    for week, aid, per, bps in db.execute(text(
            "SELECT week, asset_id, per_share, bps FROM dividend_declarations WHERE ex_done AND NOT paid "
            "AND week = :w"), {"w": season_key(now)}).all():
        sym = db.get(MarketAsset, aid).symbol
        for uid, qty in db.execute(text("SELECT user_id, quantity FROM dividend_snapshots WHERE week = :w AND asset_id = :a"),
                                   {"w": week, "a": aid}).all():
            amount = int(qty * per)
            ref = f"{week}:{aid}:{uid}"
            if amount <= 0 or db.execute(text("SELECT 1 FROM ledger_entries WHERE reference_type = 'dividend' AND reference_id = :r"),
                                         {"r": ref}).first():
                continue
            post_entry(db, lock_account(db, uid), entry_type="dividend", amount=amount, transaction_id=uuid.uuid4(),
                       reference_type="dividend", reference_id=ref, memo=f"{sym} 주간 배당 ({qty}주)")
            notify(db, uid, "dividend", f"{sym} 배당금", f"{amount:,} 크레딧 ({bps / 100:g}%)", f"/assets/{aid}")
            paid += 1
        db.execute(text("UPDATE dividend_declarations SET paid = true WHERE week = :w AND asset_id = :a"), {"w": week, "a": aid})
    return paid


def tick(db: Session, now: datetime | None = None) -> dict:
    """Run from the simulator every few minutes: snapshots, finished seasons, the week's dividend
    declarations, the ex-dividend date (Saturday) and the payment (Sunday after 21:00 KST)."""
    now = now or utcnow()
    snapped = ensure_snapshots(db, now)
    settled = settle_finished(db, now)
    declared = declare(db, now)
    db.commit()
    ex = apply_ex_dividends(db, now)
    k = now.astimezone(KST)
    paid = pay_dividends(db, now) if (k.weekday() == 6 and k.hour >= 21) else 0
    from app.services import lending

    lending.accrue_all(db)  # daily loan fees
    from app.services import genre

    genre.update(db, now)  # 장르별 지수
    return {"snapshots": snapped, "settled": settled, "declared": declared, "ex": ex, "dividends": paid}
