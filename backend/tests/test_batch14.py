"""쇼츠 vs 롱폼: the upload mix is measured and long-form counts for more."""

import httpx

from app.models import Channel, MarketAsset, MarketEvent
from app.security import utcnow
from app.services import pricing
from app.services.youtube import YouTubeDataAPIProvider, duration_seconds


def test_durations_and_mix_from_the_api():
    assert duration_seconds("PT59S") == 59 and duration_seconds("PT3M") == 180 and duration_seconds("PT1H2M3S") == 3723
    assert duration_seconds("P0D") == 0 and duration_seconds(None) is None

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/playlistItems"):
            return httpx.Response(200, json={"items": [{"contentDetails": {"videoId": v}} for v in ("s1", "l1", "s2")]})
        return httpx.Response(200, json={"items": [
            {"id": "s1", "statistics": {"viewCount": "900"}, "contentDetails": {"duration": "PT45S"}},
            {"id": "l1", "statistics": {"viewCount": "300"}, "contentDetails": {"duration": "PT12M"}},
            {"id": "s2", "statistics": {"viewCount": "800"}, "contentDetails": {"duration": "PT2M50S"}}]})

    api = YouTubeDataAPIProvider("k", client=httpx.Client(transport=httpx.MockTransport(handler)))
    mix = api.fetch_engagement({"UCx": "UUx"})["UCx"].mix()
    assert mix == {"shorts": 2, "longs": 1, "short_views": 1700, "long_views": 300, "latest": "short",
                   "long_view_share": 0.15}


def test_long_form_views_count_more_than_shorts():
    base = dict(has_7d=True, has_28d=False, hidden_subs=False, sub_g7=None, sub_g28w=None, view_g7=0.05,
                view_g28w=None, view_g7_prev=None, confidence=1.0)
    shorts, _ = pricing.fundamental_return(pricing.Features(**base, long_share=0.0), 0.0, 0.0)
    longs, info = pricing.fundamental_return(pricing.Features(**base, long_share=1.0), 0.0, 0.0)
    assert 0 < shorts < longs and info["view_weight"] == 1.0
    assert pricing.view_weight(None) == 1.0 and pricing.view_weight(0.0) == 0.5


def test_a_new_long_video_is_bigger_news_than_a_new_short(db, asset):
    from datetime import timedelta

    from app.models import ChannelMetric
    from app.services.collector import detect_new_video

    a = db.get(MarketAsset, asset)
    ch = db.get(Channel, a.channel_id)
    now = utcnow()
    for kind, day_offset in (("short", 41), ("long", 43)):
        day = (now + timedelta(days=day_offset)).date()
        ch.content_mix = {"shorts": 3, "longs": 7, "latest": kind}
        for d, n in ((day - timedelta(days=1), 100 + day_offset), (day, 101 + day_offset)):
            db.merge(ChannelMetric(channel_id=ch.id, metric_type="video_count", source=ch.data_source,
                                   metric_value=n, observed_at=now, observed_date=d, data_quality_status="ok"))
        db.flush()
        a.new_video_until = None
        assert detect_new_video(db, ch, a, day, now)
        hours = (a.new_video_until - now).total_seconds() / 3600
        assert round(hours) == (48 if kind == "long" else 16)
    events = {e.event_type: float(e.event_score) for e in db.query(MarketEvent).filter_by(asset_id=asset)}
    assert events["new_long_video"] > events["new_short_video"] > 0


def test_listing_terms_give_popular_channels_more_shares_and_bigger_caps():
    from app.services import krx
    from app.services.channel_lookup import listing_terms

    small, mid, big = (listing_terms(s, s * 200) for s in (20_000, 2_000_000, 200_000_000))
    assert small["listing_popularity"] < mid["listing_popularity"] < big["listing_popularity"] <= 50
    assert small["shares_outstanding"] < mid["shares_outstanding"] < big["shares_outstanding"] <= 5_000_000
    assert small["market_cap"] < mid["market_cap"] < big["market_cap"]
    assert all(1_000 <= t["initial_price"] <= 150_000 and krx.on_tick(t["initial_price"]) for t in (small, mid, big))
    # a heavily watched channel lists higher than a rarely watched one of the same size
    assert listing_terms(1_000_000, 900_000_000)["initial_price"] > listing_terms(1_000_000, 20_000_000)["initial_price"]
    assert listing_terms(None) == {"listing_popularity": None, "shares_outstanding": 1_000_000,
                                   "initial_price": 10_000, "market_cap": 10_000_000_000}


def test_bigger_stocks_get_deeper_books_and_calmer_days():
    from types import SimpleNamespace

    from app.services import liquidity

    small = SimpleNamespace(current_price=3_000, reference_price=3_000, shares_outstanding=200_000)
    big = SimpleNamespace(current_price=60_000, reference_price=60_000, shares_outstanding=2_500_000)
    assert liquidity.factor(small) < 1 < liquidity.factor(big)
    assert liquidity.book_level_value(big) > liquidity.order_level_value(big) > liquidity.order_level_value(small)
    assert liquidity.volatility_scale(small) > 1 > liquidity.volatility_scale(big)
