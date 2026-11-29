"""Abuse detection. Every event stores a human-readable reason plus evidence.

Response tiers (derived from the combined score of unreviewed events in the last 7 days):
  low     (< 3)   record only
  medium  (3..7)  tighter order rate limit
  high    (>= 8)  new orders held, operator review requested
  critical event  clear abuse -> account 'restricted' (reversible, appealable; never auto-ban)
No single weak signal (e.g. a shared IP) can push a user past 'low' on its own.

After every scan, auto_resolve() closes what no longer needs a person (see its docstring);
only real abuse — wash trading between linked accounts and the like — waits for an operator.
"""

from datetime import date, datetime, timedelta

from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import MarketAsset, Order, RiskEvent, Trade, User, UserSession
from app.security import utcnow
from app.services.audit import write_audit

SEVERITY_POINTS = {"low": 1, "medium": 3, "high": 6, "critical": 10}
PAIR_TRADES_MEDIUM = 5
RELATED_PAIR_TRADES_HIGH = 3
RELATED_PAIR_TRADES_CRITICAL = 10
CANCEL_MIN_ORDERS = 20
CANCEL_RATIO = 0.9
SPOOF_MIN_EVENTS = 3
SPOOF_LIFETIME_SECONDS = 60
VOLUME_SPIKE_FACTOR = 10


def add_event(db: Session, *, user_id: int | None, asset_id: int | None, event_type: str,
              severity: str, reason: str, evidence: dict, dedup_key: str | None) -> RiskEvent | None:
    if dedup_key and db.execute(select(RiskEvent.id).where(RiskEvent.dedup_key == dedup_key)).first():
        return None
    ev = RiskEvent(user_id=user_id, asset_id=asset_id, event_type=event_type, severity=severity,
                   score=SEVERITY_POINTS[severity], reason=reason[:500], evidence_json=evidence,
                   dedup_key=dedup_key)
    try:
        with db.begin_nested():
            db.add(ev)
            db.flush()
    except IntegrityError:
        return None
    return ev


def _system_ids(db: Session) -> set[int]:
    return set(db.execute(select(User.id).where(User.role.in_(("system", "bot")))).scalars())


def related(db: Session, a: int, b: int) -> list[str]:
    """Explainable links between two accounts."""
    reasons = []
    ua, ub = db.get(User, a), db.get(User, b)
    if ua and ub and ua.signup_ip_hash and ua.signup_ip_hash == ub.signup_ip_hash:
        reasons.append("same_signup_network")
    shared = db.execute(
        select(func.count()).select_from(UserSession).where(
            UserSession.user_id == a,
            UserSession.ip_hash.in_(select(UserSession.ip_hash).where(UserSession.user_id == b)),
        )
    ).scalar_one()
    if shared:
        reasons.append("shared_login_network")
    return reasons


def check_trades(db: Session, trades: list[Trade], today: date | None = None) -> list[RiskEvent]:
    """Inline checks after execution: repeated trading between the same pair of accounts."""
    today = today or utcnow().date()
    system = _system_ids(db)
    events = []
    since = utcnow() - timedelta(hours=24)
    for pair in {tuple(sorted((t.buyer_id, t.seller_id))) for t in trades}:
        a, b = pair
        if a in system or b in system:
            continue
        n = db.execute(
            select(func.count(Trade.id)).where(
                Trade.executed_at >= since,
                or_(and_(Trade.buyer_id == a, Trade.seller_id == b),
                    and_(Trade.buyer_id == b, Trade.seller_id == a)),
            )
        ).scalar_one()
        links = related(db, a, b)
        evidence = {"counterparties": [a, b], "trades_24h": n, "links": links}
        if links and n >= RELATED_PAIR_TRADES_CRITICAL:
            sev, etype = "critical", "wash_trading_related_accounts"
            reason = f"{n} trades in 24h between linked accounts ({', '.join(links)})"
        elif links and n >= RELATED_PAIR_TRADES_HIGH:
            sev, etype = "high", "related_account_trading"
            reason = f"{n} trades in 24h between linked accounts ({', '.join(links)})"
        elif n >= PAIR_TRADES_MEDIUM:
            sev, etype = "medium", "repeated_pair_trading"
            reason = f"{n} trades in 24h between the same two accounts"
        else:
            continue
        for uid in pair:
            ev = add_event(db, user_id=uid, asset_id=trades[0].asset_id, event_type=etype, severity=sev,
                           reason=reason, evidence=evidence,
                           dedup_key=f"{etype}:{a}:{b}:{uid}:{today.isoformat()}")
            if ev:
                events.append(ev)
    for uid in {e.user_id for e in events if e.user_id}:
        recompute_user_risk(db, uid)
    return events


def scan(db: Session, now: datetime | None = None) -> dict:
    """Periodic scan: cancellation abuse, spoofing-like patterns, volume spikes, concentration."""
    now = now or utcnow()
    hour = now.replace(minute=0, second=0, microsecond=0)
    since = now - timedelta(hours=1)
    system = _system_ids(db)
    created = 0

    # 1) Excessive cancellations
    rows = db.execute(
        select(Order.user_id, func.count(Order.id),
               func.count(Order.id).filter(Order.status == "canceled",
                                           Order.status_reason == "USER_CANCELED"))
        .where(Order.created_at >= since)
        .group_by(Order.user_id)
    ).all()
    for uid, total, canceled in rows:
        if uid in system or total < CANCEL_MIN_ORDERS or canceled / total < CANCEL_RATIO:
            continue
        if add_event(db, user_id=uid, asset_id=None, event_type="excessive_cancellation",
                     severity="medium", reason=f"{canceled} of {total} orders canceled within 1h",
                     evidence={"orders_1h": total, "canceled_1h": canceled},
                     dedup_key=f"cancel:{uid}:{hour.isoformat()}"):
            created += 1
            recompute_user_risk(db, uid)

    # 2) Large orders placed and canceled quickly (spoofing pattern)
    big = db.execute(
        select(Order.user_id, Order.asset_id, func.count(Order.id))
        .join(MarketAsset, MarketAsset.id == Order.asset_id)
        .where(
            Order.created_at >= since,
            Order.status == "canceled",
            Order.status_reason == "USER_CANCELED",
            Order.remaining_quantity == Order.quantity,
            Order.updated_at - Order.created_at <= timedelta(seconds=SPOOF_LIFETIME_SECONDS),
            Order.quantity * MarketAsset.reference_price >= 100_000,
        )
        .group_by(Order.user_id, Order.asset_id)
    ).all()
    for uid, asset_id, n in big:
        if uid in system or n < SPOOF_MIN_EVENTS:
            continue
        if add_event(db, user_id=uid, asset_id=asset_id, event_type="spoofing_pattern", severity="high",
                     reason=f"{n} large orders canceled unfilled within {SPOOF_LIFETIME_SECONDS}s",
                     evidence={"orders": n, "window": "1h"},
                     dedup_key=f"spoof:{uid}:{asset_id}:{hour.isoformat()}"):
            created += 1
            recompute_user_risk(db, uid)

    # 3) Volume spikes and trade concentration per asset
    week_ago = now - timedelta(days=7)
    # Only trades a person took part in: virtual traders and the market maker trading with
    # each other are the simulated market, not something to investigate.
    sys_ids = list(_system_ids(db)) or [-1]
    human = ~(Trade.buyer_id.in_(sys_ids) & Trade.seller_id.in_(sys_ids))
    for asset_id, vol_1h in db.execute(
        select(Trade.asset_id, func.sum(Trade.quantity)).where(Trade.executed_at >= since, human)
        .group_by(Trade.asset_id)
    ).all():
        vol_1h = int(vol_1h)
        vol_7d = int(db.execute(
            select(func.coalesce(func.sum(Trade.quantity), 0)).where(
                Trade.asset_id == asset_id, Trade.executed_at >= week_ago, Trade.executed_at < since, human)
        ).scalar_one())
        avg_hourly = round(vol_7d / (7 * 24), 2)  # plain float: stored as JSON evidence
        if vol_1h >= 100 and vol_1h > VOLUME_SPIKE_FACTOR * max(avg_hourly, 1):
            if add_event(db, user_id=None, asset_id=asset_id, event_type="volume_spike", severity="low",
                         reason=f"1h volume {vol_1h} vs 7d hourly average {avg_hourly:.1f}",
                         evidence={"volume_1h": int(vol_1h), "avg_hourly_7d": avg_hourly},
                         dedup_key=f"spike:{asset_id}:{hour.isoformat()}"):
                created += 1
            # Who drove it? Concentration of non-system participation.
            per_user: dict[int, int] = {}
            for b, s_, q in db.execute(
                select(Trade.buyer_id, Trade.seller_id, Trade.quantity)
                .where(Trade.asset_id == asset_id, Trade.executed_at >= since, human)
            ).all():
                for u in (b, s_):
                    if u not in system:
                        per_user[u] = per_user.get(u, 0) + q
            for uid, q in per_user.items():
                share = round(q / vol_1h, 4)
                if share >= 0.7:
                    if add_event(db, user_id=uid, asset_id=asset_id, event_type="trade_concentration",
                                 severity="medium",
                                 reason=f"Account was party to {share:.0%} of a volume spike",
                                 evidence={"share": share, "volume_1h": int(vol_1h)},
                                 dedup_key=f"conc:{uid}:{asset_id}:{hour.isoformat()}"):
                        created += 1
                        recompute_user_risk(db, uid)
    created += _scan_manipulation(db, now, hour, system)
    db.flush()
    resolved = auto_resolve(db, now)
    return {"created": created, **resolved}


def recompute_user_risk(db: Session, user_id: int) -> str:
    user = db.get(User, user_id)
    if user is None or user.role == "system":
        return "low"
    if user.role == "admin":  # operators test the market all day; never hold or restrict them
        if user.risk_level != "low":
            user.risk_level = "low"
        return "low"
    since = utcnow() - timedelta(days=7)
    events = db.execute(
        select(RiskEvent).where(RiskEvent.user_id == user_id, RiskEvent.created_at >= since,
                                RiskEvent.reviewed_at.is_(None))
    ).scalars().all()
    score = sum(e.score for e in events)
    level = "high" if score >= 8 else "medium" if score >= 3 else "low"
    if level != user.risk_level:
        write_audit(db, "risk.level_change", target_type="user", target_id=user_id,
                    metadata={"from": user.risk_level, "to": level, "score": score,
                              "events": [e.id for e in events]})
        user.risk_level = level
    if any(e.severity == "critical" for e in events) and user.status == "active":
        user.status = "restricted"
        write_audit(db, "risk.auto_restrict", target_type="user", target_id=user_id,
                    metadata={"reason": "critical risk event", "events": [e.id for e in events
                                                                          if e.severity == "critical"]})
    return level


def _scan_manipulation(db: Session, now: datetime, hour: datetime, system: set[int]) -> int:
    """시세조종: in the last 15 minutes a stock moved ≥ 5% while one player was on the buying (or
    selling) side of at least 60% of the human volume and pushed it in the direction of the move."""
    from app.models import MarketBar

    since = now - timedelta(minutes=15)
    sys_ids = list(system) or [-1]
    created = 0
    for asset_id in db.execute(select(Trade.asset_id).where(Trade.executed_at >= since).distinct()).scalars().all():
        closes = db.execute(select(MarketBar.open_price, MarketBar.close_price).where(
            MarketBar.asset_id == asset_id, MarketBar.interval == "1m", MarketBar.timestamp >= since)
            .order_by(MarketBar.timestamp)).all()
        if len(closes) < 2 or not closes[0][0]:
            continue
        move = (closes[-1][1] - closes[0][0]) / closes[0][0]
        if abs(move) < 0.05:
            continue
        buy_q: dict[int, int] = {}
        sell_q: dict[int, int] = {}
        total = 0
        for b, s_, q in db.execute(select(Trade.buyer_id, Trade.seller_id, Trade.quantity).where(
                Trade.asset_id == asset_id, Trade.executed_at >= since)).all():
            if b in system and s_ in system:
                continue
            total += q
            if b not in system:
                buy_q[b] = buy_q.get(b, 0) + q
            if s_ not in system:
                sell_q[s_] = sell_q.get(s_, 0) + q
        if not total:
            continue
        driver = buy_q if move > 0 else sell_q
        for uid, q in driver.items():
            if q / total >= 0.6 and add_event(
                    db, user_id=uid, asset_id=asset_id, event_type="price_manipulation", severity="high",
                    reason=f"15분간 가격이 {move:+.1%} 움직였고 이 계정이 {'매수' if move > 0 else '매도'} 물량의 {q / total:.0%}를 차지",
                    evidence={"move": round(move, 4), "share": round(q / total, 4), "volume": int(total)},
                    dedup_key=f"manip:{uid}:{asset_id}:{hour.isoformat()}"):
                created += 1
                recompute_user_risk(db, uid)
    return created


# ---------------------------------------------------------------- 자동 해결
AUTO = "[자동] "


def _resolve(db: Session, ev: RiskEvent, why: str, now: datetime) -> None:
    ev.reviewed_at, ev.reviewed_by, ev.resolution = now, None, (AUTO + why)[:500]


def _quiet(db: Session, user_id: int, event_type: str, since: datetime) -> bool:
    """No new event of this type for the user since `since`."""
    return db.execute(select(RiskEvent.id).where(RiskEvent.user_id == user_id, RiskEvent.event_type == event_type,
                                                 RiskEvent.created_at > since)).first() is None


def _cancel_ratio(db: Session, user_id: int, since: datetime) -> tuple[int, float]:
    total, canceled = db.execute(select(func.count(Order.id), func.count(Order.id).filter(
        Order.status == "canceled", Order.status_reason == "USER_CANCELED")).where(
        Order.user_id == user_id, Order.created_at >= since)).one()
    return total, (canceled / total if total else 0.0)


def auto_resolve(db: Session, now: datetime | None = None) -> dict:
    """Close open risk events that no longer need a person:
      * events on operator, bot or system accounts (they test and make the market);
      * volume_spike (an asset, not a person) once a day has passed, or right away when nobody
        was flagged for concentrating it;
      * trade_concentration when ≥ 90% of the account's volume in that hour was against the market
        maker or bots — you cannot wash-trade with the market maker;
      * excessive_cancellation / spoofing_pattern after 6 quiet hours with a normal cancel rate;
      * repeated_pair_trading (accounts not linked) and related_account_donation after 24 quiet hours;
      * any low/medium event older than 7 days (it no longer counts toward the risk score);
      * reconciliation_mismatch once a later reconciliation run is clean.
    Then every affected account's risk level is recomputed: holds lift by themselves, and a
    restriction the risk checks set automatically is lifted once no critical event is open.
    Linked-account wash trading stays open for an operator."""
    from app.models import AuditLog, ReconciliationRun
    from app.services.notify import notify

    now = now or utcnow()
    system = _system_ids(db)
    admins = set(db.execute(select(User.id).where(User.role == "admin")).scalars())
    open_events = db.execute(select(RiskEvent).where(RiskEvent.reviewed_at.is_(None))
                             .order_by(RiskEvent.id)).scalars().all()
    touched: set[int] = set()
    counts: dict[str, int] = {}

    def done(ev: RiskEvent, why: str) -> None:
        _resolve(db, ev, why, now)
        counts[ev.event_type] = counts.get(ev.event_type, 0) + 1
        if ev.user_id:
            touched.add(ev.user_id)

    last_recon = db.execute(select(ReconciliationRun).order_by(ReconciliationRun.id.desc()).limit(1)).scalar_one_or_none()
    for ev in open_events:
        age = now - ev.created_at
        uid = ev.user_id
        t = ev.event_type
        if uid is not None and (uid in system or uid in admins):
            done(ev, "운영자·시스템 계정")
        elif t == "reconciliation_mismatch":
            if last_recon and last_recon.status == "ok" and last_recon.created_at > ev.created_at:
                done(ev, f"이후 원장 대사 정상 (run {last_recon.id})")
        elif t == "volume_spike":
            flagged = db.execute(select(RiskEvent.id).where(
                RiskEvent.asset_id == ev.asset_id, RiskEvent.event_type == "trade_concentration",
                RiskEvent.created_at >= ev.created_at - timedelta(minutes=5),
                RiskEvent.created_at <= ev.created_at + timedelta(hours=1))).first()
            if age >= timedelta(days=1) or not flagged:
                done(ev, "특정 계정이 주도하지 않은 정상 거래량 변동")
        elif t == "trade_concentration" and uid is not None:
            start = ev.created_at - timedelta(hours=1)
            rows = db.execute(select(Trade.buyer_id, Trade.seller_id, Trade.quantity).where(
                Trade.asset_id == ev.asset_id, Trade.executed_at >= start, Trade.executed_at <= ev.created_at,
                or_(Trade.buyer_id == uid, Trade.seller_id == uid))).all()
            total = sum(q for _, _, q in rows)
            vs_market = sum(q for b, s_, q in rows if (s_ if b == uid else b) in system)
            if total and vs_market / total >= 0.9:
                done(ev, f"거래 {vs_market / total:.0%}가 시장조성자·봇 상대 (자전거래 불가)")
            elif age >= timedelta(days=7):
                done(ev, "7일 경과")
        elif t in ("excessive_cancellation", "spoofing_pattern") and uid is not None:
            if age >= timedelta(hours=6) and _quiet(db, uid, t, now - timedelta(hours=6)):
                n, ratio = _cancel_ratio(db, uid, now - timedelta(hours=6))
                if ratio < 0.5:
                    done(ev, f"6시간 동안 재발 없음 · 최근 취소율 {ratio:.0%} ({n}건)")
        elif t in ("repeated_pair_trading", "related_account_donation") and uid is not None:
            if age >= timedelta(hours=24) and _quiet(db, uid, t, now - timedelta(hours=24)):
                done(ev, "24시간 동안 재발 없음")
        elif ev.severity in ("low", "medium") and age >= timedelta(days=7):
            done(ev, "7일 경과 (위험 점수에서 제외)")
    db.flush()

    lifted = 0
    # also every restricted account: an operator may have cleared its critical event meanwhile
    touched |= set(db.execute(select(User.id).where(User.status == "restricted", User.role == "user")).scalars())
    for uid in touched:
        user = db.get(User, uid)
        if user is None:
            continue
        before = user.risk_level
        recompute_user_risk(db, uid)
        if before == "high" and user.risk_level != "high":
            notify(db, uid, "risk_cleared", "주문 보류 해제", "자동 검토 결과 문제가 없어 다시 주문할 수 있어요.", "/portfolio")
        if user.status == "restricted":
            critical_open = db.execute(select(RiskEvent.id).where(
                RiskEvent.user_id == uid, RiskEvent.severity == "critical", RiskEvent.reviewed_at.is_(None))).first()
            last = db.execute(select(AuditLog.action).where(
                AuditLog.target_type == "user", AuditLog.target_id == str(uid),
                AuditLog.action.in_(("risk.auto_restrict", "user.status_change", "risk.auto_unrestrict")))
                .order_by(AuditLog.id.desc()).limit(1)).scalar()
            if not critical_open and last == "risk.auto_restrict":  # never undo an operator's decision
                user.status = "active"
                write_audit(db, "risk.auto_unrestrict", target_type="user", target_id=uid,
                            metadata={"reason": "no open critical risk events"})
                notify(db, uid, "risk_cleared", "거래 제한 해제", "자동 검토 결과 제한이 풀렸어요.", "/portfolio")
                lifted += 1
    db.flush()
    total = sum(counts.values())
    if total:
        write_audit(db, "risk.auto_resolve", metadata={"resolved": counts, "unrestricted": lifted})
    return {"auto_resolved": total, "auto_resolved_by_type": counts, "auto_unrestricted": lifted}
