/** Whether this phone unlocks with the 5-digit passcode (the code itself lives only at the bank). */
import * as SecureStore from "expo-secure-store";

const KEY = "fnb_passcode_unlock";
export async function passcodeEnabled() {
  try {
    return (await SecureStore.getItemAsync(KEY)) === "1";
  } catch {
    return false;
  }
}
export async function setPasscodeEnabled(on) {
  await SecureStore.setItemAsync(KEY, on ? "1" : "0");
}

// A password sign-in has just happened: don't ask for the passcode straight after it.
let justSignedIn = false;
export const markSignedIn = () => { justSignedIn = true; };
export const consumeSignedIn = () => { const v = justSignedIn; justSignedIn = false; return v; };
