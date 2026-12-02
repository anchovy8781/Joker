"use client";

import { Card, Empty, ErrorBox } from "@/components/ui";
import { Sparkline } from "@/components/Sparkline";
import { useApi } from "@/lib/hooks";

type Idx = { genre: string; value: number; change_pct: number; stocks: number; series: number[] };
const tone = (v: number) => (v > 0 ? "text-up" : v < 0 ? "text-down" : "text-muted");

export default function IndicesPage() {
  const q = useApi<Idx[]>("/api/indices", 30_000);
  if (q.error) return <ErrorBox error={q.error} />;
  if (!q.data) return <Empty>불러오는 중…</Empty>;
  return (
    <div className="space-y-4">
      <section className="rounded-3xl bg-panel p-5">
        <div className="text-sm text-muted">장르별 지수</div>
        <p className="mt-1 text-xs text-muted">같은 장르 종목들의 시가총액을 합쳐 만든 지수예요. 처음 생겼을 때가 1,000이고, 종목이 늘거나 줄어도 지수가 튀지 않게 이어 붙여요.</p>
      </section>
      {!q.data.length ? <Empty>아직 지수가 없어요</Empty> : (
        <div className="grid gap-3 md:grid-cols-2">
          {q.data.map((i) => (
            <Card key={i.genre} title={`${i.genre} 지수`} right={<span className="text-xs text-muted">{i.stocks}종목</span>}>
              <div className="flex items-end justify-between gap-3">
                <div>
                  <div className="text-2xl font-extrabold tabular-nums">{i.value.toLocaleString("ko-KR", { maximumFractionDigits: 2 })}</div>
                  <div className={`text-sm font-semibold ${tone(i.change_pct)}`}>{i.change_pct > 0 ? "▲" : i.change_pct < 0 ? "▼" : ""} {Math.abs(i.change_pct).toFixed(2)}% (24시간)</div>
                </div>
                {i.series.length > 1 && <Sparkline points={i.series} />}
              </div>
            </Card>
          ))}
        </div>
      )}
    </div>
  );
}
