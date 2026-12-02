import { Platform } from "react-native";
import * as SecureStore from "expo-secure-store";

const DEVICE_ID_KEY = "bankai_device_id";

/**
 * The identifier this install presents to the fraud model.
 *
 * Shared rather than per screen, and stored rather than generated, because "is this the device
 * they normally pay from" is only a signal if the answer is stable. A screen minting its own id
 * would make every payment look like it came from a phone the customer had never used before,
 * which is precisely the pattern fraud is tuned to react to.
 */
let cached = null;

export async function getOrCreateDeviceId() {
  if (cached) return cached;
  try {
    let id = await SecureStore.getItemAsync(DEVICE_ID_KEY);
    if (!id) {
      id = `mobile-${Platform.OS}-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
      await SecureStore.setItemAsync(DEVICE_ID_KEY, id);
    }
    cached = id;
    return id;
  } catch {
    // Secure storage unavailable. A per-session id is worse than a durable one but better than
    // sending nothing, which would leave the model with no device signal at all.
    cached = cached || `mobile-${Platform.OS}-ephemeral-${Math.random().toString(36).slice(2, 10)}`;
    return cached;
  }
}
