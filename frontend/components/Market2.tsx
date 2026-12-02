"use client";

import Link from "next/link";
import { useState } from "react";
import { useAuth } from "@/components/AuthProvider";
import { Card, Empty } from "@/components/ui";
import { api, ApiError, type Asset } from "@/lib/api";
import { buzz, toast } from "@/lib/feedback";
import { credits, dateTime } from "@/lib/format";
import { useApi } from "@/lib/hooks";

const errText = (e: unknown) => (e instanceof ApiError ? e.message : "잠시 후 다시 시도해 주세요");

type Ownership = {
  shares_outstanding: number; players_pct: number; market_maker_pct: number; bots_pct: number; my_quantity: number; my_pct: number;
  top: { name: string; quantity: number; pct: number; me: boolean }[]; lister: string; comeback_until: string | null;
  lending: Lending;
};
type Lending = { on_loan: number; on_loan_pct: number; lendable: number; cap: number; fee_bps_day: number; collateral_pct: number; maintenance_pct: number };

/** 지분율 · 대차잔고 · 상장자 · 복귀 프리미엄 */
export function OwnershipCard({ assetId }: { assetId: number }) {
  const o = useApi<Ownership>(`/api/assets/${assetId}/ownership`, 20_000);
  if (!o.data) return null;
  const d = o.data;
  return (
    <Card title="지분율" right={<span className="text-xs text-muted">상장자 {d.lister}</span>}>
      {d.comeback_until && (
        <p className="mb-3 rounded-xl bg-up/10 px-3 py-2 text-sm font-semibold text-up">🎬 복귀 프리미엄 적용 중 · {dateTime(d.comeback_until)}까지</p>
      )}
      <div className="mb-3 flex h-3 overflow-hidden rounded-full bg-panel2" title="투자자 / 시장조성 / 봇">
        <div className="bg-accent" style={{ width: `${d.players_pct}%` }} />
        <div className="bg-slate-500" style={{ width: `${d.bots_pct}%` }} />
      </div>
      <div className="grid grid-cols-3 gap-2 text-center text-xs">
        <div className="rounded-xl bg-panel2 p-2"><div className="text-muted">투자자</div><b>{d.players_pct.toFixed(2)}%</b></div>
        <div className="rounded-xl bg-panel2 p-2"><div className="text-muted">기관·봇</div><b>{d.bots_pct.toFixed(2)}%</b></div>
        <div className="rounded-xl bg-panel2 p-2"><div className="text-muted">시장조성</div><b>{d.market_maker_pct.toFixed(2)}%</b></div>
      </div>
      {d.my_quantity > 0 && (
        <p className="mt-3 rounded-xl bg-panel2 px-3 py-2 text-sm">내 지분 <b>{credits(d.my_quantity)}주</b> · <b>{d.my_pct.toFixed(4)}%</b> (발행 {credits(d.shares_outstanding)}주)</p>
      )}
      {d.top.length > 0 && (
        <ol className="mt-3 divide-y divide-line text-sm">
          {d.top.map((t, i) => (
            <li key={`${t.name}-${i}`} className="flex items-center gap-2 py-1.5">
              <span className="w-5 text-center text-muted">{i + 1}</span>
              <Link href={`/u/${encodeURIComponent(t.name)}`} className={`min-w-0 flex-1 truncate ${t.me ? "font-bold text-accent" : ""}`}>{t.name}</Link>
              <span className="text-xs text-muted">{credits(t.quantity)}주</span>
              <b className="w-16 text-right tabular-nums">{t.pct.toFixed(3)}%</b>
            </li>
          ))}
        </ol>
      )}
      <p className="mt-3 text-xs text-muted">대차잔고 {credits(d.lending.on_loan)}주 ({d.lending.on_loan_pct.toFixed(3)}%) · 대차 가능 {credits(d.lending.lendable)}주</p>
    </Card>
  );
}

type Loan = { id: number; asset_id: number; symbol: string; quantity: number; open_price: number; price: number; collateral: number;
  ratio_pct: number; status: string; opened_at: string; liquidation_price: number; pnl_vs_open: number };

export function LoanList({ items, onChange, showSymbol = false }: { items: Loan[]; onChange: () => void; showSymbol?: boolean }) {
  const [busy, setBusy] = useState<number | null>(null);
  async function repay(id: number) {
    setBusy(id);
    try { await api(`/api/lending/${id}/repay`, { method: "POST" }); toast("대차를 상환했어요", "up"); buzz(20); onChange(); }
    catch (e) { toast(errText(e), "warn"); }
    finally { setBusy(null); }
  }
  if (!items.length) return <Empty>대차 내역이 없어요</Empty>;
  return (
    <ul className="space-y-2">
      {items.map((l) => (
        <li key={l.id} className="rounded-2xl bg-panel2 p-3 text-sm">
          <div className="flex items-center justify-between gap-2">
            <b>{showSymbol ? <Link href={`/assets/${l.asset_id}`}>{l.symbol}</Link> : null} {credits(l.quantity)}주 차입</b>
            <span className="text-xs text-muted">{l.status === "open" ? "진행 중" : l.status === "repaid" ? "상환" : l.status === "liquidated" ? "강제상환" : "정산"}</span>
          </div>
          <div className="mt-1 grid grid-cols-2 gap-x-3 text-xs text-muted">
            <span>차입가 {credits(l.open_price)}</span><span>현재가 {credits(l.price)}</span>
            <span>담보 {credits(l.collateral)}</span>
            {l.status === "open" && <span className={l.ratio_pct < 130 ? "text-down" : ""}>담보비율 {l.ratio_pct}%</span>}
            {l.status === "open" && <span className="col-span-2">강제상환가 {credits(l.liquidation_price)} 이상</span>}
          </div>
          {l.status === "open" && (
            <button className="btn-ghost mt-2 w-full py-2 text-sm" disabled={busy === l.id} onClick={() => repay(l.id)}>상환 (주식을 돌려줘요)</button>
          )}
        </li>
      ))}
    </ul>
  );
}

/** 대차 · 공매도 */
export function LendingPanel({ asset, loggedIn }: { asset: Asset; loggedIn: boolean }) {
  const bal = useApi<Lending>(`/api/assets/${asset.id}/lending`, 10_000);
  const mine = useApi<Loan[]>(loggedIn ? "/api/lending" : null, 10_000);
  const [qty, setQty] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const q = Number(qty.replace(/\D/g, "")) || 0;
  async function go(kind: "borrow" | "short") {
    setBusy(kind);
    try {
      await api(`/api/lending/${kind}`, { method: "POST", body: { asset_id: asset.id, quantity: q } });
      toast(kind === "short" ? `${credits(q)}주를 공매도했어요` : `${credits(q)}주를 빌렸어요`, "up"); buzz(20);
      setQty(""); mine.reload(); bal.reload();
    } catch (e) { toast(errText(e), "warn"); }
    finally { setBusy(null); }
  }
  const b = bal.data;
  const collateral = Math.ceil(q * asset.current_price * ((b?.collateral_pct ?? 150) / 100));
  const list = (mine.data ?? []).filter((l) => l.asset_id === asset.id);
  return (
    <div className="space-y-3 text-sm">
      {b && (
        <div className="grid grid-cols-2 gap-2 text-xs">
          <div className="rounded-xl bg-panel2 p-2"><div className="text-muted">대차잔고</div><b>{credits(b.on_loan)}주 ({b.on_loan_pct.toFixed(3)}%)</b></div>
          <div className="rounded-xl bg-panel2 p-2"><div className="text-muted">대차 가능</div><b>{credits(b.lendable)}주</b></div>
        </div>
      )}
      {loggedIn ? (
        <>
          <input className="input w-full" inputMode="numeric" placeholder="수량 (주)" value={qty} onChange={(e) => setQty(e.target.value.replace(/\D/g, ""))} />
          <p className="text-xs text-muted">
            담보 {b?.collateral_pct ?? 150}% ({q ? `${credits(collateral)} 크레딧` : "-"}) · 일 수수료 {((b?.fee_bps_day ?? 5) / 100).toFixed(2)}% ·
            담보가 {b?.maintenance_pct ?? 120}% 밑으로 떨어지면 강제상환돼요. 공매도는 빌린 주식을 바로 팔아요 — 주가가 내리면 이익, 오르면 손실이에요.
          </p>
          <div className="grid grid-cols-2 gap-2">
            <button className="btn-ghost py-2" disabled={!q || busy !== null} onClick={() => go("borrow")}>대차(차입)</button>
            <button className="btn-primary py-2" disabled={!q || busy !== null} onClick={() => go("short")}>공매도</button>
          </div>
          <LoanList items={list} onChange={() => { mine.reload(); bal.reload(); }} />
        </>
      ) : <p className="text-muted">로그인 후 이용하세요.</p>}
    </div>
  );
}

type Auction = { id: number; asset_id: number; symbol: string; title: string; seller: string; min_bid: number; highest_bid: number | null;
  highest_bidder: string | null; bids: number; ends_at: string; status: string; owner: string; next_min: number };

/** 채널 인수 경매 */
export function TakeoverCard({ asset }: { asset: Asset }) {
  const { user } = useAuth();
  const list = useApi<Auction[]>(`/api/takeovers?asset_id=${asset.id}`, 8_000);
  const [amount, setAmount] = useState("");
  const [minBid, setMinBid] = useState("");
  const [busy, setBusy] = useState(false);
  const open = (list.data ?? []).find((x) => x.status === "open");
  const done = (list.data ?? []).filter((x) => x.status !== "open").slice(0, 2);
  async function call(path: string, body: unknown, ok: string, method = "POST") {
    setBusy(true);
    try { await api(path, { method, body }); toast(ok, "up"); buzz(20); list.reload(); setAmount(""); }
    catch (e) { toast(errText(e), "warn"); }
    finally { setBusy(false); }
  }
  return (
    <Card title="채널 인수 경매" right={<span className="text-xs text-muted">상장자 이름이 넘어가요</span>}>
      {open ? (
        <div className="space-y-2 text-sm">
          <div className="flex justify-between"><span className="text-muted">현재 상장자</span><b>{open.owner}</b></div>
          <div className="flex justify-between"><span className="text-muted">최고 입찰</span><b>{open.highest_bid ? `${credits(open.highest_bid)} (${open.highest_bidder})` : `없음 · 최저 ${credits(open.min_bid)}`}</b></div>
          <div className="flex justify-between"><span className="text-muted">종료</span><b>{dateTime(open.ends_at)}</b></div>
          {user ? (
            <div className="flex gap-2">
              <input className="input flex-1 py-2" inputMode="numeric" placeholder={`${credits(open.next_min)} 이상`} value={amount}
                onChange={(e) => setAmount(e.target.value.replace(/\D/g, ""))} />
              <button className="btn-primary px-4" disabled={busy || !amount}
                onClick={() => call(`/api/takeovers/${open.id}/bid`, { amount: Number(amount) }, "입찰했어요")}>입찰</button>
            </div>
          ) : <p className="text-muted">로그인 후 입찰할 수 있어요.</p>}
          <p className="text-xs text-muted">입찰금은 바로 빠져나가고, 더 높은 입찰이 들어오면 돌려받아요. 마감 2분 안에 입찰하면 2분 연장돼요. 낙찰되면 판매자는 수수료 5%를 뺀 금액을 받아요.</p>
        </div>
      ) : (
        <div className="space-y-2 text-sm">
          <p className="text-muted">진행 중인 인수 경매가 없어요. 이 종목의 상장자라면 경매를 열어 이름을 넘길 수 있어요.</p>
          {user && (
            <div className="flex gap-2">
              <input className="input flex-1 py-2" inputMode="numeric" placeholder="최저 입찰가 (크레딧)" value={minBid}
                onChange={(e) => setMinBid(e.target.value.replace(/\D/g, ""))} />
              <button className="btn-ghost px-4" disabled={busy || !minBid}
                onClick={() => call("/api/takeovers", { asset_id: asset.id, min_bid: Number(minBid), hours: 24 }, "인수 경매를 열었어요 (24시간)")}>경매 열기</button>
            </div>
          )}
        </div>
      )}
      {done.length > 0 && (
        <ul className="mt-3 divide-y divide-line text-xs text-muted">
          {done.map((x) => <li key={x.id} className="py-1.5">{x.status === "closed" ? `${x.highest_bidder}님이 ${credits(x.highest_bid ?? 0)}에 인수` : "유찰·취소"} · {dateTime(x.ends_at)}</li>)}
        </ul>
      )}
    </Card>
  );
}
