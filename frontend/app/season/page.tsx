"use client";

import Link from "next/link";
import { useAuth } from "@/components/AuthProvider";
import { Card, Empty, ErrorBox } from "@/components/ui";
import { credits, dateTime } from "@/lib/format";
import { useApi } from "@/lib/hooks";

type Season = {
  season: string; starts_at: string; ends_at: string; rewards: number[];
  top: { rank: number; name: string; return_pct: number; traded: boolean }[];
  me: { rank: number; return_pct: number; traded: boolean; of: number } | null;
  last_winners: { season: string; rank: number; return_pct: number; reward: number; name: string }[];
};

const tone = (v: number) => (v > 0 ? "text-up" : v < 0 ? "text-down" : "text-muted");
const rankColor = (r: number) => (r === 1 ? "text-yellow-400" : r === 2 ? "text-slate-300" : r === 3 ? "text-amber-600" : "text-muted");

export default function SeasonPage() {
  const { user } = useAuth();
  const s = useApi<Season>("/api/season", 30_000);
  if (s.error) return <ErrorBox error={s.error} />;
  if (!s.data) return <Empty>불러오는 중…</Empty>;
  const d = s.data;
  const left = Math.max(0, Date.parse(d.ends_at) - Date.now());
  const days = Math.floor(left / 86_400_000), hours = Math.floor((left % 86_400_000) / 3_600_000);
  return (
    <div className="space-y-4">
      <section className="rounded-3xl bg-panel p-5">
        <div className="text-sm text-muted">주간 시즌 리그 · {d.season}</div>
        <div className="mt-1 text-2xl font-extrabold">{days}일 {hours}시간 남았어요</div>
        <p className="mt-1 text-xs text-muted">{dateTime(d.starts_at)} ~ {dateTime(d.ends_at)} · 이번 주 수익률로 겨뤄요. 한 번이라도 거래한 사람만 순위에 들어요.</p>
        {user && d.me && (
          <div className="mt-4 flex items-center justify-between rounded-2xl bg-panel2 px-4 py-3">
            <span className="text-sm text-muted">내 순위</span>
            <span className="font-bold">
              {d.me.traded ? <>{d.me.rank}위 <span className={`ml-1 ${tone(d.me.return_pct)}`}>{d.me.return_pct > 0 ? "+" : ""}{d.me.return_pct.toFixed(2)}%</span></> : "거래하면 순위에 올라요"}
            </span>
          </div>
        )}
        {!user && <Link href="/login" className="btn-primary mt-4 block py-3 text-center">로그인하고 참가하기</Link>}
      </section>
      <Card title="이번 주 순위" right={<span className="text-xs text-muted">상위 20명</span>}>
        {d.top.length === 0 ? <Empty>아직 참가자가 없어요</Empty> : (
          <ol className="divide-y divide-line">
            {d.top.map((r) => (
              <li key={r.rank} className="flex items-center gap-3 py-2.5">
                <span className={`w-7 text-center text-lg font-extrabold ${rankColor(r.rank)}`}>{r.rank}</span>
                <Link href={`/u/${encodeURIComponent(r.name)}`} className="min-w-0 flex-1 truncate font-semibold">{r.name}</Link>
                {r.rank <= d.rewards.length && r.traded && <span className="text-xs text-muted">+{credits(d.rewards[r.rank - 1])}</span>}
                <span className={`w-20 text-right font-bold tabular-nums ${r.traded ? tone(r.return_pct) : "text-muted"}`}>{r.traded ? `${r.return_pct > 0 ? "+" : ""}${r.return_pct.toFixed(2)}%` : "미거래"}</span>
              </li>
            ))}
          </ol>
        )}
      </Card>
      <Card title="보상">
        <ul className="space-y-1 text-sm">
          <li className="flex justify-between"><span>1위</span><b>{credits(d.rewards[0])} 크레딧</b></li>
          <li className="flex justify-between"><span>2위</span><b>{credits(d.rewards[1])} 크레딧</b></li>
          <li className="flex justify-between"><span>3위</span><b>{credits(d.rewards[2])} 크레딧</b></li>
          <li className="flex justify-between"><span>4~10위</span><b>{credits(d.rewards[3])} 크레딧</b></li>
        </ul>
        <p className="mt-2 text-xs text-muted">매주 월요일 0시(한국)에 지난주 결과가 정산돼 자동으로 입금돼요.</p>
      </Card>
      {d.last_winners.length > 0 && (
        <Card title={`지난 시즌 (${d.last_winners[0].season}) 우승자`}>
          <ul className="divide-y divide-line">
            {d.last_winners.map((w) => (
              <li key={w.rank} className="flex items-center justify-between py-2.5 text-sm">
                <span><b className={rankColor(w.rank)}>{w.rank}위</b> {w.name}</span>
                <span className={`tabular-nums ${tone(w.return_pct)}`}>{w.return_pct > 0 ? "+" : ""}{w.return_pct.toFixed(2)}%</span>
              </li>
            ))}
          </ul>
        </Card>
      )}
    </div>
  );
}
