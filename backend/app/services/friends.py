"""친구와 개인 채팅(DM). Only accepted friends can message each other; a block-free, rate-limited,
sanitised channel (same cleaning as the group chat)."""

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.errors import AppError
from app.models import User
from app.security import hit_rate_limit
from app.services.chat import clean_body
from app.services.notify import notify

MAX_FRIENDS = 200
DM_LIMIT = (30, 60)  # messages per minute


def _name(u: User) -> str:
    return u.nickname or u.username


def find_user(db: Session, name: str) -> User:
    name = (name or "").strip()
    row = db.execute(text("SELECT id FROM users WHERE role = 'user' AND status <> 'suspended' AND "
                          "(lower(nickname) = lower(:n) OR lower(username) = lower(:n)) ORDER BY (lower(nickname) = lower(:n)) DESC LIMIT 1"),
                     {"n": name}).first()
    if row is None:
        raise AppError(404, "USER_NOT_FOUND", "그 닉네임의 사용자를 찾을 수 없어요")
    return db.get(User, row[0])


def are_friends(db: Session, a: int, b: int) -> bool:
    return db.execute(text("SELECT 1 FROM friendships WHERE status = 'accepted' AND "
                           "((user_id = :a AND friend_id = :b) OR (user_id = :b AND friend_id = :a))"), {"a": a, "b": b}).first() is not None


def request(db: Session, user: User, name: str) -> dict:
    if user.status != "active":
        raise AppError(403, "ACCOUNT_RESTRICTED", "이용이 제한된 계정이에요")
    hit_rate_limit(f"friend:user:{user.id}", 20, 3600)
    other = find_user(db, name)
    if other.id == user.id:
        raise AppError(422, "SELF", "나 자신은 친구로 추가할 수 없어요")
    if are_friends(db, user.id, other.id):
        raise AppError(409, "ALREADY_FRIENDS", "이미 친구예요")
    if db.execute(text("SELECT count(*) FROM friendships WHERE (user_id = :u OR friend_id = :u) AND status = 'accepted'"), {"u": user.id}).scalar_one() >= MAX_FRIENDS:
        raise AppError(409, "TOO_MANY_FRIENDS", f"친구는 {MAX_FRIENDS}명까지예요")
    # they already asked me: accept instead
    if db.execute(text("SELECT 1 FROM friendships WHERE user_id = :o AND friend_id = :u AND status = 'pending'"), {"o": other.id, "u": user.id}).first():
        return accept(db, user, other.id)
    db.execute(text("INSERT INTO friendships (user_id, friend_id) VALUES (:u, :f) ON CONFLICT DO NOTHING"), {"u": user.id, "f": other.id})
    notify(db, other.id, "friend_request", "친구 요청", f"{_name(user)}님이 친구 요청을 보냈어요", "/friends")
    return {"status": "requested", "user_id": other.id, "name": _name(other)}


def accept(db: Session, user: User, requester_id: int) -> dict:
    n = db.execute(text("UPDATE friendships SET status = 'accepted' WHERE user_id = :r AND friend_id = :u AND status = 'pending'"),
                   {"r": requester_id, "u": user.id}).rowcount
    if not n:
        raise AppError(404, "NO_REQUEST", "받은 친구 요청이 없어요")
    notify(db, requester_id, "friend_accepted", "친구가 됐어요", f"{_name(user)}님이 친구 요청을 수락했어요", "/friends")
    return {"status": "accepted", "user_id": requester_id}


def decline_or_remove(db: Session, user: User, other_id: int) -> dict:
    db.execute(text("DELETE FROM friendships WHERE (user_id = :a AND friend_id = :b) OR (user_id = :b AND friend_id = :a)"),
               {"a": user.id, "b": other_id})
    return {"status": "removed"}


def overview(db: Session, user: User) -> dict:
    rows = db.execute(text(
        "SELECT f.user_id, f.friend_id, f.status, COALESCE(u.nickname, u.username), COALESCE(v.nickname, v.username) "
        "FROM friendships f JOIN users u ON u.id = f.user_id JOIN users v ON v.id = f.friend_id "
        "WHERE f.user_id = :u OR f.friend_id = :u ORDER BY f.created_at DESC"), {"u": user.id}).all()
    friends, incoming, outgoing = [], [], []
    unread = dict(db.execute(text("SELECT sender_id, count(*) FROM dm_messages WHERE recipient_id = :u AND read_at IS NULL GROUP BY sender_id"),
                             {"u": user.id}).all())
    for a, b, st, an, bn in rows:
        other, oname = (b, bn) if a == user.id else (a, an)
        item = {"user_id": other, "name": oname}
        if st == "accepted":
            friends.append({**item, "unread": int(unread.get(other, 0))})
        elif b == user.id:
            incoming.append(item)
        else:
            outgoing.append(item)
    return {"friends": friends, "incoming": incoming, "outgoing": outgoing}


def send(db: Session, user: User, to_id: int, body: str) -> dict:
    if user.status != "active":
        raise AppError(403, "ACCOUNT_RESTRICTED", "이용이 제한된 계정이에요")
    if not are_friends(db, user.id, to_id):
        raise AppError(403, "NOT_FRIENDS", "친구에게만 메시지를 보낼 수 있어요")
    hit_rate_limit(f"dm:user:{user.id}", *DM_LIMIT)
    text_ = clean_body(body)[:500]
    mid = db.execute(text("INSERT INTO dm_messages (sender_id, recipient_id, body) VALUES (:s, :r, :b) RETURNING id"),
                     {"s": user.id, "r": to_id, "b": text_}).scalar_one()
    return {"id": mid}


def thread(db: Session, user: User, other_id: int, after_id: int = 0, limit: int = 60) -> list[dict]:
    if not are_friends(db, user.id, other_id):
        raise AppError(403, "NOT_FRIENDS", "친구와만 대화할 수 있어요")
    rows = db.execute(text(
        "SELECT id, sender_id, body, created_at, read_at FROM dm_messages WHERE id > :a AND "
        "((sender_id = :u AND recipient_id = :o) OR (sender_id = :o AND recipient_id = :u)) "
        "ORDER BY id DESC LIMIT :l"), {"a": after_id, "u": user.id, "o": other_id, "l": min(limit, 100)}).all()
    db.execute(text("UPDATE dm_messages SET read_at = now() WHERE recipient_id = :u AND sender_id = :o AND read_at IS NULL"),
               {"u": user.id, "o": other_id})
    return [{"id": i, "mine": s == user.id, "body": b, "at": at, "read": r is not None} for i, s, b, at, r in reversed(rows)]


def unread_count(db: Session, user: User) -> int:
    return int(db.execute(text("SELECT count(*) FROM dm_messages WHERE recipient_id = :u AND read_at IS NULL"), {"u": user.id}).scalar_one())
