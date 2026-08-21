const defaultBase = "http://localhost:8000";
const defaultCore = "http://localhost:8001";
const defaultGateway = "http://localhost:8002";

export async function request(apiKey, baseUrl, path, options = {}) {
  const url = `${(baseUrl || defaultBase).replace(/\/$/, "")}${path}`;
  const headers = {
    "Content-Type": "application/json",
    ...(apiKey ? { "X-API-Key": apiKey } : {}),
    ...options.headers,
  };
  const res = await fetch(url, { ...options, headers });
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
  const url = `${(baseUrl || defaultBase).replace(/\/$/, "")}/api/v1/care/chat/stream`;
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

  xhr.open("POST", url, true);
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
  return defaultCore;
}

function gwBase() {
  return defaultGateway;
}

export async function coreRequest(authHeader, path, options = {}) {
  const url = `${coreBase().replace(/\/$/, "")}${path}`;
  const headers = {
    "Content-Type": "application/json",
    ...(authHeader ? { Authorization: authHeader } : {}),
    ...options.headers,
  };
  const res = await fetch(url, { ...options, headers });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const d = data.detail;
    const msg = Array.isArray(d) ? (d[0]?.msg || d[0]) : d;
    throw new Error(msg || data.message || res.statusText);
  }
  return data;
}

export async function gwRequest(path, options = {}) {
  const url = `${gwBase().replace(/\/$/, "")}${path}`;
  const headers = { "Content-Type": "application/json", ...options.headers };
  const res = await fetch(url, { ...options, headers });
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
export async function careSessionMessages(apiKey, baseUrl, sessionId, since, { careToken } = {}) {
  const root = (baseUrl || defaultBase).replace(/\/$/, "");
  const qs = since ? `?since=${encodeURIComponent(since)}` : "";
  const headers = { Accept: "application/json" };
  if (apiKey) headers["X-API-Key"] = apiKey;
  if (careToken) headers.Authorization = `Bearer ${careToken}`;
  const r = await fetch(`${root}/api/v1/care/sessions/${encodeURIComponent(sessionId)}/messages${qs}`, {
    headers,
  });
  if (!r.ok) throw new Error(`Could not fetch messages (${r.status})`);
  return r.json();
}
