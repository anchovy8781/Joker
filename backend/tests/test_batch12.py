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
