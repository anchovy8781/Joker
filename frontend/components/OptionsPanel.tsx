"use client";

import Link from "next/link";
import { useState } from "react";
import { Empty } from "@/components/ui";
import { api, ApiError, type Asset } from "@/lib/api";
import { buzz, toast } from "@/lib/feedback";
import { credits, dateTime } from "@/lib/format";
import { useApi } from "@/lib/hooks";

type Chain = { spot: number; vol_day_pct: number; contract_size: number;
  series: { label: string; expiry: string; strikes: { strike: number; call: number; put: number }[] }[] };
export type OptionItem = { id: number; asset_id: number; symbol: string; title: string; kind: "call" | "put"; strike: number;
  expiry: string; contracts: number; premium_paid: number; value: number; pnl: number; status: string; spot: number };

const tone = (v: number) => (v > 0 ? "text-up" : v < 0 ? "text-down" : "text-muted");

export function OptionList({ items, onChange, showTitle = false }: { items: OptionItem[]; onChange: () => void; showTitle?: boolean }) {
  const [busy, setBusy] = useState<number | null>(null);
  async function sell(id: number) {
    setBusy(id);
    try {
      const r = await api<{ pnl: number }>(`/api/options/${id}/sell`, { method: "POST" });
      toast(`옵션 매도 · 손익 ${r.pnl > 0 ? "+" : ""}${credits(r.pnl)}`, r.pnl >= 0 ? "up" : "down"); buzz(20); onChange();
    } catch (err) { toast(err instanceof ApiError ? err.message : "실패했어요", "warn"); }
    finally { setBusy(null); }
  }
  if (!items.length) return <Empty>옵션이 없어요</Empty>;
  return (
    <ul className="space-y-2">
      {items.map((o) => (
        <li key={o.id} className="rounded-2xl bg-panel2 p-3 text-sm">
          <div className="flex justify-between gap-2">
            <span className="min-w-0 truncate font-bold">
              <span className={o.kind === "call" ? "text-up" : "text-down"}>{o.kind === "call" ? "콜" : "풋"} {credits(o.strike)}</span>
              {showTitle && <> · <Link href={`/assets/${o.asset_id}`}>{o.title}</Link></>} · {o.contracts}계약
            </span>
            <span className={`shrink-0 font-bold tabular-nums ${tone(o.pnl)}`}>{o.pnl > 0 ? "+" : ""}{credits(o.pnl)}</span>
          </div>
          <div className="mt-1 flex items-center justify-between text-xs text-muted">
            <span>만기 {dateTime(o.expiry)} · 지불 {credits(o.premium_paid)} · 현재가치 {credits(o.value)}</span>
            {o.status === "open" ? <button className="rounded-full bg-panel px-3 py-1 font-semibold text-text" disabled={busy === o.id} onClick={() => sell(o.id)}>매도</button>
              : <span>{o.status === "expired" ? "만기 정산" : "매도됨"}</span>}
          </div>
        </li>
      ))}
    </ul>
  );
}

/** 옵션: a small option chain for this stock — pick a series and a strike, buy calls or puts. */
export function OptionsPanel({ asset, loggedIn }: { asset: Asset; loggedIn: boolean }) {
  const chain = useApi<Chain>(`/api/options/${asset.id}/chain`, 10_000);
  const mine = useApi<OptionItem[]>(loggedIn ? `/api/options?asset_id=${asset.id}` : null, 10_000);
  const [series, setSeries] = useState(2);
  const [pick, setPick] = useState<{ kind: "call" | "put"; strike: number; price: number } | null>(null);
  const [n, setN] = useState("1");
  const [busy, setBusy] = useState(false);
  const c = chain.data;
  if (!c) return <Empty>불러오는 중…</Empty>;
  const s = c.series[series];
  const contracts = Number.parseInt(n, 10) || 0;
  async function buy() {
    if (!pick) return;
    setBusy(true);
    try {
      await api("/api/options", { method: "POST", body: { asset_id: asset.id, kind: pick.kind, strike: pick.strike, expiry: s.label, contracts } });
      toast(`${asset.symbol} ${pick.kind === "call" ? "콜" : "풋"} ${credits(pick.strike)} ${contracts}계약 매수`, pick.kind === "call" ? "up" : "down");
      buzz(20); setPick(null); mine.reload();
    } catch (err) { toast(err instanceof ApiError ? err.message : "실패했어요", "warn"); }
    finally { setBusy(false); }
  }
  return (
    <div className="space-y-3">
      <div className="grid grid-cols-3 gap-1.5">
        {c.series.map((x, i) => (
          <button key={x.label} onClick={() => { setSeries(i); setPick(null); }} className={`chip py-1.5 text-sm ${series === i ? "chip-on" : ""}`}>{x.label}</button>
        ))}
      </div>
      <p className="text-xs text-muted">만기 {dateTime(s.expiry)} · 1계약 = {c.contract_size}주 · 하루 변동성 {c.vol_day_pct}% · 가격은 주당 프리미엄</p>
      <table className="w-full text-sm">
        <thead><tr className="text-xs text-muted"><th className="py-1 text-left">콜 (오르면)</th><th className="text-center">행사가</th><th className="text-right">풋 (내리면)</th></tr></thead>
        <tbody>
          {s.strikes.map((r) => (
            <tr key={r.strike} className={r.strike === c.spot ? "bg-panel2" : ""}>
              <td className="py-1"><button onClick={() => setPick({ kind: "call", strike: r.strike, price: r.call })}
                className={`w-full rounded-lg px-2 py-1.5 text-left tabular-nums ${pick?.kind === "call" && pick.strike === r.strike ? "bg-up text-white" : "text-up"}`}>{credits(Math.ceil(r.call))}</button></td>
              <td className="text-center font-semibold tabular-nums">{credits(r.strike)}</td>
              <td><button onClick={() => setPick({ kind: "put", strike: r.strike, price: r.put })}
                className={`w-full rounded-lg px-2 py-1.5 text-right tabular-nums ${pick?.kind === "put" && pick.strike === r.strike ? "bg-down text-white" : "text-down"}`}>{credits(Math.ceil(r.put))}</button></td>
            </tr>
          ))}
        </tbody>
      </table>
      {pick && (loggedIn ? (
        <div className="space-y-2 rounded-2xl bg-panel2 p-3">
          <div className="text-sm font-bold">{pick.kind === "call" ? "콜" : "풋"} {credits(pick.strike)} · {s.label}</div>
          <div className="flex items-center gap-2">
            <input className="input w-24" inputMode="numeric" value={n} onChange={(e) => setN(e.target.value.replace(/\D/g, ""))} aria-label="계약 수" />
            <span className="text-sm text-muted">계약 · 약 {credits(Math.ceil(pick.price * c.contract_size * contracts))} 크레딧</span>
          </div>
          <p className="text-xs text-muted">최대 손실은 낸 프리미엄까지예요. 만기 때 {pick.kind === "call" ? "가격 − 행사가" : "행사가 − 가격"}만큼(양수일 때) × {c.contract_size * contracts}주를 받아요.</p>
          <button className={`w-full rounded-2xl py-3 font-bold text-white ${pick.kind === "call" ? "bg-up" : "bg-down"}`} disabled={busy || contracts < 1} onClick={buy}>매수</button>
        </div>
      ) : <Link href="/login" className="btn-primary block py-3 text-center">로그인 후 거래</Link>)}
      {loggedIn && (
        <div>
          <div className="mb-2 text-sm font-bold">내 옵션</div>
          <OptionList items={(mine.data ?? []).filter((o) => o.status === "open")} onChange={mine.reload} />
        </div>
      )}
    </div>
  );
}
