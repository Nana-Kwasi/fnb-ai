#!/usr/bin/env bash
#
# Bring the local stack up, or take it down.
#
#   ./start.sh           start everything that is not already running
#   ./start.sh status    show what is listening, and any strays
#   ./start.sh stop      stop the five services this script manages
#   ./start.sh restart   stop, then start
#   ./start.sh logs      tail all logs
#   ./start.sh check     is this machine in a fit state to demo on?
#   ./start.sh demo      check, start, and warm every path before an audience sees it
#
# Services already listening on their port are left alone — this script never
# starts a second copy. See START.md for the manual commands and the traps.

set -uo pipefail
cd "$(dirname "$0")"
ROOT="$(pwd)"

LOGS=".logs"
mkdir -p "$LOGS"

BOLD=$'\033[1m'; DIM=$'\033[2m'; GREEN=$'\033[32m'; RED=$'\033[31m'
YELLOW=$'\033[33m'; RESET=$'\033[0m'

ok()   { printf "  ${GREEN}●${RESET} %s\n" "$*"; }
warn() { printf "  ${YELLOW}●${RESET} %s\n" "$*"; }
bad()  { printf "  ${RED}●${RESET} %s\n" "$*"; }
step() { printf "\n${BOLD}%s${RESET}\n" "$*"; }

# name | port | working dir | command
SERVICES=(
  "backend|8000|backend|PYTHONPATH=. .venv/bin/python -m uvicorn app.main:app --host 0.0.0.0 --port 8000"
  "ledger|8001|core-banking/backend|../../backend/.venv/bin/python -m uvicorn main:app --host 0.0.0.0 --port 8001"
  "gateway|8002|core-banking/backend|../../backend/.venv/bin/python -m uvicorn gateway:app --host 0.0.0.0 --port 8002"
  "admin-console|3100|frontend|npm run dev"
  "bank-console|5175|core-banking/frontend|npm run dev"
)

pid_on_port() { lsof -nP -iTCP:"$1" -sTCP:LISTEN -t 2>/dev/null | head -1; }

wait_for_port() {          # port, seconds
  local port=$1 limit=${2:-45} waited=0
  while [ "$waited" -lt "$limit" ]; do
    [ -n "$(pid_on_port "$port")" ] && return 0
    sleep 1; waited=$((waited + 1))
  done
  return 1
}

start_all() {
  step "Checking Postgres"
  if pg_isready >/dev/null 2>&1; then
    ok "postgres accepting connections"
  else
    bad "postgres is down — run: brew services start postgresql@18"
    exit 1
  fi

  step "Starting services"
  for entry in "${SERVICES[@]}"; do
    IFS='|' read -r name port dir cmd <<< "$entry"

    local existing; existing=$(pid_on_port "$port")
    if [ -n "$existing" ]; then
      warn "$(printf '%-14s :%-5s already running (pid %s) — left alone' "$name" "$port" "$existing")"
      continue
    fi

    # Redirect the whole subshell, not just the child: vite and npm spawn helpers
    # that inherit descriptors, and any one of them holding this script's stdout
    # means `./start.sh | tee` never returns. Nothing here tracks PIDs in files —
    # every lookup goes by port, which survives restarts and stale files.
    ( cd "$dir" && nohup bash -c "$cmd" & ) >>"$ROOT/$LOGS/$name.log" 2>&1 </dev/null

    # The backend loads the fraud models on boot, so give it longer and let it
    # settle before the rest pile on — memory here is the binding constraint.
    if [ "$name" = "backend" ]; then
      printf "  ${DIM}…${RESET} %-14s :%-5s booting (loading fraud models)\r" "$name" "$port"
      if wait_for_port "$port" 60; then
        ok "$(printf '%-14s :%-5s started' "$name" "$port")     "
        sleep 2
      else
        bad "$(printf '%-14s :%-5s failed — see %s/%s.log' "$name" "$port" "$LOGS" "$name")"
      fi
    else
      if wait_for_port "$port" 30; then
        ok "$(printf '%-14s :%-5s started' "$name" "$port")"
      else
        bad "$(printf '%-14s :%-5s failed — see %s/%s.log' "$name" "$port" "$LOGS" "$name")"
      fi
    fi
  done

  status
  printf "\n${DIM}Logs: tail -f %s/*.log   ·   Stop: ./start.sh stop${RESET}\n" "$LOGS"
}

# ── Pre-demo check ────────────────────────────────────────────────────────────
# This machine has 8GB and the stack plus a simulator plus Teams does not fit in it. When it
# does not fit, macOS pages to disk and everything — dashboards, the app, the chat — crawls.
# That is not a bug anyone can fix in the room, so the only useful thing is to find out before
# the meeting rather than during it.
demo_check() {
  local swap_used swap_total swap_free pressure procs simprocs
  swap_used=$(sysctl -n vm.swapusage | sed -n 's/.*used = \([0-9.]*\)M.*/\1/p')
  swap_total=$(sysctl -n vm.swapusage | sed -n 's/.*total = \([0-9.]*\)M.*/\1/p')
  swap_free=$(sysctl -n vm.swapusage | sed -n 's/.*free = \([0-9.]*\)M.*/\1/p')
  pressure=$(memory_pressure 2>/dev/null | sed -n 's/.*free percentage: \([0-9]*\).*/\1/p' | tail -1)
  simprocs=$(ps -Ao comm | grep -cE "CoreSimulator|Simulator|Expo" || true)
  procs=$(ps -Ao comm | wc -l | tr -d ' ')

  step "Machine"
  printf "  %-26s %s MB used of %s MB (%s MB free)\n" "swap" "${swap_used:-?}" "${swap_total:-?}" "${swap_free:-?}"
  printf "  %-26s %s%%\n" "memory free" "${pressure:-?}"
  printf "  %-26s %s\n" "processes running" "$procs"

  local bad=0
  # Swap in active use at all on this machine means the working set already exceeded RAM.
  if [ "${swap_used%.*}" -gt 2000 ] 2>/dev/null; then
    bad=1
    bad "swap is ${swap_used} MB — the machine is already paging. Reboot before the demo."
  fi
  if [ "${pressure:-100}" -lt 30 ] 2>/dev/null; then
    bad=1
    bad "only ${pressure}% memory free — expect the dashboard to crawl."
  fi
  if [ "$simprocs" -gt 20 ] 2>/dev/null; then
    bad=1
    bad "iOS Simulator is running ($simprocs processes). It is the single biggest cost here —"
    printf "     demo the app on a real phone instead; all three services already bind 0.0.0.0.\n"
  fi
  if pgrep -x "Microsoft Teams" >/dev/null 2>&1 || pgrep -f "Teams" >/dev/null 2>&1; then
    warn "Teams is running. Join from your phone and keep the laptop for the demo."
  fi
  if pgrep -x "Code Helper" >/dev/null 2>&1 || pgrep -f "Visual Studio Code" >/dev/null 2>&1; then
    warn "VS Code is running — quit it for the demo, it is worth ~45 processes."
  fi
  local sessions; sessions=$(pgrep -f "claude" 2>/dev/null | wc -l | tr -d ' ')
  [ "${sessions:-0}" -gt 2 ] 2>/dev/null && warn "$sessions Claude Code processes — close the ones you are not using."

  if [ "$bad" -eq 0 ]; then
    ok "memory looks healthy for a demo"
  else
    printf "\n  ${BOLD}Before Friday:${RESET} reboot, then start ONLY Postgres, this stack and one browser.\n"
    printf "  Join Teams from your phone. Demo the mobile app on a real handset, not the Simulator.\n"
  fi
  return 0
}

# Send one real request down each path so the first one the room sees is not the cold one.
# A cold care turn pays for lazy imports and a first database connection; measured, that is the
# difference between a half-second answer and a four-second one in front of an audience.
demo_warm() {
  step "Warming"
  local t0 t1
  t0=$(date +%s)
  curl -s -o /dev/null --max-time 60 "http://localhost:8000/api/v1/health" && ok "health"
  # The admin console's first load compiles a lot of JSON; ask for the heaviest list.
  curl -s -o /dev/null --max-time 60 "http://localhost:3100/" && ok "admin console"
  curl -s -o /dev/null --max-time 60 "http://localhost:5175/" && ok "bank console"
  t1=$(date +%s)
  printf "  ${DIM}warmed in %ss${RESET}\n" "$((t1 - t0))"
}


status() {
  step "Status"
  local health
  health=$(curl -s --max-time 3 localhost:8000/api/v1/health 2>/dev/null)
  for entry in "${SERVICES[@]}"; do
    IFS='|' read -r name port dir cmd <<< "$entry"
    local pid; pid=$(pid_on_port "$port")
    if [ -n "$pid" ]; then
      ok "$(printf '%-14s :%-5s pid %-7s %s' "$name" "$port" "$pid" "$(uptime_of "$pid")")"
    else
      bad "$(printf '%-14s :%-5s down' "$name" "$port")"
    fi
  done
  case "$health" in
    *'"status":"ok"'*) ok "backend health ok" ;;
    "")                bad "backend health did not answer" ;;
    *)                 warn "backend health: $health" ;;
  esac
  strays
}

uptime_of() { ps -o etime= -p "$1" 2>/dev/null | tr -d ' '; }

# Processes that look like ours but hold no port. These are what a closed terminal
# leaves behind: reparented to launchd, swapped out, still consuming memory.
strays() {
  local listed="" out=""
  for entry in "${SERVICES[@]}"; do
    IFS='|' read -r name port dir cmd <<< "$entry"
    local p; p=$(pid_on_port "$port"); [ -n "$p" ] && listed="$listed $p"
  done
  while read -r pid rest; do
    [ -z "$pid" ] && continue
    case " $listed " in *" $pid "*) continue ;; esac
    # -a ANDs the filters. Without it lsof ORs -p and -i and reports every socket on the
    # machine, so every process looks like it is still listening.
    local held; held=$(lsof -nP -a -p "$pid" -iTCP -sTCP:LISTEN 2>/dev/null </dev/null \
                        | awk 'NR>1 {n=split($9,a,":"); print a[n]}' | sort -u | paste -sd, -)
    local tag="no port — safe to kill"; [ -n "$held" ] && tag="on port $held"
    out="$out  $(printf '%-8s %-22s %s' "$pid" "$tag" "$(echo "$rest" | cut -c1-40)")"$'\n'
  done < <(ps -eo pid,command | grep -E "uvicorn (app\.main|main|gateway):app|node .*vite" | grep -v grep)
  if [ -n "$out" ]; then
    printf "\n${YELLOW}Strays holding no port (old runs, still using memory):${RESET}\n%s" "$out"
    printf "${DIM}  Clear them with: ./start.sh stop --strays${RESET}\n"
  fi
}

stop_all() {
  step "Stopping"
  for entry in "${SERVICES[@]}"; do
    IFS='|' read -r name port dir cmd <<< "$entry"
    local pid; pid=$(pid_on_port "$port")
    if [ -n "$pid" ]; then
      kill "$pid" 2>/dev/null && ok "$(printf '%-14s :%-5s stopped (pid %s)' "$name" "$port" "$pid")"
    else
      printf "  ${DIM}·${RESET} %-14s :%-5s was not running\n" "$name" "$port"
    fi
  done

  if [ "${1:-}" = "--strays" ]; then
    step "Clearing strays"
    local n=0
    while read -r pid rest; do
      [ -z "$pid" ] && continue
      kill -9 "$pid" 2>/dev/null && { ok "killed $pid"; n=$((n+1)); }
    done < <(ps -eo pid,command | grep -E "uvicorn (app\.main|main|gateway):app|node .*vite" | grep -v grep)
    [ "$n" -eq 0 ] && printf "  ${DIM}·${RESET} none found\n"
  fi
  sleep 1
}

case "${1:-start}" in
  start)   start_all ;;
  demo)    demo_check; start_all; demo_warm
           printf "\n  ${BOLD}Open:${RESET} console http://localhost:3100  ·  bank http://localhost:5175\n" ;;
  stop)    stop_all "${2:-}" ;;
  restart) stop_all "${2:-}"; start_all ;;
  status)  status ;;
  logs)    tail -f "$LOGS"/*.log ;;
  check)   demo_check ;;
  *)       echo "usage: ./start.sh [start|stop [--strays]|restart|status|logs|demo|check]"; exit 1 ;;
esac
