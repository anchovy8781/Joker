"use client";

import Link from "next/link";
import { useState } from "react";
import { Empty } from "@/components/ui";
import { api, ApiError, type Asset } from "@/lib/api";
import { buzz, toast } from "@/lib/feedback";
import { credits } from "@/lib/format";
import { useApi } from "@/lib/hooks";

export type FuturesItem = {
  id: number; asset_id: number; symbol: string; title: string; side: "long" | "short"; qty: number; leverage: number;
  entry_price: number; price: number; margin: number; pnl: number; roe: number; liquidation_price: number;
  status: "open" | "closed" | "liquidated"; exit_price: number | null; opened_at: string; closed_at: string | null;
};
type Book = { leverages: number[]; fee_bps: number; maintenance: number; open_value: number; items: FuturesItem[] };

const tone = (v: number) => (v > 0 ? "text-up" : v < 0 ? "text-down" : "text-muted");

export function FuturesList({ items, onClose, showTitle = false }: { items: FuturesItem[]; onClose: () => void; showTitle?: boolean }) {
  const [busy, setBusy] = useState<number | null>(null);
  async function close(id: number) {
    setBusy(id);
    try {
      const r = await api<{ pnl: number; payout: number }>(`/api/futures/${id}/close`, { method: "POST" });
      toast(`선물 정리 · 손익 ${r.pnl > 0 ? "+" : ""}${credits(r.pnl)}`, r.pnl >= 0 ? "up" : "down"); buzz(20);
      onClose();
    } catch (err) { toast(err instanceof ApiError ? err.message : "실패했어요", "warn"); }
    finally { setBusy(null); }
  }
  if (!items.length) return <Empty>선물 포지션이 없어요</Empty>;
  return (
    <ul className="space-y-2">
      {items.map((p) => (
        <li key={p.id} className="rounded-2xl bg-panel2 p-3 text-sm">
          <div className="flex items-center justify-between gap-2">
            <span className="min-w-0 truncate font-bold">
              <span className={p.side === "long" ? "text-up" : "text-down"}>{p.side === "long" ? "롱" : "숏"} x{p.leverage}</span>
              {showTitle ? <> · <Link href={`/assets/${p.asset_id}`}>{p.title}</Link></> : null} · {credits(p.qty)}주
            </span>
            <span className={`shrink-0 font-bold tabular-nums ${tone(p.pnl)}`}>{p.pnl > 0 ? "+" : ""}{credits(p.pnl)} ({p.roe > 0 ? "+" : ""}{p.roe}%)</span>
          </div>
          <div className="mt-1 flex items-center justify-between text-xs text-muted">
            <span>진입 {credits(p.entry_price)} → {p.status === "open" ? `현재 ${credits(p.price)}` : `정리 ${credits(p.exit_price ?? 0)}`}
              {p.status === "open" && <> · 청산가 <b className="text-amber-400">{credits(p.liquidation_price)}</b></>}</span>
            {p.status === "open" ? (
              <button className="rounded-full bg-panel px-3 py-1 font-semibold text-text" disabled={busy === p.id} onClick={() => close(p.id)}>정리</button>
            ) : <span>{p.status === "liquidated" ? "강제청산" : "정리됨"}</span>}
          </div>
        </li>
      ))}
    </ul>
  );
}

/** 선물: long or short a stock with leverage, from the stock page's order sheet. */
export function FuturesPanel({ asset, availableCash, loggedIn }: { asset: Asset; availableCash: number | null; loggedIn: boolean }) {
  const book = useApi<Book>(loggedIn ? `/api/futures?asset_id=${asset.id}` : null, 5_000);
  const [side, setSide] = useState<"long" | "short">("long");
  const [lev, setLev] = useState(3);
  const [qty, setQty] = useState("10");
  const [busy, setBusy] = useState(false);
  if (!loggedIn) return <Link href="/login" className="btn-primary block py-3 text-center">로그인 후 거래</Link>;
  const q = Number.parseInt(qty, 10) || 0;
  const price = asset.current_price;
  const margin = Math.ceil((price * q) / lev);
  const fee = Math.ceil((price * q * (book.data?.fee_bps ?? 5)) / 10_000);
  const maint = book.data?.maintenance ?? 0.8;
  const liq = side === "long" ? Math.floor(price * (1 - maint / lev)) : Math.floor(price * (1 + maint / lev));
  const maxQty = availableCash ? Math.floor((availableCash * lev) / (price * 1.001)) : 0;
  async function open() {
    setBusy(true);
    try {
      await api("/api/futures", { method: "POST", body: { asset_id: asset.id, side, qty: q, leverage: lev } });
      toast(`${asset.symbol} ${side === "long" ? "롱" : "숏"} x${lev} ${credits(q)}주 진입`, side === "long" ? "up" : "down"); buzz(20);
      book.reload();
    } catch (err) { toast(err instanceof ApiError ? err.message : "실패했어요", "warn"); }
    finally { setBusy(false); }
  }
  const open_ = book.data?.items.filter((i) => i.status === "open") ?? [];
  return (
    <div className="space-y-3">
      <div className="grid grid-cols-2 gap-1 rounded-full bg-panel2 p-1">
        {(["long", "short"] as const).map((s) => (
          <button key={s} onClick={() => setSide(s)} aria-pressed={side === s}
            className={`rounded-full py-2 text-sm font-semibold ${side === s ? (s === "long" ? "bg-up text-white" : "bg-down text-white") : "text-muted"}`}>
            {s === "long" ? "롱 (오르면 수익)" : "숏 (내리면 수익)"}
          </button>
        ))}
      </div>
      <div>
        <div className="mb-1.5 text-xs text-muted">레버리지</div>
        <div className="grid grid-cols-5 gap-1.5">
          {(book.data?.leverages ?? [1, 2, 3, 5, 10]).map((l) => (
            <button key={l} onClick={() => setLev(l)} className={`chip py-1.5 text-sm ${lev === l ? "chip-on" : ""}`}>{l}배</button>
          ))}
        </div>
      </div>
      <label className="block text-xs text-muted">수량 (주)
        <input className="input mt-1" inputMode="numeric" value={qty} onChange={(e) => setQty(e.target.value.replace(/\D/g, ""))} aria-label="선물 수량" />
        <span className="mt-1.5 grid grid-cols-4 gap-1.5">
          {[0.1, 0.25, 0.5, 1].map((f) => (
            <button key={f} type="button" className="chip py-1.5 text-xs" onClick={() => setQty(String(Math.max(1, Math.floor(maxQty * f))))}>{f === 1 ? "최대" : `${f * 100}%`}</button>
          ))}
        </span>
      </label>
      <div className="space-y-1 rounded-xl bg-panel2 p-3 text-xs text-muted">
        <div className="flex justify-between"><span>포지션 규모</span><span className="font-mono text-text">{credits(price * q)}</span></div>
        <div className="flex justify-between"><span>필요 증거금 + 수수료</span><span className="font-mono text-text">{credits(margin + fee)}</span></div>
        <div className="flex justify-between"><span>강제청산 가격</span><span className="font-mono text-amber-400">{credits(liq)}</span></div>
        <p className="pt-1">가격이 1% 움직이면 손익은 증거금의 {lev}% · 손실이 증거금의 {Math.round(maint * 100)}%에 닿으면 자동 정리돼요. 실제 주식은 오가지 않아요.</p>
      </div>
      <button className={`w-full rounded-2xl py-3.5 font-bold text-white disabled:opacity-40 ${side === "long" ? "bg-up" : "bg-down"}`}
        disabled={busy || q < 1 || (availableCash ?? 0) < margin + fee} onClick={open}>
        {(availableCash ?? 0) < margin + fee ? "증거금 부족" : `${side === "long" ? "롱" : "숏"} ${lev}배 진입`}
      </button>
      <div className="pt-1">
        <div className="mb-2 text-sm font-bold">내 선물 포지션</div>
        <FuturesList items={open_} onClose={book.reload} />
      </div>
    </div>
  );
}
