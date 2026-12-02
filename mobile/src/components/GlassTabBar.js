/**
 * The floating tab bar.
 *
 * It sits lifted off the bottom edge rather than welded to it, so the glass has something to
 * float over and the content scrolls visibly underneath — which is the whole point of a
 * translucent bar. A bar flush to the edge with a hard top border is just a footer.
 *
 * The lift is paid for elsewhere: every scroll view adds SCROLL_BOTTOM_INSET so its last row
 * clears the bar. Getting that wrong is the classic floating-tab-bar bug — the final item in
 * a list becomes permanently unreachable, which nobody notices until a customer cannot tap the
 * oldest transaction.
 *
 * Safe-area inset is added to the lift rather than replacing it, so it clears the home
 * indicator on a notched phone and still floats on a device without one.
 */
import React from "react";
import { Platform, Pressable, StyleSheet, Text, View } from "react-native";
import { BlurView } from "expo-blur";
import { Ionicons } from "@expo/vector-icons";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import { palette, radius, shadow, TAB_BAR_HEIGHT, TAB_BAR_LIFT, type } from "../theme";

const ICONS = {
  Home: { on: "wallet", off: "wallet-outline" },
  Pay: { on: "swap-vertical", off: "swap-vertical-outline" },
  Accounts: { on: "wallet", off: "wallet-outline" },
  Cards: { on: "card", off: "card-outline" },
  Profile: { on: "person", off: "person-outline" },
  Settings: { on: "settings", off: "settings-outline" },
};

export default function GlassTabBar({ state, descriptors, navigation }) {
  const insets = useSafeAreaInsets();
  return (
    <View
      style={[
        styles.wrap,
        shadow.float,
        { bottom: TAB_BAR_LIFT + Math.max(insets.bottom - 8, 0) },
      ]}
      pointerEvents="box-none"
    >
      <View style={styles.bar}>
        <BlurView
          intensity={Platform.OS === "android" ? 30 : 70}
          tint="light"
          style={StyleSheet.absoluteFill}
        />
        <View style={styles.tint} />
        <View pointerEvents="none" style={styles.sheen} />

        {state.routes.map((route, index) => {
          const { options } = descriptors[route.key];
          const focused = state.index === index;
          const icons = ICONS[route.name] || { on: "ellipse", off: "ellipse-outline" };
          const label = options.tabBarLabel ?? options.title ?? route.name;

          const onPress = () => {
            const event = navigation.emit({
              type: "tabPress",
              target: route.key,
              canPreventDefault: true,
            });
            if (!focused && !event.defaultPrevented) navigation.navigate(route.name);
          };

          return (
            <Pressable
              key={route.key}
              accessibilityRole="button"
              accessibilityState={focused ? { selected: true } : {}}
              accessibilityLabel={options.tabBarAccessibilityLabel ?? String(label)}
              onPress={onPress}
              onLongPress={() =>
                navigation.emit({ type: "tabLongPress", target: route.key })
              }
              style={styles.item}
            >
              {/* The active pill sits behind the icon rather than under the label, so the
                  selected tab reads at a glance without the labels having to shout. */}
              {focused && <View style={styles.activePill} />}
              <Ionicons
                name={focused ? icons.on : icons.off}
                size={focused ? 23 : 21}
                color={focused ? palette.accentDeep : palette.textFaint}
              />
              <Text
                numberOfLines={1}
                style={[
                  styles.label,
                  { color: focused ? palette.accentDeep : palette.textFaint },
                ]}
              >
                {label}
              </Text>
            </Pressable>
          );
        })}
      </View>
    </View>
  );
}

const styles = StyleSheet.create({
  wrap: { position: "absolute", left: 14, right: 14 },
  bar: {
    height: TAB_BAR_HEIGHT,
    flexDirection: "row",
    alignItems: "center",
    borderRadius: radius.xl,
    overflow: "hidden",
    borderWidth: 1,
    borderColor: palette.glassBorder,
  },
  tint: { ...StyleSheet.absoluteFillObject, backgroundColor: "rgba(255,255,255,0.78)" },
  // Brand hairline rather than a white sheen — see Glass.js for why white-on-white needs it.
  sheen: {
    position: "absolute",
    top: 0, left: 0, right: 0, bottom: 0,
    borderRadius: radius.xl,
    borderWidth: 1,
    borderColor: "rgba(0,169,160,0.16)",
  },
  item: { flex: 1, alignItems: "center", justifyContent: "center", gap: 3, paddingTop: 2 },
  activePill: {
    position: "absolute",
    top: 6,
    width: 46,
    height: 30,
    borderRadius: radius.pill,
    backgroundColor: "rgba(0,169,160,0.14)",
  },
  label: { ...type.micro, fontSize: 10 },
});
