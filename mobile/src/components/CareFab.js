import React, { useEffect, useRef } from "react";
import { Animated, Easing, Platform, Pressable, StyleSheet, Text, View } from "react-native";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import { brand } from "../theme";

/**
 * The button that opens the assistant, wherever the customer happens to be.
 *
 * It sits above the tab bar rather than in it, because the assistant is not a destination the
 * way Accounts and Cards are — it is something you reach for without leaving what you are
 * doing. A customer looking at a payment they do not recognise should be able to ask about it
 * from that screen, with the payment still in front of them.
 *
 * Deliberately restrained: no bounce loop, no unread badge invented for effect. It pulses once
 * on mount so it is noticed, then holds still. A control that never stops moving becomes
 * something the eye learns to skip.
 */
export default function CareFab({ onPress, hidden = false }) {
  const insets = useSafeAreaInsets();
  const scale = useRef(new Animated.Value(0.8)).current;
  const press = useRef(new Animated.Value(1)).current;

  useEffect(() => {
    Animated.sequence([
      Animated.timing(scale, {
        toValue: 1.06,
        duration: 260,
        easing: Easing.out(Easing.quad),
        useNativeDriver: true,
      }),
      Animated.spring(scale, { toValue: 1, useNativeDriver: true, bounciness: 6 }),
    ]).start();
  }, [scale]);

  if (hidden) return null;

  // Clear of the floating tab bar and the home indicator, so it never overlaps either.
  const bottom = (Platform.OS === "ios" ? 96 : 84) + Math.max(insets.bottom - 8, 0);

  return (
    <Animated.View
      pointerEvents="box-none"
      style={[styles.wrap, { bottom, transform: [{ scale }] }]}
    >
      <Animated.View style={{ transform: [{ scale: press }] }}>
        <Pressable
          onPress={onPress}
          onPressIn={() =>
            Animated.spring(press, { toValue: 0.92, useNativeDriver: true, speed: 40 }).start()
          }
          onPressOut={() =>
            Animated.spring(press, { toValue: 1, useNativeDriver: true, speed: 30 }).start()
          }
          accessibilityRole="button"
          accessibilityLabel="Ask the assistant"
          style={styles.button}
        >
          <View style={styles.inner}>
            {/* A speech mark rather than a robot: the customer is starting a conversation,
                not summoning a machine. */}
            <Text style={styles.glyph}>💬</Text>
          </View>
        </Pressable>
      </Animated.View>
    </Animated.View>
  );
}

const styles = StyleSheet.create({
  wrap: { position: "absolute", right: 18, zIndex: 40 },
  button: {
    width: 56,
    height: 56,
    borderRadius: 28,
    backgroundColor: brand.tealDeep,
    alignItems: "center",
    justifyContent: "center",
    shadowColor: brand.tealDeep,
    shadowOpacity: 0.36,
    shadowRadius: 14,
    shadowOffset: { width: 0, height: 6 },
    elevation: 10,
  },
  inner: { alignItems: "center", justifyContent: "center" },
  glyph: { fontSize: 23, lineHeight: 28 },
});
