"""User-submitted listing requests. They only create a *pending* channel; an administrator
must approve every listing."""

import uuid
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.config import get_settings
from app.errors import AppError
from app.models import Account, Channel, LedgerEntry, User
from app.security import hit_rate_limit, utcnow
from app.services import channel_lookup
from app.services.ledger import lock_account, post_entry
from app.services.listing import register_channel
from app.services.notify import notify
from app.services.youtube import get_api_provider, ProviderError, YouTubeDataAPIProvider

KST = ZoneInfo("Asia/Seoul")


def window_status(db: Session, now: datetime | None = None) -> dict:
    """Requests open every day at 19:00 KST (until midnight); at most 25 per day in total."""
    s = get_settings()
    now = now or utcnow()
    local = now.astimezone(KST)
    day_start = datetime.combine(local.date(), time(), KST)
    opens_at = day_start + timedelta(hours=s.listing_request_open_hour_kst)
    used = db.execute(select(func.count(Channel.id)).where(
        Channel.requested_by.is_not(None), Channel.created_at >= day_start)).scalar_one()
    is_open = local >= opens_at or not s.listing_window_enabled
    return {"open": is_open, "opens_at": opens_at if not is_open else None,
            "next_opens_at": opens_at if not is_open else opens_at + timedelta(days=1),
            "closes_at": day_start + timedelta(days=1), "limit": s.listing_requests_per_day,
            "used": used, "remaining": max(0, s.listing_requests_per_day - used),
            "limit_reached": used >= s.listing_requests_per_day, "listing_fee": s.listing_fee}


def _fee_paid(db: Session, channel_id: int) -> LedgerEntry | None:
    return db.execute(select(LedgerEntry).where(
        LedgerEntry.reference_type == "channel", LedgerEntry.reference_id == str(channel_id),
        LedgerEntry.entry_type == "listing_fee").order_by(LedgerEntry.id.desc())).scalars().first()


def refund_fee(db: Session, channel: Channel, actor_id: int | None) -> int:
    """Return the listing fee of a rejected request (once). Returns the refunded amount."""
    paid = _fee_paid(db, channel.id)
    if paid is None:
        return 0
    already = db.execute(select(LedgerEntry.id).where(
        LedgerEntry.reference_type == "channel", LedgerEntry.reference_id == str(channel.id),
        LedgerEntry.entry_type == "listing_fee_refund")).first()
    if already:
        return 0
    account = lock_account(db, paid.user_id)
    post_entry(db, account, entry_type="listing_fee_refund", amount=-paid.amount, transaction_id=uuid.uuid4(),
               reference_type="channel", reference_id=channel.id, actor_id=actor_id,
               memo="Listing request rejected: fee refunded")
    return -paid.amount


def tickets(db: Session, user_id: int) -> int:
    acct = db.get(Account, user_id)
    return acct.listing_tickets if acct else 0


def grant_tickets(db: Session, admin: User, user_id: int, amount: int, reason: str,
                  request_id: str | None = None) -> int:
    """상장요청권 지급 (or take back with a negative amount; never below zero)."""
    from app.services.audit import write_audit

    if amount == 0:
        raise AppError(422, "INVALID_AMOUNT", "0장은 지급할 수 없어요")
    target = db.get(User, user_id)
    if target is None or target.role not in ("user", "admin"):
        raise AppError(404, "NOT_FOUND", "사용자를 찾을 수 없어요")
    acct = lock_account(db, user_id)
    if acct.listing_tickets + amount < 0:
        raise AppError(409, "NOT_ENOUGH_TICKETS", f"보유한 상장요청권이 {acct.listing_tickets}장뿐이에요",
                       {"tickets": acct.listing_tickets})
    acct.listing_tickets += amount
    write_audit(db, "listing_ticket.grant", actor_id=admin.id, target_type="user", target_id=user_id,
                request_id=request_id, metadata={"amount": amount, "reason": reason, "after": acct.listing_tickets})
    if amount > 0:
        notify(db, user_id, "listing_ticket", f"상장요청권 {amount}장 지급",
               f"수수료 없이, 시간 제한 없이 상장을 요청할 수 있어요. 사유: {reason}", "/listings")
    db.flush()
    return acct.listing_tickets


def refund_ticket(db: Session, channel: Channel) -> bool:
    """A rejected request that used a ticket gets the ticket back (once)."""
    if not channel.listing_ticket_used or not channel.requested_by:
        return False
    lock_account(db, channel.requested_by).listing_tickets += 1
    channel.listing_ticket_used = False
    db.flush()
    return True


def submit(db: Session, user: User, channel_ref: str, note: str | None,
           api: YouTubeDataAPIProvider | None, request_id: str | None, use_ticket: bool | None = None,
           special_reason: str | None = None) -> Channel:
    s = get_settings()
    if user.status != "active":
        raise AppError(403, "ACCOUNT_RESTRICTED", "Restricted accounts cannot request listings")
    acct = db.get(Account, user.id)
    have = acct.listing_tickets if acct else 0
    if use_ticket and have <= 0:
        raise AppError(409, "NO_LISTING_TICKET", "보유한 상장요청권이 없어요")
    ticket = have > 0 if use_ticket is None else bool(use_ticket)
    st = window_status(db)
    if not ticket and not st["open"]:
        raise AppError(409, "LISTING_REQUESTS_CLOSED", "상장 요청은 매일 오후 7시부터 가능합니다",
                       {"opens_at": st["opens_at"].isoformat()})
    if not ticket and st["limit_reached"]:
        raise AppError(409, "LISTING_REQUEST_LIMIT_REACHED", "오늘의 상장 요청 최대한도에 도달했습니다",
                       {"limit": st["limit"]})
    if not ticket and s.listing_fee > 0 and (acct is None or acct.cash_balance - acct.reserved_cash < s.listing_fee):
        raise AppError(409, "INSUFFICIENT_FUNDS",
                       f"상장 신청 비용 {s.listing_fee:,} 크레딧이 필요합니다 (미션으로 모을 수 있어요)",
                       {"listing_fee": s.listing_fee})
    value, title = channel_lookup.resolve(channel_ref, api)
    existing = db.execute(select(Channel).where(Channel.youtube_channel_id == value)).scalar_one_or_none()
    if existing is not None and existing.listing_status != "delisted":  # a delisted channel may be requested again
        raise AppError(409, "ALREADY_REQUESTED", f"이미 등록된 채널입니다 (상태: {existing.listing_status})",
                       {"listing_status": existing.listing_status})
    hit_rate_limit(f"listing_req:user:{user.id}", *get_settings().rl_listing_requests_per_user)
    title = title or value
    fetched = None
    special: str | None = None
    if api is not None:  # verify the channel exists and take its official title
        try:
            fetched = api.fetch_channels([value])
        except ProviderError:
            fetched = None
        if fetched is not None:
            snap = fetched.snapshots.get(value)
            if snap is None:
                raise AppError(404, "CHANNEL_NOT_FOUND", "YouTube에서 채널을 찾을 수 없습니다")
            title = snap.title
            ok = channel_lookup.eligibility(snap.subscriber_count)  # 너무 무명 채널은 특별승인이 필요해요
            if not ok["eligible"]:
                reason = (special_reason or "").strip()
                if len(reason) < 10:
                    raise AppError(422, "CHANNEL_TOO_SMALL", ok["reason"] + " · 특별승인을 신청하려면 사유(10자 이상)를 적어 주세요",
                                   {"min_subscribers": ok["min_subscribers"], "special_possible": True})
                special = reason
    # Serialise the global daily cap, then re-count inside the lock.
    db.execute(text("SELECT pg_advisory_xact_lock(hashtext('yex_listing_requests'))"))
    if not ticket and window_status(db)["limit_reached"]:
        raise AppError(409, "LISTING_REQUEST_LIMIT_REACHED", "오늘의 상장 요청 최대한도에 도달했습니다")
    if existing is not None:  # 재상장 요청: the same channel goes back to review under the new requester
        ch = existing
        ch.listing_status, ch.requested_by, ch.request_note = "pending", user.id, (note or None)
        ch.special_request, ch.special_reason, ch.special_approved = False, None, False
        ch.approved_by = ch.approved_at = None
        ch.listing_ticket_used = False
        db.flush()
    else:
        ch = register_channel(db, youtube_channel_id=value, title=title, data_source="youtube_api",
                              category=None, actor_id=user.id, request_id=request_id,
                              requested_by=user.id, request_note=(note or None))
    kind, ref = channel_lookup.parse_channel_ref(channel_ref)
    if special:
        ch.special_request, ch.special_reason = True, special[:500]
    if kind == "handle":
        ch.handle = ref
    if api is not None and fetched is not None and value in fetched.snapshots:
        # keep the numbers we just fetched: the approval prices the stock from them
        from app.services.listing import store_snapshot

        snap = fetched.snapshots[value]
        store_snapshot(db, ch, snap, utcnow())
        ch.thumbnail_url = snap.thumbnail_url or ch.thumbnail_url
        ch.uploads_playlist_id = snap.uploads_playlist_id
        ch.last_data_update_at = utcnow()
        ch.data_quality_status = "low_confidence" if snap.hidden_subscriber_count else "ok"
    if ticket:
        acct = lock_account(db, user.id)
        if acct.listing_tickets <= 0:  # spent by a concurrent request
            raise AppError(409, "NO_LISTING_TICKET", "보유한 상장요청권이 없어요")
        acct.listing_tickets -= 1
        ch.listing_ticket_used = True
    elif s.listing_fee > 0:
        post_entry(db, lock_account(db, user.id), entry_type="listing_fee", amount=-s.listing_fee,
                   transaction_id=uuid.uuid4(), reference_type="channel", reference_id=ch.id,
                   actor_id=user.id, memo=f"Listing request fee: {title}")
    # Remote approval: every administrator gets a notification that links to the approval screen.
    for admin_id in db.execute(select(User.id).where(User.role == "admin", User.status == "active")).scalars():
        notify(db, admin_id, "listing_request", "무명 채널 특별승인 요청" if special else "새 상장 요청",
               f"{user.username}: {title}" + (f" · 사유: {special[:60]}" if special else ""), "/admin?tab=listing")
    return ch


def mine(db: Session, user: User) -> list[dict]:
    rows = db.execute(select(Channel).where(Channel.requested_by == user.id).order_by(Channel.id.desc())).scalars()
    return [{"id": c.id, "youtube_channel_id": c.youtube_channel_id, "title": c.title,
             "listing_status": c.listing_status, "created_at": c.created_at, "note": c.request_note,
             "fee_paid": -fee.amount if (fee := _fee_paid(db, c.id)) else 0,
             "ticket_used": c.listing_ticket_used, "special_request": c.special_request,
             "special_approved": c.special_approved} for c in rows]


def grant(db: Session, ch: Channel, admin: User, reason: str, special: bool, request_id: str | None) -> Channel:
    """승인 by an administrator: the requester may now list the channel themselves. A channel under the
    subscriber minimum can only be granted as a 특별승인 (special=True), which is audited."""
    from app.services.audit import write_audit

    if ch.listing_status != "pending":
        raise AppError(409, "INVALID_LISTING_STATE", f"이미 {ch.listing_status} 상태예요")
    subs = None
    try:
        with db.begin_nested():
            subs = channel_lookup.prefetch(db, ch, get_api_provider())
    except Exception:
        subs = None
    ok = channel_lookup.eligibility(subs)
    if not ok["eligible"]:
        if not special:
            raise AppError(422, "CHANNEL_TOO_SMALL", ok["reason"] + " · 특별승인으로만 승인할 수 있어요",
                           {"min_subscribers": ok["min_subscribers"], "special_possible": True})
        ch.special_approved = True
    now = utcnow()
    ch.listing_status, ch.approved_by, ch.approved_at = "approved", admin.id, now
    write_audit(db, "listing.grant", actor_id=admin.id, target_type="channel", target_id=ch.id, request_id=request_id,
                metadata={"reason": reason, "special": ch.special_approved, "subscribers": subs,
                          "requested_by": ch.requested_by})
    if ch.requested_by:
        notify(db, ch.requested_by, "listing_granted",
               "특별승인됨 — 직접 상장해 보세요" if ch.special_approved else "상장 승인 — 직접 상장해 보세요",
               f"'{ch.title}' 상장이 승인됐어요. 상장 요청 화면에서 '상장하기'를 누르면 공모가 시작돼요.", "/listings")
    db.flush()
    return ch


def list_approved(db: Session, user: User, channel_id: int, symbol: str | None, request_id: str | None):
    """The requester lists their approved channel: the terms come from the channel's public numbers (as
    in a one-touch listing), the 공모 auction opens, and the listing is recorded under the approving
    administrator with the requester named."""
    from app.services import listing
    from app.services.audit import write_audit

    ch = db.execute(select(Channel).where(Channel.id == channel_id).with_for_update()).scalar_one_or_none()
    if ch is None or ch.requested_by != user.id:
        raise AppError(404, "NOT_FOUND", "내가 신청한 채널이 아니에요")
    if ch.listing_status != "approved" or ch.approved_by is None:
        raise AppError(409, "NOT_APPROVED", "아직 승인되지 않은 채널이에요" if ch.listing_status == "pending"
                       else f"상장할 수 없는 상태예요 ({ch.listing_status})")
    if user.status != "active":
        raise AppError(403, "ACCOUNT_RESTRICTED", "이 계정은 거래가 제한되어 있어요")
    subs = None
    try:
        with db.begin_nested():
            subs = channel_lookup.prefetch(db, ch, get_api_provider())
    except Exception:
        subs = None
    ok = channel_lookup.eligibility(subs)
    if not ok["eligible"] and not ch.special_approved:
        raise AppError(422, "CHANNEL_TOO_SMALL", ok["reason"], {"min_subscribers": ok["min_subscribers"]})
    sug = channel_lookup.suggest_listing(db, ch, subs)
    wanted = symbol.strip().upper() if symbol else None
    a = listing.approve_listing(db, channel_id=ch.id, symbol=wanted or sug["symbol"],
                                initial_price=sug["initial_price"], shares_outstanding=sug["shares_outstanding"],
                                actor_id=ch.approved_by, request_id=request_id)
    write_audit(db, "listing.self_list", actor_id=user.id, target_type="asset", target_id=a.id, request_id=request_id,
                metadata={"approved_by": ch.approved_by, "special": ch.special_approved, "symbol": a.symbol})
    return a
