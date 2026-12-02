"use client";

import { useParams } from "next/navigation";
import { useEffect, useState } from "react";
import { useAuth } from "@/components/AuthProvider";
import { OrderBookView } from "@/components/OrderBookView";
import { OrderPanel } from "@/components/OrderPanel";
import { AutoOrderPanel } from "@/components/AutoOrderPanel";
import { ChatBox } from "@/components/ChatBox";
import { useMarketHours } from "@/components/MarketHoursBadge";
import { CandleChart, type VolumeProfile } from "@/components/CandleChart";
import { ChannelAvatar } from "@/components/ChannelAvatar";
import { LivePanel } from "@/components/LivePanel";
import { MyOrders } from "@/components/MyOrders";
import { InvestorFlow } from "@/components/InvestorFlow";
import { PredictionCard } from "@/components/Fun";
import { FuturesPanel } from "@/components/FuturesPanel";
import { LendingPanel, OwnershipCard, TakeoverCard } from "@/components/Market2";
import { OptionsPanel } from "@/components/OptionsPanel";
import { ChannelGrowth } from "@/components/ChannelGrowth";
import { PriceAlerts } from "@/components/PriceAlerts";
import { Card, Change, DemoBadge, Empty, ErrorBox, FreshnessBadge, TradingBadge } from "@/components/ui";
import type { Account, Asset, Bar, MetricPoint, Order, OrderBook, Position, Trade } from "@/lib/api";
import { api } from "@/lib/api";
import { compact, credits, dateTime, orderStatusLabel, pct, popularityLabel } from "@/lib/format";
import { usePriceFlash } from "@/lib/feedback";
import { useApi } from "@/lib/hooks";

type PriceUpdate = { effective_date: string; status: string; old_price: number; new_price: number; daily_return: string | null; fundamental_return: string | null; flow_return: string | null; sentiment_return: string | null; error: string | null };
type Event = { id: number; event_type: string; event_score: number; source: string; observed_at: string; expires_at: string; active: boolean };

const EVENT_LABEL: Record<string, string> = {
  trending: "인기 급상승 (YouTube 인기 차트)",
  new_long_video: "새 롱폼 영상 업로드",
  new_short_video: "새 쇼츠 업로드",
  growth_acceleration: "구독자 성장 가속",
  subscriber_loss: "구독자 감소",
  sustained_view_decline: "조회 수 증가세 지속 둔화",
};


type ChartInterval = "1s" | "5s" | "10s" | "30s" | "1m" | "3m" | "5m" | "15m" | "30m" | "1h" | "1d" | "1w" | "1mo";
const INTERVALS: { key: ChartInterval; label: string; group: string; limit: number; poll: number }[] = [
  { key: "1s", label: "1초", group: "초", limit: 300, poll: 3_000 },
  { key: "5s", label: "5초", group: "초", limit: 300, poll: 3_000 },
  { key: "10s", label: "10초", group: "초", limit: 300, poll: 3_000 },
  { key: "30s", label: "30초", group: "초", limit: 300, poll: 5_000 },
  { key: "1m", label: "1분", group: "분", limit: 300, poll: 5_000 },
  { key: "3m", label: "3분", group: "분", limit: 300, poll: 10_000 },
  { key: "5m", label: "5분", group: "분", limit: 300, poll: 10_000 },
  { key: "15m", label: "15분", group: "분", limit: 90, poll: 15_000 },
  { key: "30m", label: "30분", group: "분", limit: 90, poll: 30_000 },
  { key: "1h", label: "시간", group: "시간", limit: 120, poll: 30_000 },
  { key: "1d", label: "일", group: "일", limit: 120, poll: 60_000 },
  { key: "1w", label: "주", group: "주", limit: 104, poll: 60_000 },
  { key: "1mo", label: "월", group: "월", limit: 60, poll: 60_000 },
];
const GROUPS = ["초", "분", "시간", "일", "주", "월"] as const;

export default function AssetPage() {
  const { id } = useParams<{ id: string }>();
  const { user } = useAuth();
  const [chartInterval, setChartInterval] = useState<ChartInterval>("1m");
  const [show, setShow] = useState({ ma: true, trend: true, profile: true });
  const [picked, setPicked] = useState<number | null>(null);
  const asset = useApi<Asset>(`/api/assets/${id}`, 4_000);
  const iv = INTERVALS.find((x) => x.key === chartInterval)!;
  const bars = useApi<Bar[]>(`/api/assets/${id}/history?interval=${chartInterval}&limit=${iv.limit}`, iv.poll);
  const since = bars.data?.[0]?.timestamp;
  const profile = useApi<VolumeProfile>(show.profile && since ? `/api/assets/${id}/volume-profile?bins=24&since=${encodeURIComponent(since)}` : null, 30_000);
  const book = useApi<OrderBook>(`/api/assets/${id}/orderbook`, 4_000);
  const trades = useApi<Trade[]>(`/api/assets/${id}/trades?limit=30`, 8_000);
  const metrics = useApi<MetricPoint[]>(`/api/assets/${id}/metrics?days=60`);
  const isAdmin = user?.role === "admin";
  const events = useApi<Event[]>(isAdmin ? `/api/assets/${id}/events` : null);
  const updates = useApi<PriceUpdate[]>(isAdmin ? `/api/assets/${id}/price-updates` : null);
  const account = useApi<Account>(user ? "/api/account" : null, 10_000);
  const hours = useMarketHours();
  const [panel, setPanel] = useState<"order" | "futures" | "options" | "lend" | "auto" | "alert">("order");
  const [tab, setTab] = useState<"chart" | "book" | "info" | "talk">("chart");
  const [sheet, setSheet] = useState(false);  // mobile: the order panel as a bottom sheet
  const [sideReq, setSideReq] = useState<{ side: "buy" | "sell"; n: number } | undefined>();
  const positions = useApi<Position[]>(user ? "/api/account/positions" : null, 10_000);
  const orders = useApi<Order[]>(user ? `/api/orders?asset_id=${id}&limit=20` : null, 10_000);

  const divs = useApi<{ yields: Record<string, number>; declared?: Record<string, { per_share: number; ex_at: string; ex_done: boolean }> }>(user ? "/api/dividends" : null, 120_000);
  const a = asset.data;
  const dividend = a ? divs.data?.yields[String(a.id)] ?? 0 : 0;
  if (asset.error) return <ErrorBox error={asset.error} />;
  if (!a) return <Empty>불러오는 중…</Empty>;
  const pos = positions.data?.find((p) => p.asset_id === a.id);
  const m = metrics.data ?? [];
  const latest = m[m.length - 1];
  const refresh = () => { asset.reload(); book.reload(); trades.reload(); account.reload(); positions.reload(); orders.reload(); };

  const tabCls = (k: typeof tab) => `${tab === k ? "" : "hidden"} lg:block`;
  const openOrder = (side?: "buy" | "sell") => {
    setPanel("order");
    if (side) setSideReq({ side, n: Date.now() });
    setSheet(true);
  };
  const held = pos ? pos.quantity : 0;

  return (
    <div className="space-y-3 pb-24 lg:pb-0">
      <div className="flex items-center gap-3">
        <ChannelAvatar src={a.channel.thumbnail_url} title={a.channel.title} seed={a.symbol} size={48} />
        <div className="min-w-0 flex-1">
          <h1 className="truncate text-lg font-bold leading-tight">{a.channel.title.replace(/^\[DEMO\]\s*/, "")}</h1>
          <div className="flex flex-wrap items-center gap-1.5 text-xs text-muted">
            <span className="font-mono">{a.symbol}</span>
            <DemoBadge isDemo={a.is_demo} />
            <TradingBadge status={a.trading_status} reason={a.halt_reason} />
            {a.freshness.status !== "fresh" && <FreshnessBadge f={a.freshness} />}
          </div>
        </div>
      </div>
      <div>
        <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
          <PriceTicker price={a.current_price} />
          <Change value={a.change} percent={a.change_pct} />
        </div>
        <div className="mt-1 flex flex-wrap gap-x-3 text-xs text-muted">
          <span>상한가 <span className="text-up">{credits(a.upper_limit)}</span></span>
          <span>하한가 <span className="text-down">{credits(a.lower_limit)}</span></span>
          <span>거래대금 {compact(a.turnover_24h)}</span>
          {held > 0 && <span className="font-semibold text-text">보유 {credits(held)}주</span>}
          {a.listed_by && <span>상장자 <b className="text-text">{a.listed_by}</b></span>}
        </div>
      </div>
      {a.fee_surcharge_reason && (
        <div className="rounded-xl border border-orange-500/50 bg-orange-500/10 px-4 py-2 text-sm text-orange-200">
          {a.fee_surcharge_reason === "new_video" ? "신규 영상 업로드" : "유명인 신규 채널"} 할증 수수료 {a.fee_bps / 100}% 적용 중
          {a.fee_surcharge_until && ` (${dateTime(a.fee_surcharge_until)}까지)`} · 손실 매도 시 매도 수수료 면제
        </div>
      )}
      <ViBanner a={a} />
      {a.trading_status !== "active" && (
        <div role="alert" className="rounded-xl border border-red-500/50 bg-red-500/10 px-4 py-2 text-sm text-red-200">
          ⏸ 거래 정지: {a.halt_reason?.replace(/^AUTO:/, "자동 정지 · ")}
        </div>
      )}
      {a.freshness.status !== "fresh" && (
        <div className="rounded-xl border border-amber-500/50 bg-amber-500/10 px-4 py-2 text-sm text-amber-200">
          ⚠ 채널 데이터가 최신이 아닙니다 (마지막 갱신: {dateTime(a.freshness.last_update_at)}). 표시된 지표는 최신 값이 아닐 수 있습니다.
        </div>
      )}

      <div role="tablist" aria-label="종목 정보" className="sticky top-[calc(3.25rem+env(safe-area-inset-top))] z-10 -mx-4 flex gap-1 border-b border-line bg-bg/95 px-4 backdrop-blur lg:hidden">
        {([["chart", "차트"], ["book", "호가"], ["info", "정보"], ["talk", "토론"]] as const).map(([k, l]) => (
          <button key={k} role="tab" aria-selected={tab === k} onClick={() => setTab(k)}
            className={`flex-1 border-b-2 py-2.5 text-[15px] font-bold ${tab === k ? "border-text text-text" : "border-transparent text-muted"}`}>{l}</button>
        ))}
      </div>

      <div className="grid gap-4 lg:grid-cols-[1fr_320px]">
        <div className={`${tab === "chart" || tab === "info" ? "" : "hidden"} space-y-4 lg:block`}>
          <div className={`${tabCls("chart")} space-y-4`}>
            <Card>
              <div className="mb-2 flex gap-1.5" role="tablist" aria-label="차트 종류">
                {GROUPS.map((g) => (
                  <button key={g} role="tab" aria-selected={iv.group === g}
                    onClick={() => setChartInterval(INTERVALS.find((x) => x.group === g)!.key)}
                    className={`chip flex-1 px-2 py-1.5 text-sm ${iv.group === g ? "chip-on" : ""}`}>{g === "초" || g === "분" ? `${g}봉` : g}</button>
                ))}
              </div>
              {(iv.group === "초" || iv.group === "분") && (
                <div className="mb-2 flex gap-1.5" role="tablist" aria-label={`${iv.group}봉 간격`}>
                  {INTERVALS.filter((x) => x.group === iv.group).map((x) => (
                    <button key={x.key} role="tab" aria-selected={chartInterval === x.key} onClick={() => setChartInterval(x.key)}
                      className={`flex-1 rounded-full border px-2 py-1 text-xs font-semibold ${chartInterval === x.key ? "border-text text-text" : "border-line text-muted"}`}>{x.label}</button>
                  ))}
                </div>
              )}
              <div className="mb-3 flex flex-wrap gap-1.5">
                {([["ma", "이동평균선"], ["trend", "추세선"], ["profile", "매물대"]] as const).map(([k, label]) => (
                  <button key={k} aria-pressed={show[k]} onClick={() => setShow({ ...show, [k]: !show[k] })}
                    className={`rounded-full border px-3 py-1 text-xs font-semibold ${show[k] ? "border-text text-text" : "border-line text-muted"}`}>
                    {show[k] ? "✓ " : ""}{label}
                  </button>
                ))}
              </div>
              <CandleChart bars={bars.data ?? []} interval={chartInterval} profile={show.profile ? profile.data : null} show={show} />
            </Card>

            <PredictionCard assetId={a.id} price={a.current_price} />
            <LivePanel assetId={a.id} />
          </div>
          <div className={`${tabCls("info")} space-y-4`}>
            <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
              <Metric label="시가총액" value={`${compact(a.market_cap)}`} />
              <Metric label="거래대금 (24h)" value={`${compact(a.turnover_24h)}`} />
              <Metric label="거래량 (24h)" value={`${credits(a.volume_24h)}주`} />
              <Metric label="인기도" value={a.popularity_score ? `${a.popularity_score} / 50 ${popularityLabel(a.popularity_score)}` : "—"} />
              <Metric label="상장 주식 수" value={`${compact(a.shares_outstanding)}주`} />
              <Metric label="주간 배당" value={dividend ? `${dividend}%` : "없음"} />
              {divs.data?.declared?.[String(a.id)] && (
                <Metric label="배당락일" value={`${new Date(divs.data.declared[String(a.id)].ex_at).toLocaleDateString("ko-KR", { month: "numeric", day: "numeric", weekday: "short" })}${divs.data.declared[String(a.id)].ex_done ? " (지남)" : ""} · 주당 ${credits(divs.data.declared[String(a.id)].per_share)}`} />
              )}
            </div>
            {a.channel.content_mix && <ContentMix mix={a.channel.content_mix} />}
            <Card title="투자자별 수급" right={<span className="text-xs text-muted">최근 5일</span>}>
              <InvestorFlow assetId={a.id} />
            </Card>

            <Card title="채널 공개 지표" right={<span className="text-xs text-muted">{a.is_demo ? "데모 공급자 생성값" : "YouTube Data API 공개 통계"}</span>}>
              <ChannelGrowth assetId={a.id} fallback={{ subscribers: latest?.subscriber_count ?? null, views: latest?.view_count ?? null }} />
              <p className="mt-3 text-xs text-muted">변화량은 2분마다 모은 기록과 일별 기록으로 계산해요. 기록이 기간보다 짧으면 있는 기록의 기간 기준으로 보여 줘요. YouTube는 구독자 수를 앞 3자리까지만 반올림해 공개해서, 구독자 변화는 계단식으로 보일 수 있어요. 데이터 품질: {a.channel.data_quality_status}</p>
            </Card>

            <div className="grid gap-4 md:grid-cols-2">
              <OwnershipCard assetId={a.id} />
              <TakeoverCard asset={a} />
            </div>

            {isAdmin && <div className="grid gap-4 md:grid-cols-2">
              <Card title="시장 이벤트 (관리자 전용)">
                {!events.data?.length ? <Empty>이벤트 없음</Empty> : (
                  <ul className="space-y-2 text-sm">
                    {events.data.slice(0, 8).map((e) => (
                      <li key={e.id} className="flex items-center justify-between gap-2">
                        <span>{e.event_score > 0 ? "▲" : "▼"} {EVENT_LABEL[e.event_type] ?? e.event_type}</span>
                        <span className={`text-xs ${e.active ? "text-text" : "text-muted line-through"}`}>{e.active ? "반영 중" : "만료"} · {dateTime(e.observed_at)}</span>
                      </li>
                    ))}
                  </ul>
                )}
              </Card>
              <Card title="일일 가격 산정 내역">
                {!updates.data?.length ? <Empty>아직 산정 기록이 없습니다</Empty> : (
                  <table className="table text-xs">
                    <thead><tr><th>날짜</th><th className="num">이전 → 신규</th><th className="num">변동</th><th>상태</th></tr></thead>
                    <tbody>
                      {updates.data.slice(0, 7).map((u) => (
                        <tr key={u.effective_date} title={`실적 ${u.fundamental_return ?? "-"} / 수급 ${u.flow_return ?? "-"} / 심리 ${u.sentiment_return ?? "-"}`}>
                          <td>{u.effective_date}</td>
                          <td className="num">{credits(u.old_price)} → {credits(u.new_price)}</td>
                          <td className="num">{u.daily_return ? pct(Number(u.daily_return) * 100) : "—"}</td>
                          <td>{u.status === "applied" ? "적용" : u.status === "skipped" ? "보류(데이터)" : "실패·유지"}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
              </Card>
            </div>}
          </div>
        </div>

        <div className={`${tab === "info" && !sheet ? "hidden" : ""} space-y-4 lg:block`}>
          {sheet && <div className="fixed inset-0 z-40 bg-black/60 lg:hidden" onClick={() => setSheet(false)} aria-hidden />}
          <Card id="order-card" className={`${sheet ? "fixed inset-x-0 bottom-0 z-50 max-h-[88vh] overflow-y-auto rounded-b-none pb-[env(safe-area-inset-bottom)]" : "hidden"} lg:static lg:z-auto lg:block lg:max-h-none lg:overflow-visible lg:rounded-b-3xl lg:pb-0`}
            right={<button className="rounded-full px-2 text-xl text-muted lg:hidden" onClick={() => setSheet(false)} aria-label="주문창 닫기">✕</button>}
            title={
            <div id="order" className="flex gap-1">
              <button onClick={() => setPanel("order")} className={`rounded-full px-2 py-0.5 ${panel === "order" ? "bg-panel2" : "text-muted"}`}>주문</button>
              <button onClick={() => setPanel("futures")} className={`rounded-full px-2 py-0.5 ${panel === "futures" ? "bg-panel2" : "text-muted"}`}>선물</button>
              <button onClick={() => setPanel("options")} className={`rounded-full px-2 py-0.5 ${panel === "options" ? "bg-panel2" : "text-muted"}`}>옵션</button>
              <button onClick={() => setPanel("lend")} className={`rounded-full px-2 py-0.5 ${panel === "lend" ? "bg-panel2" : "text-muted"}`}>공매도</button>
              <button onClick={() => setPanel("auto")} className={`rounded-full px-2 py-0.5 ${panel === "auto" ? "bg-panel2" : "text-muted"}`}>자동</button>
              <button onClick={() => setPanel("alert")} className={`rounded-full px-2 py-0.5 ${panel === "alert" ? "bg-panel2" : "text-muted"}`}>알림</button>
            </div>}>
            {panel === "options" ? <OptionsPanel asset={a} loggedIn={!!user} />
              : panel === "lend" ? <LendingPanel asset={a} loggedIn={!!user} />
              : panel === "futures" ? <FuturesPanel asset={a} availableCash={account.data?.available_cash ?? null} loggedIn={!!user} />
              : panel === "alert" ? (user ? <PriceAlerts assetId={a.id} current={a.current_price} /> : <p className="text-sm text-muted">로그인 후 이용하세요.</p>)
              : panel === "auto" ? (user ? <AutoOrderPanel asset={a} /> : <p className="text-sm text-muted">로그인 후 이용하세요.</p>) : <>
            <OrderPanel asset={a} loggedIn={!!user} pickedPrice={picked} marketOpen={hours.data?.open ?? true} requestedSide={sideReq}
              availableCash={account.data?.available_cash ?? null}
              availableShares={pos ? pos.quantity - pos.reserved_quantity : user ? 0 : null}
              onDone={refresh} />
            {pos && pos.quantity > 0 && (
              <div className="mt-3 rounded-xl bg-panel2 p-3 text-xs text-muted">
                보유 {credits(pos.quantity)}주 · 평균 {credits(pos.average_cost)} · 평가 {credits(pos.market_value)}
              </div>
            )}
            </>}
          </Card>
          <div className={`${tabCls("book")} space-y-4`}>
            <Card title="호가창"><OrderBookView book={book.data} onPick={(p) => { setPicked(p); openOrder(); document.getElementById("order")?.scrollIntoView({ behavior: "smooth", block: "start" }); }}
              currentPrice={a.current_price} previousPrice={a.previous_price} /></Card>
            {user && (
              <Card title="내 주문 (이 종목)">
                <MyOrders orders={orders.data ?? []} currentPrice={a.current_price} onChange={refresh} />
              </Card>
            )}
          </div>
          <div className={tabCls("chart")}>
            <Card title="최근 체결">
              {!trades.data?.length ? <Empty>체결 없음</Empty> : (
                <table className="table text-xs">
                  <thead><tr><th>시각</th><th className="num">가격</th><th className="num">수량</th></tr></thead>
                  <tbody>
                    {trades.data.map((t) => (
                      <tr key={t.id}>
                        <td className="text-muted">{new Date(t.executed_at).toLocaleTimeString("ko-KR")}</td>
                        <td className={`num ${t.taker_side === "buy" ? "text-up" : "text-down"}`}>{t.taker_side === "buy" ? "▲" : "▼"} {credits(t.execution_price)}</td>
                        <td className="num">{credits(t.quantity)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </Card>
          </div>
          <div className={tabCls("talk")}>
            <Card title={`${a.symbol} 종목방`}><ChatBox room={`asset:${a.id}`} height="h-[55vh] lg:h-64" /></Card>
          </div>
        </div>
      </div>

      {/* Toss-style action bar: always within thumb reach, above the bottom menu */}
      {!sheet && (
        <div className="fixed inset-x-0 bottom-[calc(4.25rem+env(safe-area-inset-bottom))] z-30 flex gap-2 bg-gradient-to-t from-bg via-bg/90 to-transparent px-4 pb-2 pt-4 lg:hidden">
          <button onClick={() => openOrder("sell")} disabled={!held && !!user}
            className="flex-1 rounded-2xl bg-down py-3.5 text-base font-bold text-white shadow-lg disabled:bg-panel2 disabled:text-muted">매도</button>
          <button onClick={() => { setPanel("futures"); setSheet(true); }}
            className="w-20 rounded-2xl bg-panel2 py-3.5 text-base font-bold shadow-lg">선물</button>
          <button onClick={() => openOrder("buy")}
            className="flex-1 rounded-2xl bg-up py-3.5 text-base font-bold text-white shadow-lg">매수</button>
        </div>
      )}
    </div>
  );
}

/** 쇼츠 vs 롱폼 among the channel's recent uploads — long-form views move the price more. */
function ContentMix({ mix }: { mix: NonNullable<Asset["channel"]["content_mix"]> }) {
  const total = mix.shorts + mix.longs;
  const longPct = total ? Math.round((mix.longs / total) * 100) : 0;
  const avg = (v: number, n: number) => (n ? compact(Math.round(v / n)) : "—");
  return (
    <Card title="최근 영상 구성" right={<span className="text-xs text-muted">최근 업로드 {total}개</span>}>
      <div className="flex h-3 overflow-hidden rounded-full bg-panel2" aria-label={`롱폼 ${longPct}%`}>
        <div className="bg-blue-500" style={{ width: `${longPct}%` }} />
        <div className="bg-pink-500" style={{ width: `${100 - longPct}%` }} />
      </div>
      <div className="mt-3 grid grid-cols-2 gap-2 text-sm">
        <div className="rounded-xl bg-panel2 p-3">
          <div className="text-xs text-muted"><span className="text-blue-400">●</span> 롱폼</div>
          <div className="mt-1 font-bold">{mix.longs}개</div>
          <div className="text-xs text-muted">평균 조회 {avg(mix.long_views, mix.longs)}</div>
        </div>
        <div className="rounded-xl bg-panel2 p-3">
          <div className="text-xs text-muted"><span className="text-pink-400">●</span> 쇼츠</div>
          <div className="mt-1 font-bold">{mix.shorts}개</div>
          <div className="text-xs text-muted">평균 조회 {avg(mix.short_views, mix.shorts)}</div>
        </div>
      </div>
      <p className="mt-3 text-xs text-muted">
        {mix.latest && <>가장 최근 업로드: <b className="text-text">{mix.latest === "long" ? "롱폼" : "쇼츠"}</b> · </>}
        롱폼 조회수가 쇼츠보다 주가에 크게 반영돼요. 새 롱폼 영상은 큰 호재, 새 쇼츠는 작은 호재로 계산돼요.
      </p>
    </Card>
  );
}

function Metric({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-xl bg-panel2 p-3">
      <div className="text-xs text-muted">{label}</div>
      <div className="mt-1 font-mono text-base tabular-nums">{value}</div>
    </div>
  );
}

/** The big price, flashing red/blue on each tick like a trading screen. */
function PriceTicker({ price }: { price: number }) {
  const flash = usePriceFlash(price);
  return <span className={`px-1 text-3xl font-bold tabular-nums ${flash}`}>₩{credits(price)}</span>;
}

/** 변동성완화장치 (VI) countdown, or a 상한가/하한가 notice when the price sits at the limit. */
/** 공모 경매: live demand and where it would clear now; bids are ordinary limit buys. */
function IpoBanner({ a, left }: { a: Asset; left: number }) {
  const ind = useApi<{ floor: number; price: number; volume: number; offer: number; demand: number; bidders: number; competition: number | null }>(
    `/api/assets/${a.id}/auction`, 5_000);
  const d = ind.data;
  return (
    <section className="rounded-2xl border border-blue-500/40 bg-blue-500/10 p-4">
      <div className="flex items-baseline justify-between">
        <b className="text-[15px]">공모 경매 진행 중</b>
        <span className="text-lg font-extrabold tabular-nums">{Math.floor(left / 60)}:{String(left % 60).padStart(2, "0")}</span>
      </div>
      {d && (
        <div className="mt-2 grid grid-cols-3 gap-2 text-center text-sm">
          <div className="rounded-xl bg-panel p-2"><div className="text-xs text-muted">공모가 하단</div><div className="font-bold tabular-nums">₩{credits(d.floor)}</div></div>
          <div className="rounded-xl bg-panel p-2"><div className="text-xs text-muted">예상 체결가</div><div className="font-bold tabular-nums text-up">₩{credits(d.price)}</div></div>
          <div className="rounded-xl bg-panel p-2"><div className="text-xs text-muted">경쟁률</div><div className="font-bold tabular-nums">{d.competition != null ? `${d.competition}:1` : "—"}</div></div>
        </div>
      )}
      <p className="mt-2 text-xs text-muted">
        {d ? `공모 ${credits(d.offer)}주에 ${d.bidders}명이 ${credits(d.demand)}주를 청약했어요. ` : ""}
        원하는 가격으로 지정가 매수를 넣으면 경매에 참여해요. 끝나면 모두 한 가격으로 체결되고, 수요가 많을수록 공모가가 올라가요.
      </p>
    </section>
  );
}

function ViBanner({ a }: { a: Asset }) {
  const [now, setNow] = useState(() => Date.now());
  const until = a.vi_until ? new Date(a.vi_until).getTime() : 0;
  useEffect(() => {
    if (until <= Date.now()) return;
    const t = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(t);
  }, [until]);
  if (until > now && a.vi_kind === "ipo") return <IpoBanner a={a} left={Math.ceil((until - now) / 1000)} />;
  if (until > now) {
    const left = Math.ceil((until - now) / 1000);
    return (
      <div role="status" className="rounded-xl border border-amber-500/50 bg-amber-500/10 px-4 py-2 text-sm">
        <b>{a.vi_kind === "static" ? "정적" : "동적"} VI 발동</b> · 단일가 매매 중 ({Math.floor(left / 60)}:{String(left % 60).padStart(2, "0")} 남음)
        <div className="text-xs text-muted">가격이 급하게 움직여 2분간 주문을 모은 뒤 한 가격으로 체결합니다. 그동안 즉시 체결은 없어요.</div>
      </div>
    );
  }
  if (a.upper_limit && a.current_price >= a.upper_limit)
    return <div className="rounded-xl bg-up/10 px-4 py-2 text-sm font-semibold text-up">상한가 · 오늘은 더 오를 수 없어요</div>;
  if (a.lower_limit && a.current_price <= a.lower_limit)
    return <div className="rounded-xl bg-down/10 px-4 py-2 text-sm font-semibold text-down">하한가 · 오늘은 더 내릴 수 없어요</div>;
  return null;
}
