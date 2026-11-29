"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { useAuth } from "@/components/AuthProvider";
import { Card, Empty } from "@/components/ui";
import { api, ApiError } from "@/lib/api";
import { buzz, toast } from "@/lib/feedback";
import { credits, timeAgo } from "@/lib/format";
import { useApi } from "@/lib/hooks";
import { PROFILE_THEMES } from "@/lib/profile";

const errText = (e: unknown) => (e instanceof ApiError ? e.message : "잠시 후 다시 시도해 주세요");

/** 닉네임: shown in chat, rankings and as the 상장자 of stocks you got listed. */
export function NicknameForm({ compact = false }: { compact?: boolean }) {
  const { user, refresh } = useAuth();
  const [nick, setNick] = useState(user?.nickname ?? "");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  if (!user) return null;
  async function save(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true); setMsg(null);
    try {
      const r = await api<{ nickname: string }>("/api/me/nickname", { method: "POST", body: { nickname: nick } });
      toast(`닉네임이 '${r.nickname}'(으)로 정해졌어요`, "up"); buzz(20);
      await refresh();
    } catch (err) { setMsg(`⚠ ${errText(err)}`); }
    finally { setBusy(false); }
  }
  return (
    <form onSubmit={save} className="space-y-2">
      {!compact && <p className="text-sm text-muted">채팅·순위와 내가 상장시킨 종목의 <b className="text-text">상장자</b>로 표시돼요. 한글·영문·숫자 2~12자.</p>}
      <div className="flex gap-2">
        <input className="input flex-1" maxLength={12} placeholder={user.nickname ?? "닉네임"} value={nick} onChange={(e) => setNick(e.target.value)} aria-label="닉네임" />
        <button className="btn-primary shrink-0 px-4" disabled={busy || nick.trim().length < 2 || nick === user.nickname}>{busy ? "…" : "저장"}</button>
      </div>
      {msg && <p className="text-sm">{msg}</p>}
    </form>
  );
}

/** 프로필 꾸미기: a color theme and a one-line bio for the public profile page. */
export function ProfileEditor() {
  const { user, refresh } = useAuth();
  const [bio, setBio] = useState(user?.bio ?? "");
  const [busy, setBusy] = useState(false);
  if (!user) return null;
  const name = user.nickname || user.username;
  async function save(body: Record<string, string>) {
    setBusy(true);
    try { await api("/api/me/profile", { method: "POST", body }); await refresh(); toast("프로필을 저장했어요", "up"); }
    catch (err) { toast(errText(err), "warn"); }
    finally { setBusy(false); }
  }
  return (
    <div className="space-y-3">
      <div>
        <div className="mb-1.5 text-sm text-muted">테마 색</div>
        <div className="flex flex-wrap gap-2">
          {Object.entries(PROFILE_THEMES).map(([k, cls]) => (
            <button key={k} aria-label={k} aria-pressed={user.profile_color === k} disabled={busy} onClick={() => save({ color: k })}
              className={`h-9 w-9 rounded-full bg-gradient-to-br ${cls} ${user.profile_color === k || (!user.profile_color && k === "blue") ? "ring-2 ring-white ring-offset-2 ring-offset-panel" : ""}`} />
          ))}
        </div>
      </div>
      <div className="flex gap-2">
        <input className="input flex-1" maxLength={80} placeholder="한 줄 소개" value={bio} onChange={(e) => setBio(e.target.value)} aria-label="한 줄 소개" />
        <button className="btn-primary shrink-0 px-4" disabled={busy} onClick={() => save({ bio })}>저장</button>
      </div>
      <Link href={`/u/${encodeURIComponent(name)}`} className="btn-ghost block py-2 text-center text-sm">내 프로필 보기</Link>
    </div>
  );
}

export function NicknameNudge() {
  const { user } = useAuth();
  if (!user || user.nickname) return null;
  return (
    <section className="rounded-3xl bg-gradient-to-br from-violet-500/20 to-sky-500/10 p-5">
      <div className="mb-2 font-bold">닉네임을 정해 보세요</div>
      <NicknameForm compact />
    </section>
  );
}

// ---------------------------------------------------------------- 시장 뉴스
type News = { at: string; icon: string; asset_id: number | null; kind: string; text: string };

const NEWS_TAG: Record<string, [string, string]> = {
  listing: ["상장", "bg-blue-500/15 text-blue-300"], vi: ["VI", "bg-amber-500/15 text-amber-300"],
  limit: ["급변", "bg-red-500/15 text-red-300"], mover: ["등락", "bg-emerald-500/15 text-emerald-300"],
  event: ["채널", "bg-violet-500/15 text-violet-300"], product: ["상품", "bg-teal-500/15 text-teal-300"],
};

export function NewsFeed({ limit = 8 }: { limit?: number }) {
  const { data } = useApi<News[]>(`/api/news?limit=${limit}`, 20_000);
  return (
    <Card title="시장 뉴스" right={<span className="text-xs text-muted">실시간</span>}>
      {!data ? <Empty>불러오는 중…</Empty> : data.length === 0 ? <Empty>아직 소식이 없어요</Empty> : (
        <ul className="divide-y divide-line">
          {data.map((n, i) => (
            <li key={i}>
              <Link href={n.asset_id ? `/assets/${n.asset_id}` : "#"} className="flex items-start gap-3 py-2.5">
                <span className={`mt-0.5 w-11 shrink-0 rounded-md py-0.5 text-center text-[11px] font-bold ${NEWS_TAG[n.kind]?.[1] ?? "bg-panel2 text-muted"}`}>{NEWS_TAG[n.kind]?.[0] ?? "소식"}</span>
                <span className="min-w-0 flex-1 text-[15px] leading-6">{n.text}</span>
                <span className="shrink-0 pt-0.5 text-xs text-muted">{timeAgo(n.at)}</span>
              </Link>
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}

// ---------------------------------------------------------------- 출석 룰렛
type Roulette = { spun_today: boolean; prize: string | null; amount: number; prizes: { key: string; label: string; weight: number }[] };
const COLORS = ["#60a5fa", "#34d399", "#fbbf24", "#f472b6", "#a78bfa", "#f87171", "#22d3ee"];

export function RouletteCard() {
  const { user } = useAuth();
  const st = useApi<Roulette>(user ? "/api/fun/roulette" : null);
  const [angle, setAngle] = useState(0);
  const [spinning, setSpinning] = useState(false);
  const [result, setResult] = useState<string | null>(null);
  if (!user || !st.data) return null;
  const prizes = st.data.prizes;
  const slice = 360 / prizes.length;
  const done = st.data.spun_today || !!result;

  async function spin() {
    if (spinning || done) return;
    setSpinning(true); buzz(15);
    try {
      const r = await api<{ label: string; index: number; amount: number }>("/api/fun/roulette/spin", { method: "POST" });
      // land the pointer (top) in the middle of the winning slice, after a few full turns
      const target = 360 * 6 + (360 - (r.index * slice + slice / 2));
      setAngle((a) => a - (a % 360) + target);
      setTimeout(() => {
        setResult(r.label); setSpinning(false);
        toast(`${r.label} 당첨!`, "up"); buzz([30, 60, 30]);
        st.reload();
      }, 4200);
    } catch (err) {
      setSpinning(false); toast(errText(err), "warn");
    }
  }

  const gradient = `conic-gradient(${prizes.map((_, i) => `${COLORS[i % COLORS.length]} ${i * slice}deg ${(i + 1) * slice}deg`).join(", ")})`;
  const won = result ?? prizes.find((p) => p.key === st.data!.prize)?.label;
  return (
    <Card title="오늘의 출석 룰렛" right={<span className="text-xs text-muted">하루 1번</span>}>
      <div className="flex flex-col items-center gap-4">
        <div className="relative h-56 w-56">
          <div className="absolute left-1/2 top-[-6px] z-10 h-0 w-0 -translate-x-1/2 border-x-[10px] border-t-[18px] border-x-transparent border-t-white drop-shadow" aria-hidden />
          <div className="h-full w-full rounded-full border-4 border-panel2 shadow-xl"
            style={{ background: gradient, transform: `rotate(${angle}deg)`, transition: spinning ? "transform 4s cubic-bezier(0.12, 0.8, 0.12, 1)" : "none" }}>
            {prizes.map((p, i) => (
              <div key={p.key} className="absolute left-1/2 top-1/2 origin-left text-[11px] font-bold text-black/80"
                style={{ transform: `rotate(${i * slice + slice / 2 - 90}deg) translateX(30px)` }}>
                {p.label.replace(" 크레딧", "").replace("상장요청권 1장", "요청권")}
              </div>
            ))}
          </div>
        </div>
        {done ? (
          <p className="text-center font-semibold">오늘의 당첨: <span className="text-up">{won}</span><br /><span className="text-sm font-normal text-muted">내일 또 돌릴 수 있어요</span></p>
        ) : (
          <button className="btn-primary w-full py-3 text-base" onClick={spin} disabled={spinning}>{spinning ? "돌아가는 중…" : "룰렛 돌리기"}</button>
        )}
      </div>
    </Card>
  );
}

// ---------------------------------------------------------------- 주가 예측
type Pred = { id: number; asset_id: number; symbol: string; title: string; direction: "up" | "down"; start_price: number;
  end_price: number | null; status: "open" | "won" | "lost" | "draw"; reward: number; created_at: string; resolve_at: string };
type Preds = { streak: number; won: number; lost: number; hit_rate: number | null; next_reward: number; minutes: number; items: Pred[] };

function Countdown({ until }: { until: string }) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => { const t = setInterval(() => setNow(Date.now()), 1000); return () => clearInterval(t); }, []);
  const left = Math.max(0, Math.ceil((Date.parse(until) - now) / 1000));
  return <span className="tabular-nums">{left > 0 ? `${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}` : "판정 중…"}</span>;
}

/** On a stock page: "higher or lower in 30 minutes?" */
export function PredictionCard({ assetId, price }: { assetId: number; price: number }) {
  const { user } = useAuth();
  const p = useApi<Preds>(user ? "/api/predictions" : null, 15_000);
  const [busy, setBusy] = useState(false);
  if (!user) return null;
  const open = p.data?.items.find((x) => x.asset_id === assetId && x.status === "open");
  const last = p.data?.items.find((x) => x.asset_id === assetId && x.status !== "open");
  async function go(direction: "up" | "down") {
    setBusy(true);
    try {
      await api("/api/predictions", { method: "POST", body: { asset_id: assetId, direction } });
      toast(`${direction === "up" ? "오른다" : "내린다"}에 걸었어요! ${p.data?.minutes ?? 30}분 뒤 결과`, direction === "up" ? "up" : "down"); buzz(20);
      p.reload();
    } catch (err) { toast(errText(err), "warn"); }
    finally { setBusy(false); }
  }
  return (
    <Card title="주가 예측" right={p.data && p.data.streak > 0 ? <span className="text-sm font-bold text-orange-400">{p.data.streak}연승</span> : undefined}>
      {open ? (
        <div className="rounded-2xl bg-panel2 p-4 text-center">
          <div className="text-sm text-muted">₩{credits(open.start_price)}에서 <b className={open.direction === "up" ? "text-up" : "text-down"}>{open.direction === "up" ? "오른다 ▲" : "내린다 ▼"}</b></div>
          <div className="mt-1 text-2xl font-extrabold"><Countdown until={open.resolve_at} /></div>
          <div className="text-xs text-muted">지금 ₩{credits(price)} · {price === open.start_price ? "그대로" : (price > open.start_price) === (open.direction === "up") ? "맞히는 중 " : "빗나가는 중 "}</div>
        </div>
      ) : (
        <>
          <p className="mb-3 text-sm text-muted">{p.data?.minutes ?? 30}분 뒤 지금(₩{credits(price)})보다 오를까요, 내릴까요? 맞히면 <b className="text-text">{credits(p.data?.next_reward ?? 2000)} 크레딧</b> (연승할수록 최대 5배)</p>
          <div className="grid grid-cols-2 gap-2">
            <button className="rounded-2xl bg-up py-3 font-bold text-white disabled:opacity-50" disabled={busy} onClick={() => go("up")}>▲ 오른다</button>
            <button className="rounded-2xl bg-down py-3 font-bold text-white disabled:opacity-50" disabled={busy} onClick={() => go("down")}>▼ 내린다</button>
          </div>
        </>
      )}
      {last && (
        <p className="mt-3 text-xs text-muted">지난 예측: {last.direction === "up" ? "오른다" : "내린다"} · ₩{credits(last.start_price)} → ₩{credits(last.end_price ?? 0)} ·{" "}
          <b className={last.status === "won" ? "text-up" : last.status === "lost" ? "text-down" : ""}>{last.status === "won" ? `적중 +${credits(last.reward)}` : last.status === "lost" ? "빗나감" : "무승부"}</b></p>
      )}
    </Card>
  );
}

export function PredictionHistory() {
  const { user } = useAuth();
  const p = useApi<Preds>(user ? "/api/predictions" : null, 20_000);
  if (!user || !p.data) return null;
  const d = p.data;
  return (
    <Card title="내 주가 예측" right={<span className="text-sm text-muted">적중 {d.won} · 빗나감 {d.lost}{d.hit_rate !== null && ` · ${Math.round(d.hit_rate * 100)}%`}</span>}>
      {d.streak > 0 && <p className="mb-2 text-sm font-bold text-orange-400">{d.streak}연승 중! 다음 적중 시 {credits(d.next_reward)} 크레딧</p>}
      {d.items.length === 0 ? <Empty>종목 화면에서 오를지 내릴지 맞혀 보세요</Empty> : (
        <ul className="divide-y divide-line">
          {d.items.slice(0, 10).map((x) => (
            <li key={x.id}>
              <Link href={`/assets/${x.asset_id}`} className="flex items-center justify-between gap-2 py-2.5 text-sm">
                <span className="min-w-0 truncate">{x.title.replace(/^\[DEMO\]\s*/, "")} <span className={x.direction === "up" ? "text-up" : "text-down"}>{x.direction === "up" ? "▲" : "▼"}</span></span>
                <span className="shrink-0 text-right">
                  {x.status === "open" ? <span className="text-muted"><Countdown until={x.resolve_at} /></span>
                    : x.status === "won" ? <b className="text-up">+{credits(x.reward)}</b>
                    : <span className="text-muted">{x.status === "lost" ? "빗나감" : "무승부"}</span>}
                </span>
              </Link>
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}
