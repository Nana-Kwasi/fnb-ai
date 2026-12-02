import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Animated,
  Dimensions,
  Keyboard,
  Modal,
  PanResponder,
  Platform,
  Pressable,
  StyleSheet,
  Text,
  View,
} from "react-native";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import { brand, palette } from "../theme";
import CareTestScreen from "../screens/CareTestScreen";

/**
 * The assistant, over whatever the customer was already doing.
 *
 * Reached from a floating button rather than only the Support tab, because the moments a
 * customer needs help are the moments they are in the middle of something: a payment they are
 * unsure about, a card that has stopped working, a balance that looks wrong. Sending them to
 * another tab loses that context and, often, the thing they were halfway through.
 *
 * Sizing is the customer's choice, not ours. Three heights, reached by dragging the handle or
 * tapping it:
 *
 *   PEEK    just over half the screen, so the page behind stays visible and the conversation
 *           keeps its context
 *   TALL    the default, enough for a real exchange
 *   FULL    everything but the status bar, for reading a long reply or a statement
 *
 * Dragging down past PEEK closes it, which is what every sheet on the platform does and what a
 * thumb reaches for without thinking.
 */

const SNAP = { PEEK: 0.56, TALL: 0.82, FULL: 0.96 };
const ORDER = ["PEEK", "TALL", "FULL"];

export default function CareSheet({ visible, onClose }) {
  const insets = useSafeAreaInsets();
  const screenH = Dimensions.get("window").height;

  const [snap, setSnap] = useState("TALL");
  const heightFor = useCallback((key) => Math.round(screenH * SNAP[key]), [screenH]);

  // Animated so a drag feels continuous and a snap settles rather than jumping.
  const height = useRef(new Animated.Value(heightFor("TALL"))).current;
  const dragStart = useRef(heightFor("TALL"));

  useEffect(() => {
    if (visible) {
      setSnap("TALL");
      height.setValue(heightFor("TALL"));
    }
  }, [visible, height, heightFor]);

  const settle = useCallback(
    (key) => {
      setSnap(key);
      Animated.spring(height, {
        toValue: heightFor(key),
        useNativeDriver: false,
        bounciness: 2,
        speed: 14,
      }).start();
    },
    [height, heightFor],
  );

  const pan = useMemo(
    () =>
      PanResponder.create({
        onMoveShouldSetPanResponder: (_e, g) => Math.abs(g.dy) > 4,
        onPanResponderGrant: () => {
          // Dismiss the keyboard the moment a drag starts. Resizing the sheet while the
          // keyboard is animating fights the keyboard-avoiding view and the composer jumps.
          Keyboard.dismiss();
          height.stopAnimation((v) => {
            dragStart.current = v;
          });
        },
        onPanResponderMove: (_e, g) => {
          // Dragging down shrinks. Clamped a little beyond PEEK so the sheet can be pulled
          // past its smallest size to signal a close without snapping back first.
          const next = Math.min(
            heightFor("FULL"),
            Math.max(heightFor("PEEK") - 90, dragStart.current - g.dy),
          );
          height.setValue(next);
        },
        onPanResponderRelease: (_e, g) => {
          const current = dragStart.current - g.dy;
          if (current < heightFor("PEEK") - 40 || g.vy > 1.4) {
            onClose?.();
            return;
          }
          // Snap to whichever stop is nearest where the thumb let go.
          let best = ORDER[0];
          let bestGap = Infinity;
          for (const key of ORDER) {
            const gap = Math.abs(heightFor(key) - current);
            if (gap < bestGap) {
              bestGap = gap;
              best = key;
            }
          }
          settle(best);
        },
      }),
    [height, heightFor, onClose, settle],
  );

  /** Tapping the handle cycles up through the stops, then back to the smallest. */
  const cycle = () => {
    const i = ORDER.indexOf(snap);
    settle(ORDER[(i + 1) % ORDER.length]);
  };

  return (
    <Modal
      visible={visible}
      transparent
      animationType="slide"
      statusBarTranslucent
      onRequestClose={onClose}
    >
      <View style={styles.root}>
        {/* Tapping the page behind closes, which is the gesture people try first. */}
        <Pressable style={styles.backdrop} onPress={onClose} accessibilityLabel="Close assistant" />

        <Animated.View style={[styles.sheet, { height }]}>
          <View {...pan.panHandlers} style={styles.grabArea}>
            <Pressable onPress={cycle} hitSlop={12} style={styles.grabPress}>
              <View style={styles.grabber} />
            </Pressable>
          </View>

          <View style={styles.titleRow}>
            <View style={styles.titleLeft}>
              <Text style={styles.title}>Support</Text>
              <Text style={styles.subtitle}>
                {snap === "FULL" ? "Full screen" : snap === "TALL" ? "Drag to resize" : "Drag up for more"}
              </Text>
            </View>
            <Pressable onPress={onClose} hitSlop={10} style={styles.close}>
              <Text style={styles.closeText}>Done</Text>
            </Pressable>
          </View>

          <View style={styles.body}>
            {/* Nothing sits between the composer and the bottom of the sheet, so the chat's
                keyboard offset is the home-indicator inset and nothing more. Passing it in
                keeps that knowledge here, where the layout is, rather than in the chat. */}
            <CareTestScreen embedded bottomInset={insets.bottom} />
          </View>
        </Animated.View>
      </View>
    </Modal>
  );
}

const styles = StyleSheet.create({
  root: { flex: 1, justifyContent: "flex-end" },
  backdrop: { ...StyleSheet.absoluteFillObject, backgroundColor: "rgba(6,38,37,0.34)" },
  sheet: {
    backgroundColor: palette.bg1,
    borderTopLeftRadius: 26,
    borderTopRightRadius: 26,
    overflow: "hidden",
    shadowColor: brand.tealDeep,
    shadowOpacity: 0.22,
    shadowRadius: 26,
    shadowOffset: { width: 0, height: -8 },
    elevation: 22,
  },
  grabArea: { paddingTop: 8, paddingBottom: 2, alignItems: "center" },
  grabPress: { paddingVertical: 6, paddingHorizontal: 40 },
  grabber: {
    width: 42,
    height: 5,
    borderRadius: 3,
    backgroundColor: "rgba(0,125,119,0.30)",
  },
  titleRow: {
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "space-between",
    paddingHorizontal: 18,
    paddingBottom: 6,
  },
  titleLeft: { flex: 1 },
  title: { fontSize: 17, fontWeight: "700", color: "#0F2B2A", letterSpacing: -0.2 },
  subtitle: { fontSize: 11, color: "#7D9593", marginTop: 1 },
  close: { paddingHorizontal: 12, paddingVertical: 6, borderRadius: 14 },
  closeText: { fontSize: 15, fontWeight: "600", color: brand.tealDeep },
  body: { flex: 1 },
});
