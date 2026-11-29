"""Group chat, notifications, missions and user listing requests."""

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.config import get_settings
from app.errors import AppError
from app.db import get_db, run_in_transaction
from app.models import AutoOrder, Notification, User
from app.schemas import (
    AutoOrderIn, BoxGiveIn, BoxOpenIn, ChatIn, DonationIn, ListingRequestIn, MarkReadIn, PriceAlertIn, TipIn,
)
from app.security import optional_user, require_user, utcnow
from app.services import alerts, auto_orders, chat, donations, listing_requests, market_hours, missions
from app.services.youtube import get_api_provider

router = APIRouter(prefix="/api", tags=["social"])


def _rid(request: Request) -> str | None:
    return getattr(request.state, "request_id", None)


# ---------------------------------------------------------------- chat
@router.get("/chat/{room}/messages")
def chat_messages(room: str, after_id: int = Query(default=0, ge=0),
                  limit: int = Query(default=50, ge=1, le=100), db: Session = Depends(get_db)):
    return chat.list_messages(db, room, after_id, limit)


@router.post("/chat/{room}/messages", status_code=201)
def chat_post(room: str, body: ChatIn, user: User = Depends(require_user), db: Session = Depends(get_db)):
    msg = chat.post_message(db, user, room, body.body)
    db.commit()
    return {"id": msg.id, "room": msg.room, "username": user.nickname or user.username, "body": msg.body,
            "created_at": msg.created_at}


@router.get("/chat/{room}/boxes")
def chat_boxes(room: str, db: Session = Depends(get_db)):
    return chat.open_boxes(db, room)


@router.post("/chat/{room}/boxes", status_code=201)
def chat_open_box(room: str, body: BoxOpenIn, request: Request, user: User = Depends(require_user),
                  db: Session = Depends(get_db)):
    uid = user.id
    box = run_in_transaction(db, lambda s: donations.open_box(s, s.get(User, uid), room, body.title, body.goal,
                                                               _rid(request)))
    return donations.box_out(box, user.username)


@router.post("/donation-boxes/{box_id}/give", status_code=201)
def give_to_box(box_id: int, body: BoxGiveIn, request: Request, user: User = Depends(require_user),
                db: Session = Depends(get_db)):
    uid = user.id

    def tx(s):
        d, box = donations.give_to_box(s, s.get(User, uid), box_id, body.amount, body.message, _rid(request))
        return d.id, donations.box_out(box, s.get(User, box.owner_id).username)
    did, box = run_in_transaction(db, tx)
    return {"donation_id": did, "box": box}


@router.post("/donation-boxes/{box_id}/close")
def close_box(box_id: int, user: User = Depends(require_user), db: Session = Depends(get_db)):
    uid = user.id
    box = run_in_transaction(db, lambda s: donations.close_box(s, s.get(User, uid), box_id))
    return donations.box_out(box, user.username)


@router.post("/chat/{room}/tip", status_code=201)
def chat_tip(room: str, body: TipIn, request: Request, user: User = Depends(require_user),
             db: Session = Depends(get_db)):
    uid = user.id
    d = run_in_transaction(db, lambda s: donations.tip(s, s.get(User, uid), room, body.to, body.amount,
                                                        body.message, _rid(request)))
    return {"donation_id": d.id, "amount": d.amount}


# ---------------------------------------------------------------- price alerts
@router.get("/price-alerts")
def list_alerts(asset_id: int | None = None, user: User = Depends(require_user), db: Session = Depends(get_db)):
    return alerts.mine(db, user, asset_id)


@router.post("/price-alerts", status_code=201)
def create_alert(body: PriceAlertIn, user: User = Depends(require_user), db: Session = Depends(get_db)):
    uid = user.id
    a = run_in_transaction(db, lambda s: alerts.create(s, s.get(User, uid), body.asset_id, body.direction,
                                                        body.target_price))
    return {"id": a.id, "active": True}


@router.post("/price-alerts/{alert_id}/cancel")
def cancel_alert(alert_id: int, user: User = Depends(require_user), db: Session = Depends(get_db)):
    uid = user.id
    run_in_transaction(db, lambda s: alerts.cancel(s, s.get(User, uid), alert_id))
    return {"id": alert_id, "active": False}


# ---------------------------------------------------------------- notifications
@router.get("/notifications")
def notifications(user: User = Depends(require_user), db: Session = Depends(get_db),
                  unread_only: bool = False, limit: int = Query(default=30, ge=1, le=100)):
    q = select(Notification).where(Notification.user_id == user.id)
    if unread_only:
        q = q.where(Notification.read_at.is_(None))
    return [{"id": n.id, "kind": n.kind, "title": n.title, "body": n.body, "link": n.link,
             "created_at": n.created_at, "read": n.read_at is not None}
            for n in db.execute(q.order_by(Notification.id.desc()).limit(limit)).scalars()]


@router.get("/notifications/unread-count")
def unread_count(user: User = Depends(require_user), db: Session = Depends(get_db)):
    n = db.execute(select(func.count(Notification.id)).where(
        Notification.user_id == user.id, Notification.read_at.is_(None))).scalar_one()
    return {"unread": n}


@router.post("/notifications/read")
def mark_read(body: MarkReadIn, user: User = Depends(require_user), db: Session = Depends(get_db)):
    # Always scoped to the caller: ids belonging to other users are silently ignored.
    stmt = update(Notification).where(Notification.user_id == user.id, Notification.read_at.is_(None))
    if not body.all:
        stmt = stmt.where(Notification.id.in_(body.ids or []))
    n = db.execute(stmt.values(read_at=utcnow())).rowcount
    db.commit()
    return {"marked": n}


# ---------------------------------------------------------------- missions
@router.get("/missions")
def list_missions(user: User = Depends(require_user), db: Session = Depends(get_db)):
    return missions.list_missions(db, user)


@router.post("/missions/{code}/claim", status_code=201)
def claim_mission(code: str, request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    uid = user.id
    um = run_in_transaction(db, lambda s: missions.claim(s, s.get(User, uid), code, _rid(request)))
    return {"mission_code": um.mission_code, "period": um.period, "reward": um.reward}


# ---------------------------------------------------------------- listing requests
@router.post("/listing-requests", status_code=201)
def request_listing(body: ListingRequestIn, request: Request, user: User = Depends(require_user),
                    db: Session = Depends(get_db)):
    ch = listing_requests.submit(db, user, body.channel, body.note, get_api_provider(), _rid(request),
                                 use_ticket=body.use_ticket, special_reason=body.special_reason)
    db.commit()
    return {"id": ch.id, "youtube_channel_id": ch.youtube_channel_id, "title": ch.title,
            "listing_status": ch.listing_status}


@router.get("/listing-requests")
def my_listing_requests(user: User = Depends(require_user), db: Session = Depends(get_db)):
    return listing_requests.mine(db, user)


@router.get("/channels/search")
def channel_search(q: str = Query(min_length=1, max_length=100), user: User = Depends(require_user)):
    """Find channels by name (or handle / URL / ID) to pick from; fills in the channel ID."""
    from app.security import hit_rate_limit
    from app.services import channel_lookup

    hit_rate_limit(f"channel_search:user:{user.id}", 30, 60)
    return channel_lookup.search_channels(q, get_api_provider())


@router.get("/listing-requests/preview")
def listing_preview(channel: str = Query(min_length=2, max_length=200), user: User = Depends(require_user),
                    db: Session = Depends(get_db)):
    """Profile preview before paying the listing fee (looks the channel up on YouTube)."""
    from app.security import hit_rate_limit
    from app.services import channel_lookup

    hit_rate_limit(f"listing_preview:user:{user.id}", 30, 60)
    out = channel_lookup.preview(db, channel, get_api_provider())
    db.commit()  # rate-limit bookkeeping
    # the terms it would list with (공모가 / 주식 수 / 상장 인기도), from the numbers just looked up
    terms = channel_lookup.listing_terms(out.get("subscriber_count") or channel_lookup.parse_count(out.get("subscriber_text")),
                                         out.get("view_count"))
    from app.services.channel_lookup import eligibility

    subs = out.get("subscriber_count") or channel_lookup.parse_count(out.get("subscriber_text"))
    return {**out, "listing_fee": get_settings().listing_fee, "terms": terms, **eligibility(subs)}


@router.post("/listing-requests/{channel_id}/list", status_code=201)
def list_my_channel(channel_id: int, body: dict, request: Request, user: User = Depends(require_user),
                    db: Session = Depends(get_db)):
    """승인된 상장 요청: the requester lists the channel themselves (the 공모 auction opens)."""
    uid = user.id
    a = run_in_transaction(db, lambda s: listing_requests.list_approved(
        s, s.get(User, uid), channel_id, (body or {}).get("symbol"), _rid(request)))
    return {"asset_id": a.id, "symbol": a.symbol, "initial_price": a.reference_price,
            "shares_outstanding": a.shares_outstanding}


@router.get("/listing-requests/tickets")
def my_listing_tickets(user: User = Depends(require_user), db: Session = Depends(get_db)):
    """보유한 상장요청권."""
    return {"tickets": listing_requests.tickets(db, user.id)}


@router.get("/listing-requests/status")
def listing_request_status(db: Session = Depends(get_db)):
    return listing_requests.window_status(db)


# ---------------------------------------------------------------- market hours
@router.get("/market/hours")
def market_hours_status():
    st = market_hours.status(utcnow())
    return {"open": st.open, "enforced": st.enforced, "session_open": st.session_open,
            "session_close": st.session_close, "next_open": st.next_open, "next_close": st.next_close,
            "timezone": "Asia/Seoul", "schedule": market_hours.schedule_table(),
            "note": "장외 시간에는 매수·매도 예약 주문(시장가·지정가)이 가능하며, 장 시작 시 접수 순서대로 제출됩니다."}


# ---------------------------------------------------------------- auto (price-triggered) orders
def _auto_out(a: AutoOrder) -> dict:
    return {"id": a.id, "asset_id": a.asset_id, "side": a.side, "trigger_condition": a.trigger_condition,
            "trigger_price": a.trigger_price, "order_type": a.order_type, "limit_price": a.limit_price,
            "quantity": a.quantity, "status": a.status, "expires_at": a.expires_at, "order_id": a.order_id,
            "failure_reason": a.failure_reason, "created_at": a.created_at, "triggered_at": a.triggered_at}


@router.post("/auto-orders", status_code=201)
def create_auto_order(body: AutoOrderIn, request: Request, user: User = Depends(require_user),
                      db: Session = Depends(get_db)):
    a = auto_orders.create(db, user, asset_id=body.asset_id, side=body.side, trigger_condition=body.trigger_condition,
                           trigger_price=body.trigger_price, order_type=body.order_type,
                           limit_price=body.limit_price, quantity=body.quantity, days=body.days)
    db.commit()
    # It may already be satisfied by the current price.
    auto_orders.evaluate(db, asset_id=body.asset_id)
    db.commit()
    db.refresh(a)
    return _auto_out(a)


@router.get("/auto-orders")
def list_auto_orders(user: User = Depends(require_user), db: Session = Depends(get_db),
                     asset_id: int | None = None):
    q = select(AutoOrder).where(AutoOrder.user_id == user.id)
    if asset_id:
        q = q.where(AutoOrder.asset_id == asset_id)
    return [_auto_out(a) for a in db.execute(q.order_by(AutoOrder.id.desc()).limit(100)).scalars()]


@router.post("/auto-orders/{auto_id}/cancel")
def cancel_auto_order(auto_id: int, user: User = Depends(require_user), db: Session = Depends(get_db)):
    a = auto_orders.cancel(db, user, auto_id)
    db.commit()
    return _auto_out(a)


# ---------------------------------------------------------------- donation box
@router.get("/donations")
def donation_box(user: User = Depends(require_user), db: Session = Depends(get_db)):
    return {"box": donations.box_status(db, user.id), "history": donations.history(db, user.id),
            "my_boxes": donations.my_boxes(db, user)}


@router.post("/donations", status_code=201)
def donate(body: DonationIn, request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    uid = user.id
    d = run_in_transaction(db, lambda s: donations.donate(s, s.get(User, uid), body.recipient, body.amount,
                                                           body.message, _rid(request)))
    return {"id": d.id, "amount": d.amount, "box": donations.box_status(db, uid)}


# ---------------------------------------------------------------- 재미 요소 (services/fun.py)
@router.post("/me/nickname")
def set_my_nickname(body: dict, user: User = Depends(require_user), db: Session = Depends(get_db)):
    from app.security import hit_rate_limit
    from app.services import fun

    hit_rate_limit(f"nickname:user:{user.id}", 5, 86_400)
    uid = user.id
    nick = run_in_transaction(db, lambda s: fun.set_nickname(s, s.get(User, uid), str((body or {}).get("nickname") or "")))
    return {"nickname": nick}


@router.get("/fun/roulette")
def roulette(user: User = Depends(require_user), db: Session = Depends(get_db)):
    from app.services import fun

    return fun.roulette_status(db, user)


@router.post("/fun/roulette/spin")
def roulette_spin(user: User = Depends(require_user), db: Session = Depends(get_db)):
    from app.services import fun

    uid = user.id
    return run_in_transaction(db, lambda s: fun.spin_roulette(s, s.get(User, uid)))


@router.get("/predictions")
def my_predictions(user: User = Depends(require_user), db: Session = Depends(get_db)):
    from app.services import fun

    out = fun.my_predictions(db, user)
    db.commit()  # results judged on the way
    return out


@router.post("/predictions", status_code=201)
def make_prediction(body: dict, user: User = Depends(require_user), db: Session = Depends(get_db)):
    from app.services import fun

    uid = user.id
    try:
        asset_id = int((body or {}).get("asset_id"))
    except (TypeError, ValueError):
        raise AppError(422, "INVALID_ASSET", "종목을 골라 주세요")
    p = run_in_transaction(db, lambda s: fun.predict(s, s.get(User, uid), asset_id, str((body or {}).get("direction"))))
    return {"id": p.id, "direction": p.direction, "start_price": p.start_price, "resolve_at": p.resolve_at}


@router.get("/news")
def market_news(limit: int = Query(default=30, ge=1, le=60), db: Session = Depends(get_db)):
    """시장 뉴스: headlines from what actually happened on the exchange."""
    from app.services import fun

    return fun.news(db, limit)


# ---------------------------------------------------------------- 금융상품 (services/products.py)
@router.get("/products")
def list_products(user: User | None = Depends(optional_user), db: Session = Depends(get_db)):
    from app.services import products

    out = products.listing(db, user)
    db.commit()  # a product may have just launched
    return out


@router.post("/products/{product_id}/trade")
def trade_product(product_id: int, body: dict, user: User = Depends(require_user), db: Session = Depends(get_db)):
    from app.services import products

    uid = user.id
    try:
        units = int((body or {}).get("units"))
    except (TypeError, ValueError):
        raise AppError(422, "INVALID_ORDER", "수량을 입력해 주세요")
    side = str((body or {}).get("side"))
    return run_in_transaction(db, lambda s: products.trade(s, s.get(User, uid), product_id, side, units))


# ---------------------------------------------------------------- 프로필
@router.get("/profiles/{name}")
def get_profile(name: str, db: Session = Depends(get_db)):
    from app.services import fun

    return fun.profile(db, name)


@router.post("/me/profile")
def update_my_profile(body: dict, user: User = Depends(require_user), db: Session = Depends(get_db)):
    from app.services import fun

    uid = user.id
    return run_in_transaction(db, lambda s: fun.update_profile(s, s.get(User, uid), (body or {}).get("color"),
                                                               (body or {}).get("bio")))


# ---------------------------------------------------------------- 선물거래 (services/futures.py)
@router.get("/futures")
def my_futures(asset_id: int | None = None, user: User = Depends(require_user), db: Session = Depends(get_db)):
    from app.services import futures

    return futures.mine(db, user, asset_id)


@router.post("/futures", status_code=201)
def open_futures(body: dict, user: User = Depends(require_user), db: Session = Depends(get_db)):
    from app.services import futures

    uid = user.id
    try:
        asset_id, qty, lev = int(body["asset_id"]), int(body["qty"]), int(body["leverage"])
    except (KeyError, TypeError, ValueError):
        raise AppError(422, "INVALID_ORDER", "종목, 수량, 레버리지를 확인해 주세요")
    p = run_in_transaction(db, lambda s: futures.open_position(s, s.get(User, uid), asset_id, str(body.get("side")), qty, lev))
    return {"id": p.id, "entry_price": p.entry_price, "margin": p.margin,
            "liquidation_price": futures.liquidation_price(p.side, p.entry_price, p.leverage)}


@router.post("/futures/{position_id}/close")
def close_futures(position_id: int, user: User = Depends(require_user), db: Session = Depends(get_db)):
    from app.services import futures

    uid = user.id
    return run_in_transaction(db, lambda s: futures.close_position(s, s.get(User, uid), position_id))


# ---------------------------------------------------------------- 옵션 · 스왑 (services/options.py, swaps.py)
@router.get("/products/{product_id}/history")
def product_history(product_id: int, hours: int = Query(default=24, ge=1, le=168), db: Session = Depends(get_db)):
    from app.services import products

    return products.history(db, product_id, hours)


@router.get("/options/{asset_id}/chain")
def option_chain(asset_id: int, db: Session = Depends(get_db)):
    from app.services import options

    return options.chain(db, asset_id)


@router.get("/options")
def my_options(asset_id: int | None = None, user: User = Depends(require_user), db: Session = Depends(get_db)):
    from app.services import options

    return options.mine(db, user, asset_id)


@router.post("/options", status_code=201)
def buy_option(body: dict, user: User = Depends(require_user), db: Session = Depends(get_db)):
    from app.services import options

    uid = user.id
    try:
        asset_id, strike, n = int(body["asset_id"]), int(body["strike"]), int(body["contracts"])
    except (KeyError, TypeError, ValueError):
        raise AppError(422, "INVALID_ORDER", "종목, 행사가, 계약 수를 확인해 주세요")
    p = run_in_transaction(db, lambda s: options.buy(s, s.get(User, uid), asset_id, str(body.get("kind")), strike,
                                                     str(body.get("expiry")), n))
    return {"id": p.id, "premium_paid": p.premium_paid, "expiry": p.expiry}


@router.post("/options/{position_id}/sell")
def sell_option(position_id: int, user: User = Depends(require_user), db: Session = Depends(get_db)):
    from app.services import options

    uid = user.id
    return run_in_transaction(db, lambda s: options.sell(s, s.get(User, uid), position_id))


@router.get("/swaps")
def my_swaps(user: User = Depends(require_user), db: Session = Depends(get_db)):
    from app.services import swaps

    return {"fixed_rate_pct": swaps.FIXED_RATE_BPS / 100, "margin_pct": swaps.MARGIN_BPS / 100,
            "items": swaps.mine(db, user)}


@router.post("/swaps", status_code=201)
def open_swap(body: dict, user: User = Depends(require_user), db: Session = Depends(get_db)):
    from app.services import swaps

    uid = user.id
    try:
        receive, notional = int(body["receive_asset_id"]), int(body["notional"])
        pay = int(body["pay_asset_id"]) if body.get("pay_asset_id") else None
    except (KeyError, TypeError, ValueError):
        raise AppError(422, "INVALID_ORDER", "종목과 명목금액을 확인해 주세요")
    s = run_in_transaction(db, lambda x: swaps.open_swap(x, x.get(User, uid), receive, pay, notional))
    return {"id": s.id, "margin": s.margin}


@router.post("/swaps/{swap_id}/close")
def close_swap(swap_id: int, user: User = Depends(require_user), db: Session = Depends(get_db)):
    from app.services import swaps

    uid = user.id
    return run_in_transaction(db, lambda s: swaps.close_swap(s, s.get(User, uid), swap_id))
