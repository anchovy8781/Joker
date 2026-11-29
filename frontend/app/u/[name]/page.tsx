"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useAuth } from "@/components/AuthProvider";
import { TierBadge } from "@/components/TierBadge";
import { Card, Empty, ErrorBox } from "@/components/ui";
import { credits, dateTime } from "@/lib/format";
import { PROFILE_THEMES } from "@/lib/profile";
import { useApi } from "@/lib/hooks";

type Profile = {
  name: string; color: string; bio: string | null; joined_at: string; tier: string; level: number; return_pct: number;
  listed: { asset_id: number; symbol: string; title: string; price: number }[];
  top_holdings: { asset_id: number; title: string; weight: number }[];
  predictions: { won: number; lost: number; streak: number };
  badges: { key: string; label: string; desc: string }[];
};


export default function ProfilePage() {
  const { name } = useParams<{ name: string }>();
  const { user } = useAuth();
  const p = useApi<Profile>(`/api/profiles/${encodeURIComponent(decodeURIComponent(name))}`);
  if (p.error) return <ErrorBox error={p.error} />;
  if (!p.data) return <Empty>불러오는 중…</Empty>;
  const d = p.data;
  const me = user && (user.nickname || user.username) === d.name;
  const hits = d.predictions.won + d.predictions.lost;
  return (
    <div className="space-y-4">
      <section className="overflow-hidden rounded-3xl bg-panel">
        <div className={`h-24 bg-gradient-to-br ${PROFILE_THEMES[d.color] ?? PROFILE_THEMES.blue}`} />
        <div className="-mt-10 px-5 pb-5">
          <div className={`flex h-20 w-20 items-center justify-center rounded-3xl border-4 border-panel bg-gradient-to-br text-3xl font-extrabold text-white ${PROFILE_THEMES[d.color] ?? PROFILE_THEMES.blue}`}>
            {d.name.slice(0, 1)}
          </div>
          <div className="mt-3 flex flex-wrap items-center gap-2">
            <h1 className="text-2xl font-bold">{d.name}</h1>
            <TierBadge tier={d.tier} />
            <span className="rounded-full bg-panel2 px-2 py-0.5 text-xs font-bold">Lv.{d.level}</span>
          </div>
          {d.bio && <p className="mt-1 text-[15px]">{d.bio}</p>}
          <p className="mt-1 text-xs text-muted">{dateTime(d.joined_at)} 가입</p>
          <div className="mt-4 grid grid-cols-3 gap-2 text-center">
            <div className="rounded-2xl bg-panel2 p-3"><div className="text-xs text-muted">수익률</div>
              <div className={`font-bold tabular-nums ${d.return_pct > 0 ? "text-up" : d.return_pct < 0 ? "text-down" : ""}`}>{d.return_pct > 0 ? "+" : ""}{d.return_pct.toFixed(1)}%</div></div>
            <div className="rounded-2xl bg-panel2 p-3"><div className="text-xs text-muted">예측 적중</div>
              <div className="font-bold tabular-nums">{hits ? `${Math.round((d.predictions.won / hits) * 100)}%` : "—"}</div></div>
            <div className="rounded-2xl bg-panel2 p-3"><div className="text-xs text-muted">상장 채널</div>
              <div className="font-bold tabular-nums">{d.listed.length}</div></div>
          </div>
          {me && <Link href="/portfolio?tab=account" className="btn-ghost mt-3 block py-2 text-center text-sm">프로필 꾸미기</Link>}
        </div>
      </section>

      <Card title="배지">
        {d.badges.length === 0 ? <Empty>아직 받은 배지가 없어요</Empty> : (
          <div className="grid grid-cols-2 gap-2">
            {d.badges.map((b) => (
              <div key={b.key} className="rounded-2xl bg-panel2 p-3">
                <div className="font-bold">{b.label}</div>
                <div className="text-xs text-muted">{b.desc}</div>
              </div>
            ))}
          </div>
        )}
      </Card>

      {d.listed.length > 0 && (
        <Card title="상장시킨 채널">
          <ul className="divide-y divide-line">
            {d.listed.map((l) => (
              <li key={l.asset_id}><Link href={`/assets/${l.asset_id}`} className="flex justify-between py-2.5">
                <span className="truncate">{l.title}</span><span className="shrink-0 tabular-nums text-muted">₩{credits(l.price)}</span>
              </Link></li>
            ))}
          </ul>
        </Card>
      )}

      {d.top_holdings.length > 0 && (
        <Card title="주력 종목">
          <ul className="space-y-2">
            {d.top_holdings.map((h) => (
              <li key={h.asset_id}>
                <Link href={`/assets/${h.asset_id}`} className="block">
                  <div className="flex justify-between text-sm"><span className="truncate">{h.title}</span><span className="text-muted">{h.weight}%</span></div>
                  <div className="mt-1 h-1.5 rounded-full bg-panel2"><div className="h-full rounded-full bg-primary" style={{ width: `${h.weight}%` }} /></div>
                </Link>
              </li>
            ))}
          </ul>
        </Card>
      )}
    </div>
  );
}
