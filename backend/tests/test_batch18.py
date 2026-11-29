"""리스크 스캔 후 자동 해결."""

from datetime import timedelta

from sqlalchemy import select

from app.models import AuditLog, RiskEvent, User
from app.security import utcnow
from app.services import risk
from app.services.audit import write_audit


def _uid(db, u):
    return db.execute(select(User.id).where(User.username == u.username)).scalar_one()


def _event(db, uid, etype, severity, age_hours=0, asset_id=None):
    ev = risk.add_event(db, user_id=uid, asset_id=asset_id, event_type=etype, severity=severity,
                        reason="test", evidence={}, dedup_key=f"t:{etype}:{uid}:{age_hours}")
    ev.created_at = utcnow() - timedelta(hours=age_hours)
    db.flush()
    return ev


def test_benign_events_resolve_and_holds_lift(make_user, db, asset):
    u = make_user()
    uid = _uid(db, u)
    old_cancel = _event(db, uid, "excessive_cancellation", "medium", age_hours=7)
    old_spoof = _event(db, uid, "spoofing_pattern", "high", age_hours=8, asset_id=asset)
    risk.recompute_user_risk(db, uid)
    db.commit()
    assert db.get(User, uid).risk_level == "high"
    assert u.order(asset, "buy", 1, price=9_990).status_code == 423  # held
    out = risk.auto_resolve(db)
    db.commit()
    assert out["auto_resolved"] == 2
    db.expire_all()
    assert db.get(RiskEvent, old_cancel.id).resolution.startswith("[자동]")
    assert db.get(RiskEvent, old_spoof.id).reviewed_at is not None
    assert db.get(User, uid).risk_level == "low"
    assert u.order(asset, "buy", 1, price=9_990).status_code == 201  # hold lifted
    assert any(n["kind"] == "risk_cleared" for n in u.get("/api/notifications").json())


def test_recent_or_serious_events_wait_for_an_operator(make_user, db):
    u = make_user()
    uid = _uid(db, u)
    fresh = _event(db, uid, "excessive_cancellation", "medium", age_hours=1)
    wash = _event(db, uid, "wash_trading_related_accounts", "critical", age_hours=48)
    db.commit()
    risk.auto_resolve(db)
    db.commit()
    db.expire_all()
    assert db.get(RiskEvent, fresh.id).reviewed_at is None  # too recent to call it over
    assert db.get(RiskEvent, wash.id).reviewed_at is None  # real abuse: a person decides


def test_operator_events_and_automatic_restrictions(make_user, make_admin, db):
    make_admin()
    aid = db.execute(select(User.id).where(User.role == "admin")).scalars().first()
    ev = _event(db, aid, "spoofing_pattern", "high", age_hours=0)
    u = make_user()
    uid = _uid(db, u)
    crit = _event(db, uid, "wash_trading_related_accounts", "critical", age_hours=1)
    risk.recompute_user_risk(db, uid)  # → restricted automatically
    db.commit()
    assert db.get(User, uid).status == "restricted"
    risk.auto_resolve(db)
    db.commit()
    db.expire_all()
    assert db.get(RiskEvent, ev.id).resolution == "[자동] 운영자·시스템 계정"
    assert db.get(User, uid).status == "restricted"  # critical still open
    # an operator clears the critical event: the automatic restriction lifts on the next scan
    c = db.get(RiskEvent, crit.id)
    c.reviewed_at, c.resolution = utcnow(), "확인 결과 문제 없음"
    db.commit()
    risk.auto_resolve(db, utcnow())
    db.commit()
    db.expire_all()
    assert db.get(User, uid).status == "active"
    assert db.execute(select(AuditLog).where(AuditLog.action == "risk.auto_unrestrict")).first()
    # an operator's own restriction is never undone
    db.get(User, uid).status = "restricted"
    write_audit(db, "user.status_change", actor_id=aid, target_type="user", target_id=uid, metadata={})
    _event(db, uid, "repeated_pair_trading", "medium", age_hours=30)
    db.commit()
    risk.auto_resolve(db)
    db.commit()
    db.expire_all()
    assert db.get(User, uid).status == "restricted"
