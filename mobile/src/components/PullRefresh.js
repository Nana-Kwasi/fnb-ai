/**
 * Pull down to refresh — drawn by the app itself on iOS, so it always shows.
 *
 *   pull      a glass pill appears above the content: "Pull to refresh"
 *   past 70pt  "Release to refresh", the arrow turns
 *   release   the content stays lowered with "Refreshing…" and a spinner until the bank has
 *             answered, then "Updated" for a moment and the content settles back
 *
 * Usage:
 *   const pr = usePullRefresh(reload);
 *   <ScrollView {...pr.props}>{pr.indicator} …content… </ScrollView>
 *
 * Android keeps the system RefreshControl, which works reliably there.
 */
import React, { useCallback, useRef, useState } from "react";
import { ActivityIndicator, Platform, RefreshControl, StyleSheet, Text, View } from "react-native";
import { Ionicons } from "@expo/vector-icons";
import { brand } from "../theme";

const THRESHOLD = 70;
const HOLD = 64;

export function usePullRefresh(reload, { tint = brand.tealDeep } = {}) {
  const [phase, setPhase] = useState("idle"); // idle | pulling | armed | refreshing | done
  const phaseRef = useRef("idle");
  const set = (p) => {
    if (phaseRef.current !== p) {
      phaseRef.current = p;
      setPhase(p);
    }
  };

  const run = useCallback(async () => {
    set("refreshing");
    const started = Date.now();
    try {
      await reload?.();
    } catch {
      /* the screen shows its own error */
    }
    const left = 800 - (Date.now() - started);
    if (left > 0) await new Promise((r) => setTimeout(r, left));
    set("done");
    setTimeout(() => set("idle"), 700);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [reload]);

  if (Platform.OS !== "ios") {
    return {
      props: {
        refreshControl: (
          <RefreshControl refreshing={phase === "refreshing"} onRefresh={run} tintColor={tint} colors={[tint]} />
        ),
      },
      indicator: null,
    };
  }

  const busy = phase === "refreshing" || phase === "done";
  const props = {
    alwaysBounceVertical: true,
    scrollEventThrottle: 16,
    contentInset: { top: busy ? HOLD : 0 },
    onScroll: (e) => {
      if (busy) return;
      const pulled = -e.nativeEvent.contentOffset.y;
      set(pulled > THRESHOLD ? "armed" : pulled > 8 ? "pulling" : "idle");
    },
    onScrollEndDrag: (e) => {
      if (busy) return;
      if (-e.nativeEvent.contentOffset.y > THRESHOLD) run();
      else set("idle");
    },
  };

  const light = tint === "#FFFFFF";
  const indicator = (
    <View pointerEvents="none" style={[s.wrap, { opacity: phase === "idle" ? 0 : 1 }]}>
      <View style={[s.pill, light && s.pillDark]}>
        {phase === "refreshing" ? (
          <ActivityIndicator size="small" color={light ? "#FFFFFF" : brand.tealDeep} />
        ) : phase === "done" ? (
          <Ionicons name="checkmark-circle" size={18} color={light ? "#FFFFFF" : brand.tealDeep} />
        ) : (
          <Ionicons name="arrow-down" size={17} color={light ? "#FFFFFF" : brand.tealDeep}
            style={{ transform: [{ rotate: phase === "armed" ? "180deg" : "0deg" }] }} />
        )}
        <Text style={[s.text, light && { color: "#FFFFFF" }]}>
          {phase === "refreshing" ? "Refreshing…" : phase === "done" ? "Updated" : phase === "armed" ? "Release to refresh" : "Pull to refresh"}
        </Text>
      </View>
    </View>
  );

  return { props, indicator, refreshing: phase === "refreshing" };
}

const s = StyleSheet.create({
  wrap: { position: "absolute", top: -54, left: 0, right: 0, alignItems: "center" },
  pill: {
    flexDirection: "row", alignItems: "center", gap: 8, paddingHorizontal: 14, height: 36, borderRadius: 18,
    backgroundColor: "rgba(255,255,255,0.92)", borderWidth: 1, borderColor: "rgba(0,125,119,0.12)",
    shadowColor: "#00585A", shadowOpacity: 0.12, shadowRadius: 10, shadowOffset: { width: 0, height: 4 },
  },
  pillDark: { backgroundColor: "rgba(255,255,255,0.18)", borderColor: "rgba(255,255,255,0.4)" },
  text: { fontSize: 13, fontWeight: "600", color: brand.tealDeep },
});
