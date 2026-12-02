import React, { useEffect, useRef, useState } from "react";
import { View, ActivityIndicator, StatusBar, StyleSheet } from "react-native";
import { NavigationContainer, createNavigationContainerRef } from "@react-navigation/native";
import { createBottomTabNavigator } from "@react-navigation/bottom-tabs";
import CareFab from "./src/components/CareFab";
import CareSheet from "./src/components/CareSheet";
import { SafeAreaProvider } from "react-native-safe-area-context";
import GlassTabBar from "./src/components/GlassTabBar";
import { Screen } from "./src/components/Glass";
import { palette } from "./src/theme";
import { ApiKeyProvider } from "./src/context/ApiKeyContext";
import { AuthProvider, useAuth } from "./src/context/AuthContext";
import SettingsScreen from "./src/screens/SettingsScreen";
import AccountsScreen from "./src/screens/AccountsScreen";
import CardsScreen from "./src/screens/CardsScreen";
import MoveMoneyScreen from "./src/screens/MoveMoneyScreen";
import ProfileScreen from "./src/screens/ProfileScreen";
import LoginScreen from "./src/screens/LoginScreen";
import RegisterScreen from "./src/screens/RegisterScreen";
import { onNotificationTap } from "./src/push";
import careOpener from "./src/careOpener";

const Tab = createBottomTabNavigator();

// Tapping "Your bank replied" has to land on the conversation it is about. The notification
// deliberately carries no message text — only identifiers — so opening the chat is where the
// customer actually reads what the agent said.
const navigationRef = createNavigationContainerRef();

function AuthGate() {
  const { user, loaded } = useAuth();
  const [authMode, setAuthMode] = useState("login");

  if (!loaded) {
    return (
      <Screen>
        <View style={styles.centered}>
          <ActivityIndicator size="large" color={palette.accent} />
        </View>
      </Screen>
    );
  }
  if (!user) {
    if (authMode === "register") {
      return <RegisterScreen onLogin={() => setAuthMode("login")} />;
    }
    return <LoginScreen onRegister={() => setAuthMode("register")} />;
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
      // The bar is rendered by us, not by the navigator: a floating translucent pill cannot be
      // expressed through tabBarStyle, and the header is transparent so screens can paint their
      // own backdrop right up under the status bar.
      tabBar={(props) => <GlassTabBar {...props} />}
      screenOptions={{
        headerTransparent: true,
        headerStyle: { backgroundColor: "transparent" },
        headerTintColor: palette.text,
        headerTitleStyle: { fontWeight: "700", fontSize: 17, letterSpacing: -0.2 },
        headerShadowVisible: false,
        sceneContainerStyle: { backgroundColor: palette.bg0 },
      }}
    >
      <Tab.Screen name="Accounts" component={AccountsScreen} options={{ title: "Accounts" }} />
      <Tab.Screen name="Pay" component={MoveMoneyScreen} options={{ title: "Move Money" }} />
      <Tab.Screen name="Cards" component={CardsScreen} options={{ title: "Cards" }} />
      <Tab.Screen name="Profile" component={ProfileScreen} options={{ title: "Profile" }} />
      <Tab.Screen name="Settings" component={SettingsScreen} options={{ title: "Settings" }} />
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
      <CareFab hidden={careOpen} onPress={() => setCareOpen(true)} />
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
