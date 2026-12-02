"use client";

import Link from "next/link";
import { useState } from "react";
import { ChannelPicker } from "@/components/ChannelPicker";
import type { ChannelPreviewData } from "@/components/ChannelPreview";
import { useAuth } from "@/components/AuthProvider";
import { Card, Empty, LoginPrompt } from "@/components/ui";
import { buzz, toast } from "@/lib/feedback";
import { api, ApiError, type Account, type ListingRequest, type ListingWindow } from "@/lib/api";
import { credits, dateTime, kstTime } from "@/lib/format";
import { useApi } from "@/lib/hooks";

const STATUS: Record<string, string> = { pending: "심사 중", approved: "승인됨 · 상장 가능", listed: "상장됨", rejected: "✕ 거절", delisted: "상장 폐지" };

export default function Listings() {
  const { user, ready } = useAuth();
  const win = useApi<ListingWindow>("/api/listing-requests/status", 30_000);
  const mine = useApi<ListingRequest[]>(user ? "/api/listing-requests" : null);
  const account = useApi<Account>(user ? "/api/account" : null);
  const tix = useApi<{ tickets: number }>(user ? "/api/listing-requests/tickets" : null);
  const [useTicket, setUseTicket] = useState(true);
  const [channel, setChannel] = useState("");
  const [note, setNote] = useState("");
  const [msg, setMsg] = useState<string | null>(null);
  const [pending, setPending] = useState(false);
  const [preview, setPreview] = useState<ChannelPreviewData | null>(null);
  const [pickerKey, setPickerKey] = useState(0);
  const [specialReason, setSpecialReason] = useState("");
  const [listing, setListing] = useState<number | null>(null);

  if (!ready) return <Empty>…</Empty>;
  if (!user) return <LoginPrompt />;
  const w = win.data;
  const fee = w?.listing_fee ?? 0;
  const tickets = tix.data?.tickets ?? 0;
  const ticket = tickets > 0 && useTicket;  // 상장요청권: no fee, any time, past the daily cap
  const short = !ticket && account.data ? account.data.available_cash < fee : false;
  const closed = !ticket && (!w?.open || w?.limit_reached);
  const obscure = preview?.eligible === false;  // under the subscriber minimum: only a 특별승인 request
  const needReason = obscure && specialReason.trim().length < 10;

  async function listNow(id: number) {
    setListing(id);
    try {
      const r = await api<{ asset_id: number; symbol: string }>(`/api/listing-requests/${id}/list`, { method: "POST", body: {} });
      toast(`${r.symbol} 상장 완료! 공모 경매가 시작돼요`, "up"); buzz([30, 60, 30]);
      window.location.href = `/assets/${r.asset_id}`;
    } catch (err) {
      toast(err instanceof ApiError ? err.message : "실패했어요", "warn");
    } finally { setListing(null); }
  }

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setPending(true);
    setMsg(null);
    try {
      await api("/api/listing-requests", { method: "POST", body: { channel, note: note || null, use_ticket: tickets > 0 ? useTicket : false,
        special_reason: obscure ? specialReason.trim() : null } });
      setMsg(obscure ? "✓ 특별승인 요청이 접수되었어요. 승인되면 직접 상장할 수 있어요." : "✓ 상장 요청이 접수되었습니다. 승인되면 직접 상장할 수 있어요.");
      setChannel(""); setNote(""); setSpecialReason(""); setPreview(null); setPickerKey((k) => k + 1);
      mine.reload(); win.reload(); account.reload(); tix.reload();
    } catch (err) {
      setMsg(err instanceof ApiError ? `⚠ ${err.message}` : "실패");
    } finally {
      setPending(false);
    }
  }

  return (
    <div className="space-y-4">
      <Card title="상장 요청">
        {w && (
          w.limit_reached ? (
            <div role="alert" className="mb-3 rounded-xl border border-amber-500/50 bg-amber-500/10 p-3 text-sm text-amber-200">
              ⚠ 오늘의 상장 요청 최대한도({w.limit}개)에 도달했습니다. 내일 오후 7시에 다시 열립니다.
            </div>
          ) : !w.open ? (
            <div className="mb-3 rounded-xl border border-line bg-panel2 p-3 text-sm">
              상장 요청은 매일 <b>오후 7시</b>부터 가능합니다. 다음 접수: {kstTime(w.next_opens_at)}
            </div>
          ) : (
            <div className="mb-3 rounded-xl border border-emerald-500/40 bg-emerald-500/10 p-3 text-sm">
              ● 접수 중 · 오늘 남은 요청 <b>{w.remaining}</b> / {w.limit}
            </div>
          )
        )}
        <form onSubmit={submit} className="space-y-3">
          <div className="space-y-1">
            <span className="block text-xs text-muted">채널 이름으로 검색해서 고르면 채널 ID가 자동으로 들어가요</span>
            <ChannelPicker key={pickerKey} onPicked={(p) => { setPreview(p); setChannel(p?.youtube_channel_id ?? ""); }} />
          </div>
          {tickets > 0 && (
            <label className="flex cursor-pointer items-center justify-between gap-2 rounded-xl border border-primary/40 bg-primary/10 px-3 py-2.5 text-sm">
              <span>상장요청권 사용 <span className="text-muted">(보유 {tickets}장 · 비용 없이 언제든)</span></span>
              <input type="checkbox" className="h-4 w-4" checked={useTicket} onChange={(e) => setUseTicket(e.target.checked)} />
            </label>
          )}
          <div className="flex items-center justify-between rounded-xl bg-panel2 px-3 py-2.5 text-sm">
            <span className="text-muted">상장 신청 비용</span>
            <span className="font-bold tabular-nums">{ticket ? "상장요청권 1장" : `₩${credits(fee)}`}</span>
          </div>
          {account.data && !ticket && (
            <p className={`text-xs ${short ? "text-amber-300" : "text-muted"}`}>
              주문 가능 금액 ₩{credits(account.data.available_cash)}
              {short && <> · 비용이 부족해요. <Link href="/missions" className="underline">미션</Link>으로 모아 보세요.</>}
            </p>
          )}
          {obscure ? (
            <label className="block text-xs text-muted">특별승인 신청 사유 (10자 이상)
              <textarea className="input mt-1 h-24 resize-none" maxLength={500} value={specialReason} onChange={(e) => setSpecialReason(e.target.value)}
                placeholder="왜 이 채널이 상장될 만한지 적어 주세요 (성장세, 화제성 등)" />
            </label>
          ) : (
            <label className="block text-xs text-muted">요청 사유 (선택)
              <input className="input mt-1" maxLength={500} value={note} onChange={(e) => setNote(e.target.value)} />
            </label>
          )}
          <button className="btn-primary w-full py-2.5" disabled={pending || !preview || (!!preview.listing_status && preview.listing_status !== "delisted") || needReason || closed || short}>
            {closed ? (w?.limit_reached ? "요청 최대한도 도달" : "오후 7시부터 요청 가능") : short ? "비용 부족" : pending ? "처리 중…" : !preview ? "채널을 먼저 확인해 주세요"
              : preview.listing_status && preview.listing_status !== "delisted" ? "요청할 수 없는 채널" : needReason ? "신청 사유를 적어 주세요"
              : obscure ? `'${preview.title}' 특별승인 신청` : ticket ? `'${preview.title}' 상장요청권으로 요청` : `'${preview.title}' ₩${credits(fee)}로 상장 요청`}
          </button>
          {msg && <p role="status" className="text-sm">{msg}</p>}
        </form>
        <p className="mt-3 text-xs text-muted">모든 상장은 운영자 승인제입니다. 거절되면 신청 비용(또는 상장요청권)은 돌려드려요. 전체 사용자 합계 하루 {w?.limit ?? 25}개까지 접수되며(상장요청권은 예외), 내가 요청한 채널이 상장되면 미션 보상을 받을 수 있어요.</p>
      </Card>
      <Card title="내 요청">
        {!mine.data?.length ? <Empty>요청 내역이 없습니다</Empty> : (
          <ul className="divide-y divide-line">
            {mine.data.map((r) => (
              <li key={r.id} className="flex items-center justify-between gap-2 py-2 text-sm">
                <div className="min-w-0"><div className="truncate">{r.title}</div><div className="font-mono text-[11px] text-muted">{r.youtube_channel_id}</div></div>
                <div className="shrink-0 text-right">
                  {r.listing_status === "approved" && (
                    <button className="btn-primary mb-1 px-4 py-1.5 text-sm" disabled={listing !== null} onClick={() => listNow(r.id)}>
                      {listing === r.id ? "상장 중…" : "상장하기"}
                    </button>
                  )}
                  <div>{r.special_request && <span className="mr-1 rounded bg-amber-500/15 px-1 text-[11px] font-bold text-amber-300">특별승인</span>}{STATUS[r.listing_status] ?? r.listing_status}{r.ticket_used && <span className="text-xs text-muted"> · 요청권 사용</span>}{r.listing_status === "rejected" && r.fee_paid > 0 && <span className="text-xs text-muted"> · 환불됨</span>}</div><div className="text-xs text-muted">{dateTime(r.created_at)}</div>
                </div>
              </li>
            ))}
          </ul>
        )}
      </Card>
    </div>
  );
}
