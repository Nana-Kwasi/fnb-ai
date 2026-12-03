/**
 * Face ID / fingerprint unlock.
 *
 * The saved sign-in stays in the secure keychain as before; when biometric unlock is on, the
 * app will not open past the lock screen until the phone's owner passes Face ID or a
 * fingerprint. It re-locks after the app has been in the background for a minute.
 */
import * as LocalAuthentication from "expo-local-authentication";
import * as SecureStore from "expo-secure-store";

const KEY = "fnb_biometric_unlock";
export const RELOCK_AFTER_MS = 60 * 1000;

export async function biometricAvailable() {
  try {
    const [hw, enrolled] = await Promise.all([
      LocalAuthentication.hasHardwareAsync(),
      LocalAuthentication.isEnrolledAsync(),
    ]);
    return hw && enrolled;
  } catch {
    return false;
  }
}

export async function biometricEnabled() {
  try {
    return (await SecureStore.getItemAsync(KEY)) === "1";
  } catch {
    return false;
  }
}

export async function setBiometricEnabled(on) {
  await SecureStore.setItemAsync(KEY, on ? "1" : "0");
}

export async function authenticate(prompt = "Unlock First National Bank") {
  try {
    const r = await LocalAuthentication.authenticateAsync({
      promptMessage: prompt,
      cancelLabel: "Cancel",
      disableDeviceFallback: false,
    });
    return !!r.success;
  } catch {
    return false;
  }
}
