import React, { useEffect, useRef } from "react";
import { Animated, Easing, View } from "react-native";
import Svg, { Circle, Defs, G, LinearGradient, Path, Rect, Stop } from "react-native-svg";

// The assistant's face, drawn rather than imported.
//
// A PNG would have been one line, and wrong: the mark has three parts that are supposed to *move*
// while the assistant is working — the ring sweeps, the three dots fill in turn, the eyes breathe.
// Flattened to a bitmap those become one static picture, and the only way back is to overlay
// animated elements on top of a drawing of the same elements, which never quite lines up. As
// vectors each part is addressable, it stays sharp at every size from a 28px chat avatar to a
// splash screen, and it costs a few kilobytes instead of a few hundred.
//
// The animation exists to answer one question the customer is actually asking — "is this thing
// still working?" — so it runs only while that question is live. When the assistant is idle the
// same face renders completely still. A ring that spins forever stops meaning anything.

const AnimatedG = Animated.createAnimatedComponent(G);
const AnimatedCircle = Animated.createAnimatedComponent(Circle);

// Drawn on a 100×100 grid and scaled by the caller, so every measurement below is a percentage of
// the avatar in disguise.
const VB = 100;

const TEAL = "#00A9A0";
const CYAN = "#7FD8D2";
const AMBER = "#F58220";
const SHELL_LIGHT = "#ffffff";
const SHELL_SHADE = "#E3EFED";
const SCREEN = "#0F2B2A";
const DOT_IDLE = "#8AA5A3";

export default function BotAvatar({ size = 32, active = false, style }) {
  // One driver per behaviour, so they can start and stop independently.
  const spin = useRef(new Animated.Value(0)).current;
  const pulse = useRef(new Animated.Value(0)).current;
  const dots = useRef([0, 1, 2].map(() => new Animated.Value(0.25))).current;

  useEffect(() => {
    if (!active) {
      // Return to the resting state rather than freezing mid-sweep: a ring stopped at a random
      // angle reads as an interface that crashed halfway through something.
      spin.stopAnimation(() => spin.setValue(0));
      pulse.stopAnimation(() => pulse.setValue(0));
      dots.forEach((d) => d.stopAnimation(() => d.setValue(0.25)));
      return undefined;
    }

    const ring = Animated.loop(
      Animated.timing(spin, {
        toValue: 1,
        duration: 2600, // slow enough to read as considered rather than busy
        easing: Easing.linear,
        useNativeDriver: true,
      })
    );

    const breathe = Animated.loop(
      Animated.sequence([
        Animated.timing(pulse, {
          toValue: 1,
          duration: 1100,
          easing: Easing.inOut(Easing.quad),
          useNativeDriver: true,
        }),
        Animated.timing(pulse, {
          toValue: 0,
          duration: 1100,
          easing: Easing.inOut(Easing.quad),
          useNativeDriver: true,
        }),
      ])
    );

    // One after another, then round again. The stagger is what makes it read as progress; three
    // dots pulsing in unison reads as a warning light.
    const step = (value, delay) =>
      Animated.sequence([
        Animated.delay(delay),
        Animated.timing(value, {
          toValue: 1,
          duration: 260,
          easing: Easing.out(Easing.quad),
          useNativeDriver: true,
        }),
        Animated.timing(value, {
          toValue: 0.25,
          duration: 460,
          easing: Easing.in(Easing.quad),
          useNativeDriver: true,
        }),
      ]);
    const marching = Animated.loop(
      Animated.parallel([step(dots[0], 0), step(dots[1], 180), step(dots[2], 360)])
    );

    ring.start();
    breathe.start();
    marching.start();
    return () => {
      ring.stop();
      breathe.stop();
      marching.stop();
    };
  }, [active, spin, pulse, dots]);

  const rotate = spin.interpolate({ inputRange: [0, 1], outputRange: ["0deg", "360deg"] });
  // Kept shallow on purpose. The brief asked for subtle, and an avatar sitting beside text is read
  // in peripheral vision — anything stronger pulls the eye off the words being streamed.
  const eyeOpacity = pulse.interpolate({ inputRange: [0, 1], outputRange: [0.75, 1] });
  const haloOpacity = pulse.interpolate({ inputRange: [0, 1], outputRange: [0, 0.28] });

  return (
    <View style={[{ width: size, height: size }, style]}>
      <Svg width={size} height={size} viewBox={`0 0 ${VB} ${VB}`}>
        <Defs>
          <LinearGradient id="shell" x1="0" y1="0" x2="0" y2="1">
            <Stop offset="0" stopColor={SHELL_LIGHT} />
            <Stop offset="1" stopColor={SHELL_SHADE} />
          </LinearGradient>
        </Defs>

        {/* The ring. Two arcs of one circle: a long teal sweep and a short amber one, drawn with
            dash offsets so there is a single stroke to rotate rather than two shapes to keep in
            step with each other. r=42 → circumference ≈ 263.9. */}
        <AnimatedG
          style={{ transform: [{ rotate }] }}
          originX={VB / 2}
          originY={VB / 2}
        >
          <Circle
            cx={VB / 2}
            cy={VB / 2}
            r={42}
            stroke={TEAL}
            strokeWidth={5}
            fill="none"
            strokeLinecap="round"
            strokeDasharray="196 68"
            strokeDashoffset={0}
          />
          <Circle
            cx={VB / 2}
            cy={VB / 2}
            r={42}
            stroke={AMBER}
            strokeWidth={5}
            fill="none"
            strokeLinecap="round"
            strokeDasharray="62 202"
            strokeDashoffset={-198}
          />
        </AnimatedG>

        {/* A soft halo behind the head, brightening on the breath. This is the "glow" — done as a
            wide, very transparent stroke because a real blur filter is expensive on Android and
            unsupported in older react-native-svg. */}
        <AnimatedCircle
          cx={VB / 2}
          cy={54}
          r={26}
          fill={CYAN}
          opacity={active ? haloOpacity : 0}
        />

        {/* Antenna */}
        <Rect x={48.6} y={26} width={2.8} height={12} rx={1.4} fill={TEAL} />
        <Circle cx={50} cy={23} r={5.4} fill={TEAL} />

        {/* Ears */}
        <Circle cx={26} cy={56} r={7.5} fill={CYAN} opacity={0.9} />
        <Circle cx={74} cy={56} r={7.5} fill={CYAN} opacity={0.9} />

        {/* Head */}
        <Rect x={25} y={38} width={50} height={38} rx={15} fill="url(#shell)" />
        {/* Face screen */}
        <Rect x={32} y={45} width={36} height={24} rx={10} fill={SCREEN} />

        {/* Eyes and smile: the parts that read as "alive", so they carry the breath. */}
        <AnimatedG opacity={active ? eyeOpacity : 1}>
          <Circle cx={42.5} cy={55.5} r={3.6} fill={CYAN} />
          <Circle cx={57.5} cy={55.5} r={3.6} fill={CYAN} />
          <Path
            d="M44 62.4 Q50 66.6 56 62.4"
            stroke={CYAN}
            strokeWidth={2.4}
            strokeLinecap="round"
            fill="none"
          />
        </AnimatedG>

        {/* The three dots. Opacity is animated rather than colour because opacity is one of the
            few properties the native driver can handle off the JS thread — which is exactly where
            this needs to run, since the JS thread is busy parsing the stream it is reporting on. */}
        {[41, 50, 59].map((cx, i) => (
          <AnimatedCircle
            key={cx}
            cx={cx}
            cy={83}
            r={3.1}
            fill={active ? CYAN : DOT_IDLE}
            opacity={active ? dots[i] : 0.55}
          />
        ))}
      </Svg>
    </View>
  );
}
