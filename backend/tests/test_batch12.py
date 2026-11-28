"""상장요청권: granted by an administrator, spent on a free request any time, refunded on rejection."""

from sqlalchemy import func, select

from app.config import get_settings
from app.models import Account, LedgerEntry, User


def _uid(db, u):
    return db.execute(select(User.id).where(User.username == u.username)).scalar_one()


def test_admin_grants_tickets_and_a_ticket_skips_fee_window_and_cap(make_user, make_admin, db, monkeypatch):
    from app.services import listing_requests
    from tests.test_batch2 import kst

    admin, u, other = make_admin(), make_user(), make_user()
    uid = _uid(db, u)
    assert u.get("/api/listing-requests/tickets").json() == {"tickets": 0}
    # players cannot grant themselves tickets
    assert u.post(f"/api/admin/users/{uid}/listing-tickets", json={"amount": 3}).status_code == 403
    r = admin.post(f"/api/admin/users/{uid}/listing-tickets", json={"amount": 2, "reason": "이벤트 당첨"})
    assert r.status_code == 200 and r.json()["tickets"] == 2, r.text
    assert any(n["kind"] == "listing_ticket" for n in u.get("/api/notifications").json())
    row = next(x for x in admin.get("/api/admin/users").json() if x["id"] == uid)
    assert row["listing_tickets"] == 2
    # cannot take back more than held
    r = admin.post(f"/api/admin/users/{uid}/listing-tickets", json={"amount": -5})
    assert r.status_code == 409 and r.json()["error"]["code"] == "NOT_ENOUGH_TICKETS"
    # closed window and full daily cap: a ticket still goes through, with no fee
    monkeypatch.setattr(get_settings(), "listing_request_open_hour_kst", 19)
    monkeypatch.setattr(listing_requests, "utcnow", lambda: kst(2026, 10, 19, 10, 0))
    monkeypatch.setattr(get_settings(), "listing_requests_per_day", 0)
    cash = db.get(Account, uid).cash_balance
    r = u.post("/api/listing-requests", json={"channel": "UC" + "t" * 22})
    assert r.status_code == 201, r.text
    assert u.get("/api/listing-requests/tickets").json() == {"tickets": 1}
    db.expire_all()
    assert db.get(Account, uid).cash_balance == cash
    assert db.execute(select(func.count(LedgerEntry.id)).where(
        LedgerEntry.user_id == uid, LedgerEntry.entry_type == "listing_fee")).scalar_one() == 0
    assert u.get("/api/listing-requests").json()[0]["ticket_used"] is True
    # without a ticket the normal rules apply
    r = other.post("/api/listing-requests", json={"channel": "UC" + "o" * 22})
    assert r.status_code == 409 and r.json()["error"]["code"] == "LISTING_REQUESTS_CLOSED"
    r = other.post("/api/listing-requests", json={"channel": "UC" + "o" * 22, "use_ticket": True})
    assert r.status_code == 409 and r.json()["error"]["code"] == "NO_LISTING_TICKET"
    # a rejected request gives the ticket back
    cid = u.get("/api/listing-requests").json()[0]["id"]
    assert admin.post(f"/api/admin/channels/{cid}/reject", json={"reason": "중복 채널"}).status_code == 200
    assert u.get("/api/listing-requests/tickets").json() == {"tickets": 2}


def test_paying_the_fee_instead_of_using_a_ticket(make_user, make_admin, db):
    admin, u = make_admin(), make_user()
    uid = _uid(db, u)
    admin.post(f"/api/admin/users/{uid}/listing-tickets", json={"amount": 1})
    r = u.post("/api/listing-requests", json={"channel": "UC" + "f" * 22, "use_ticket": False})
    assert r.status_code == 201, r.text
    assert u.get("/api/listing-requests/tickets").json() == {"tickets": 1}
    assert u.get("/api/listing-requests").json()[0]["fee_paid"] == get_settings().listing_fee


def test_approval_prices_a_real_channel_from_its_fetched_numbers(make_user, make_admin, db, monkeypatch):
    from app.api import admin as admin_api
    from app.models import Channel, MarketAsset
    from app.services import channel_lookup
    from app.services.youtube import ChannelSnapshot, FetchResult

    class FakeAPI:
        def fetch_channels(self, ids):
            return FetchResult({i: ChannelSnapshot(youtube_channel_id=i, title="Real Channel", thumbnail_url="https://yt3.ggpht.com/x",
                                                   handle="@real", subscriber_count=3_456_000, view_count=9_000_000,
                                                   video_count=321, source_timestamp=None,
                                                   hidden_subscriber_count=False, uploads_playlist_id="UUr")
                                for i in ids}, [])

    admin, u = make_admin(), make_user()
    r = u.post("/api/listing-requests", json={"channel": "UC" + "r" * 22, "use_ticket": False})
    assert r.status_code == 201, r.text
    cid = r.json()["id"]
    monkeypatch.setattr(admin_api, "get_api_provider", lambda: FakeAPI())
    r = admin.post(f"/api/admin/channels/{cid}/approve", json={"reason": "상장 승인"})
    assert r.status_code == 201, r.text
    terms = channel_lookup.listing_terms(3_456_000, 9_000_000)
    assert r.json()["initial_price"] == terms["initial_price"] and r.json()["shares_outstanding"] == terms["shares_outstanding"]
    assert terms["initial_price"] != 10_000  # priced from the fetched numbers, not the default
    db.expire_all()
    ch = db.get(Channel, cid)
    assert ch.last_data_update_at is not None and ch.title == "Real Channel" and ch.data_quality_status == "ok"
    assert db.get(MarketAsset, r.json()["asset_id"]).trading_status == "active"
    assert channel_lookup.parse_count("구독자 12.3만명") == 123_000
    assert channel_lookup.parse_count("1.2M subscribers") == 1_200_000
    assert channel_lookup.parse_count("구독자 1,234명") == 1_234
