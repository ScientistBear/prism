#!/usr/bin/env bash
# Start Prism in the background (or reuse the running one) and open it in the browser.
# Works from the host (it enters the distrobox) and from inside the box.
#
#   PRISM_PORT  port (default 8420)
#   PRISM_BOX   distrobox that holds Prism's Python (default claude-desktop)

PRISM_DIR="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
PORT="${PRISM_PORT:-8420}"
URL="http://127.0.0.1:$PORT"
BOX="${PRISM_BOX:-claude-desktop}"
LOG="$PRISM_DIR/data/logs/prism.log"

up() { curl -fs -m 1 "$URL/api/status" >/dev/null 2>&1; }
say() { command -v notify-send >/dev/null && notify-send -a Prism -i "$PRISM_DIR/web/icon.svg" "Prism" "$1"; }

if ! up; then
  mkdir -p "$(dirname "$LOG")"
  if [ -f /run/.containerenv ]; then
    cmd=("$PRISM_DIR/.venv/bin/python" "$PRISM_DIR/run.py" --port "$PORT")
  else
    cmd=(distrobox enter -T "$BOX" -- "$PRISM_DIR/.venv/bin/python" "$PRISM_DIR/run.py" --port "$PORT")
  fi
  printf '\n==== %s starting Prism ====\n' "$(date '+%F %T')" >>"$LOG"
  setsid nohup "${cmd[@]}" >>"$LOG" 2>&1 </dev/null &
  for _ in $(seq 1 120); do
    up && break
    sleep 0.5
  done
  if ! up; then
    say "Prism didn't start. See $LOG"
    exit 1
  fi
fi

[ -n "$PRISM_NO_BROWSER" ] || xdg-open "$URL" >/dev/null 2>&1 &
