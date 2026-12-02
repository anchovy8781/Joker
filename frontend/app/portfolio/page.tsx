"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { useAuth } from "@/components/AuthProvider";
import { NicknameForm, ProfileEditor } from "@/components/Fun";
import { FuturesList, type FuturesItem } from "@/components/FuturesPanel";
import { LoanList } from "@/components/Market2";
import { Card, DemoBadge, Empty, ErrorBox, LoginPrompt, PnL } from "@/components/ui";
import { api, ApiError, type Account, type LedgerEntry, type MyTrade, type Order, type Position } from "@/lib/api";
import { credits, dateTime, orderStatusLabel, reasonLabel, signed } from "@/lib/format";
import { useApi } from "@/lib/hooks";

const LEDGER_LABEL: Record<string, string> = {
  signup_grant: "가입 지급금", trade_buy: "매수 대금", trade_sell: "매도 대금", trade_fee: "거래 수수료",
  admin_adjustment: "운영 조정", correction: "정정", mission_reward: "미션 보상", donation_sent: "기부 보냄",
  donation_received: "기부 받음",
};

type RiskInfo = { risk_level: string; status: string; events: { id: number; event_type: string; severity: string; reason: string; created_at: string; resolution: string | null }[]; appeals: { id: number; status: string; message: string; resolution: string | null }[] };

export default function Portfolio() {
  const { user, ready } = useAuth();
  const [tab, setTab] = useState<"positions" | "futures" | "loans" | "orders" | "trades" | "ledger" | "account">("positions");
  const fut = useApi<{ items: FuturesItem[] }>(tab === "futures" ? "/api/futures" : null, 5_000);
  const loans = useApi<React.ComponentProps<typeof LoanList>["items"]>(tab === "loans" ? "/api/lending" : null, 5_000);
  useEffect(() => { if (new URLSearchParams(window.location.search).get("tab") === "account") setTab("account"); }, []);
  const account = useApi<Account>(user ? "/api/account" : null, 15_000);
  const positions = useApi<Position[]>(user ? "/api/account/positions" : null, 15_000);
  const orders = useApi<Order[]>(user ? "/api/orders?limit=100" : null, 15_000);
  const trades = useApi<MyTrade[]>(user ? "/api/trades?limit=100" : null);
  const ledger = useApi<LedgerEntry[]>(user ? "/api/account/ledger?limit=200" : null);
  const risk = useApi<RiskInfo>(user ? "/api/account/risk" : null);
  const [msg, setMsg] = useState<string | null>(null);

  if (!ready) return <Empty>…</Empty>;
  if (!user) return <LoginPrompt />;
  const a = account.data;

  async function cancel(id: number) {
    try {
      await api(`/api/orders/${id}/cancel`, { method: "POST" });
      orders.reload(); account.reload(); positions.reload();
    } catch (e) {
      setMsg(e instanceof ApiError ? e.message : "취소 실패");
    }
  }

  return (
    <div className="space-y-4">
      {a && (() => {
        const stocks = a.total_equity - a.cash_balance;
        const unreal = Number(a.unrealized_pnl);
        const cost = stocks - unreal;
        return (
          <section className="rounded-3xl bg-panel p-5">
            <div className="text-sm text-muted">총자산</div>
            <div className="mt-1 text-3xl font-extrabold tabular-nums">{credits(a.total_equity)}원</div>
            <div className="mt-1 text-sm">
              평가손익 <PnL value={unreal} />
              {cost > 0 && <span className={unreal > 0 ? "text-up" : unreal < 0 ? "text-down" : "text-muted"}> ({unreal > 0 ? "+" : ""}{(unreal / cost * 100).toFixed(2)}%)</span>}
            </div>
            <dl className="mt-4 space-y-2 rounded-2xl bg-panel2 p-4 text-sm">
              <div className="flex justify-between"><dt className="text-muted">주식</dt><dd className="font-semibold tabular-nums">{credits(stocks)}원</dd></div>
              <div className="flex justify-between"><dt className="text-muted">현금</dt><dd className="font-semibold tabular-nums">{credits(a.cash_balance)}원</dd></div>
              <div className="flex justify-between"><dt className="text-muted">주문 가능</dt><dd className="tabular-nums">{credits(a.available_cash)}원{a.reserved_cash > 0 && <span className="text-muted"> · 예약 {credits(a.reserved_cash)}</span>}</dd></div>
              <div className="flex justify-between"><dt className="text-muted">실현 손익 (누적)</dt><dd><PnL value={a.realized_pnl} /></dd></div>
            </dl>
          </section>
        );
      })()}
      <ErrorBox error={account.error ?? msg} />
      <div className="-mx-4 flex gap-1 overflow-x-auto px-4 pb-1" role="tablist">
        {([["positions", "보유 종목"], ["futures", "선물"], ["loans", "대차"], ["orders", "주문"], ["trades", "체결 내역"], ["ledger", "원장"], ["account", "계정"]] as const).map(([k, l]) => (
          <button key={k} role="tab" aria-selected={tab === k} onClick={() => setTab(k)}
            className={`shrink-0 rounded-full px-3.5 py-1.5 text-sm font-semibold ${tab === k ? "bg-text text-bg" : "bg-panel2 text-muted"}`}>{l}</button>
        ))}
      </div>

      {tab === "positions" && (
        <Card title="보유 종목">
          {!positions.data?.length ? <Empty>보유 종목이 없습니다. <Link href="/assets" className="underline">종목 보기</Link></Empty> : (<>
            <ul className="divide-y divide-line lg:hidden">
              {positions.data.map((p) => {
                const u = Number(p.unrealized_pnl);
                const base = p.market_value - u;
                return (
                  <li key={p.asset_id}>
                    <Link href={`/assets/${p.asset_id}`} className="flex items-center gap-3 py-3">
                      <div className="min-w-0 flex-1">
                        <div className="truncate font-semibold">{p.title.replace(/^\[DEMO\]\s*/, "")}</div>
                        <div className="text-xs text-muted">{credits(p.quantity)}주 · 평균 {credits(p.average_cost)}{p.reserved_quantity > 0 && ` · 예약 ${p.reserved_quantity}`}</div>
                      </div>
                      <div className="shrink-0 text-right">
                        <div className="font-bold tabular-nums">{credits(p.market_value)}원</div>
                        <div className={`text-xs tabular-nums ${u > 0 ? "text-up" : u < 0 ? "text-down" : "text-muted"}`}>
                          {u > 0 ? "+" : ""}{credits(u)} ({base > 0 ? `${u > 0 ? "+" : ""}${(u / base * 100).toFixed(2)}%` : "—"})
                        </div>
                      </div>
                    </Link>
                  </li>
                );
              })}
            </ul>
            <div className="hidden overflow-x-auto lg:block"><table className="table">
              <thead><tr><th>종목</th><th className="num">수량</th><th className="num">평균 매입가</th><th className="num">현재가</th><th className="num">평가액</th><th className="num">미실현</th><th className="num">실현</th></tr></thead>
              <tbody>{positions.data.map((p) => (
                <tr key={p.asset_id}>
                  <td><Link href={`/assets/${p.asset_id}`} className="flex items-center gap-2 font-mono">{p.symbol} <DemoBadge isDemo={p.is_demo} /></Link></td>
                  <td className="num">{credits(p.quantity)}{p.reserved_quantity > 0 && <span className="text-xs text-muted"> (예약 {p.reserved_quantity})</span>}</td>
                  <td className="num">{credits(p.average_cost)}</td>
                  <td className="num">{credits(p.current_price)}</td>
                  <td className="num">{credits(p.market_value)}</td>
                  <td className="num"><PnL value={p.unrealized_pnl} /></td>
                  <td className="num"><PnL value={p.realized_pnl} /></td>
                </tr>))}
              </tbody>
            </table></div>
          </>)}
        </Card>
      )}

      {tab === "futures" && (
        <Card title="선물 포지션">
          {!fut.data ? <Empty>불러오는 중…</Empty> : <FuturesList items={fut.data.items} onClose={fut.reload} showTitle />}
        </Card>
      )}

      {tab === "loans" && (
        <Card title="대차 · 공매도">
          {!loans.data ? <Empty>불러오는 중…</Empty> : <LoanList items={loans.data} onChange={loans.reload} showSymbol />}
        </Card>
      )}

      {tab === "orders" && (
        <Card title="주문 내역">
          {!orders.data?.length ? <Empty>주문이 없습니다</Empty> : (
            <div className="-mx-4 overflow-x-auto px-4"><table className="table">
              <thead><tr><th>#</th><th>시각</th><th>구분</th><th>유형</th><th className="num">가격</th><th className="num">체결/수량</th><th>상태</th><th /></tr></thead>
              <tbody>{orders.data.map((o) => (
                <tr key={o.id}>
                  <td className="text-muted">{o.id}</td>
                  <td className="text-muted">{dateTime(o.created_at)}</td>
                  <td className={o.side === "buy" ? "text-up" : "text-down"}>{o.side === "buy" ? "▲ 매수" : "▼ 매도"}</td>
                  <td>{o.order_type === "limit" ? "지정가" : "시장가"}</td>
                  <td className="num">{o.limit_price ? credits(o.limit_price) : "—"}</td>
                  <td className="num">{o.filled_quantity}/{o.quantity}</td>
                  <td title={reasonLabel(o.status_reason)}>{orderStatusLabel(o.status)}</td>
                  <td>{(o.status === "open" || o.status === "partially_filled" || o.status === "scheduled") && <button className="btn-ghost px-2 py-0.5 text-xs" onClick={() => cancel(o.id)}>취소</button>}</td>
                </tr>))}
              </tbody>
            </table></div>
          )}
        </Card>
      )}

      {tab === "trades" && (
        <Card title="체결 내역">
          {!trades.data?.length ? <Empty>체결 내역이 없습니다</Empty> : (
            <div className="-mx-4 overflow-x-auto px-4"><table className="table">
              <thead><tr><th>시각</th><th>종목</th><th>구분</th><th className="num">가격</th><th className="num">수량</th><th className="num">수수료</th><th className="num">실현 손익</th></tr></thead>
              <tbody>{trades.data.map((t) => (
                <tr key={t.id}>
                  <td className="text-muted">{dateTime(t.executed_at)}</td>
                  <td className="font-mono">{t.symbol}</td>
                  <td className={t.side === "buy" ? "text-up" : "text-down"}>{t.side === "buy" ? "▲ 매수" : "▼ 매도"}</td>
                  <td className="num">{credits(t.execution_price)}</td>
                  <td className="num">{credits(t.quantity)}</td>
                  <td className="num">{t.fee_waived ? <span title="할증 종목 손실 매도 수수료 면제">면제</span> : credits(t.fee)}</td>
                  <td className="num">{t.realized_pnl !== null ? <PnL value={t.realized_pnl} /> : "—"}</td>
                </tr>))}
              </tbody>
            </table></div>
          )}
        </Card>
      )}

      {tab === "ledger" && (
        <Card title="크레딧 원장 (변경 불가 기록)">
          {!ledger.data?.length ? <Empty>기록 없음</Empty> : (
            <div className="-mx-4 overflow-x-auto px-4"><table className="table">
              <thead><tr><th>시각</th><th>유형</th><th className="num">금액</th><th className="num">잔액</th><th>참조</th></tr></thead>
              <tbody>{ledger.data.map((e) => (
                <tr key={e.id}>
                  <td className="text-muted">{dateTime(e.created_at)}</td>
                  <td>{LEDGER_LABEL[e.entry_type] ?? e.entry_type}</td>
                  <td className={`num ${e.amount > 0 ? "text-up" : "text-down"}`}>{signed(e.amount)}</td>
                  <td className="num">{credits(e.balance_after)}</td>
                  <td className="text-xs text-muted">{e.reference_type} {e.reference_id}{e.memo && ` · ${e.memo}`}</td>
                </tr>))}
              </tbody>
            </table></div>
          )}
        </Card>
      )}

      {tab === "account" && <Card title="닉네임"><NicknameForm /></Card>}
      {tab === "account" && <Card title="프로필 꾸미기"><ProfileEditor /></Card>}
      {tab === "account" && <AccountTab risk={risk.data} reload={risk.reload} />}
    </div>
  );
}

function AccountTab({ risk, reload }: { risk: RiskInfo | null; reload: () => void }) {
  const [text, setText] = useState("");
  const [reportTarget, setReportTarget] = useState("");
  const [reportText, setReportText] = useState("");
  const [msg, setMsg] = useState<string | null>(null);
  const send = async (path: string, body: unknown, done: () => void) => {
    try { await api(path, { method: "POST", body }); setMsg("접수되었습니다."); done(); reload(); }
    catch (e) { setMsg(e instanceof ApiError ? e.message : "실패"); }
  };
  return (
    <div className="grid gap-4 md:grid-cols-2">
      <Card title="계정 상태 및 탐지 기록">
        {!risk ? <Empty>…</Empty> : (
          <>
            <p className="text-sm">상태: <b>{risk.status}</b> · 위험 수준: <b>{risk.risk_level}</b></p>
            <p className="mt-1 text-xs text-muted">자동 탐지 결과만으로 영구 정지하지 않습니다. 사유가 부당하면 이의를 제기할 수 있습니다.</p>
            <ul className="mt-3 space-y-2 text-xs">
              {risk.events.length === 0 && <li className="text-muted">탐지 기록이 없습니다.</li>}
              {risk.events.map((e) => (
                <li key={e.id} className="rounded bg-panel2 p-2">
                  <b>[{e.severity}]</b> {e.reason} <span className="text-muted">· {dateTime(e.created_at)}</span>
                  {e.resolution && <div className="text-muted">처리: {e.resolution}</div>}
                </li>
              ))}
            </ul>
          </>
        )}
      </Card>
      <div className="space-y-4">
        <Card title="이의 제기">
          <textarea className="input h-24" value={text} onChange={(e) => setText(e.target.value)} placeholder="상황을 설명해 주세요 (10자 이상)" />
          <button className="btn-primary mt-2" disabled={text.length < 10} onClick={() => send("/api/appeals", { message: text }, () => setText(""))}>제출</button>
          {risk?.appeals.map((a) => <div key={a.id} className="mt-2 text-xs text-muted">#{a.id} {a.status}{a.resolution && ` · ${a.resolution}`}</div>)}
        </Card>
        <Card title="신고하기">
          <input className="input" placeholder="대상 (종목 심볼 또는 사용자명)" value={reportTarget} onChange={(e) => setReportTarget(e.target.value)} />
          <textarea className="input mt-2 h-20" value={reportText} onChange={(e) => setReportText(e.target.value)} placeholder="신고 사유 (5자 이상)" />
          <button className="btn-ghost mt-2" disabled={reportText.length < 5}
            onClick={() => send("/api/reports", { target_type: "other", target_id: reportTarget || null, reason: reportText }, () => { setReportText(""); setReportTarget(""); })}>신고</button>
        </Card>
        {msg && <p className="text-sm text-muted">{msg}</p>}
      </div>
    </div>
  );
}
