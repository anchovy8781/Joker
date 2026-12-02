"""Channel data providers.

* YouTubeDataAPIProvider — official YouTube Data API v3 (`channels.list`, `videos.list`
  chart=mostPopular). Uses only public fields the API returns; free daily quota, API key only.
* DemoProvider — deterministic synthetic numbers for channels explicitly registered as
  `data_source='demo'`. Every row it produces is stored with source='demo' and the UI labels it.

The two never mix: a channel's data_source decides which provider may write its metrics.
"""

import hashlib
import math
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime

import httpx
from sqlalchemy import text

from app.config import get_settings
from app.db import get_engine

API_BASE = "https://www.googleapis.com/youtube/v3"


class ProviderError(Exception):
    pass


class QuotaExceeded(ProviderError):
    pass


@dataclass
class ChannelSnapshot:
    youtube_channel_id: str
    title: str
    thumbnail_url: str | None
    handle: str | None
    subscriber_count: int | None  # None when the channel hides it
    view_count: int
    video_count: int
    source_timestamp: datetime | None
    hidden_subscriber_count: bool
    uploads_playlist_id: str | None = None


@dataclass
class Engagement:
    """Totals over the channel's most recent uploads (public video statistics)."""
    videos: int
    views: int
    likes: int | None  # None when every recent video hides its like count
    comments: int | None
    # 쇼츠 (at most SHORTS_MAX_SECONDS long) vs 롱폼 among the same uploads
    shorts: int = 0
    longs: int = 0
    short_views: int = 0
    long_views: int = 0
    latest_kind: str | None = None  # "short" | "long": the newest upload
    latest_at: str | None = None  # when the newest upload was published (ISO)
    gap_days: int | None = None  # quiet days between the newest upload and the one before it

    def mix(self) -> dict | None:
        if not self.shorts and not self.longs:
            return None
        views = self.short_views + self.long_views
        out = {"shorts": self.shorts, "longs": self.longs, "short_views": self.short_views,
               "long_views": self.long_views, "latest": self.latest_kind,
               "long_view_share": round(self.long_views / views, 4) if views else None}
        if self.latest_at:  # when the newest upload came out, and how long the channel was quiet before it
            out["latest_at"] = self.latest_at
        if self.gap_days is not None:
            out["gap_days"] = self.gap_days
        return out


SHORTS_MAX_SECONDS = 180  # YouTube Shorts can be up to 3 minutes long
_DURATION = re.compile(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?")


def duration_seconds(iso: str | None) -> int | None:
    """ISO 8601 video duration ('PT1M5S') → seconds."""
    m = _DURATION.fullmatch(iso or "")
    if not m or not iso or iso == "P":
        return None
    d, h, mi, s = (int(x or 0) for x in m.groups())
    return ((d * 24 + h) * 60 + mi) * 60 + s


@dataclass
class FetchResult:
    snapshots: dict[str, ChannelSnapshot]
    missing: list[str]  # deleted/terminated/inaccessible channels


def consume_quota(provider: str, units: int, limit: int) -> None:
    """Atomically account API quota units; refuse calls that would exceed the daily limit.
    Uses its own connection so usage is counted even if the caller's transaction rolls back."""
    with get_engine().begin() as conn:
        used = conn.execute(
            text(
                "INSERT INTO api_quota_usage (provider, usage_date, units_used) VALUES (:p, :d, :u) "
                "ON CONFLICT (provider, usage_date) DO UPDATE "
                "SET units_used = api_quota_usage.units_used + EXCLUDED.units_used "
                "RETURNING units_used"
            ),
            {"p": provider, "d": datetime.now(UTC).date(), "u": units},
        ).scalar_one()
    if used > limit:
        raise QuotaExceeded(f"{provider} daily quota exhausted ({used}/{limit})")


class YouTubeDataAPIProvider:
    name = "youtube_api"

    def __init__(self, api_key: str, client: httpx.Client | None = None):
        if not api_key:
            raise ProviderError("YEX_YOUTUBE_API_KEY is not configured")
        self.api_key = api_key
        self.client = client or httpx.Client(timeout=10)

    def _get(self, path: str, params: dict, units: int) -> dict:
        consume_quota(self.name, units, get_settings().youtube_daily_quota)
        try:
            r = self.client.get(f"{API_BASE}/{path}", params={**params, "key": self.api_key})
        except httpx.HTTPError as exc:
            raise ProviderError(f"network error: {type(exc).__name__}") from exc
        if r.status_code == 403 and "quota" in r.text.lower():
            raise QuotaExceeded("YouTube API reported quota exceeded")
        if r.status_code != 200:
            # Never echo the request URL: it contains the API key.
            raise ProviderError(f"YouTube API HTTP {r.status_code}")
        return r.json()

    def fetch_channels(self, channel_ids: list[str]) -> FetchResult:
        snapshots: dict[str, ChannelSnapshot] = {}
        for i in range(0, len(channel_ids), 50):  # API max 50 ids per call, 1 unit each
            batch = channel_ids[i : i + 50]
            data = self._get(
                "channels", {"part": "snippet,statistics,contentDetails", "id": ",".join(batch), "maxResults": 50}, 1
            )
            for item in data.get("items", []):
                st = item.get("statistics", {})
                sn = item.get("snippet", {})
                hidden = bool(st.get("hiddenSubscriberCount", False))
                thumbs = sn.get("thumbnails", {})
                thumb = (thumbs.get("medium") or thumbs.get("default") or {}).get("url")
                snapshots[item["id"]] = ChannelSnapshot(
                    youtube_channel_id=item["id"],
                    title=sn.get("title", item["id"])[:200],
                    thumbnail_url=thumb,
                    handle=sn.get("customUrl"),
                    subscriber_count=None if hidden else int(st.get("subscriberCount", 0)),
                    view_count=int(st.get("viewCount", 0)),
                    video_count=int(st.get("videoCount", 0)),
                    source_timestamp=None,  # API does not timestamp statistics; we record fetch time
                    hidden_subscriber_count=hidden,
                    uploads_playlist_id=(item.get("contentDetails", {}).get("relatedPlaylists", {})
                                         .get("uploads")),
                )
        missing = [c for c in channel_ids if c not in snapshots]
        return FetchResult(snapshots, missing)

    def fetch_engagement(self, playlists: dict[str, str], per_channel: int = 10) -> dict[str, Engagement]:
        """Likes/views/comments of each channel's latest uploads.
        Cost: 1 unit per channel (playlistItems) + 1 unit per 50 videos (videos.list)."""
        video_owner: dict[str, str] = {}
        newest: dict[str, str] = {}  # channel -> its most recent upload (playlist order is newest first)
        published: dict[str, list[str]] = {}
        for channel_id, playlist in playlists.items():
            data = self._get("playlistItems", {"part": "contentDetails", "playlistId": playlist,
                                               "maxResults": per_channel}, 1)
            for it in data.get("items", []):
                vid = (it.get("contentDetails") or {}).get("videoId")
                if vid:
                    video_owner[vid] = channel_id
                    newest.setdefault(channel_id, vid)
                    at = (it.get("contentDetails") or {}).get("videoPublishedAt")
                    if at:
                        published.setdefault(channel_id, []).append(at)
        totals = {c: {"videos": 0, "views": 0, "likes": None, "comments": None, "shorts": 0, "longs": 0,
                      "short_views": 0, "long_views": 0, "latest_kind": None} for c in playlists}
        ids = list(video_owner)
        for i in range(0, len(ids), 50):
            data = self._get("videos", {"part": "statistics,contentDetails", "id": ",".join(ids[i:i + 50])}, 1)
            for v in data.get("items", []):
                owner = video_owner[v["id"]]
                t = totals[owner]
                st = v.get("statistics", {})
                t["videos"] += 1
                t["views"] += int(st.get("viewCount", 0))
                secs = duration_seconds((v.get("contentDetails") or {}).get("duration"))
                if secs is not None:
                    kind = "short" if secs <= SHORTS_MAX_SECONDS else "long"
                    t[f"{kind}s"] += 1
                    t[f"{kind}_views"] += int(st.get("viewCount", 0))
                    if newest.get(owner) == v["id"]:
                        t["latest_kind"] = kind
                if "likeCount" in st:
                    t["likes"] = (t["likes"] or 0) + int(st["likeCount"])
                if "commentCount" in st:
                    t["comments"] = (t["comments"] or 0) + int(st["commentCount"])
        for c, t in totals.items():
            dates = sorted((d for d in published.get(c, [])), reverse=True)  # ISO strings sort by time
            if dates:
                t["latest_at"] = dates[0]
                if len(dates) > 1:
                    try:
                        a = datetime.fromisoformat(dates[0].replace("Z", "+00:00"))
                        b = datetime.fromisoformat(dates[1].replace("Z", "+00:00"))
                        t["gap_days"] = max(0, (a - b).days)
                    except ValueError:
                        pass
        return {c: Engagement(**t) for c, t in totals.items() if t["videos"] > 0}

    def resolve_handle(self, handle: str) -> str | None:
        """@handle -> channel ID via channels.list(forHandle) (1 quota unit)."""
        data = self._get("channels", {"part": "id", "forHandle": handle}, 1)
        items = data.get("items") or []
        return items[0]["id"] if items else None

    def search_channels(self, query: str, limit: int = 8) -> list[dict]:
        """search.list type=channel (100 quota units) — fallback only."""
        data = self._get("search", {"part": "snippet", "type": "channel", "q": query, "maxResults": limit}, 100)
        out = []
        for item in data.get("items", []):
            sn = item.get("snippet", {})
            cid = (item.get("id") or {}).get("channelId")
            if not cid:
                continue
            thumbs = sn.get("thumbnails", {})
            out.append({"youtube_channel_id": cid, "title": sn.get("title", cid), "handle": None,
                        "thumbnail_url": (thumbs.get("medium") or thumbs.get("default") or {}).get("url"),
                        "subscriber_text": None})
        return out

    def fetch_trending_channels(self, region: str) -> set[str]:
        data = self._get(
            "videos",
            {"part": "snippet", "chart": "mostPopular", "regionCode": region, "maxResults": 50},
            1,
        )
        ids = {(v.get("snippet") or {}).get("channelId") for v in data.get("items", [])}
        return {i for i in ids if i}


def _unit(seed: str) -> float:
    """Deterministic pseudo-random number in [0, 1)."""
    return int(hashlib.sha256(seed.encode()).hexdigest()[:12], 16) / 16**12


class DemoProvider:
    """Synthetic, reproducible channel statistics. Clearly labelled as demo everywhere."""

    name = "demo"

    def snapshot_for(self, channel_id: str, title: str, day: date) -> ChannelSnapshot:
        base_subs = int(50_000 + _unit(channel_id + ":subs") * 5_000_000)
        base_views = base_subs * int(80 + _unit(channel_id + ":vpr") * 300)
        drift = (_unit(channel_id + ":drift") - 0.35) * 0.004  # per-day growth tendency
        epoch = date(2026, 1, 1)
        t = (day - epoch).days
        phase = _unit(channel_id + ":phase") * 6.28
        # Integrated growth = drift * t plus a slow wave so channels accelerate/decelerate.
        growth = drift * t + 0.03 * math.sin(t / 17 + phase)
        noise = (_unit(f"{channel_id}:{day.isoformat()}") - 0.5) * 0.002
        subs = max(100, int(base_subs * math.exp(growth + noise)))
        # Views are cumulative, so they never fall: the pace still speeds up and slows down
        # (x - sin x is non-decreasing), it just never goes negative.
        pace = 0.0015 * t + 0.02 * (t / 17 - math.sin(t / 17 + phase) + math.sin(phase)) + max(0.0, drift) * t * 1.4
        views = max(1000, int(base_views * math.exp(pace)))
        return ChannelSnapshot(
            youtube_channel_id=channel_id,
            title=title,
            thumbnail_url=None,
            handle=None,
            subscriber_count=subs,
            view_count=views,
            video_count=int(100 + _unit(channel_id + ":videos") * 2000 + t // 3),
            source_timestamp=datetime(day.year, day.month, day.day, 12, tzinfo=UTC),
            hidden_subscriber_count=False,
        )

    def engagement_for(self, channel_id: str, day: date) -> Engagement:
        snap = self.snapshot_for(channel_id, "", day)
        epoch = date(2026, 1, 1)
        t = (day - epoch).days
        views = int(snap.subscriber_count * (0.15 + 0.25 * _unit(channel_id + ":reach")))
        rate = 0.015 + 0.045 * _unit(channel_id + ":likerate") + 0.006 * math.sin(t / 9)
        likes = int(views * max(0.005, rate))
        shorts = int(10 * _unit(channel_id + ":shorts"))  # demo channels: a fixed share of shorts
        short_views = int(views * shorts / 10 * 1.6) if shorts < 10 else views
        return Engagement(videos=10, views=views, likes=likes, comments=int(likes * 0.08), shorts=shorts,
                          longs=10 - shorts, short_views=min(views, short_views), long_views=max(0, views - short_views),
                          latest_kind="short" if _unit(f"{channel_id}:latest:{day.isoformat()}") * 10 < shorts else "long")

    def is_trending(self, channel_id: str, day: date) -> bool:
        return _unit(f"{channel_id}:trend:{day.isoformat()}") < 0.05


def get_api_provider(client: httpx.Client | None = None) -> YouTubeDataAPIProvider | None:
    key = get_settings().youtube_api_key
    return YouTubeDataAPIProvider(key, client) if key else None
