"use client";

import Link from "next/link";
import { useState } from "react";
import { useAuth } from "@/components/AuthProvider";
import { Card, Empty, ErrorBox } from "@/components/ui";
import { api, ApiError } from "@/lib/api";
import { buzz, toast } from "@/lib/feedback";
import { credits } from "@/lib/format";
import { useApi } from "@/lib/hooks";
import { Sparkline } from "@/components/Sparkline";

const KIND_LABEL: Record<string, string> = { index: "지수 ETF", theme: "테마 ETF", etn: "ETN", covered_call: "커버드콜", commodity: "원자재" };
const GROUPS: [string, string, string[]][] = [
  ["etf", "ETF", ["index", "theme"]], ["etn", "ETN", ["etn"]], ["cc", "커버드콜", ["covered_call"]], ["cmd", "원자재", ["commodity"]],
];

type Product = {
  id: number; code: string; name: string; kind: string; description: string; nav: number; change_pct: number;
  since_launch_pct: number; created_at: string; fee_bps: number;
  components: { asset_id: number; title: string; weight: number }[];
  info: { leverage?: number; underlying?: string; cap_pct?: number; yield_pct?: number; unit?: string; vol_pct?: number } | null;
  spark: number[];
  mine: { units: number; value: number; cost: number; pnl: number } | null;
};

const tone = (v: number) => (v > 0 ? "text-up" : v < 0 ? "text-down" : "text-muted");
const sign = (v: number) => (v > 0 ? "+" : "");

function ProductCard({ p, onDone }: { p: Product; onDone: () => void }) {
  const { user } = useAuth();
  const [open, setOpen] = useState(false);
  const [units, setUnits] = useState("1");
  const [busy, setBusy] = useState(false);
  const n = Number.parseInt(units, 10) || 0;
  async function trade(side: "buy" | "sell") {
    setBusy(true);
    try {
      const r = await api<{ nav: number; fee: number }>(`/api/products/${p.id}/trade`, { method: "POST", body: { side, units: n } });
      toast(`${p.name} ${n}좌 ${side === "buy" ? "매수" : "매도"} · 기준가 ₩${credits(r.nav)}`, side === "buy" ? "up" : "down");
      buzz(20); onDone();
    } catch (err) { toast(err instanceof ApiError ? err.message : "실패했어요", "warn"); }
    finally { setBusy(false); }
  }
  return (
    <section className="rounded-3xl bg-panel p-5">
      <button className="w-full text-left" onClick={() => setOpen(!open)} aria-expanded={open}>
        <div className="flex items-start justify-between gap-3">
          <div className="min-w-0">
            <div className="text-xs font-semibold text-muted">{KIND_LABEL[p.kind] ?? p.kind} · {p.code}</div>
            <div className="mt-0.5 truncate text-lg font-bold">{p.name}</div>
          </div>
          <div className="shrink-0 text-right">
            <div className="text-lg font-bold tabular-nums">₩{credits(p.nav)}</div>
            <div className={`text-sm tabular-nums ${tone(p.change_pct)}`}>{sign(p.change_pct)}{p.change_pct.toFixed(2)}%</div>
          </div>
        </div>
        {p.spark.length > 1 && <Sparkline points={p.spark} width={320} height={40} className="mt-3 w-full" />}
        {p.info && (
          <div className="mt-2 text-xs text-muted">
            {p.kind === "etn" && <>기초지수 {p.info.underlying} · 하루 수익률 x{p.info.leverage}</>}
            {p.kind === "covered_call" && <>연 분배율 약 {p.info.yield_pct}% (매일 지급) · 상승은 주 {p.info.cap_pct}%까지</>}
            {p.kind === "commodity" && <>{p.info.unit} 기준 · 하루 변동성 약 {p.info.vol_pct}%</>}
          </div>
        )}
        {p.components.length > 0 && <div className="mt-3 flex h-2 overflow-hidden rounded-full bg-panel2">
          {p.components.map((c, i) => (
            <div key={c.asset_id} style={{ width: `${c.weight}%` }} className={["bg-blue-500", "bg-violet-500", "bg-teal-500", "bg-amber-500", "bg-pink-500", "bg-sky-500", "bg-lime-500", "bg-orange-500"][i % 8]} />
          ))}
        </div>}
        <div className="mt-2 text-xs text-muted">출시 후 <span className={tone(p.since_launch_pct)}>{sign(p.since_launch_pct)}{p.since_launch_pct.toFixed(2)}%</span>{p.components.length > 0 && ` · 구성 ${p.components.length}종목`}</div>
        {p.mine && (
          <div className="mt-3 flex justify-between rounded-2xl bg-panel2 px-4 py-2.5 text-sm">
            <span>보유 {credits(p.mine.units)}좌 · ₩{credits(p.mine.value)}</span>
            <span className={tone(p.mine.pnl)}>{sign(p.mine.pnl)}{credits(p.mine.pnl)}</span>
          </div>
        )}
      </button>
      {open && (
        <div className="mt-4 space-y-3 border-t border-line pt-4">
          <p className="text-sm text-muted">{p.description}. 기준가는 담긴 종목들의 현재 가격으로 실시간 계산돼요. 수수료 {p.fee_bps / 100}%.</p>
          <ul className="space-y-1.5 text-sm">
            {p.components.map((c) => (
              <li key={c.asset_id} className="flex justify-between">
                <Link href={`/assets/${c.asset_id}`} className="truncate underline-offset-2 hover:underline">{c.title}</Link>
                <span className="shrink-0 tabular-nums text-muted">{c.weight}%</span>
              </li>
            ))}
          </ul>
          {user ? (
            <div className="space-y-2">
              <div className="flex items-center gap-2">
                <input className="input w-28" inputMode="numeric" value={units} onChange={(e) => setUnits(e.target.value.replace(/\D/g, ""))} aria-label="수량(좌)" />
                <span className="text-sm text-muted">좌 · 약 ₩{credits(n * p.nav)}</span>
              </div>
              <div className="grid grid-cols-2 gap-2">
                <button className="rounded-2xl bg-down py-3 font-bold text-white disabled:opacity-40" disabled={busy || n < 1 || !p.mine || p.mine.units < n} onClick={() => trade("sell")}>매도</button>
                <button className="rounded-2xl bg-up py-3 font-bold text-white disabled:opacity-40" disabled={busy || n < 1} onClick={() => trade("buy")}>매수</button>
              </div>
            </div>
          ) : <Link href="/login" className="btn-primary block py-3 text-center">로그인 후 거래</Link>}
        </div>
      )}
    </section>
  );
}

export default function Products() {
  const list = useApi<Product[]>("/api/products", 10_000);
  const [group, setGroup] = useState("etf");
  const shown = (list.data ?? []).filter((p) => GROUPS.find(([k]) => k === group)![2].includes(p.kind));
  return (
    <div className="space-y-4">
      <div className="px-1">
        <h1 className="text-xl font-bold">금융상품</h1>
        <p className="mt-1 text-sm text-muted">ETF·ETN·커버드콜·원자재를 좌 단위로 사고팔아요. 시장이 커지면 조건을 채운 상품이 자동으로 출시돼요.</p>
      </div>
      <div className="-mx-4 flex gap-1 overflow-x-auto px-4" role="tablist">
        {GROUPS.map(([k, l]) => (
          <button key={k} role="tab" aria-selected={group === k} onClick={() => setGroup(k)}
            className={`shrink-0 rounded-full px-4 py-1.5 text-sm font-semibold ${group === k ? "bg-text text-bg" : "bg-panel2 text-muted"}`}>{l}</button>
        ))}
      </div>
      <ErrorBox error={list.error} />
      {!list.data ? <Empty>불러오는 중…</Empty> : shown.length === 0 ? (
        <Card><Empty>아직 출시된 상품이 없어요 (아래 출시 조건을 참고하세요)</Empty></Card>
      ) : shown.map((p) => <ProductCard key={p.id} p={p} onDone={list.reload} />)}
      <Card title="출시 조건">
        <ul className="space-y-1.5 text-sm text-muted">
          <li><b className="text-text">YTX 대형주 TOP5</b> — 거래 가능한 종목 5개 이상 (시가총액 비중)</li>
          <li><b className="text-text">YTX 인기 TOP5</b> — 인기도가 매겨진 종목 5개 이상 (같은 비중)</li>
          <li><b className="text-text">YTX 신규상장</b> — 최근 2주 안에 상장한 종목 3개 이상</li>
          <li><b className="text-text">분야 테마</b> — 같은 분야 채널 종목 3개 이상</li>
          <li><b className="text-text">TOP5 2X / 인버스 ETN, TOP5 커버드콜</b> — 대형주 TOP5 출시 후</li>
          <li><b className="text-text">원자재</b> — 금·은·원유·구리·천연가스·커피는 항상 거래 가능</li>
        </ul>
      </Card>
    </div>
  );
}
