#!/usr/bin/env bash
# Start every Coverage agent as its own process in mailbox mode (Agentverse / ASI:One).
# Logs: logs/<agent>.log (and logs/cloudflared.log). Ctrl+C stops everything.
#
# First run: open each agent's "Agent inspector" link (printed in its log) and click
# Connect -> Mailbox so Agentverse can relay messages to it.
#
# P1: if VERIFY_ENABLED=true (in .env or the environment), a cloudflared quick tunnel is
# started for the Call Verifier's Twilio webhooks and PUBLIC_BASE_URL is exported to the agents.
# Works with macOS bash 3.2.
set -euo pipefail
cd "$(dirname "$0")/.."

PY=.venv/bin/python
[ -x "$PY" ] || { echo "No .venv found. Run: /usr/local/bin/python3.12 -m venv .venv && .venv/bin/pip install -r requirements.txt"; exit 1; }
[ -f .env ] || echo "warning: no .env found; agents will use INSECURE dev seeds (see .env.example)"

# Read one setting: environment first, then .env (via python-dotenv, so .env is never `source`d).
setting() {
  "$PY" - "$1" "${2:-}" <<'EOF'
import os, sys
from dotenv import dotenv_values
name, default = sys.argv[1], sys.argv[2]
val = os.environ.get(name) or (dotenv_values(".env").get(name) if os.path.exists(".env") else None)
print((val or default).strip())
EOF
}

export AGENT_MODE=mailbox
# call_verifier starts before the concierge so it is up when the first verify arrives
AGENTS=(triage_guard plan_reader care_finder cost_estimator call_verifier concierge)
mkdir -p logs
PIDS=()
TUNNEL_PID=""

cleanup() {
  trap - INT TERM EXIT
  echo; echo "Stopping agents..."
  for pid in "${PIDS[@]+"${PIDS[@]}"}"; do kill "$pid" 2>/dev/null || true; done
  if [ -n "$TUNNEL_PID" ]; then kill "$TUNNEL_PID" 2>/dev/null || true; fi
  wait 2>/dev/null || true
}
trap cleanup INT TERM EXIT

VERIFY_ENABLED=$(setting VERIFY_ENABLED false | tr '[:upper:]' '[:lower:]')
case "$VERIFY_ENABLED" in
  1|true|yes|on)
    PORT=$(setting CALL_WEBHOOK_PORT 8010)
    command -v cloudflared >/dev/null 2>&1 || { echo "error: VERIFY_ENABLED=true but cloudflared is not installed (brew install cloudflared)"; exit 1; }
    PUBLIC_BASE_URL=""
    # Quick tunnels are sometimes rate-limited (HTTP 429): retry with backoff.
    for attempt in 1 2 3; do
      : > logs/cloudflared.log
      cloudflared tunnel --url "http://127.0.0.1:${PORT}" --no-autoupdate > logs/cloudflared.log 2>&1 &
      TUNNEL_PID=$!
      echo "Starting cloudflared tunnel -> http://127.0.0.1:${PORT} (attempt ${attempt}, logs/cloudflared.log)"
      for _ in $(seq 1 30); do
        PUBLIC_BASE_URL=$(grep -Eo 'https://[a-z0-9-]+\.trycloudflare\.com' logs/cloudflared.log | head -n 1 || true)
        [ -n "$PUBLIC_BASE_URL" ] && break
        kill -0 "$TUNNEL_PID" 2>/dev/null || break
        sleep 1
      done
      [ -n "$PUBLIC_BASE_URL" ] && break
      kill "$TUNNEL_PID" 2>/dev/null || true
      TUNNEL_PID=""
      if grep -q "status 429" logs/cloudflared.log; then
        echo "  cloudflared quick tunnel was rate-limited (429); retrying in $((attempt * 15))s..."
      else
        echo "  no tunnel URL yet; retrying in $((attempt * 15))s..."
      fi
      [ "$attempt" -lt 3 ] && sleep $((attempt * 15))
    done
    if [ -z "$PUBLIC_BASE_URL" ]; then
      echo "error: could not get a trycloudflare.com URL after 3 attempts. See logs/cloudflared.log."
      echo "       If it says 429, Cloudflare is rate-limiting quick tunnels: wait a few minutes and rerun."
      exit 1
    fi
    export PUBLIC_BASE_URL
    echo "Verification ON. Twilio webhooks: ${PUBLIC_BASE_URL}"
    ;;
  *)
    echo "Verification OFF (VERIFY_ENABLED=${VERIFY_ENABLED}). No tunnel; 'Verify by phone' shows the clinic's number instead."
    ;;
esac
echo

echo "Agent addresses:"
for a in "${AGENTS[@]}"; do
  addr=$("$PY" -c "import sys; sys.path.insert(0, '.'); from common.config import address_for; print(address_for('$a'))")
  printf "  %-15s %s\n" "$a" "$addr"
done
echo

for a in "${AGENTS[@]}"; do
  if [ ! -f "agents/$a/agent.py" ]; then
    echo "skip $a (agents/$a/agent.py not found)"
    continue
  fi
  "$PY" "agents/$a/agent.py" > "logs/$a.log" 2>&1 &
  PIDS+=($!)
  echo "started $a (pid $!) -> logs/$a.log"
done

echo
echo "All agents running. Inspector / mailbox links are in logs/*.log. Ctrl+C to stop."
wait
