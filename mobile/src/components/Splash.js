/**
 * The opening screen: First National Bank's roundel on teal, gently breathing while the app
 * gets ready. iOS shows a still copy of the same picture (assets/splash-logo.png) the instant
 * the app is tapped; this takes over without a jump and animates it.
 */
import React, { useEffect, useRef } from "react";
import { Animated, Easing, StatusBar, StyleSheet, Text, useWindowDimensions, View } from "react-native";
import Svg, { Circle, Path } from "react-native-svg";
import { FNB_LOGO_PATHS } from "./FnbLogo";

export const SPLASH_TEAL = "#66CFD1";

export default function Splash({ label = "Loading" }) {
  const { width } = useWindowDimensions();
  const halo = Math.min(width * 0.78, 340);
  const logo = halo * (27.2 / 46);
  const breath = useRef(new Animated.Value(0)).current;

  useEffect(() => {
    // Hand over from the native splash only once this screen is drawn.
    try {
      require("expo-splash-screen").hideAsync().catch(() => {});
    } catch {
      /* not available — nothing to hide */
    }
    const loop = Animated.loop(
      Animated.sequence([
        Animated.timing(breath, { toValue: 1, duration: 1400, easing: Easing.inOut(Easing.sin), useNativeDriver: true }),
        Animated.timing(breath, { toValue: 0, duration: 1400, easing: Easing.inOut(Easing.sin), useNativeDriver: true }),
      ]),
    );
    loop.start();
    return () => loop.stop();
  }, [breath]);

  const haloScale = breath.interpolate({ inputRange: [0, 1], outputRange: [1, 1.1] });
  const haloOpacity = breath.interpolate({ inputRange: [0, 1], outputRange: [1, 0.55] });
  const logoScale = breath.interpolate({ inputRange: [0, 1], outputRange: [1, 1.04] });

  return (
    <View style={s.root}>
      <StatusBar barStyle="light-content" />
      <View style={s.middle}>
        <View style={{ width: halo, height: halo, alignItems: "center", justifyContent: "center" }}>
          <Animated.View
            style={[s.halo, { width: halo, height: halo, borderRadius: halo / 2, opacity: haloOpacity, transform: [{ scale: haloScale }] }]}
          />
          <Animated.View style={{ transform: [{ scale: logoScale }] }}>
            <Svg width={logo} height={logo} viewBox="2.9 2.9 27.2 27.2">
              <Circle cx="16.5" cy="16.5" r="13.6" fill="#FFFFFF" />
              {FNB_LOGO_PATHS.slice(1).map(([d, fill], i) => <Path key={i} d={d} fill={fill} />)}
            </Svg>
          </Animated.View>
        </View>
        <Text style={s.loading}>{label}</Text>
      </View>
      <Text style={s.legal}>
        First National Bank Ghana Limited, a member of the FirstRand Group.{"\n"}Licensed and regulated by the Bank of Ghana.
      </Text>
    </View>
  );
}

const s = StyleSheet.create({
  root: { flex: 1, backgroundColor: SPLASH_TEAL, alignItems: "center" },
  middle: { flex: 1, alignItems: "center", justifyContent: "center" },
  halo: { position: "absolute", backgroundColor: "rgba(255,255,255,0.32)" },
  loading: { marginTop: 56, color: "#FFFFFF", fontSize: 30, fontWeight: "700", letterSpacing: 0.2 },
  legal: { color: "rgba(255,255,255,0.92)", fontSize: 12, textAlign: "center", lineHeight: 17, paddingHorizontal: 30, marginBottom: 44 },
});
