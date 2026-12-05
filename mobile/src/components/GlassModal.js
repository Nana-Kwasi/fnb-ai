/**
 * A frosted bottom panel: blurred backdrop, glass sheet, handle, title and a round close button.
 * Used for anything that is a quick look or a short task over the current screen.
 */
import React from "react";
import { KeyboardAvoidingView, Modal, Platform, Pressable, ScrollView, StyleSheet, Text, View } from "react-native";
import { BlurView } from "expo-blur";
import { Ionicons } from "@expo/vector-icons";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import { GlassSheetBg } from "./Glass";
import { fx } from "./Fintech";

export default function GlassModal({ visible, title, subtitle, onClose, children, footer, maxHeight = "90%" }) {
  const insets = useSafeAreaInsets();
  return (
    <Modal visible={visible} transparent animationType="slide" onRequestClose={onClose}>
      <KeyboardAvoidingView style={s.root} behavior={Platform.OS === "ios" ? "padding" : undefined}>
        <Pressable style={s.backdrop} onPress={onClose} accessibilityLabel="Close">
          <BlurView intensity={16} tint="dark" style={StyleSheet.absoluteFill} />
        </Pressable>
        <View style={[s.sheet, { maxHeight, paddingBottom: insets.bottom + 12 }]}>
          <GlassSheetBg radius={30} />
          <View style={s.handle} />
          <View style={s.head}>
            <View style={{ flex: 1 }}>
              <Text style={s.title}>{title}</Text>
              {subtitle ? <Text style={s.sub}>{subtitle}</Text> : null}
            </View>
            <Pressable onPress={onClose} hitSlop={10} style={s.close} accessibilityLabel="Close">
              <Ionicons name="close" size={18} color={fx.ink} />
            </Pressable>
          </View>
          <ScrollView contentContainerStyle={{ paddingHorizontal: 18, paddingBottom: 8 }} keyboardShouldPersistTaps="handled"
            showsVerticalScrollIndicator={false}>
            {children}
          </ScrollView>
          {footer ? <View style={{ paddingHorizontal: 18, paddingTop: 10 }}>{footer}</View> : null}
        </View>
      </KeyboardAvoidingView>
    </Modal>
  );
}

const s = StyleSheet.create({
  root: { flex: 1, justifyContent: "flex-end" },
  backdrop: { ...StyleSheet.absoluteFillObject, backgroundColor: "rgba(6,38,37,0.25)" },
  sheet: { borderTopLeftRadius: 30, borderTopRightRadius: 30, paddingTop: 10 },
  handle: { alignSelf: "center", width: 42, height: 5, borderRadius: 3, backgroundColor: "rgba(0,125,119,0.25)", marginBottom: 8 },
  head: { flexDirection: "row", alignItems: "center", paddingHorizontal: 20, paddingBottom: 10, gap: 12 },
  title: { fontSize: 19, fontWeight: "700", color: fx.ink },
  sub: { fontSize: 13, color: fx.inkSoft, marginTop: 2 },
  close: {
    width: 36, height: 36, borderRadius: 18, alignItems: "center", justifyContent: "center",
    backgroundColor: "rgba(255,255,255,0.85)", borderWidth: 1, borderColor: "rgba(0,125,119,0.1)",
  },
});
