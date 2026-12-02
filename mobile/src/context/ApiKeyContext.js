import React, { createContext, useContext, useState, useEffect } from "react";
import Constants from "expo-constants";
import * as SecureStore from "expo-secure-store";

import { setServiceHost } from "../api";

// Where the API is, before anyone has been to Settings.
//
// In development the phone has already reached the machine — it downloaded the bundle from it —
// and Expo records that address in `hostUri` ("172.20.10.4:8081"). Reusing its host is right far
// more often than "localhost", which on a physical handset points the app at itself and produces
// "Network request failed" at sign-in with nothing to suggest the address is the problem.
//
// Falls back to localhost when there is no dev server, which is the case in a release build; a
// shipped app is pointed at a real hostname and never at this default.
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

function defaultBaseUrl() {
  const hostUri =
    Constants?.expoConfig?.hostUri ||
    Constants?.expoGoConfig?.debuggerHost ||
    Constants?.manifest2?.extra?.expoGo?.debuggerHost ||
    "";
  const host = String(hostUri).split(":")[0];
  if (host && host !== "localhost" && host !== "127.0.0.1") return `http://${host}:8000`;
  const fromBundle = bundleHost();
  if (fromBundle) return `http://${fromBundle}:8000`;
  // A release build installed on a phone has no dev server to learn the host from. Without
  // this it fell through to localhost — the phone itself — so sign-in (which discovers the Mac
  // by its Bonjour name) worked while customer care could never connect.
  const bonjour =
    Constants?.expoConfig?.extra?.devHostname || Constants?.manifest?.extra?.devHostname || null;
  if (bonjour) return `http://${String(bonjour).replace(/^https?:\/\//, "")}:8000`;
  return "http://localhost:8000";
}

const KEY_STORE = "bankai_api_key";
const BASE_STORE = "bankai_api_base";
// How the stored address got there. "manual" means someone typed it in Settings and it is a
// deliberate choice; anything else means the app derived it from the dev server on a previous
// launch and has no claim on it.
//
// Without this distinction the two were indistinguishable, and a derived address was treated as
// deliberate forever. On a hotspot — which hands out a new address on every reconnect — that
// meant the app kept dialling a machine that had moved, with no error until the socket gave up.
const BASE_SOURCE_STORE = "bankai_api_base_source";

// The tenant this app talks to. It must be the SAME tenant whose key core-banking is started
// with (BANKAI_API_KEY in core-banking/backend/.env), because the care token core-banking
// mints embeds sha256 of that key and the backend refuses any request where the header key
// names a different tenant — "Token tenant mismatch" (app/middleware/end_user_auth.py).
//
// Currently: First National Bank Ghana.
const DEFAULT_API_KEY = "bankai_live_dHZx2UeTxFMv4MaAjAKnwZfgJm7Z2dNT";

// Keys that shipped as the default before and are now wrong. A stored key overrides the
// default, so simply changing DEFAULT_API_KEY would not help anyone whose keychain already
// holds the old one — they would keep getting "Token tenant mismatch" with no clue why, and
// the only fix would be to retype the key in Settings. Treating a known-stale stored key as
// absent makes the switch take effect on next launch instead.
//
// Only ever list keys that were a hardcoded default here. A key the user typed themselves is
// a deliberate choice and must not be silently replaced.
const STALE_DEFAULT_KEYS = [
  "bankai_live_QTGls7F38T-L5UdyCd3br7kY5KzaVwAY", // Demo Bank — wrong tenant for this core-banking
];

// Applied at import, before any screen renders, so sign-in on a cold start already knows the host
// rather than waiting for the stored value to come back from the keychain.
setServiceHost(defaultBaseUrl());

const ApiKeyContext = createContext(null);

export function ApiKeyProvider({ children }) {
  const [apiKey, setApiKeyState] = useState(DEFAULT_API_KEY);
  const [baseUrl, setBaseUrlState] = useState(defaultBaseUrl);
  const [loaded, setLoaded] = useState(false);

  useEffect(() => {
    (async () => {
      try {
        const k = await SecureStore.getItemAsync(KEY_STORE);
        const b = await SecureStore.getItemAsync(BASE_STORE);
        if (k && STALE_DEFAULT_KEYS.includes(k.trim())) {
          // Drop it so the new default applies, and persist the correction so this only
          // happens once.
          await SecureStore.setItemAsync(KEY_STORE, DEFAULT_API_KEY);
          setApiKeyState(DEFAULT_API_KEY);
        } else if (k) {
          setApiKeyState(k);
        }
        // An address typed in Settings wins, always. A derived one only holds while it still
        // agrees with the dev server.
        //
        // Two ways a stored address goes bad, and the second used to be missed entirely:
        //   * `localhost` on a real handset — points the app at the phone, nothing answers.
        //   * an address from a previous session — the dev machine has since moved. This is the
        //     common one on a hotspot, and it is worse than the first, because the address is
        //     well-formed and simply unreachable: the connect hangs instead of failing.
        //
        // The dev server is authoritative about where it is. When it tells us a host and the
        // stored value disagrees, the stored value is out of date unless a person chose it.
        const source = await SecureStore.getItemAsync(BASE_SOURCE_STORE);
        const derived = defaultBaseUrl();
        const haveDevServer = derived !== "http://localhost:8000";
        const pointsAtPhone = /^https?:\/\/(localhost|127\.0\.0\.1)\b/i.test(String(b || "").trim());
        const supersededByDevServer =
          haveDevServer && source !== "manual" && String(b || "").trim() !== derived;
        const useStored = b && !(pointsAtPhone && haveDevServer) && !supersededByDevServer;
        const effective = useStored ? b : derived;
        setBaseUrlState(effective);
        // Set here as well as at import: sign-in runs against the core-banking service, and it has
        // to know the address on the very first attempt, not after the first Settings save.
        setServiceHost(effective);
        if (effective !== b) {
          await SecureStore.setItemAsync(BASE_STORE, effective);
          // Derived, not chosen — so the next launch is free to correct it again.
          await SecureStore.setItemAsync(BASE_SOURCE_STORE, "auto");
        }
      } finally {
        setLoaded(true);
      }
    })();
  }, []);

  const setApiKey = async (value) => {
    setApiKeyState(value || "");
    if (value) await SecureStore.setItemAsync(KEY_STORE, value);
    else await SecureStore.deleteItemAsync(KEY_STORE);
  };

  const resetApiKey = async () => {
    await SecureStore.setItemAsync(KEY_STORE, DEFAULT_API_KEY);
    setApiKeyState(DEFAULT_API_KEY);
  };

  const setBaseUrl = async (value) => {
    const v = value || defaultBaseUrl();
    setBaseUrlState(v);
    setServiceHost(v);
    await SecureStore.setItemAsync(BASE_STORE, v);
    // Typed in Settings. Clearing the field is a request to go back to following the dev
    // server, so only a non-empty value counts as a deliberate choice.
    await SecureStore.setItemAsync(BASE_SOURCE_STORE, value ? "manual" : "auto");
  };

  return (
    <ApiKeyContext.Provider
      value={{
        apiKey,
        baseUrl,
        setApiKey,
        resetApiKey,
        setBaseUrl,
        loaded,
        hasKey: !!apiKey?.trim(),
        isDefaultKey: apiKey?.trim() === DEFAULT_API_KEY,
      }}
    >
      {children}
    </ApiKeyContext.Provider>
  );
}

export function useApiKey() {
  const ctx = useContext(ApiKeyContext);
  if (!ctx) throw new Error("useApiKey must be used inside ApiKeyProvider");
  return ctx;
}
