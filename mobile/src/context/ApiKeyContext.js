import React, { createContext, useContext, useState, useEffect } from "react";
import * as SecureStore from "expo-secure-store";

const KEY_STORE = "bankai_api_key";
const BASE_STORE = "bankai_api_base";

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

const ApiKeyContext = createContext(null);

export function ApiKeyProvider({ children }) {
  const [apiKey, setApiKeyState] = useState(DEFAULT_API_KEY);
  const [baseUrl, setBaseUrlState] = useState("http://localhost:8000");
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
        if (b) setBaseUrlState(b);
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
    const v = value || "http://localhost:8000";
    setBaseUrlState(v);
    await SecureStore.setItemAsync(BASE_STORE, v);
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
