# Starting the stack locally

Five services plus the mobile app. Every path below is relative to this directory (`fnb-ai/`).
**Each service needs its own terminal tab** — they all run in the foreground.

Verified 2026-09-12.

---

## The short way

```bash
./start.sh            # start whatever is not already running
./start.sh status     # what is up, for how long, plus strays
./start.sh stop       # stop the five
./start.sh logs       # tail everything
```

It starts each service in the background with output going to `.logs/`, waits for the backend to
bind before starting the rest, and **skips anything already listening** — so running it twice is
safe and never gives you two copies.

The rest of this file is the manual version: what each command is, and what goes wrong.

---

## 0. Prerequisites (once per reboot)

Postgres must be up before the backends:

```bash
pg_isready
```

Expect `accepting connections`. If not:

```bash
brew services start postgresql@18
```

**Free the memory first.** The machine has 8GB, and the care model's sentence encoder needs a few
hundred MB of *physical* memory to load. Before a demo, quit the iOS Simulator, spare VS Code
windows and Chrome. See the care wedge note at the bottom.

---

## 1. BankAI backend — port 8000

Fraud scoring and care chat. **Start this first and let it settle** before anything else.

```bash
cd backend && PYTHONPATH=. .venv/bin/python -m uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Health check, from another tab:

```bash
curl -s localhost:8000/api/v1/health
```

---

## 2. Core-banking ledger — port 8001

Register, login, accounts, balances. Reuses the backend venv — it has no venv of its own, and its
dependencies are a subset. It loads `core-banking/backend/.env` itself, so nothing needs exporting.

```bash
cd core-banking/backend && ../../backend/.venv/bin/python -m uvicorn main:app --host 0.0.0.0 --port 8001
```

---

## 3. Payment gateway — port 8002

App → fraud → ledger. Only needed for the Payments screen, not for care chat.

```bash
cd core-banking/backend && ../../backend/.venv/bin/python -m uvicorn gateway:app --host 0.0.0.0 --port 8002
```

> `--host 0.0.0.0` is not optional if you test on a real phone: uvicorn binds `127.0.0.1` by
> default, and the handset then cannot reach any of the three services.


---

## 4. Admin console — port 3100

```bash
cd frontend && npm run dev
```

Open **http://localhost:3100**

> Not 3000. Another project on this machine binds `[::1]:3000`, and a more specific binding wins —
> so `localhost:3000` silently served *that* app's login page while `127.0.0.1:3000` served this
> one. It looks exactly like the wrong app being deployed. `strictPort` is on, so if the port is
> busy you get told instead of drifting to 3101 (an origin CORS has never heard of, whose only
> symptom is a CORS error on login that reads like a broken backend).

---

## 5. Core-banking console — port 5175

```bash
cd core-banking/frontend && npm run dev
```

Open **http://localhost:5175**

> Both vite servers bind **IPv6 localhost only**. `curl 127.0.0.1:5175` fails while
> `curl localhost:5175` works. That is not a broken service.

---

## 6. Mobile app (optional)

```bash
cd mobile && npx expo start
```

Then `i` for the iOS Simulator. The app needs **8000, 8001 and 8002** running — "Create account"
hits core-banking on 8001, not the main backend, so registration failing with
*"Network request failed"* means 8001 is down.

Only the 8000 base URL is set in the app's Settings screen; core and gateway follow its host. On a
physical device this works with no Settings step, since the default is derived from Expo's host.

---

## Check everything is up

```bash
curl -s localhost:8000/api/v1/health && echo
for p in 8001 8002 3100 5175; do
  code=$(curl -s -o /dev/null -w "%{http_code}" "localhost:$p")
  [ "$code" = "000" ] && echo "$p  DOWN" || echo "$p  up ($code)"
done
```

`8001` and `8002` answer **404** at `/` — they have no root route, and 404 means the service is up.
Only `DOWN` (no connection at all) is a problem.

---

## Stop everything

Ctrl-C in each tab, or:

```bash
pkill -f "uvicorn app.main:app"
pkill -f "uvicorn main:app"
pkill -f "uvicorn gateway:app"
pkill -f "vite"
```

---

## When something goes wrong

**Services you never started are already running.** Uvicorn and vite keep running after you close
the terminal tab: they get reparented to `launchd` and survive until killed or a reboot. On
2026-09-12 there were four backend copies alive, the oldest 26 days old, three of them holding no
port at all — just sitting in swap on a machine whose memory is the binding constraint for the care
model. Check and clear:

```bash
./start.sh status            # lists strays separately from live services
./start.sh stop --strays     # kill the live five and the leftovers
```

**"Address already in use"** — a previous process still holds the port. Find and kill it:

```bash
lsof -nP -iTCP:8000 -sTCP:LISTEN     # swap in 8001, 8002, 3100, 5175
```

A wedged backend keeps port 8000, so the next start dies this way and looks like a different fault.

**Backend stops responding on the first `/care/chat`** — health times out, CPU sits at 0%, swap is
full. macOS has paged the process out while the sentence encoder tried to load. This is memory
contention, not a code defect. Free memory and restart:

```bash
pkill -9 -f "uvicorn app.main:app"
lsof -nP -iTCP:8000 -sTCP:LISTEN     # confirm the port is actually free
```

**Care replies lose their policy passages** — quieter version of the same wedge: retrieval degrades
to empty with no error in the logs. Diagnose from the event log, not the console:

```bash
grep care_kb_retrieval backend/app/logs/care_events.log | tail -5
```

Anything other than `embedder:"loaded"` means retrieval cannot work in that process at all — a
different fault from "nothing scored above the threshold".

**CORS error on login** — check the console is really on 3100. If vite drifted to 3101, that origin
is not in the allowlist.
