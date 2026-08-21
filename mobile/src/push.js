import { Platform } from "react-native";
import Constants from "expo-constants";
import * as Notifications from "expo-notifications";

// Registering this device so the bank can reach the customer when the app is closed.
//
// Two things happen today only while the app is open and on screen: an agent replies to a handoff,
// and the fraud engine holds a payment. Both are worth a tap on the lock screen, and neither
// reaches anybody without this.
//
// Worth knowing before testing: **the iOS Simulator cannot receive push notifications.** That is a
// platform limitation, not a configuration gap — verifying delivery needs a physical device and a
// development build (Expo Go no longer carries remote push credentials).

// How a notification behaves when it arrives while the customer is already in the app. Without
// this, iOS shows nothing at all in the foreground — which looks like the notification never
// arrived, and is the first thing anyone testing this would (wrongly) report as a bug.
Notifications.setNotificationHandler({
  handleNotification: async () => ({
    // SDK 54 / expo-notifications 0.32 split the old `shouldShowAlert` into two required fields:
    // the banner that drops down at the moment it arrives, and whether it stays in the
    // notification list afterwards. Both are wanted here — a customer who misses the banner while
    // reading something else should still find the alert waiting in their notifications.
    shouldShowBanner: true,
    shouldShowList: true,
    shouldPlaySound: true,
    shouldSetBadge: false,
  }),
});

const API_BASE_FALLBACK = "http://localhost:8000";

/**
 * The EAS project this app belongs to.
 *
 * Expo needs it to issue a push token, and it is read from the config rather than hardcoded so a
 * bank building its own white-labelled copy changes app.json and nothing else.
 */
function projectId() {
  return (
    Constants?.expoConfig?.extra?.eas?.projectId ||
    Constants?.easConfig?.projectId ||
    null
  );
}

/**
 * Ask permission, get this device's address, and hand it to the bank.
 *
 * Returns a status object rather than throwing: nothing here is worth interrupting a customer
 * over. Losing notifications is a degraded experience, not a broken app — every message is still
 * delivered in the chat itself.
 */
export async function registerForPush({ apiKey, baseUrl, careToken }) {
  if (!apiKey || !careToken) return { ok: false, reason: "not signed in" };

  const project = projectId();
  if (!project) return { ok: false, reason: "no EAS projectId in app.json" };

  try {
    // Android delivers nothing without a channel. Created before the permission prompt so the
    // first notification to arrive has somewhere to land.
    if (Platform.OS === "android") {
      await Notifications.setNotificationChannelAsync("default", {
        name: "Account alerts",
        importance: Notifications.AndroidImportance.HIGH,
        lockscreenVisibility: Notifications.AndroidNotificationVisibility.PRIVATE,
      });
    }

    const existing = await Notifications.getPermissionsAsync();
    let status = existing.status;
    // Only ask if we have not been told already. Re-prompting someone who declined is how an app
    // gets its notifications permanently muted at the OS level.
    if (status !== "granted") {
      const asked = await Notifications.requestPermissionsAsync();
      status = asked.status;
    }
    if (status !== "granted") return { ok: false, reason: "permission not granted" };

    const tokenResponse = await Notifications.getExpoPushTokenAsync({ projectId: project });
    const token = tokenResponse?.data;
    if (!token) return { ok: false, reason: "no token returned" };

    const root = (baseUrl || API_BASE_FALLBACK).replace(/\/$/, "");
    const response = await fetch(`${root}/api/v1/care/push/register`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-API-Key": apiKey,
        Authorization: `Bearer ${careToken}`,
      },
      body: JSON.stringify({
        token,
        platform: Platform.OS === "ios" ? "ios" : Platform.OS === "android" ? "android" : "web",
        app_version: Constants?.expoConfig?.version || null,
      }),
    });
    if (!response.ok) return { ok: false, reason: `server said ${response.status}` };
    const body = await response.json();
    // delivery_live is false when the bank is in mirror mode or has notifications switched off.
    // The app must not promise alerts in that state.
    return { ok: true, deliveryLive: !!body.delivery_live, token };
  } catch (e) {
    return { ok: false, reason: e?.message || "registration failed" };
  }
}

/** Stop notifying this device — on sign-out, or when the customer turns alerts off. */
export async function unregisterPush({ apiKey, baseUrl, careToken, token }) {
  if (!token || !apiKey || !careToken) return false;
  try {
    const root = (baseUrl || API_BASE_FALLBACK).replace(/\/$/, "");
    const response = await fetch(
      `${root}/api/v1/care/push/register?token=${encodeURIComponent(token)}`,
      {
        method: "DELETE",
        headers: { "X-API-Key": apiKey, Authorization: `Bearer ${careToken}` },
      }
    );
    return response.ok;
  } catch {
    return false;
  }
}

/**
 * Call `onOpenChat` when the customer taps a notification about their conversation.
 *
 * Returns an unsubscribe function. The payload carries identifiers only — the backend deliberately
 * keeps the agent's words out of the notification, so the app opens the chat and the message is
 * read there.
 */
export function onNotificationTap(onOpenChat) {
  const sub = Notifications.addNotificationResponseReceivedListener((response) => {
    const data = response?.notification?.request?.content?.data || {};
    if (data.type === "agent_reply") onOpenChat(data);
  });
  return () => sub.remove();
}
