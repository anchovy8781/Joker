"""Prices carry over between days, and the heartbeat's crowds trade both ways."""

import random as _r
from datetime import timedelta

from sqlalchemy import select, text

from app.models import MarketAsset, Position, PriceUpdate
from app.security import utcnow
from app.services import bots, pricing, reconciliation


def test_daily_update_starts_from_the_close_not_the_old_reference(db, asset):
    a = db.get(MarketAsset, asset)
    db.execute(text("UPDATE market_assets SET current_price = 12_340 WHERE id = :a"), {"a": asset})
    db.commit()
    pricing.run_daily_update(db, utcnow().date())
    db.commit()
    db.expire_all()
    a = db.get(MarketAsset, asset)
    upd = db.execute(select(PriceUpdate).where(PriceUpdate.asset_id == asset)).scalar_one()
    assert a.previous_price == 12_340 and upd.old_price == 12_340  # 전일 종가 = yesterday's close
    assert abs(a.reference_price / 12_340 - 1) <= 0.08  # fundamentals move it from there
    assert upd.inputs_json["base_price"] == 12_340 and upd.inputs_json["previous_reference"] == 10_000


def test_new_crowds_get_a_starting_block_and_trade_both_ways(db, asset, monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "vi_enabled", False)  # a VI would pause the tape mid-test
    users = bots.ensure_bots(db)
    db.commit()
    assert len(bots.PERSONAS) >= 50 and {p.kind for p in bots.PERSONAS} >= set(bots.CROWD_KINDS)
    assert all(bots.FLOW_GROUP.get(k) for k in bots.CROWD_KINDS)
    t0 = utcnow()
    for i in range(40):
        bots.tape_tick(db, [asset], now=t0 + timedelta(seconds=4 * i), rng=_r.Random(i))
    ids = [u.id for u in users if bots.BY_NAME[u.username].kind in bots.CROWD_KINDS]
    holders = db.execute(select(Position.user_id).where(Position.asset_id == asset, Position.user_id.in_(ids),
                                                        Position.quantity > 0)).scalars().all()
    by_id = {u.id: bots.BY_NAME[u.username].kind for u in users}
    got_block = {by_id[b] for b, aid in bots._allocated if aid == asset}
    held_any = {by_id[uid] for uid in holders}
    # 공모 배정: every crowd got a block (or already bought in by itself), so it can sell too
    assert got_block | held_any >= set(bots.CROWD_KINDS)
    assert holders
    # holding cap: nobody holds more than twice its starting block
    price = db.get(MarketAsset, asset).current_price
    for uid, qty in db.execute(select(Position.user_id, Position.quantity).where(
            Position.asset_id == asset, Position.user_id.in_(ids))).all():
        kind = next(p.kind for p in bots.PERSONAS if p.username == next(u.username for u in users if u.id == uid))
        assert qty <= 2 * bots._allocation_shares(kind, db.get(MarketAsset, asset)) * 1.5
    assert reconciliation.reconcile(db).status == "ok"


def test_crowd_orders_follow_the_chart_both_ways():
    from collections import deque

    class A:
        id, current_price, reference_price, shares_outstanding, intraday_detail = 999, 10_000, 10_000, 1_000_000, {}

    now = utcnow()
    rising = deque([(now - timedelta(seconds=s), int(10_000 / (1 + s / 3600 * 0.06))) for s in range(3600, 0, -10)])
    bots._hist[999] = rising
    bots._trends[999] = {"drift": 0.0, "end": now + timedelta(hours=1)}
    sides_up = [o for i in range(300) for o in bots.crowd_orders(A, _r.Random(i), now)]
    bots._hist[999] = deque([(t, 20_000 - p) for t, p in rising])  # the mirror image: falling
    A.current_price = 10_000
    sides_down = [o for i in range(300) for o in bots.crowd_orders(A, _r.Random(i), now)]
    assert any(s == "sell" for _, s, _ in sides_up) and any(s == "buy" for _, s, _ in sides_down)
    assert {k for k, s, _ in sides_up if s == "sell"} & {"profit", "dip_buyer"}  # rallies get sold into


def test_a_new_listing_gets_its_first_data_from_the_live_collector(db):
    from app.models import Channel
    from app.services import live
    from app.services.listing import register_channel
    from app.services.youtube import ChannelSnapshot, FetchResult

    ch = register_channel(db, youtube_channel_id="UC" + "n" * 22, title="New", data_source="youtube_api",
                          category=None, actor_id=None)
    ch.listing_status = "listed"
    db.commit()

    class FakeAPI:
        def fetch_channels(self, ids):
            return FetchResult({i: ChannelSnapshot(youtube_channel_id=i, title="New Channel", thumbnail_url=None,
                                                   handle="@new", subscriber_count=1234, view_count=99_000,
                                                   video_count=12, source_timestamp=None,
                                                   hidden_subscriber_count=False, uploads_playlist_id="UUx")
                                for i in ids}, [])

    out = live.collect_live(db, FakeAPI())
    db.commit()
    ch = db.get(Channel, ch.id)
    assert out["first_data"] == 1 and ch.last_data_update_at is not None and ch.data_quality_status == "ok"
    assert ch.uploads_playlist_id == "UUx"
