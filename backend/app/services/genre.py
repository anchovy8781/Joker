"""장르별 지수: a market-cap-weighted index per channel genre (음악 지수, 게임 지수, ...), base 1000 when a
genre first has a stock. The divisor is chain-linked, so a stock listed or delisted never makes the
index jump. Sampled every few minutes by the simulator."""

from datetime import datetime, timedelta

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.models import Channel, MarketAsset
from app.security import utcnow

KEYWORDS = (
    ("음악", ("music", "음악", "뮤직", "노래", "records", "레코즈", "kpop", "k-pop", "mv", "official", "band", "밴드", "ost", "dj")),
    ("게임", ("game", "gaming", "게임", "겜", "플레이", "minecraft", "마인크래프트", "lol", "롤", "배그")),
    ("먹방·요리", ("먹방", "요리", "쿡", "food", "cook", "맛집", "mukbang", "레시피", "베이킹")),
    ("스포츠", ("sport", "스포츠", "축구", "야구", "농구", "골프", "football", "soccer", "fitness", "운동", "헬스")),
    ("교육·지식", ("교육", "공부", "강의", "지식", "과학", "history", "역사", "study", "edu", "science", "뉴스", "news")),
    ("키즈", ("kids", "키즈", "어린이", "동요", "토이", "toy", "baby", "베이비", "뽀로로", "핑크퐁")),
    ("뷰티·라이프", ("beauty", "뷰티", "패션", "fashion", "vlog", "브이로그", "일상", "life", "여행", "travel", "메이크업")),
    ("엔터·예능", ("entertainment", "예능", "코미디", "comedy", "드라마", "drama", "웹툰", "토크", "show", "쇼", "tv", "방송")),
)
OTHER = "기타"


def genre_of(c: Channel) -> str:
    if c.category and c.category.strip():
        return c.category.strip()[:32]
    hay = f"{c.title or ''} {c.handle or ''}".lower()
    for name, words in KEYWORDS:
        if any(w in hay for w in words):
            return name
    return OTHER


def _caps(db: Session) -> dict[str, tuple[int, list[int]]]:
    out: dict[str, tuple[int, list[int]]] = {}
    for a, c in db.query(MarketAsset, Channel).join(Channel, Channel.id == MarketAsset.channel_id).filter(
            Channel.listing_status == "listed", MarketAsset.trading_status == "active").all():
        g = genre_of(c)
        cap, ids = out.get(g, (0, []))
        out[g] = (cap + a.current_price * a.shares_outstanding, ids + [a.id])
    return out


def update(db: Session, now: datetime | None = None) -> int:
    now = (now or utcnow()).replace(second=0, microsecond=0)
    n = 0
    for genre, (cap, ids) in _caps(db).items():
        members = ",".join(str(i) for i in sorted(ids))
        st = db.execute(text("SELECT divisor, last_value, members FROM genre_index_state WHERE genre = :g"), {"g": genre}).first()
        if st is None:
            divisor, value = cap / 1000, 1000.0
        elif st[2] != members:  # constituents changed: keep the level, change the divisor
            value = float(st[1])
            divisor = cap / value if value else cap / 1000
        else:
            divisor = float(st[0])
            value = cap / divisor if divisor else 1000.0
        db.execute(text("INSERT INTO genre_index_state (genre, divisor, last_value, members) VALUES (:g, :d, :v, :m) "
                        "ON CONFLICT (genre) DO UPDATE SET divisor = :d, last_value = :v, members = :m"),
                   {"g": genre, "d": divisor, "v": value, "m": members})
        n += db.execute(text("INSERT INTO genre_index_points (genre, ts, value) VALUES (:g, :t, :v) ON CONFLICT DO NOTHING"),
                        {"g": genre, "t": now, "v": round(value, 2)}).rowcount
    db.execute(text("DELETE FROM genre_index_points WHERE ts < :t"), {"t": now - timedelta(days=14)})
    return n


def overview(db: Session) -> list[dict]:
    update(db)
    now = utcnow()
    out = []
    for genre, value, members in db.execute(text("SELECT genre, last_value, members FROM genre_index_state ORDER BY genre")).all():
        if genre not in {g for g in _caps(db)}:
            continue
        past = db.execute(text("SELECT value FROM genre_index_points WHERE genre = :g AND ts <= :t ORDER BY ts DESC LIMIT 1"),
                          {"g": genre, "t": now - timedelta(hours=24)}).scalar()
        base = float(past) if past else float(db.execute(text("SELECT value FROM genre_index_points WHERE genre = :g ORDER BY ts LIMIT 1"),
                                                         {"g": genre}).scalar() or value)
        series = [float(v) for (v,) in db.execute(text("SELECT value FROM genre_index_points WHERE genre = :g ORDER BY ts DESC LIMIT 60"),
                                                  {"g": genre}).all()][::-1]
        out.append({"genre": genre, "value": round(float(value), 2), "change_pct": round((float(value) / base - 1) * 100, 2) if base else 0.0,
                    "stocks": len(members.split(",")) if members else 0, "series": series})
    out.sort(key=lambda r: -r["stocks"])
    return out
