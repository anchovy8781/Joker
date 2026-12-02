"use client";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useAuth } from "@/components/AuthProvider";
import { Card, Empty } from "@/components/ui";
import { api, ApiError } from "@/lib/api";
import { toast } from "@/lib/feedback";
import { timeAgo } from "@/lib/format";
import { useApi } from "@/lib/hooks";

type Overview = { friends: { user_id: number; name: string; unread: number }[]; incoming: { user_id: number; name: string }[]; outgoing: { user_id: number; name: string }[] };
type Msg = { id: number; mine: boolean; body: string; at: string; read: boolean };
const errText = (e: unknown) => (e instanceof ApiError ? e.message : "잠시 후 다시 시도해 주세요");

function Chat({ friend, onClose }: { friend: { user_id: number; name: string }; onClose: () => void }) {
  const msgs = useApi<Msg[]>(`/api/dm/${friend.user_id}`, 4_000);
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const end = useRef<HTMLDivElement>(null);
  useEffect(() => { end.current?.scrollIntoView({ block: "end" }); }, [msgs.data?.length]);
  async function send(e: React.FormEvent) {
    e.preventDefault();
    if (!text.trim()) return;
    setBusy(true);
    try { await api(`/api/dm/${friend.user_id}`, { method: "POST", body: { body: text } }); setText(""); msgs.reload(); }
    catch (err) { toast(errText(err), "warn"); }
    finally { setBusy(false); }
  }
  return (
    <Card title={`${friend.name}님과 대화`} right={<button className="text-sm text-muted" onClick={onClose}>닫기</button>}>
      <div className="h-72 space-y-2 overflow-y-auto rounded-2xl bg-panel2 p-3">
        {!msgs.data?.length ? <Empty>첫 메시지를 보내 보세요</Empty> : msgs.data.map((m) => (
          <div key={m.id} className={`flex ${m.mine ? "justify-end" : "justify-start"}`}>
            <div className={`max-w-[80%] rounded-2xl px-3 py-2 text-sm ${m.mine ? "bg-accent text-black" : "bg-panel"}`}>
              <div className="whitespace-pre-wrap break-words">{m.body}</div>
              <div className="mt-0.5 text-[10px] opacity-60">{timeAgo(m.at)}{m.mine && m.read ? " · 읽음" : ""}</div>
            </div>
          </div>
        ))}
        <div ref={end} />
      </div>
      <form onSubmit={send} className="mt-2 flex gap-2">
        <input className="input flex-1" maxLength={300} placeholder="메시지" value={text} onChange={(e) => setText(e.target.value)} />
        <button className="btn-primary px-4" disabled={busy || !text.trim()}>보내기</button>
      </form>
    </Card>
  );
}

export default function FriendsPage() {
  const { user } = useAuth();
  const o = useApi<Overview>(user ? "/api/friends" : null, 8_000);
  const [name, setName] = useState("");
  const [open, setOpen] = useState<{ user_id: number; name: string } | null>(null);
  if (!user) return <Empty><Link href="/login" className="underline">로그인</Link> 후 친구를 추가할 수 있어요</Empty>;
  async function call(path: string, method: string, body: unknown, ok: string) {
    try { await api(path, { method, body }); toast(ok, "up"); o.reload(); }
    catch (e) { toast(errText(e), "warn"); }
  }
  const d = o.data;
  return (
    <div className="space-y-4">
      <Card title="친구 추가">
        <form className="flex gap-2" onSubmit={(e) => { e.preventDefault(); call("/api/friends/request", "POST", { name }, "친구 요청을 보냈어요").then(() => setName("")); }}>
          <input className="input flex-1" placeholder="닉네임 또는 아이디" value={name} onChange={(e) => setName(e.target.value)} />
          <button className="btn-primary px-4" disabled={!name.trim()}>요청</button>
        </form>
        <p className="mt-2 text-xs text-muted">상대가 수락하면 친구가 되고, 친구끼리는 개인 채팅을 할 수 있어요.</p>
      </Card>
      {d && d.incoming.length > 0 && (
        <Card title={`받은 요청 ${d.incoming.length}`}>
          <ul className="divide-y divide-line">
            {d.incoming.map((r) => (
              <li key={r.user_id} className="flex items-center gap-2 py-2">
                <span className="flex-1 font-semibold">{r.name}</span>
                <button className="btn-primary px-3 py-1 text-sm" onClick={() => call(`/api/friends/${r.user_id}/accept`, "POST", undefined, "친구가 됐어요")}>수락</button>
                <button className="btn-ghost px-3 py-1 text-sm" onClick={() => call(`/api/friends/${r.user_id}/remove`, "POST", undefined, "거절했어요")}>거절</button>
              </li>
            ))}
          </ul>
        </Card>
      )}
      {open && <Chat friend={open} onClose={() => { setOpen(null); o.reload(); }} />}
      <Card title={`내 친구 ${d?.friends.length ?? 0}`}>
        {!d?.friends.length ? <Empty>아직 친구가 없어요</Empty> : (
          <ul className="divide-y divide-line">
            {d.friends.map((f) => (
              <li key={f.user_id} className="flex items-center gap-2 py-2">
                <Link href={`/u/${encodeURIComponent(f.name)}`} className="flex-1 font-semibold">{f.name}</Link>
                {f.unread > 0 && <span className="rounded-full bg-up px-2 text-xs font-bold text-black">{f.unread}</span>}
                <button className="btn-ghost px-3 py-1 text-sm" onClick={() => setOpen({ user_id: f.user_id, name: f.name })}>채팅</button>
                <button className="px-2 text-xs text-muted" onClick={() => { if (confirm(`${f.name}님을 친구에서 삭제할까요?`)) call(`/api/friends/${f.user_id}/remove`, "POST", undefined, "삭제했어요"); }}>삭제</button>
              </li>
            ))}
          </ul>
        )}
        {d && d.outgoing.length > 0 && <p className="mt-3 text-xs text-muted">보낸 요청: {d.outgoing.map((x) => x.name).join(", ")}</p>}
      </Card>
    </div>
  );
}
