import React, { useEffect, useRef, useState } from "react";
import { View, ActivityIndicator, AppState, StatusBar, StyleSheet } from "react-native";
import LockScreen from "./src/components/LockScreen";
import { consumeSignedIn, passcodeEnabled } from "./src/passcode";
import Splash from "./src/components/Splash";
import { RELOCK_AFTER_MS, biometricEnabled } from "./src/biometric";
import { setOnDeviceRemoved } from "./src/api";
import { NavigationContainer, createNavigationContainerRef } from "@react-navigation/native";
import { createBottomTabNavigator } from "@react-navigation/bottom-tabs";
import CareFab from "./src/components/CareFab";
import CareSheet from "./src/components/CareSheet";
import { SafeAreaProvider } from "react-native-safe-area-context";
import FnbTabBar from "./src/components/FnbTabBar";
import { Screen } from "./src/components/Glass";
import { palette } from "./src/theme";
import { ApiKeyProvider } from "./src/context/ApiKeyContext";
import { AuthProvider, useAuth } from "./src/context/AuthContext";
import SettingsScreen from "./src/screens/SettingsScreen";
import AccountsScreen from "./src/screens/AccountsScreen";
import CardsScreen from "./src/screens/CardsScreen";
import PayReceiveScreen from "./src/screens/PayReceiveScreen";
import ProfileScreen from "./src/screens/ProfileScreen";
import LoginScreen from "./src/screens/LoginScreen";
import { EnrolScreen, OpenAccountScreen } from "./src/screens/Onboarding";
import { onNotificationTap } from "./src/push";
import careOpener from "./src/careOpener";

const Tab = createBottomTabNavigator();

// Tapping "Your bank replied" has to land on the conversation it is about. The notification
// deliberately carries no message text — only identifiers — so opening the chat is where the
// customer actually reads what the agent said.
const navigationRef = createNavigationContainerRef();

// Keep iOS's still splash up until the animated one is drawn, so there is no white flash.
try {
  require("expo-splash-screen").preventAutoHideAsync().catch(() => {});
} catch {
  /* splash module unavailable */
}

function AuthGate() {
  const { user, loaded, setUser } = useAuth();
  // The splash breathes for at least a moment on a cold start, even if everything is ready.
  const [minSplash, setMinSplash] = useState(true);
  useEffect(() => {
    const t = setTimeout(() => setMinSplash(false), 1800);
    return () => clearTimeout(t);
  }, []);
  const [authMode, setAuthMode] = useState("login");
  // Biometric lock: null = still checking, true = locked, false = open.
  const [locked, setLocked] = useState(null);
  const leftAt = useRef(0);

  // This phone was removed from the account (Settings → Devices, possibly from another phone):
  // forget the saved sign-in so whoever holds it needs the password.
  useEffect(() => {
    setOnDeviceRemoved(() => setUser(null, null));
    return () => setOnDeviceRemoved(null);
  }, [setUser]);

  useEffect(() => {
    if (!user) {
      setLocked(false);
      return;
    }
    if (consumeSignedIn()) {
      setLocked(false); // they've just typed their password
      return;
    }
    Promise.all([biometricEnabled(), passcodeEnabled()]).then(([b, p]) => setLocked(b || p));
  }, [user]);

  // Re-lock after a minute in the background.
  useEffect(() => {
    const sub = AppState.addEventListener("change", async (st) => {
      if (st === "background") leftAt.current = Date.now();
      if (st === "active" && user && leftAt.current && Date.now() - leftAt.current > RELOCK_AFTER_MS) {
        if ((await biometricEnabled()) || (await passcodeEnabled())) setLocked(true);
      }
    });
    return () => sub.remove();
  }, [user]);

  if (!loaded || minSplash) {
    return <Splash />;
  }
  if (!user) {
    if (authMode === "register") {
      return <OpenAccountScreen onBack={() => setAuthMode("login")} onDone={() => setAuthMode("login")} />;
    }
    if (authMode === "enrol") {
      return <EnrolScreen onBack={() => setAuthMode("login")} onDone={() => setAuthMode("login")} />;
    }
    return <LoginScreen onRegister={() => setAuthMode("register")} onEnrol={() => setAuthMode("enrol")} />;
  }

  if (locked === null) {
    return <Splash />;
  }
  if (locked) {
    return <LockScreen onUnlock={() => setLocked(false)} onUsePassword={() => setUser(null, null)} />;
  }
  return <SignedInApp />;
}

/** The tab navigator on its own, so the shell above it can float things over every screen. */
function MainTabs({ onRouteChange }) {
  return (
    <Tab.Navigator
      screenListeners={{
        state: (e) => {
          const routes = e.data?.state?.routes;
          const index = e.data?.state?.index;
          if (routes && typeof index === "number") onRouteChange?.(routes[index]?.name);
        },
      }}
      // Bottom bar after the bank's chosen reference: Home · Cards · [Pay] · Settings · Me.
      tabBar={(props) => <FnbTabBar {...props} />}
      screenOptions={{
        headerTransparent: true,
        headerStyle: { backgroundColor: "transparent" },
        headerTintColor: palette.text,
        headerTitleStyle: { fontWeight: "700", fontSize: 17, letterSpacing: -0.2 },
        headerShadowVisible: false,
        sceneContainerStyle: { backgroundColor: palette.bg0 },
      }}
    >
      <Tab.Screen name="Home" component={AccountsScreen} options={{ title: "Home", headerShown: false }} />
      <Tab.Screen name="Cards" component={CardsScreen} options={{ title: "Cards", headerShown: false }} />
      <Tab.Screen name="Pay" component={PayReceiveScreen} options={{ title: "Pay/Receive", headerShown: false }} />
      <Tab.Screen name="Settings" component={SettingsScreen} options={{ title: "Settings", headerShown: false }} />
      <Tab.Screen name="Me" component={ProfileScreen} options={{ title: "Me", headerShown: false }} />
    </Tab.Navigator>
  );
}

/**
 * The signed-in app, with the assistant available over every screen.
 *
 * The sheet is held here rather than inside a screen so it survives tab changes: a customer who
 * opens it on Accounts, switches to Cards and comes back finds the same conversation still
 * there, with the screen behind it changed underneath.
 */
function SignedInApp() {
  const [careOpen, setCareOpen] = useState(false);
  const [route, setRoute] = useState("Home");

  // Registered while this shell is mounted so a notification tap can open the assistant, and
  // cleared on unmount so a tap after sign-out does nothing rather than reviving a dead screen.
  useEffect(() => {
    careOpener.open = () => setCareOpen(true);
    return () => {
      careOpener.open = null;
    };
  }, []);

  return (
    <View style={{ flex: 1 }}>
      <MainTabs onRouteChange={setRoute} />
      {/* Hidden only while the sheet is open: a button that opens what you are already
          looking at is clutter. */}
      <CareFab hidden={careOpen || route === "Pay"} onPress={() => setCareOpen(true)} />
      <CareSheet visible={careOpen} onClose={() => setCareOpen(false)} />
    </View>
  );
}

export default function App() {
  useEffect(() => onNotificationTap(() => careOpener.open?.()), []);

  return (
    <SafeAreaProvider>
      {/* The ground is white now, so the status bar needs dark content — the default light
          content is invisible against it. */}
      <StatusBar barStyle="dark-content" backgroundColor="transparent" translucent />
      <AuthProvider>
        <ApiKeyProvider>
          <NavigationContainer ref={navigationRef}>
            <AuthGate />
          </NavigationContainer>
        </ApiKeyProvider>
      </AuthProvider>
    </SafeAreaProvider>
  );
}

const styles = StyleSheet.create({
  centered: { flex: 1, justifyContent: "center", alignItems: "center" },
});
