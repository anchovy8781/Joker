"use client";

import Link from "next/link";
import { useState } from "react";
import { useAuth } from "@/components/AuthProvider";
import { FuturesList, type FuturesItem } from "@/components/FuturesPanel";
import { OptionList, type OptionItem } from "@/components/OptionsPanel";
import { Card, Empty, LoginPrompt } from "@/components/ui";
import { api, ApiError, type Asset } from "@/lib/api";
import { buzz, toast } from "@/lib/feedback";
import { credits } from "@/lib/format";
import { useApi } from "@/lib/hooks";

type Swap = { id: number; notional: number; margin: number; pnl: number; roe: number; status: string;
  receive: { asset_id: number; title: string; entry: number; price: number };
  pay: { asset_id?: number; title?: string; entry?: number; price?: number; fixed_rate_pct?: number } };
type Swaps = { fixed_rate_pct: number; margin_pct: number; items: Swap[] };

const tone = (v: number) => (v > 0 ? "text-up" : v < 0 ? "text-down" : "text-muted");
const name = (a: Asset) => a.channel.title.replace(/^\[DEMO\]\s*/, "");

function SwapForm({ assets, info, onDone }: { assets: Asset[]; info: Swaps; onDone: () => void }) {
  const [receive, setReceive] = useState<number>(assets[0]?.id ?? 0);
  const [pay, setPay] = useState<number>(0);  // 0 = 고정금리 (TRS)
  const [notional, setNotional] = useState("1000000");
  const [busy, setBusy] = useState(false);
  const n = Number.parseInt(notional, 10) || 0;
  async function open() {
    setBusy(true);
    try {
      await api("/api/swaps", { method: "POST", body: { receive_asset_id: receive, pay_asset_id: pay || null, notional: n } });
      toast("스왑 계약을 맺었어요", "up"); buzz(20); onDone();
    } catch (err) { toast(err instanceof ApiError ? err.message : "실패했어요", "warn"); }
    finally { setBusy(false); }
  }
  return (
    <div className="space-y-3">
      <label className="block text-xs text-muted">받는 쪽 (이 종목 수익률을 받아요)
        <select className="input mt-1" value={receive} onChange={(e) => setReceive(Number(e.target.value))}>
          {assets.map((a) => <option key={a.id} value={a.id}>{name(a)} · ₩{credits(a.current_price)}</option>)}
        </select>
      </label>
      <label className="block text-xs text-muted">내는 쪽
        <select className="input mt-1" value={pay} onChange={(e) => setPay(Number(e.target.value))}>
          <option value={0}>고정금리 연 {info.fixed_rate_pct}% (총수익스왑)</option>
          {assets.filter((a) => a.id !== receive).map((a) => <option key={a.id} value={a.id}>{name(a)} 수익률 (수익률 교환)</option>)}
        </select>
      </label>
      <label className="block text-xs text-muted">명목금액 (크레딧)
        <input className="input mt-1" inputMode="numeric" value={notional} onChange={(e) => setNotional(e.target.value.replace(/\D/g, ""))} />
      </label>
      <div className="rounded-xl bg-panel2 p-3 text-xs text-muted">
        증거금 {credits(Math.ceil((n * info.margin_pct) / 100))} ({info.margin_pct}%) · 수수료 0.05% ·
        {pay ? " 받는 종목이 내는 종목보다 더 오르면 그 차이만큼 이익이에요." : ` 받는 종목 수익률에서 연 ${info.fixed_rate_pct}% 이자를 뺀 만큼이 손익이에요.`}
        {" "}손실이 증거금의 80%에 닿으면 강제청산돼요.
      </div>
      <button className="btn-primary w-full py-3" disabled={busy || n < 100_000 || !receive} onClick={open}>스왑 계약</button>
    </div>
  );
}

export default function Derivatives() {
  const { user, ready } = useAuth();
  const assets = useApi<Asset[]>("/api/assets", 30_000);
  const sw = useApi<Swaps>(user ? "/api/swaps" : null, 5_000);
  const fut = useApi<{ items: FuturesItem[] }>(user ? "/api/futures" : null, 5_000);
  const opt = useApi<OptionItem[]>(user ? "/api/options" : null, 10_000);
  const [tab, setTab] = useState<"swap" | "futures" | "options">("swap");
  if (!ready) return <Empty>…</Empty>;
  if (!user) return <LoginPrompt />;
  const tradable = (assets.data ?? []).filter((a) => a.trading_status === "active");
  return (
    <div className="space-y-4">
      <div className="px-1">
        <h1 className="text-xl font-bold">파생상품</h1>
        <p className="mt-1 text-sm text-muted">스왑을 맺고, 선물·옵션 포지션을 한곳에서 봐요. 선물과 옵션은 각 종목 화면의 주문창에서 시작해요.</p>
      </div>
      <div className="flex gap-1" role="tablist">
        {([["swap", "스왑"], ["futures", "선물"], ["options", "옵션"]] as const).map(([k, l]) => (
          <button key={k} role="tab" aria-selected={tab === k} onClick={() => setTab(k)}
            className={`rounded-full px-4 py-1.5 text-sm font-semibold ${tab === k ? "bg-text text-bg" : "bg-panel2 text-muted"}`}>{l}</button>
        ))}
      </div>
      {tab === "swap" && (
        <>
          <Card title="새 스왑">{sw.data && tradable.length > 0 ? <SwapForm assets={tradable} info={sw.data} onDone={sw.reload} /> : <Empty>불러오는 중…</Empty>}</Card>
          <Card title="내 스왑">
            {!sw.data?.items.length ? <Empty>스왑이 없어요</Empty> : (
              <ul className="space-y-2">
                {sw.data.items.map((s) => (
                  <li key={s.id} className="rounded-2xl bg-panel2 p-3 text-sm">
                    <div className="flex justify-between gap-2">
                      <span className="min-w-0 truncate font-bold"><Link href={`/assets/${s.receive.asset_id}`}>{s.receive.title}</Link> ↔ {s.pay.title ?? `고정 ${s.pay.fixed_rate_pct}%`}</span>
                      <span className={`shrink-0 font-bold tabular-nums ${tone(s.pnl)}`}>{s.pnl > 0 ? "+" : ""}{credits(s.pnl)} ({s.roe}%)</span>
                    </div>
                    <div className="mt-1 flex items-center justify-between text-xs text-muted">
                      <span>명목 {credits(s.notional)} · 증거금 {credits(s.margin)}</span>
                      {s.status === "open" ? (
                        <button className="rounded-full bg-panel px-3 py-1 font-semibold text-text" onClick={async () => {
                          try { const r = await api<{ pnl: number }>(`/api/swaps/${s.id}/close`, { method: "POST" }); toast(`스왑 정산 · ${credits(r.pnl)}`, r.pnl >= 0 ? "up" : "down"); sw.reload(); }
                          catch (err) { toast(err instanceof ApiError ? err.message : "실패했어요", "warn"); }
                        }}>정산</button>
                      ) : <span>{s.status === "liquidated" ? "강제청산" : "정산됨"}</span>}
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </Card>
        </>
      )}
      {tab === "futures" && <Card title="선물 포지션">{fut.data ? <FuturesList items={fut.data.items} onClose={fut.reload} showTitle /> : <Empty>불러오는 중…</Empty>}</Card>}
      {tab === "options" && <Card title="옵션">{opt.data ? <OptionList items={opt.data} onChange={opt.reload} showTitle /> : <Empty>불러오는 중…</Empty>}</Card>}
    </div>
  );
}
