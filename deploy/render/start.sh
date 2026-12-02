#!/bin/bash
# Migrate, then run API (127.0.0.1:8000) and web (public $PORT). If either exits, the
# container exits and Render restarts it.
set -euo pipefail
cd /app/backend
# Database setup must never keep the public port closed: if the database is unreachable (for
# example a free Supabase project paused after a week without activity), a hung migration
# would leave visitors on an endless loading screen. Try briefly, then start the servers
# anyway and keep retrying in the background; the app answers with an error meanwhile.
db_setup() {
  timeout 90 python -m alembic upgrade head &&
    timeout 90 python -m app.cli bootstrap   # first admin / demo stocks from env (Render free has no shell)
}
# Then archive old bot trades and give the space back (the free database holds 500 MB).
# (after a delay: a second Python process while the API and the web server are starting is exactly
# when the 512 MB instance runs out of memory and restarts)
maintenance() { sleep 240; timeout 1500 python -m app.cli maintenance || echo "maintenance did not finish" >&2; }
if db_setup; then
  maintenance &
else
  echo "database setup failed; starting anyway and retrying in the background" >&2
  (for i in $(seq 1 60); do sleep 30; db_setup && { echo "database setup done (retry $i)" >&2; maintenance; break; }; done) &
fi

# Keep-alive longer than the proxy in front of each server: when a server closes an idle
# connection the proxy is about to reuse, the request fails with a 502.
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --workers 1 --log-level warning --timeout-keep-alive 75 &
API=$!
# Open the public port only once the API answers, so health checks and early visitors are not
# proxied to a port that is still starting (ECONNREFUSED noise in the logs).
for _ in $(seq 1 90); do
  python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/ping', timeout=2)" 2>/dev/null && break
  kill -0 "$API" 2>/dev/null || { echo "API exited during startup" >&2; exit 1; }
  sleep 1
done
cd /app/web
# Node is capped well below the instance's 512 MB so a leak restarts Node's garbage collector, not the container
PORT="${PORT:-10000}" HOSTNAME=0.0.0.0 KEEP_ALIVE_TIMEOUT=120000 NODE_OPTIONS="--max-old-space-size=160" node server.js &
WEB=$!

# Optional: publish this service's address for the app's auto-connect (needs YTX_GITHUB_TOKEN).
if [ -n "${YTX_GITHUB_TOKEN:-}" ] && [ -n "${RENDER_EXTERNAL_URL:-}" ]; then
  (cd /app && YTX_PUBLIC_URL="$RENDER_EXTERNAL_URL" YTX_DATA_DIR=/tmp/ytx python address_watcher.py --once) || true
fi

wait -n "$API" "$WEB"
echo "a process exited; stopping so the platform restarts the service" >&2
kill "$API" "$WEB" 2>/dev/null || true
exit 1
