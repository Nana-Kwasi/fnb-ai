/**
 * Bottom tabs: Home · Cards · [Pay/Receive] · Settings · Me.
 *
 * A floating frosted-glass bar lifted off the bottom edge, with the middle button drawn in First
 * National Bank's roundel style — teal ring, white gap, orange disc — and "fnb" kept inside it.
 * The active tab gets a soft teal capsule behind its icon. "Me" is the customer's initials, with
 * an orange dot while there are unread notifications.
 *
 * A screen can hide the bar (full-screen camera, keypad) with
 * navigation.setOptions({ tabBarHidden: true }).
 */
import React, { useCallback, useEffect, useState } from "react";
import { Platform, Pressable, StyleSheet, Text, View } from "react-native";
import { BlurView } from "expo-blur";
import { Ionicons } from "@expo/vector-icons";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import { useAuth } from "../context/AuthContext";
import { getNotifications } from "../api";
import { brand } from "../theme";
import { initialsOf } from "./Fintech";

const ICONS = {
  Home: { on: "home", off: "home-outline" },
  Cards: { on: "card", off: "card-outline" },
  Settings: { on: "settings", off: "settings-outline" },
};

const ACTIVE = brand.tealDeep;
const IDLE = "#7A9492";
const CENTER = 62;

/** Extra bottom padding a scroll view needs so its last row clears the floating bar. */
export const TAB_CLEARANCE = 120;

export default function FnbTabBar({ state, descriptors, navigation }) {
  const insets = useSafeAreaInsets();
  const { user, authHeader } = useAuth();
  const [unread, setUnread] = useState(0);

  const refreshUnread = useCallback(async () => {
    if (!authHeader) return;
    try {
      const d = await getNotifications(authHeader, { limit: 1 });
      setUnread(Number(d.unread || 0));
    } catch {
      /* the dot is a nicety */
    }
  }, [authHeader]);
  useEffect(() => {
    refreshUnread();
  }, [refreshUnread, state.index]);
  useEffect(() => {
    const t = setInterval(refreshUnread, 60000);
    return () => clearInterval(t);
  }, [refreshUnread]);

  const focusedOptions = descriptors[state.routes[state.index].key]?.options || {};
  if (focusedOptions.tabBarHidden) return null;

  return (
    <View pointerEvents="box-none" style={[s.dock, { bottom: Math.max(insets.bottom - 6, 10) }]}>
      <View style={s.bar}>
        <View style={s.glassClip}>
          <BlurView intensity={Platform.OS === "android" ? 30 : 70} tint="light" style={StyleSheet.absoluteFill} />
          <View style={[StyleSheet.absoluteFill, s.glassTint]} />
        </View>
        {state.routes.map((route, index) => {
          const { options } = descriptors[route.key];
          const focused = state.index === index;
          const label = options.tabBarLabel ?? options.title ?? route.name;
          const color = focused ? ACTIVE : IDLE;
          const onPress = () => {
            const event = navigation.emit({ type: "tabPress", target: route.key, canPreventDefault: true });
            if (!event.defaultPrevented) {
              // Tapping Pay/Receive again returns it to its first screen.
              navigation.navigate(route.name, focused && route.name === "Pay" ? { reset: Date.now() } : undefined);
            }
          };

          if (route.name === "Pay") {
            return (
              <Pressable key={route.key} onPress={onPress} accessibilityRole="button"
                accessibilityLabel="Pay or receive" accessibilityState={focused ? { selected: true } : {}} style={s.item}>
                <View style={s.centerLift}>
                  <View style={s.ring}>
                    <View style={s.gap}>
                      <View style={s.disc}>
                        <Text style={s.centerMark}>fnb</Text>
                      </View>
                    </View>
                  </View>
                </View>
                <Text style={[s.label, { color, fontWeight: focused ? "800" : "600" }]} numberOfLines={1}>
                  Pay/Receive
                </Text>
              </Pressable>
            );
          }

          return (
            <Pressable key={route.key} onPress={onPress}
              onLongPress={() => navigation.emit({ type: "tabLongPress", target: route.key })}
              accessibilityRole="button" accessibilityLabel={String(label)}
              accessibilityState={focused ? { selected: true } : {}} style={s.item}>
              <View style={[s.iconPill, focused && s.iconPillOn]}>
                {route.name === "Me" ? (
                  <View style={[s.me, focused && s.meOn]}>
                    <Text style={[s.meText, focused && { color: "#FFFFFF" }]}>{initialsOf(user?.username, "ME").slice(0, 2)}</Text>
                    {unread > 0 ? <View style={s.meDot} /> : null}
                  </View>
                ) : (
                  <Ionicons name={focused ? ICONS[route.name]?.on : ICONS[route.name]?.off} size={22} color={color} />
                )}
              </View>
              <Text style={[s.label, { color, fontWeight: focused ? "800" : "600" }]} numberOfLines={1}>{label}</Text>
            </Pressable>
          );
        })}
      </View>
    </View>
  );
}

const s = StyleSheet.create({
  dock: { position: "absolute", left: 12, right: 12 },
  bar: {
    flexDirection: "row",
    alignItems: "flex-end",
    height: 72,
    paddingBottom: 9,
    borderRadius: 30,
    shadowColor: "#00585A",
    shadowOpacity: 0.2,
    shadowRadius: 24,
    shadowOffset: { width: 0, height: 12 },
    elevation: 16,
  },
  glassClip: {
    ...StyleSheet.absoluteFillObject,
    borderRadius: 30,
    overflow: "hidden",
    borderWidth: 1,
    borderColor: "rgba(255,255,255,0.95)",
  },
  glassTint: { backgroundColor: "rgba(255,255,255,0.72)" },
  item: { flex: 1, alignItems: "center", justifyContent: "flex-end", gap: 3 },
  label: { fontSize: 11, letterSpacing: 0.1 },
  iconPill: { width: 46, height: 30, borderRadius: 15, alignItems: "center", justifyContent: "center" },
  iconPillOn: { backgroundColor: "rgba(0,169,172,0.13)" },

  centerLift: {
    marginTop: -40,
    marginBottom: 1,
    width: CENTER + 10,
    height: CENTER + 10,
    borderRadius: (CENTER + 10) / 2,
    backgroundColor: "rgba(255,255,255,0.95)",
    alignItems: "center",
    justifyContent: "center",
    shadowColor: "#00585A",
    shadowOpacity: 0.28,
    shadowRadius: 14,
    shadowOffset: { width: 0, height: 8 },
    elevation: 12,
  },
  ring: {
    width: CENTER,
    height: CENTER,
    borderRadius: CENTER / 2,
    backgroundColor: "#00A9AC",
    alignItems: "center",
    justifyContent: "center",
  },
  gap: {
    width: CENTER - 13,
    height: CENTER - 13,
    borderRadius: (CENTER - 13) / 2,
    backgroundColor: "#FFFFFF",
    alignItems: "center",
    justifyContent: "center",
  },
  disc: {
    width: CENTER - 17,
    height: CENTER - 17,
    borderRadius: (CENTER - 17) / 2,
    backgroundColor: "#FA9D1E",
    alignItems: "center",
    justifyContent: "center",
  },
  centerMark: { color: "#0B0B0B", fontSize: 17, fontWeight: "900", letterSpacing: -0.6, fontStyle: "italic", marginTop: -1 },

  me: {
    width: 26, height: 26, borderRadius: 13, backgroundColor: "#CFE7E5", alignItems: "center", justifyContent: "center",
  },
  meOn: { backgroundColor: ACTIVE },
  meText: { fontSize: 10.5, fontWeight: "800", color: brand.tealDeep },
  meDot: {
    position: "absolute", top: -2, right: -3, width: 10, height: 10, borderRadius: 5,
    backgroundColor: brand.orange, borderWidth: 1.5, borderColor: "#FFFFFF",
  },
});
