/**
 * Bottom tabs: Home · Cards · [Pay] · Settings · Me.
 *
 * A white bar docked to the bottom edge with a raised round First National Bank button in the
 * middle for the thing customers open the app to do — move money. The active tab is marked by
 * colour and weight rather than a pill. "Me" is the customer's own initials, with an orange
 * dot while they have unread notifications.
 *
 * The bar sits in the layout rather than floating over it, so screens end above it and no list
 * loses its last row behind the bar.
 */
import React, { useCallback, useEffect, useState } from "react";
import { Pressable, StyleSheet, Text, View } from "react-native";
import { LinearGradient } from "expo-linear-gradient";
import { Ionicons } from "@expo/vector-icons";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import { useAuth } from "../context/AuthContext";
import { getNotifications } from "../api";
import { brand } from "../theme";
import { fx, initialsOf } from "./Fintech";

const ICONS = {
  Home: { on: "home", off: "home-outline" },
  Cards: { on: "card", off: "card-outline" },
  Settings: { on: "settings", off: "settings-outline" },
};

const ACTIVE = brand.tealDeep;
const IDLE = "#6F8B89";
const CENTER = 64;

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
      /* the dot is a nicety; a failed check just leaves it as it was */
    }
  }, [authHeader]);

  // On every tab change and once a minute, so reading notifications on one screen clears the
  // dot by the time the customer looks down.
  useEffect(() => {
    refreshUnread();
  }, [refreshUnread, state.index]);
  useEffect(() => {
    const t = setInterval(refreshUnread, 60000);
    return () => clearInterval(t);
  }, [refreshUnread]);

  return (
    <View style={[s.bar, { paddingBottom: Math.max(insets.bottom, 8) }]}>
      {state.routes.map((route, index) => {
        const { options } = descriptors[route.key];
        const focused = state.index === index;
        const label = options.tabBarLabel ?? options.title ?? route.name;
        const color = focused ? ACTIVE : IDLE;

        const onPress = () => {
          const event = navigation.emit({ type: "tabPress", target: route.key, canPreventDefault: true });
          if (!focused && !event.defaultPrevented) navigation.navigate(route.name);
        };

        if (route.name === "Pay") {
          return (
            <Pressable
              key={route.key}
              onPress={onPress}
              accessibilityRole="button"
              accessibilityLabel="Pay or transfer"
              accessibilityState={focused ? { selected: true } : {}}
              style={s.item}
            >
              <View style={s.centerLift}>
                <LinearGradient
                  colors={[fx.heroFrom, brand.teal, brand.tealDeep]}
                  start={{ x: 0, y: 0 }}
                  end={{ x: 1, y: 1 }}
                  style={s.center}
                >
                  <Text style={s.centerMark}>fnb</Text>
                </LinearGradient>
              </View>
              <Text style={[s.label, { color, fontWeight: focused ? "700" : "600" }]} numberOfLines={1}>
                Pay/Transfer
              </Text>
            </Pressable>
          );
        }

        return (
          <Pressable
            key={route.key}
            onPress={onPress}
            onLongPress={() => navigation.emit({ type: "tabLongPress", target: route.key })}
            accessibilityRole="button"
            accessibilityLabel={String(label)}
            accessibilityState={focused ? { selected: true } : {}}
            style={s.item}
          >
            {route.name === "Me" ? (
              <View style={[s.me, focused && s.meOn]}>
                <Text style={s.meText}>{initialsOf(user?.username, "ME").slice(0, 2)}</Text>
                {unread > 0 ? <View style={s.meDot} /> : null}
              </View>
            ) : (
              <Ionicons
                name={focused ? ICONS[route.name]?.on || "ellipse" : ICONS[route.name]?.off || "ellipse-outline"}
                size={25}
                color={color}
              />
            )}
            <Text style={[s.label, { color, fontWeight: focused ? "700" : "600" }]} numberOfLines={1}>
              {label}
            </Text>
          </Pressable>
        );
      })}
    </View>
  );
}

const s = StyleSheet.create({
  bar: {
    flexDirection: "row",
    alignItems: "flex-end",
    backgroundColor: "#FFFFFF",
    paddingTop: 8,
    borderTopWidth: StyleSheet.hairlineWidth,
    borderTopColor: "rgba(11,31,30,0.12)",
    shadowColor: "#0B1F1E",
    shadowOpacity: 0.06,
    shadowRadius: 12,
    shadowOffset: { width: 0, height: -4 },
    elevation: 12,
  },
  item: { flex: 1, alignItems: "center", justifyContent: "flex-end", gap: 4, minHeight: 52 },
  label: { fontSize: 12, letterSpacing: 0.1 },

  centerLift: {
    marginTop: -34,
    width: CENTER + 8,
    height: CENTER + 8,
    borderRadius: (CENTER + 8) / 2,
    backgroundColor: "#FFFFFF",
    alignItems: "center",
    justifyContent: "center",
    shadowColor: brand.tealDeep,
    shadowOpacity: 0.3,
    shadowRadius: 12,
    shadowOffset: { width: 0, height: 6 },
    elevation: 10,
  },
  center: {
    width: CENTER,
    height: CENTER,
    borderRadius: CENTER / 2,
    alignItems: "center",
    justifyContent: "center",
  },
  centerMark: { color: "#FFFFFF", fontSize: 22, fontWeight: "900", letterSpacing: -0.8, fontStyle: "italic" },

  me: {
    width: 27,
    height: 27,
    borderRadius: 14,
    backgroundColor: "#CFE7E5",
    alignItems: "center",
    justifyContent: "center",
  },
  meOn: { borderWidth: 2, borderColor: ACTIVE },
  meText: { fontSize: 11, fontWeight: "800", color: brand.tealDeep },
  meDot: {
    position: "absolute",
    top: -2,
    right: -3,
    width: 10,
    height: 10,
    borderRadius: 5,
    backgroundColor: brand.orange,
    borderWidth: 1.5,
    borderColor: "#FFFFFF",
  },
});
