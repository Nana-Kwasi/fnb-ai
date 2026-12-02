import { getOrCreateDeviceId } from "./device";

const defaultBase = "http://localhost:8000";
const defaultCore = "http://localhost:8001";
const defaultGateway = "http://localhost:8002";

// The three services live on one machine at three ports, but only the care API's address is
// configurable in Settings. Core banking (sign-in, accounts) and the gateway used to be pinned to
// `localhost` regardless of what was configured — which works on a simulator, where localhost *is*
// the development machine, and cannot work on a real handset, where localhost is the handset. That
// is why sign-in failed on a phone with "Network request failed" while the simulator was fine, and
// why changing the address in Settings never helped: sign-in never read it.
//
// So the configured address supplies the host for all three, and each keeps its own port. A bank
// running these behind separate hostnames overrides them below rather than relying on this.
let configuredHost = null;

/** Host (scheme + host, no port) from a configured base URL, or null if it is unusable. */
function hostOf(url) {
  const m = /^(https?:\/\/[^/:]+)/i.exec(String(url || "").trim());
  return m ? m[1] : null;
}

/** Point core banking and the gateway at the same machine as the care API. */
export function setServiceHost(baseUrl) {
  configuredHost = hostOf(baseUrl);
}

function sameHostAs(fallback) {
  if (!configuredHost) return fallback;
  const port = fallback.slice(fallback.lastIndexOf(":"));
  return `${configuredHost}${port}`;
}

// ── Finding the machine, rather than remembering where it was ────────────────────────────────
//
// Every previous fix here stored an address and hoped it stayed true. On a laptop tethered to a
// phone it does not: DHCP hands out a different address on most reconnects, and the app was left
// dialling a host that had moved. Worse, an address typed in Settings was treated as permanent,
// so the one action that looks like a fix — going to Settings and typing the current address —
// is what pinned it to an address guaranteed to expire.
//
// So nothing is trusted on faith any more. A candidate is only used once it has answered a
// health check, and a host that stops answering is dropped and re-discovered on the spot. The
// candidates, best first:
//
//   1. whatever Settings holds — still first, because a real deployment is pinned there
//   2. the machine's Bonjour name — survives every address change on the same network
//   3. the address Expo served the bundle from — correct as of this launch
//   4. the last host that actually worked
//   5. localhost — right on a simulator, harmless elsewhere
//
// The result is cached, so this costs one probe per app launch, not one per request.
const DISCOVERY_PROBE_MS = 2500;
const HEALTH_PATH = "/api/v1/health";

let discoveredHost = null;      // scheme + host of the machine, no port
let discovering = null;         // in-flight promise, so parallel calls probe once

/** The Bonjour name of the dev machine, if the app was told one. Stable across address changes. */
function bonjourHost() {
  try {
    const Constants = require("expo-constants").default;
    const name =
      Constants?.expoConfig?.extra?.devHostname ||
      Constants?.manifest?.extra?.devHostname ||
      null;
    return name ? `http://${String(name).replace(/^https?:\/\//, "")}` : null;
  } catch (e) {
    return null;
  }
}

// The machine the JavaScript bundle came from. Expo Go reports it as `hostUri`; a development
// build does not, but React Native still knows the bundle URL ("http://172.20.10.4:8081/…"), and
// that is the same machine the API runs on. Without this the dev build fell back to localhost —
// the phone itself — and every chat message failed with "Network request failed".
function bundleHost() {
  try {
    const { NativeModules } = require("react-native");
    const url = NativeModules?.SourceCode?.getConstants?.().scriptURL || NativeModules?.SourceCode?.scriptURL || "";
    const m = /^https?:\/\/([^/:]+)/.exec(String(url));
    return m && m[1] !== "localhost" && m[1] !== "127.0.0.1" ? m[1] : null;
  } catch (e) {
    return null;
  }
}

/** The address Expo served this bundle from — current as of launch, wrong after a move. */
function expoHost() {
  try {
    const Constants = require("expo-constants").default;
    const hostUri =
      Constants?.expoConfig?.hostUri ||
      Constants?.expoGoConfig?.debuggerHost ||
      Constants?.manifest2?.extra?.expoGo?.debuggerHost ||
      "";
    const h = String(hostUri).split(":")[0];
    if (h && h !== "localhost" && h !== "127.0.0.1") return `http://${h}`;
    const b = bundleHost();
    return b ? `http://${b}` : null;
  } catch (e) {
    return null;
  }
}

async function answers(host) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), DISCOVERY_PROBE_MS);
  try {
    const r = await fetch(`${host}:8000${HEALTH_PATH}`, { signal: controller.signal });
    return r.ok;
  } catch (e) {
    return false;
  } finally {
    clearTimeout(timer);
  }
}

/** First candidate that answers, remembered for next time. */
async function discoverHost() {
  const seen = new Set();
  const candidates = [configuredHost, bonjourHost(), expoHost(), discoveredHost, "http://localhost"]
    .filter((h) => h && !seen.has(h) && seen.add(h));
  for (const host of candidates) {
    if (await answers(host)) {
      discoveredHost = host;
      return host;
    }
  }
  // Nothing answered. Keep the best guess so the error names something meaningful rather than
  // failing with no address at all.
  return configuredHost || expoHost() || discoveredHost || "http://localhost";
}

async function activeHost() {
  if (discoveredHost) return discoveredHost;
  if (!discovering) {
    discovering = discoverHost().finally(() => {
      discovering = null;
    });
  }
  return discovering;
}

/** Called when a request fails at the network level: the cached host is no longer good. */
function forgetHost() {
  discoveredHost = null;
}

/** Base URL for one of the three services, on whichever host is currently answering. */
async function baseFor(port) {
  const host = await activeHost();
  return `${host}:${port}`;
}


// A request that cannot reach its host must fail loudly and quickly.
//
// Every helper below used a bare fetch with no timeout. On a dev machine whose address has
// moved — a hotspot hands out a new one on every reconnect — the connect does not refuse, it
// hangs, so sign-in showed a spinner until the OS gave up and the only clue was the word
// "timeout". The address the app was actually dialling appeared nowhere. Ten seconds is
// generous for a LAN call and short enough that the failure is still attached to the tap that
// caused it, and naming the host in the message makes the next question answer itself.
const REQUEST_TIMEOUT_MS = 10000;

async function fetchWithTimeout(url, options) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);
  try {
    return await fetch(url, { ...options, signal: controller.signal });
  } catch (e) {
    const host = /^https?:\/\/[^/]+/.exec(String(url))?.[0] || url;
    const err = new Error(
      e?.name === "AbortError" ? `No answer from ${host}.` : `Cannot reach ${host}.`,
    );
    err.networkFailure = true;
    throw err;
  } finally {
    clearTimeout(timer);
  }
}

/**
 * Run a request against whichever host is answering, re-discovering once if it is not.
 *
 * The retry is the whole point: the common failure is not "the server is down", it is "the
 * server is somewhere else now". One re-probe turns that from an error the user has to
 * diagnose into a pause they barely notice.
 */
async function viaActiveHost(port, path, options, describe) {
  for (let attempt = 0; attempt < 2; attempt += 1) {
    const base = await baseFor(port);
    try {
      return await fetchWithTimeout(`${base}${path}`, options);
    } catch (e) {
      if (!e?.networkFailure || attempt === 1) {
        throw new Error(
          `${e.message} Tried ${describe}. Pull down to retry, or set the address in Settings.`,
        );
      }
      forgetHost();
    }
  }
  throw new Error("unreachable");
}

export async function request(apiKey, baseUrl, path, options = {}) {
  const headers = {
    "Content-Type": "application/json",
    ...(apiKey ? { "X-API-Key": apiKey } : {}),
    ...options.headers,
  };
  const res = await viaActiveHost(8000, path, { ...options, headers }, "the care API");
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const d = data.detail;
    const msg = Array.isArray(d) ? (d[0]?.msg || d[0]) : d;
    throw new Error(msg || data.message || res.statusText);
  }
  return data;
}

export async function fraudScore(apiKey, baseUrl, body) {
  return request(apiKey, baseUrl, "/api/v1/fraud/score", {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export async function listTransactions(apiKey, baseUrl, { account_id, limit = 50 } = {}) {
  const params = new URLSearchParams();
  if (account_id) params.set("account_id", account_id);
  if (limit) params.set("limit", String(limit));
  const qs = params.toString() ? `?${params.toString()}` : "";
  return request(apiKey, baseUrl, `/api/v1/fraud/transactions${qs}`);
}

// `signal` lets the caller abort an in-flight reply (the chat screen's Stop button).
export async function careChat(apiKey, baseUrl, body, { careToken, signal } = {}) {
  return request(apiKey, baseUrl, "/api/v1/care/chat", {
    method: "POST",
    headers: careToken ? { Authorization: `Bearer ${careToken}` } : {},
    body: JSON.stringify(body),
    signal,
  });
}

// Voice. Speech is a transport around the chat, not a second assistant: the recording becomes
// text here, and that text goes through careChatStream like anything typed, so a spoken "yes"
// meets the same consent gate as a typed one.
export async function careVoiceTranscribe(apiKey, baseUrl, fileUri, { careToken } = {}) {
  const form = new FormData();
  // RN's FormData takes a file by uri; no read into JS memory needed.
  // The native module records 16 kHz WAV; expo-audio records m4a.
  const wav = /\.wav$/i.test(fileUri);
  form.append("audio", {
    uri: fileUri,
    name: wav ? "speech.wav" : "speech.m4a",
    type: wav ? "audio/wav" : "audio/mp4",
  });
  form.append("language", "en");
  const res = await viaActiveHost(
    8000,
    "/api/v1/care/voice/transcribe",
    {
      method: "POST",
      // No Content-Type: fetch must write the multipart boundary itself.
      headers: {
        ...(apiKey ? { "X-API-Key": apiKey } : {}),
        ...(careToken ? { Authorization: `Bearer ${careToken}` } : {}),
      },
      body: form,
    },
    "the care API",
  );
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || res.statusText || "Voice failed");
  // `confidence`: Whisper's lowest segment log-probability, used to tell a clear word from a
  // guess when deciding whether the customer has finished speaking.
  return { text: data.text || "", confidence: data.confidence ?? null };
}

// One or two sentences of a reply -> { audio_base64, mime_type, spoken_text }.
export async function careVoiceSpeak(apiKey, baseUrl, text, { careToken } = {}) {
  return request(apiKey, baseUrl, "/api/v1/care/voice/speak", {
    method: "POST",
    headers: careToken ? { Authorization: `Bearer ${careToken}` } : {},
    body: JSON.stringify({ text }),
  });
}

// Streaming chat over Server-Sent Events.
//
// Implemented on XMLHttpRequest rather than fetch: React Native's fetch resolves only once
// the whole body has arrived and exposes no ReadableStream, so a fetch-based client cannot
// show a reply as it is written no matter what the server does. XHR fires `onprogress` with
// the bytes received so far, which is exactly the hook a text/event-stream needs.
//
// Callbacks: onStatus(text), onDelta(text), onReset(), onDone(result), onError(Error).
// Returns { abort } so the caller's Stop button can cut the turn off mid-stream.
export function careChatStream(apiKey, baseUrl, body, {
  careToken,
  onStatus,
  onDelta,
  onReset,
  onDone,
  onError,
} = {}) {
  const xhr = new XMLHttpRequest();
  // How much of responseText has already been parsed. onprogress hands over the whole
  // response each time, so without this every frame would be re-emitted on every tick and
  // the reply would appear duplicated and growing.
  let consumed = 0;
  let settled = false;

  const finish = (fn, arg) => {
    if (settled) return;
    settled = true;
    fn?.(arg);
  };

  // One SSE frame: any number of `event:`/`data:` lines, terminated by a blank line.
  const handleFrame = (frame) => {
    let event = "message";
    const dataLines = [];
    for (const line of frame.split("\n")) {
      if (line.startsWith("event:")) event = line.slice(6).trim();
      else if (line.startsWith("data:")) dataLines.push(line.slice(5).trim());
    }
    if (!dataLines.length) return;
    let payload;
    try {
      payload = JSON.parse(dataLines.join("\n"));
    } catch {
      return; // A truncated frame; the next progress tick will carry the rest.
    }
    if (event === "status") onStatus?.(payload.text || "");
    else if (event === "delta") onDelta?.(payload.text || "");
    else if (event === "reset") onReset?.();
    else if (event === "done") finish(onDone, payload);
    else if (event === "error") finish(onError, new Error(payload.detail || "Stream error"));
  };

  const drain = () => {
    const text = xhr.responseText || "";
    // Frames are separated by a blank line. Keep any trailing partial frame buffered by
    // only consuming up to the last complete separator.
    let idx;
    while ((idx = text.indexOf("\n\n", consumed)) !== -1) {
      handleFrame(text.slice(consumed, idx));
      consumed = idx + 2;
    }
  };

  // Open once the address is known. A base pointing at localhost is the phone itself on a real
  // handset, so it is resolved the way every other call is: whichever host is answering.
  const open = async () => {
    const given = (baseUrl || defaultBase).replace(/\/$/, "");
    const base = /^https?:\/\/(localhost|127\.0\.0\.1)(:|$)/i.test(given) ? await baseFor(8000) : given;
    if (settled) return; // aborted while resolving
    xhr.open("POST", `${base}/api/v1/care/chat/stream`, true);
    xhr.setRequestHeader("Content-Type", "application/json");
    xhr.setRequestHeader("Accept", "text/event-stream");
    if (apiKey) xhr.setRequestHeader("X-API-Key", apiKey);
    if (careToken) xhr.setRequestHeader("Authorization", `Bearer ${careToken}`);

    xhr.onprogress = drain;
    xhr.onload = () => {
      drain();
      if (xhr.status < 200 || xhr.status >= 300) {
        // A non-2xx never produced SSE frames, so the body is a normal JSON error.
        let detail = xhr.statusText;
        try {
          const d = JSON.parse(xhr.responseText || "{}").detail;
          detail = (Array.isArray(d) ? d[0]?.msg || d[0] : d) || detail;
        } catch {
          /* keep statusText */
        }
        finish(onError, new Error(detail || "Request failed"));
        return;
      }
      // A 200 that ended without a `done` frame means the connection dropped mid-reply.
      // Say so rather than leaving the UI waiting forever on a stream that will never finish.
      finish(onError, new Error("The reply was cut off. Please try again."));
    };
    xhr.onerror = () => finish(onError, new Error("Network request failed"));
    xhr.ontimeout = () => finish(onError, new Error("The reply timed out."));
    xhr.send(JSON.stringify(body));
  };
  open().catch((e) => finish(onError, e));

  return {
    abort: () => {
      settled = true; // Suppress the onload/onerror that abort() triggers.
      try {
        xhr.abort();
      } catch {
        /* already finished */
      }
    },
  };
}

export function makeBasicAuth(username, password) {
  const s = `${username}:${password}`;
  if (typeof Buffer !== "undefined") return `Basic ${Buffer.from(s, "utf8").toString("base64")}`;
  if (typeof btoa !== "undefined") return `Basic ${btoa(unescape(encodeURIComponent(s)))}`;
  const chars = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
  let out = "";
  for (let i = 0; i < s.length; i += 3) {
    const a = s.charCodeAt(i);
    const b = i + 1 < s.length ? s.charCodeAt(i + 1) : 0;
    const c = i + 2 < s.length ? s.charCodeAt(i + 2) : 0;
    out += chars[a >> 2] + chars[((a & 3) << 4) | (b >> 4)] + (i + 1 < s.length ? chars[((b & 15) << 2) | (c >> 6)] : "=") + (i + 2 < s.length ? chars[c & 63] : "=");
  }
  return `Basic ${out}`;
}

function coreBase() {
  return sameHostAs(defaultCore);
}

function gwBase() {
  return sameHostAs(defaultGateway);
}

export async function coreRequest(authHeader, path, options = {}) {
  const headers = {
    "Content-Type": "application/json",
    ...(authHeader ? { Authorization: authHeader } : {}),
    ...options.headers,
  };
  const res = await viaActiveHost(8001, path, { ...options, headers }, "core banking");
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const d = data.detail;
    const msg = Array.isArray(d) ? (d[0]?.msg || d[0]) : d;
    const err = new Error(msg || data.message || res.statusText);
    // A fraud refusal is a decision, not just a failure, and the screen needs to tell the two
    // apart: one offers verification, the other does not. Carried on the error so callers that
    // only want the message are unaffected.
    err.status = res.status;
    if (data.decision) {
      err.decision = data.decision;
      err.reasons = data.reasons || [];
      err.requiresVerification = !!data.requires_verification;
      err.underReview = !!data.under_review;
      err.transactionId = data.transaction_id || null;
    }
    throw err;
  }
  return data;
}

export async function gwRequest(path, options = {}) {
  const headers = { "Content-Type": "application/json", ...options.headers };
  const res = await viaActiveHost(8002, path, { ...options, headers }, "the payments gateway");
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const d = data.detail;
    const msg = Array.isArray(d) ? (d[0]?.msg || d[0]) : d;
    throw new Error(msg || data.message || res.statusText);
  }
  return data;
}

export async function registerUser(body) {
  return coreRequest(null, "/api/auth/register", {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export async function loginUser(authHeader) {
  return coreRequest(authHeader, "/api/auth/login", { method: "POST" });
}

export async function getMyAccounts(authHeader) {
  const data = await coreRequest(authHeader, "/api/me/accounts");
  return data.accounts || [];
}

export async function deposit(authHeader, { account_id, amount, currency = "USD" }) {
  return coreRequest(authHeader, "/api/deposit", {
    method: "POST",
    body: JSON.stringify({ account_id, amount, currency }),
  });
}

export async function updateLimit(authHeader, { account_id, daily_transfer_limit }) {
  return coreRequest(authHeader, "/api/account-settings/limits", {
    method: "PATCH",
    body: JSON.stringify({ account_id, daily_transfer_limit: daily_transfer_limit ?? null }),
  });
}

export async function payViaGateway(body) {
  return gwRequest("/api/pay", {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export async function transferViaGateway(body) {
  return gwRequest("/api/transfers", {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export async function getBalance(accountId) {
  return gwRequest(`/api/balance?account_id=${encodeURIComponent(accountId)}`);
}

export async function getTransactions(accountId, limit = 50) {
  const data = await gwRequest(`/api/transactions?account_id=${encodeURIComponent(accountId)}&limit=${limit}`);
  return data.transactions || [];
}

// New messages in a conversation, including anything a human agent has sent.
//
// The chat stream is per-turn — it opens on a send and closes when that reply finishes — so an
// agent replying minutes later has nothing to write to. While a handoff is active the app asks
// here instead. It requests only what it has not seen (`since`), and the caller renders only the
// agent's messages: its own turns and the assistant's are already on screen, so this cannot
// duplicate them.
/**
 * Which conversation this customer is in, according to the backend.
 *
 * Asked on every open rather than remembered per device: the session id is what makes a
 * conversation the same conversation across a phone, a tablet and a reinstall, so the answer has
 * to come from the side that can see all of them.
 */
export async function careCurrentSession(apiKey, baseUrl, { careToken } = {}) {
  const root = (baseUrl || defaultBase).replace(/\/$/, "");
  const headers = { Accept: "application/json" };
  if (apiKey) headers["X-API-Key"] = apiKey;
  if (careToken) headers.Authorization = `Bearer ${careToken}`;
  const r = await fetchWithTimeout(`${root}/api/v1/care/session/current`, { headers });
  if (!r.ok) throw new Error(`Could not resolve the conversation (${r.status})`);
  return r.json();
}

export async function careSessionMessages(apiKey, baseUrl, sessionId, since, { careToken, limit } = {}) {
  const root = (baseUrl || defaultBase).replace(/\/$/, "");
  const params = [];
  if (since) params.push(`since=${encodeURIComponent(since)}`);
  // Opening a conversation asks for the server's maximum. Fifty is plenty for a catch-up poll
  // and not enough for a transcript — a long conversation would open mid-sentence.
  if (limit) params.push(`limit=${encodeURIComponent(limit)}`);
  const qs = params.length ? `?${params.join("&")}` : "";
  const headers = { Accept: "application/json" };
  if (apiKey) headers["X-API-Key"] = apiKey;
  if (careToken) headers.Authorization = `Bearer ${careToken}`;
  const r = await fetchWithTimeout(
    `${root}/api/v1/care/sessions/${encodeURIComponent(sessionId)}/messages${qs}`,
    { headers },
  );
  if (!r.ok) throw new Error(`Could not fetch messages (${r.status})`);
  return r.json();
}

// ── Retail banking ──────────────────────────────────────────────────────────────────────────
//
// One wrapper per endpoint rather than a generic helper at the call sites, so a screen never
// has to know a path or a method and a change to either happens in one place.

/** Accounts, grouped as the Accounts screen lists them. */
export async function getAccounts(authHeader, { includeHidden = false } = {}) {
  return coreRequest(authHeader, `/api/accounts?include_hidden=${includeHidden ? "true" : "false"}`);
}

/** Save what "Edit accounts" changed: order, nickname, or whether it is listed. */
export async function saveAccountPrefs(authHeader, body) {
  return coreRequest(authHeader, "/api/accounts/preferences", {
    method: "POST",
    body: JSON.stringify(body),
  });
}

/** Cards held, with their real status. One is issued on first call if none exist. */
export async function getCards(authHeader) {
  return coreRequest(authHeader, "/api/cards");
}

/** action: "block" | "unblock" | "cancel". Cancelling is refused on an already-cancelled card. */
export async function cardAction(authHeader, cardId, action) {
  return coreRequest(authHeader, `/api/cards/${encodeURIComponent(cardId)}/action`, {
    method: "POST",
    body: JSON.stringify({ action }),
  });
}

export async function getRecipients(authHeader) {
  return coreRequest(authHeader, "/api/recipients");
}

export async function createRecipient(authHeader, body) {
  return coreRequest(authHeader, "/api/recipients", {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export async function deleteRecipient(authHeader, recipientId) {
  return coreRequest(authHeader, `/api/recipients/${encodeURIComponent(recipientId)}`, {
    method: "DELETE",
  });
}

/** Bank list, payment types and the Bank of Ghana purpose categories. */
export async function getReferenceData(authHeader) {
  return coreRequest(authHeader, "/api/reference-data");
}

export async function getNotifications(authHeader, { limit = 50 } = {}) {
  return coreRequest(authHeader, `/api/notifications?limit=${limit}`);
}

/** Mark one read, or every unread one when no id is passed. */
export async function markNotificationsRead(authHeader, notificationId) {
  const q = notificationId ? `?notification_id=${encodeURIComponent(notificationId)}` : "";
  return coreRequest(authHeader, `/api/notifications/read${q}`, { method: "POST" });
}

/**
 * Device context every payment carries.
 *
 * Attached here rather than by each screen, so a new payment form cannot ship without it. The
 * fraud model treats a missing device as a weaker signal than an unfamiliar one, so silently
 * omitting this would quietly degrade scoring rather than fail loudly.
 */
async function withDeviceContext(body) {
  let device_id = null;
  try {
    device_id = await getOrCreateDeviceId();
  } catch {
    /* scored without it rather than blocking the payment on a storage read */
  }
  return { ...body, device_id };
}

/** Between two accounts the customer holds. `when` is "now" or an ISO date. */
export async function transferOwn(authHeader, body) {
  return coreRequest(authHeader, "/api/transfers/own", {
    method: "POST",
    body: JSON.stringify(await withDeviceContext(body)),
  });
}

/** To a saved recipient at another bank. */
export async function payLocal(authHeader, body) {
  return coreRequest(authHeader, "/api/payments/local", {
    method: "POST",
    body: JSON.stringify(await withDeviceContext(body)),
  });
}

/** The customer confirms a payment fraud held. The bank sends it on their word. */
export async function confirmHeldPayment(authHeader, transactionId) {
  return coreRequest(authHeader, `/api/payments/held/${encodeURIComponent(transactionId)}/confirm`, {
    method: "POST",
  });
}

export async function getScheduledPayments(authHeader) {
  return coreRequest(authHeader, "/api/payments/scheduled");
}

export async function cancelScheduledPayment(authHeader, scheduledId) {
  return coreRequest(authHeader, `/api/payments/scheduled/${encodeURIComponent(scheduledId)}`, {
    method: "DELETE",
  });
}

/**
 * The customer's whole conversation, across every session they have had.
 *
 * `careSessionMessages` fetches one session, which is right for polling a live handoff and
 * wrong for opening the chat: a session is created whenever a client supplies a new id, so a
 * customer accumulates several over reinstalls and devices, and loading only the newest looks
 * exactly like the older conversation having been deleted. It never was.
 *
 * `before` pages backwards. Pass the `oldest` value from the previous response.
 */
export async function careMessages(apiKey, baseUrl, { since, before, limit, careToken } = {}) {
  const root = (baseUrl || defaultBase).replace(/\/$/, "");
  const params = [];
  if (since) params.push(`since=${encodeURIComponent(since)}`);
  if (before) params.push(`before=${encodeURIComponent(before)}`);
  if (limit) params.push(`limit=${encodeURIComponent(limit)}`);
  const qs = params.length ? `?${params.join("&")}` : "";
  const headers = { Accept: "application/json" };
  if (apiKey) headers["X-API-Key"] = apiKey;
  if (careToken) headers.Authorization = `Bearer ${careToken}`;
  const r = await fetchWithTimeout(`${root}/api/v1/care/messages${qs}`, { headers });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.detail || r.statusText);
  return data;
}
