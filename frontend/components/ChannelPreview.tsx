import Link from "next/link";
import { compact } from "@/lib/format";
import { ChannelAvatar } from "./ChannelAvatar";

export type ChannelPreviewData = {
  youtube_channel_id: string; title: string; handle: string | null; thumbnail_url: string | null;
  subscriber_count: number | null; view_count: number | null; video_count: number | null;
  subscriber_text: string | null; hidden_subscriber_count: boolean; source: string | null;
  listing_status: string | null; asset_id?: number | null; listing_fee?: number;
  eligible?: boolean; reason?: string | null; min_subscribers?: number;
  terms?: { listing_popularity: number | null; shares_outstanding: number; initial_price: number; market_cap: number };
};

const STATUS: Record<string, string> = { pending: "이미 상장 심사 중", listed: "이미 상장된 채널", rejected: "이전에 거절된 채널", delisted: "상장폐지된 채널 · 다시 상장을 요청할 수 있어요" };

/** Profile card shown before a listing request (or a one-touch listing). */
export function ChannelPreview({ p }: { p: ChannelPreviewData }) {
  const subs = p.hidden_subscriber_count ? "구독자 비공개"
    : p.subscriber_count != null ? `구독자 ${compact(p.subscriber_count)}명` : p.subscriber_text;
  return (
    <div className="space-y-2">
    <div className="flex items-center gap-3 rounded-2xl bg-panel2 p-3">
      <ChannelAvatar src={p.thumbnail_url} title={p.title} seed={p.youtube_channel_id} size={64} className="rounded-full" />
      <div className="min-w-0 flex-1">
        <div className="truncate text-base font-bold">{p.title}</div>
        <div className="truncate text-sm text-muted">{p.handle ?? p.youtube_channel_id}</div>
        <div className="mt-0.5 flex flex-wrap gap-x-2 text-sm">
          {subs && <span>{subs}</span>}
          {p.video_count != null && <span className="text-muted">영상 {compact(p.video_count)}개</span>}
          {p.view_count != null && <span className="text-muted">조회 {compact(p.view_count)}</span>}
        </div>
        {p.listing_status && (
          <div className="mt-1 text-sm font-semibold text-amber-300">
            ⚠ {STATUS[p.listing_status] ?? p.listing_status}
            {p.listing_status === "listed" && p.asset_id && <> · <Link className="underline" href={`/assets/${p.asset_id}`}>종목 보기</Link></>}
          </div>
        )}
      </div>
    </div>
    {p.eligible === false && (
      <div role="alert" className="rounded-xl border border-red-500/50 bg-red-500/10 px-3 py-2.5 text-sm text-red-200">
        구독자 기준에 못 미치는 무명 채널이에요. {p.reason?.replace(/ \(이 채널.*$/, "")} 사유를 적어 <b>특별승인</b>을 신청하면 운영자가 심사해요.
      </div>
    )}
    {p.terms && (!p.listing_status || p.listing_status === "delisted") && p.eligible !== false && (
      <div className="grid grid-cols-3 gap-2 text-center text-sm" aria-label="예상 상장 조건">
        <div className="rounded-xl bg-panel2 p-2.5"><div className="text-xs text-muted">예상 공모가</div><div className="font-bold tabular-nums">₩{compact(p.terms.initial_price)}</div></div>
        <div className="rounded-xl bg-panel2 p-2.5"><div className="text-xs text-muted">상장 주식 수</div><div className="font-bold tabular-nums">{compact(p.terms.shares_outstanding)}주</div></div>
        <div className="rounded-xl bg-panel2 p-2.5"><div className="text-xs text-muted">상장 인기도</div><div className="font-bold tabular-nums">{p.terms.listing_popularity ?? "—"}/50</div></div>
        <p className="col-span-3 text-left text-xs text-muted">인기 채널일수록 주식 수가 많아 시가총액이 크고 호가가 두꺼워요(덜 출렁임). 작은 채널은 가볍게 크게 움직여요. 최종 조건은 승인 시점 데이터로 정해져요.</p>
      </div>
    )}
    </div>
  );
}
