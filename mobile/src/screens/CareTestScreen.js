import React, { useState, useRef, useEffect, useContext, useCallback } from "react";
import {
  View,
  Text,
  TextInput,
  TouchableOpacity,
  StyleSheet,
  ScrollView,
  Alert,
  KeyboardAvoidingView,
  Modal,
  Platform,
  Linking,
  Animated,
  Easing,
} from "react-native";
import { useSafeAreaInsets } from "react-native-safe-area-context";
import { BottomTabBarHeightContext } from "@react-navigation/bottom-tabs";
import { useApiKey } from "../context/ApiKeyContext";
import { useAuth } from "../context/AuthContext";
import { careChatStream, careCurrentSession, careMessages, careSessionMessages } from "../api";
import { registerForPush } from "../push";
import BotAvatar from "../components/BotAvatar";
import VoiceDock from "../components/VoiceDock";
import Svg, { Path as SvgPath, Rect as SvgRect } from "react-native-svg";
import RichText from "../components/RichText";
import PrivacyPolicyScreen from "./PrivacyPolicyScreen";
import * as SecureStore from "expo-secure-store";
import { Screen } from "../components/Glass";
import { SCROLL_BOTTOM_INSET } from "../theme";
import { takeCareDraft } from "../careOpener";

// ── Reveal pacing ───────────────────────────────────────────────────────────────────────────
// The server sends the reply as fast as it can, which is not the speed anyone wants to read it
// at: a scripted answer arrives as ~30 deltas inside one second, and an LLM turn sits silent
// for several seconds and then lands almost whole. Both paint as a wall of text appearing at
// once. XHR compounds it by handing over several SSE frames per progress tick.
//
// How fast text *arrives* is a transport detail; how it is *revealed* is a presentation choice,
// so the pacing lives here rather than as sleeps in the API — which would slow every other
// consumer of /care/chat/stream down to reading speed for no reason.
const REVEAL_TICK_MS = 20;
// One character is the slowest the tail is ever allowed to go. At the tick above that is a
// floor of ~36 characters a second, which is about the pace of someone typing an answer they
// already know. The floor was 2 — twice reading speed — and it governed every short reply,
// which is why the assistant appeared to blurt.
const REVEAL_MIN_CHARS = 2;
// Each tick takes this fraction of whatever is still waiting, with the floor above, so the
// type-out starts brisk and settles — and long replies speed up instead of trickling.
//
// Retuned after testing on a physical handset, where the earlier pacing read as sluggish: a
// long branch list took eight seconds to finish drawing and the customer was waiting on text
// that had already arrived. Simulated across the current constants: a 40-character line takes
// 0.4s, a 120-character answer 1.1s, the 420-character branch list 2.1s, and a 3,000-character
// statement 3.8s — roughly half the previous 1.1 / 2.6 / 4.5 / 7.9, and still well short of
// the blurt these constants exist to prevent. The multiplier is
// deliberately even across lengths: slowing only the short replies would leave the long ones
// still racing, and slowing everything by the same factor as the shortest would make a
// statement take a quarter of a minute to finish drawing.
const REVEAL_TARGET_MS = 900;
const REVEAL_TICKS_PER_PASS = Math.max(1, Math.round(REVEAL_TARGET_MS / REVEAL_TICK_MS));

// How long a progress line stays up before the next one replaces it.
//
// The server reports a real step each time one finishes, and for a small statement the whole
// build — read the period, query the rows, lay out the document, sign the link — lands inside
// about a tenth of a second. Six labels through a single slot that fast is one flicker, so the
// customer learns nothing from work that genuinely happened. Queueing them and holding each for a
// readable beat is the same separation as the reveal buffer above: the server says what happened
// as fast as it can, the client decides how it is shown. It is NOT padding — no step is invented
// and nothing waits on this; a slow step simply keeps its own line up for longer.
const STATUS_MIN_MS = 450;

// Restoring the transcript is worth retrying: the backend being briefly unavailable is the one
// case where the customer's history exists and the screen shows nothing. Linear backoff over
// roughly half a minute, then stop — beyond that something is wrong that a retry will not fix,
// and the customer can pull the screen again.
const RESTORE_RETRY_MS = 1500;
const RESTORE_MAX_ATTEMPTS = 6;

// The server's ceiling. A transcript is read from the bottom, so the cost of asking for more
// than is needed is one larger response on open; the cost of asking for too few is a
// conversation that appears to begin in the middle.
const HISTORY_LIMIT = 200;

const nowIso = () => new Date().toISOString();

/** 1 for identical strings, 0 for nothing in common (Levenshtein, normalised by length). */
const similarity = (a, b) => {
  if (!a || !b) return 0;
  const m = a.length;
  const n = b.length;
  let prev = Array.from({ length: n + 1 }, (_, j) => j);
  for (let i = 1; i <= m; i += 1) {
    const cur = [i];
    for (let j = 1; j <= n; j += 1) {
      cur[j] = Math.min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (a[i - 1] === b[j - 1] ? 0 : 1));
    }
    prev = cur;
  }
  return 1 - prev[n] / Math.max(m, n);
};

//: The label the server sends alongside client_action "request_location". Matched here only to
//: recognise the tap; the *decision* to ask came from the structured field, never from this text.
const LOCATION_CHIP = "Use my location";

//: Sent when the customer taps Deny. A token rather than a sentence, because the server needs to
//: record the refusal exactly — a typed phrase is a guess about intent, this is the intent.
const LOCATION_DECLINE_TOKEN = "__location_declined__";

// A question the server asked on its own — a payment was challenged or stopped and only the
// account holder can say whether it was them. It arrives through history or the poll rather
// than as a reply, so it carries no suggested actions of its own; the intent is the signal.
const FRAUD_CONFIRM_INTENT = "FRAUD_CONFIRM_REQUEST";
const FRAUD_CONFIRM_ACTIONS = ["Yes, it was me", "No, report fraud"];
// Same idea for "we couldn't email you — shall I tell customer care?".
const MISSING_EMAIL_INTENT = "MISSING_EMAIL_NOTICE";
const MISSING_EMAIL_ACTIONS = ["Yes, let them know", "Not now"];
/** Buttons for a message the assistant posted on its own, keyed by its intent. */
const pushedActions = (msg) =>
  msg?.intent === FRAUD_CONFIRM_INTENT
    ? FRAUD_CONFIRM_ACTIONS
    : msg?.intent === MISSING_EMAIL_INTENT
      ? MISSING_EMAIL_ACTIONS
      : null;

const _parse = (at) => {
  if (!at) return null;
  const d = new Date(at);
  return Number.isNaN(d.getTime()) ? null : d;
};

/** "14:32" in the reader's own locale and timezone — the server speaks UTC, the customer does not. */
const clockTime = (at) => {
  const d = _parse(at);
  return d ? d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : "";
};

/**
 * The label on a day separator: "Today", "Yesterday", then the date.
 *
 * Compared by calendar day rather than by elapsed hours, because "yesterday" is what a person
 * means by yesterday — a message at 23:50 last night is yesterday at 00:10, not "20 minutes ago".
 */
const dayLabel = (at) => {
  const d = _parse(at);
  if (!d) return "";
  const midnight = (x) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const days = Math.round((midnight(new Date()) - midnight(d)) / 86400000);
  if (days === 0) return "Today";
  if (days === 1) return "Yesterday";
  return d.toLocaleDateString([], {
    day: "numeric",
    month: "short",
    // Only say the year when it is not this one. "12 Mar" reads better than "12 Mar 2026"
    // right up until the conversation is genuinely from another year, when it matters.
    ...(d.getFullYear() === new Date().getFullYear() ? {} : { year: "numeric" }),
  });
};

const sameDay = (a, b) => {
  const x = _parse(a);
  const y = _parse(b);
  if (!x || !y) return false;
  return (
    x.getFullYear() === y.getFullYear() &&
    x.getMonth() === y.getMonth() &&
    x.getDate() === y.getDate()
  );
};

// While a human owns the conversation the assistant stops replying, so nothing arrives on the
// send-response path — the agent's messages have to be fetched. Three seconds is fast enough that
// a reply feels like chat and slow enough to be free: it only runs during a handoff, which is rare
// and short, and it stops the moment the case is closed.
const HANDOFF_POLL_MS = 3000;
// How often to check for messages when the assistant — not a human — owns the conversation.
//
// Polling used to run *only* during a handoff, so a conversation held on a phone never appeared
// on the same customer's other device: the session is shared server-side, but nothing on the
// second device ever asked for what had been said. The effect was worse than a missing feature,
// because the shared session still carried its state — sending "Hi" on the second device was
// answered as a continuation of a conversation that device had never displayed.
//
// Slower than the handoff cadence: nobody is waiting on a keystroke here, and this runs for the
// whole time the screen is open.
const IDLE_POLL_MS = 10000;

// Three dots that rise in sequence — the conventional "writing…" cue, and calmer than text
// that pulses. Shown with the server's own status line, so the wait says what is happening
// ("Looking at your account…") instead of just that something is.
function TypingDots({ color = "#00A9A0", size = 6 }) {
  const dots = [useRef(new Animated.Value(0)).current, useRef(new Animated.Value(0)).current, useRef(new Animated.Value(0)).current];

  useEffect(() => {
    const loops = dots.map((dot, i) =>
      Animated.loop(
        Animated.sequence([
          // Stagger by index so the three read as one travelling wave rather than a blink.
          Animated.delay(i * 160),
          Animated.timing(dot, { toValue: 1, duration: 320, easing: Easing.out(Easing.quad), useNativeDriver: true }),
          Animated.timing(dot, { toValue: 0, duration: 320, easing: Easing.in(Easing.quad), useNativeDriver: true }),
          Animated.delay((2 - i) * 160),
        ])
      )
    );
    loops.forEach((l) => l.start());
    return () => loops.forEach((l) => l.stop());
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  return (
    <View style={styles.dotsRow}>
      {dots.map((dot, i) => (
        <Animated.View
          key={i}
          style={[
            styles.dot,
            {
              width: size,
              height: size,
              borderRadius: size / 2,
              backgroundColor: color,
              opacity: dot.interpolate({ inputRange: [0, 1], outputRange: [0.35, 1] }),
              transform: [{ translateY: dot.interpolate({ inputRange: [0, 1], outputRange: [0, -4] }) }],
            },
          ]}
        />
      ))}
    </View>
  );
}

// The cursor on the bubble still being written. A blink is what makes text read as *being*
// typed rather than as having stopped mid-sentence, which is how the static block character
// this replaces looked whenever a delta was slow to arrive.
function BlinkingCaret() {
  const blink = useRef(new Animated.Value(1)).current;

  useEffect(() => {
    const loop = Animated.loop(
      Animated.sequence([
        Animated.timing(blink, { toValue: 0.15, duration: 480, easing: Easing.inOut(Easing.ease), useNativeDriver: true }),
        Animated.timing(blink, { toValue: 1, duration: 480, easing: Easing.inOut(Easing.ease), useNativeDriver: true }),
      ])
    );
    loop.start();
    return () => loop.stop();
  }, [blink]);

  return <Animated.View style={[styles.caret, { opacity: blink }]} />;
}

// Bubbles arrive rather than appear: a short fade and rise. Mounted once per message — the
// Animated.Value lives in this child, so the streaming bubble re-rendering on every reveal
// tick does not restart the animation.
function EnteringRow({ children, style }) {
  const enter = useRef(new Animated.Value(0)).current;

  useEffect(() => {
    Animated.timing(enter, {
      toValue: 1,
      duration: 260,
      easing: Easing.out(Easing.cubic),
      useNativeDriver: true,
    }).start();
  }, [enter]);

  return (
    <Animated.View
      style={[
        style,
        {
          opacity: enter,
          transform: [{ translateY: enter.interpolate({ inputRange: [0, 1], outputRange: [8, 0] }) }],
        },
      ]}
    >
      {children}
    </Animated.View>
  );
}

function ThinkingBubble({ label }) {
  return (
    <EnteringRow style={styles.assistantRow}>
      {/* The waiting state, before a single token has arrived — the moment the customer most needs
          to be told something is happening. */}
      <BotAvatar size={30} active style={styles.avatar} />
      <View style={[styles.bubble, styles.assistantBubble, styles.thinkingBubble]}>
        <TypingDots />
        {label ? <Text style={styles.thinkingText}>{label}</Text> : null}
      </View>
    </EnteringRow>
  );
}

/**
 * The tab bar's height, or a floor when this component is not inside a tab navigator.
 *
 * Read from the context rather than through `useBottomTabBarHeight`, which throws when there is
 * no tab navigator above it — exactly the case when this same screen renders inside the care
 * sheet. Wrapping that hook in a try/catch appears to work and is a trap: a hook that sometimes
 * runs and sometimes throws changes the hook count between renders, which React reports later
 * and somewhere else. The context simply yields undefined.
 */
function useTabBarHeightSafely(bottomSafeArea) {
  const fromTabs = useContext(BottomTabBarHeightContext);
  return typeof fromTabs === "number" ? fromTabs : bottomSafeArea || 0;
}

export default function CareTestScreen({ embedded = false, bottomInset = null } = {}) {
  // How much sits below the composer. On the tab screen that is the floating tab bar plus the
  // home-indicator inset; inside the care sheet it is nothing, because the sheet is already
  // above them. useBottomTabBarHeight throws outside a tab navigator, so it is read through a
  // hook that tolerates being called from the sheet.
  const safeInsets = useSafeAreaInsets();
  const measuredTabBar = useTabBarHeightSafely(safeInsets.bottom);
  const tabBarInset = embedded ? 0 : measuredTabBar;

  const { apiKey, baseUrl, hasKey } = useApiKey();
  const { careToken, accountId } = useAuth();
  const [loading, setLoading] = useState(false);
  const [messages, setMessages] = useState([]);
  // The conversation id, kept across app restarts.
  //
  // It used to be `sess-${Date.now()}` created on every mount, so force-quitting the app started a
  // brand-new conversation — and if a human agent had the old one, the customer came back to an
  // empty chat while the agent kept typing into a thread nobody was reading. A handoff that
  // survives only while the app stays open is not a handoff.
  //
  // Stored per customer, never globally: a second customer signing in on the same handset must not
  // resume the first one's conversation.
  const [sessionId, setSessionId] = useState(null);
  // History has been loaded for this session, so it is only fetched once per screen.
  const restoredRef = useRef(false);
  const customerId = accountId || "acc-demo-001";
  const [message, setMessage] = useState("");

  // A draft left by whatever opened the chat — a held payment, for instance. Put in the
  // composer rather than sent, so the customer sees it before it goes.
  useEffect(() => {
    const draft = takeCareDraft();
    if (draft) setMessage(draft);
  }, []);
  const [suggestedActions, setSuggestedActions] = useState([]);
  //: Whether the location permission card is on screen. Separate from locationAskRef, which
  //: holds the question to re-send: one drives rendering, the other survives the tap.
  const [locationAsk, setLocationAsk] = useState(false);
  // The policy opens over the conversation rather than navigating away from it, so the customer
  // comes back to exactly what they were typing.
  const [showPrivacy, setShowPrivacy] = useState(false);
  const [pdfLink, setPdfLink] = useState(null);
  // What the server says it is doing, shown in the thinking bubble until text starts.
  const [statusLabel, setStatusLabel] = useState("");
  // True from the first delta until the reply has finished *revealing* — not until `done`.
  // The distinction matters: the queue drain and the Stop button both key off it, and a turn
  // whose text is still typing itself is not finished.
  const [streaming, setStreaming] = useState(false);
  const scrollRef = useRef(null);
  // Messages typed while a reply is still streaming. They are sent one at a time once the
  // current turn finishes, so the conversation stays ordered and the backend never sees
  // two turns of the same session at once. queueRef is the source of truth (the drain runs
  // inside an async callback where the state value would be stale); queue drives rendering.
  const [queue, setQueue] = useState([]);
  const queueRef = useRef([]);
  const abortRef = useRef(null);
  // Voice mode replaces the composer with the voice dock. The dock gets every stream event of
  // the turn through this ref so it can speak the reply as it is written.
  const [voiceMode, setVoiceMode] = useState(false);
  const voiceRef = useRef(null);
  const voiceModeRef = useRef(false);
  voiceModeRef.current = voiceMode;
  const onVoiceUtterance = useCallback((text) => voiceAnswerRef.current(text), []);
  // What the customer had heard of the reply they just cut off; sent with their next spoken
  // turn so the assistant answers *about* that reply instead of starting the task again.
  const interruptedHeardRef = useRef(null);
  const onVoiceClose = useCallback(() => setVoiceMode(false), []);

  // In voice mode the reply's text follows the voice. The dock reports each sentence as it
  // starts playing, with its length; the text is released at that pace, so what is on screen is
  // what has been said. `voiceSched` is the sentence now being spoken: `base` characters were
  // already allowed before it, and `len` more are released over `ms`.
  const voiceSched = useRef({ base: 0, len: 0, ms: 0, start: 0, all: true, stopped: false, at: 0 });
  const voiceAllowed = () => {
    const v = voiceSched.current;
    if (v.all) return Infinity;
    const elapsed = Date.now() - v.start;
    // Word timings from the synthesiser: [offset into this sentence, ms] — reveal up to the
    // word being said, interpolating within it.
    const marks = v.marks;
    if (marks && marks.length > 1) {
      let shown = 0;
      for (let i = 0; i < marks.length; i += 1) {
        const [off, at] = marks[i];
        if (elapsed >= at) {
          shown = off;
          continue;
        }
        const [prevOff, prevAt] = i > 0 ? marks[i - 1] : [0, 0];
        const span = Math.max(1, at - prevAt);
        shown = prevOff + Math.floor((off - prevOff) * Math.max(0, (elapsed - prevAt) / span));
        break;
      }
      return v.base + Math.min(v.len, shown);
    }
    // No timings (expo-audio or an older server): spread the sentence over its clip.
    const frac = v.ms > 0 ? Math.min(1, elapsed / v.ms) : 1;
    return v.base + Math.floor(v.len * frac);
  };
  const onVoiceText = useCallback((e) => {
    const v = voiceSched.current;
    if (e.type === "chunk") {
      // The previous sentence has finished by the time the next one starts.
      voiceSched.current = {
        ...v, base: v.base + v.len, len: e.text.length, ms: e.ms || 0, marks: e.marks || null,
        start: Date.now(), at: Date.now(),
      };
    } else if (e.type === "all") {
      voiceSched.current = { ...v, all: true };
    } else if (e.type === "stop") {
      interruptedHeardRef.current = revealedRef.current || "";
      // Interrupted: the text ends where the voice did. Nothing more of this reply is shown.
      voiceSched.current = { ...v, stopped: true, all: false, base: voiceAllowed(), len: 0, ms: 0 };
      pendingRef.current = "";
      if (finalRef.current) applyFinal();
    }
  }, []);
  // Set by Stop so the drain doesn't immediately fire the next queued message.
  const stoppedRef = useRef(false);

  // ── Reveal state ──────────────────────────────────────────────────────────────────────────
  // Text that has arrived but is not on screen yet.
  const pendingRef = useRef("");
  // Text currently displayed in the filling bubble. Kept as a ref as well as in `messages` so
  // the reveal tick and the `done` handler can reason about it without reading stale state.
  const revealedRef = useRef("");
  const revealTimerRef = useRef(null);
  // The `done` payload, held until the buffer drains so arriving deltas are not cut short.
  const finalRef = useRef(null);
  // Progress lines waiting their turn on screen, and the timer walking through them.
  const statusQueueRef = useRef([]);
  const statusTimerRef = useRef(null);
  // A human has the conversation. Drives the polling loop and the banner.
  const [handoff, setHandoff] = useState(null);
  const handoffRef = useRef(null);
  const pollTimerRef = useRef(null);
  // Only messages after this are asked for, so a long conversation is not re-sent every 3s.
  const cursorRef = useRef(null);
  // Guards the restore against running twice concurrently, separately from restoredRef, which
  // now means "restored successfully" rather than "we had a go".
  const restoreBusyRef = useRef(false);
  // Identifies the assistant bubble currently being typed into, so it can be found by identity
  // instead of by position. A new one is minted per turn.
  const streamKeyRef = useRef(0);
  // Assistant replies this screen has already painted from the stream, waiting to be recognised
  // when the poll hands the same text back. Consumed on the first match, so a genuinely repeated
  // answer later still renders. See `alreadyShown`.
  const paintedRef = useRef([]);
  // The question that made the assistant ask for location, so that granting it re-asks the
  // original question rather than sending the words "Use my location" to the router.
  const locationAskRef = useRef(null);

  const setQueueBoth = (next) => {
    queueRef.current = next;
    setQueue(next);
  };

  // A turn is running while we are waiting on the server OR while text is still revealing.
  const busy = loading || streaming;

  const lastMessageLen = messages.length ? messages[messages.length - 1].content.length : 0;

  useEffect(() => {
    if (messages.length) scrollRef.current?.scrollToEnd({ animated: true });
  }, [messages.length, lastMessageLen]);

  // Write revealedRef into the assistant bubble that is filling, creating it on first text.
  // The bubble is always the last message, so this only ever touches the tail.
  const paintRevealed = () => {
    const content = revealedRef.current;
    setMessages((prev) => {
      // Find the bubble by its key rather than by assuming it is last.
      //
      // It is not always last. An agent poll can append while the reply is still typing, and
      // then this pushed a *second* bubble and started the same sentence again in it — leaving
      // the first one frozen mid-word forever. That is why the escalation message appeared
      // truncated at "review your specifi" with a complete copy of itself further down.
      const i = prev.findIndex((m) => m.streamKey === streamKeyRef.current);
      if (i === -1) {
        return [
          ...prev,
          { role: "assistant", content, streaming: true, streamKey: streamKeyRef.current, at: nowIso() },
        ];
      }
      const next = [...prev];
      next[i] = { ...next[i], content };
      return next;
    });
  };

  const stopRevealTimer = () => {
    if (revealTimerRef.current) {
      clearInterval(revealTimerRef.current);
      revealTimerRef.current = null;
    }
  };

  const stopPolling = () => {
    if (pollTimerRef.current) {
      clearTimeout(pollTimerRef.current);
      pollTimerRef.current = null;
    }
  };

  // Ask for anything new and render everything this app could not already know about.
  //
  // This used to keep only `role === "agent"`, on the reasoning that the customer's own turns and
  // the assistant's replies are already on screen from the send path. That is true of replies to
  // something the customer sent, and false for everything the *server* writes on its own — the
  // hand-back and feedback question when an agent closes a case, and the alert when the fraud
  // engine stops a payment. Those are assistant messages nobody requested, so they were dropped
  // here: the console showed "we have closed your case — I'm back with you now" in the transcript
  // and the customer's phone showed nothing but a grey note the app had written itself.
  //
  // The customer's own messages are still skipped — those really are echoes of what is on screen.
  // Did this screen already draw this assistant message itself?
  //
  // The cursor seeding in startPolling handles the backlog, but not the live case: while a
  // person owns the conversation the assistant still writes — the hand-back when a case closes,
  // and any reply the customer's own message triggers. Those arrive by stream first and by poll
  // a second later, and matching on the text is the only handle the client has, since a streamed
  // reply carries no server id.
  //
  // Consume-once rather than a permanent set: a customer who asks the same question twice
  // deserves to see the answer twice.
  const alreadyShown = (content) => {
    const key = (content || "").trim();
    if (!key) return false;
    // Same reply even if one copy was shortened ("…Say full guide…") and the other wasn't:
    // compare the opening of each, whitespace-normalised.
    const head = (t) => t.replace(/\s+/g, " ").slice(0, 160);
    let i = paintedRef.current.indexOf(key);
    if (i === -1) i = paintedRef.current.findIndex((p) => head(p) === head(key));
    if (i === -1) return false;
    paintedRef.current.splice(i, 1);
    return true;
  };

  const pollOnce = async () => {
    // Streaming owns the screen while it runs. Skip the body and come back.
    if (abortRef.current) {
      pollTimerRef.current = setTimeout(
        pollOnce,
        handoffRef.current ? HANDOFF_POLL_MS : IDLE_POLL_MS,
      );
      return;
    }
    try {
      const data = await careSessionMessages(apiKey, baseUrl, sessionId, cursorRef.current, {
        careToken,
      });
      if (data.cursor) cursorRef.current = data.cursor;
      const incoming = (data.messages || []).filter(
        (m) =>
          (m.role === "agent" || m.role === "assistant") &&
          (m.content || "").trim() &&
          // Agent messages are never suppressed — this screen cannot have drawn one itself.
          (m.role === "agent" || !alreadyShown(m.content))
      );
      if (incoming.length) {
        setMessages((prev) => [
          ...prev,
          ...incoming.map((m) => ({
            role: m.role === "agent" ? "agent" : "assistant",
            content: m.content,
            author: m.role === "agent" ? data.assigned_to : undefined,
            at: m.created_at,
            intent: m.intent,
          })),
        ]);
      }
      const lastIn = incoming[incoming.length - 1];
      if (pushedActions(lastIn)) {
        setSuggestedActions(pushedActions(lastIn));
      }
      if (data.handoff_active) {
        const next = { reference: data.reference_code, assignedTo: data.assigned_to };
        handoffRef.current = next;
        setHandoff(next);
      } else if (handoffRef.current) {
        // The case was closed — the assistant is answering again, so stop asking. No note is
        // added: the assistant's own hand-back message says this, and it has just been rendered
        // above. The note existed only because that message was being thrown away.
        handoffRef.current = null;
        setHandoff(null);
        // Do NOT stop: drop back to the idle cadence. Stopping here is what left a device
        // silent for the rest of the session once a case was closed.
        pollTimerRef.current = setTimeout(pollOnce, IDLE_POLL_MS);
        return;
      }
    } catch {
      // A failed poll is not worth telling the customer about; the next one is 3s away.
    }
    // Always reschedule. A handoff is checked often because a person is typing; otherwise this
    // is the slow sync that keeps a second device honest.
    pollTimerRef.current = setTimeout(
      pollOnce,
      handoffRef.current ? HANDOFF_POLL_MS : IDLE_POLL_MS,
    );
  };

  const startPolling = async (state) => {
    handoffRef.current = state;
    setHandoff(state);
    if (pollTimerRef.current) return;

    // Catch the cursor up to *now* before the first poll, throwing the messages away.
    //
    // The cursor is only ever advanced by a poll, and polling only begins at the moment of
    // escalation. So every turn the customer had between opening the app and asking for an
    // agent was still on the far side of it — and the first poll asked for everything since
    // the session was restored and got all of them back, each one already on screen from the
    // send path. That is the duplicate-message bug: one "talk to agent" replayed the branch
    // hours, the contact number and the escalation itself, every one of them twice.
    //
    // Discarding here is safe precisely because of when it runs: nothing an agent has written
    // can predate the escalation that assigns them, so there is no message worth keeping in
    // what we drop. Everything from this point forward is genuinely new.
    try {
      const seed = await careSessionMessages(apiKey, baseUrl, sessionId, cursorRef.current, {
        careToken,
      });
      if (seed.cursor) cursorRef.current = seed.cursor;
    } catch {
      // Leave the cursor as it is; a duplicate is better than a dropped agent reply.
    }

    // An agent can have replied while the customer was still reading the handoff message, and a
    // three-second blank start looks broken.
    if (!pollTimerRef.current) pollTimerRef.current = setTimeout(pollOnce, 250);
  };

  const stopStatusTimer = () => {
    if (statusTimerRef.current) {
      clearTimeout(statusTimerRef.current);
      statusTimerRef.current = null;
    }
    statusQueueRef.current = [];
  };

  // Show the next queued progress line, then come back for the one after it. The last line stays
  // up rather than blanking, because it describes the step still in flight.
  const drainStatus = () => {
    const next = statusQueueRef.current.shift();
    if (next === undefined) {
      statusTimerRef.current = null;
      // Progress is finished; whatever reply arrived meanwhile can now start typing.
      maybeStartReveal();
      return;
    }
    setStatusLabel(next);
    statusTimerRef.current = setTimeout(drainStatus, STATUS_MIN_MS);
  };

  // The reply waits for the progress lines. Without this the first delta cleared the thinking
  // bubble the lines are displayed in, so the customer saw one of the five and the rest were
  // dropped — the reply arrives fast enough to overtake a queue that has barely started.
  const maybeStartReveal = () => {
    if (statusTimerRef.current) return;
    if (!pendingRef.current) {
      if (finalRef.current) applyFinal();
      return;
    }
    setLoading(false);
    setStreaming(true);
    startRevealTimer();
  };

  const enqueueStatus = (label) => {
    if (!label) return;
    statusQueueRef.current.push(label);
    // Nothing is walking the queue: show this one immediately and start the walk.
    if (!statusTimerRef.current) drainStatus();
  };

  // Applied once the last character is on screen: the `done` payload is authoritative for
  // everything except the text we have just finished typing out.
  const applyFinal = () => {
    const data = finalRef.current;
    finalRef.current = null;
    stopRevealTimer();
    stopStatusTimer();
    if (data) {
      // Set from the reply whenever the field is present, including when it is empty. Treating an
      // empty list as "no update" left the previous turn's chips on screen — which is how a
      // "Never mind, carry on" button survived into a conversation a human agent had taken over,
      // sitting under the agent's own question as if the assistant were still in the room.
      if (Array.isArray(data.suggested_actions)) setSuggestedActions(data.suggested_actions);
      if (data.pdf_url) {
        setPdfLink(`${(baseUrl || "http://localhost:8000").replace(/\/$/, "")}${data.pdf_url}`);
      }
    }
    abortRef.current = null;
    setLoading(false);
    setStreaming(false);
    setStatusLabel("");
    // Drop the streaming marker so the next turn starts a new bubble and the caret goes away.
    // By key, not by position: if anything was appended while the reply was typing, the bubble
    // this turn owns is no longer the last one, and the caret would blink on it forever.
    setMessages((prev) =>
      prev.map((m) => (m.streamKey === streamKeyRef.current ? { ...m, streaming: false } : m))
    );
    if (data && (data.response || "").trim()) {
      paintedRef.current.push(data.response.trim());
      // Only the recent tail can still be in flight; an unbounded list would grow for the life
      // of the conversation and start suppressing genuine repeats from much earlier.
      if (paintedRef.current.length > 8) paintedRef.current.shift();
    }
    revealedRef.current = "";
    pendingRef.current = "";
  };

  const tick = () => {
    if (!pendingRef.current) {
      // Nothing waiting: finish if the server is done, otherwise idle and let more arrive.
      if (finalRef.current) applyFinal();
      else stopRevealTimer();
      return;
    }
    // Scale to the backlog so short replies type at a readable pace and long ones catch up
    // instead of trickling: whatever is waiting clears in about REVEAL_TARGET_MS either way.
    //
    // Not in voice mode: the reply is being read aloud, so typing it out as well only delays
    // the end of the turn — and a turn is busy until the typing finishes, which held the
    // customer's next spoken question in the queue.
    let n = Math.max(REVEAL_MIN_CHARS, Math.ceil(pendingRef.current.length / REVEAL_TICKS_PER_PASS));
    if (voiceModeRef.current) {
      const vs = voiceSched.current;
      // Safety net: if the voice has gone quiet for a long time (synthesis failing), stop
      // holding the words back.
      if (!vs.all && Date.now() - vs.at > 8000) voiceSched.current = { ...vs, all: true };
      n = Math.min(pendingRef.current.length, Math.max(0, voiceAllowed() - revealedRef.current.length));
      if (n === 0) return; // waiting for the voice to catch up
    }
    revealedRef.current += pendingRef.current.slice(0, n);
    pendingRef.current = pendingRef.current.slice(n);
    paintRevealed();
  };

  const startRevealTimer = () => {
    if (!revealTimerRef.current) revealTimerRef.current = setInterval(tick, REVEAL_TICK_MS);
  };

  // Which conversation this is — decided by the backend, not by this device.
  //
  // This screen used to mint `sess-<epoch millis>` and keep it in device storage. That gave every
  // handset its own conversation: the same customer on a phone and a simulator held two separate
  // threads, neither showing the other's messages, and an agent replying to one was invisible in
  // the other. A conversation belongs to a customer, so only the server — which can see all their
  // devices — can say which one it is.
  //
  // The stored id is now a cache, used to keep talking when the lookup cannot be reached, and it
  // is overwritten whenever the server names a different one.
  useEffect(() => {
    let cancelled = false;
    (async () => {
      if (!customerId) return;
      // SecureStore keys allow letters, digits, ".", "-" and "_" only.
      const key = `care_session_${String(customerId).replace(/[^A-Za-z0-9._-]/g, "_")}`;
      let cached = null;
      try {
        cached = await SecureStore.getItemAsync(key);
      } catch {
        cached = null;
      }

      let resolved = null;
      if (apiKey && careToken) {
        try {
          const current = await careCurrentSession(apiKey, baseUrl, { careToken });
          resolved = current?.session_id || null;
          // The server decides whether the opening options still apply — they do until the
          // customer has actually said something, not only on the turn the chat was created.
          if (resolved && Array.isArray(current?.suggested_actions) && current.suggested_actions.length) {
            if (!cancelled) setSuggestedActions(current.suggested_actions);
          }
        } catch {
          // Offline, or the backend is older than this build. Fall through to the cached id so the
          // customer can still hold a conversation; it will re-converge on the next successful
          // lookup.
        }
      }

      const id = resolved || cached || `sess-${Date.now()}`;
      if (id !== cached) {
        try {
          await SecureStore.setItemAsync(key, id);
        } catch {
          // Storage unavailable: carry on with the id in memory.
        }
      }
      if (!cancelled) setSessionId(id);
    })();
    return () => {
      cancelled = true;
    };
  }, [customerId, apiKey, careToken, baseUrl]);

  // Bring the conversation back. Without this a resumed session is a blank screen with a backend
  // that remembers everything — the customer would repeat themselves to an assistant that already
  // knew, and would not see the agent messages waiting for them.
  useEffect(() => {
    if (!sessionId || !apiKey || !careToken || restoredRef.current || restoreBusyRef.current) return;

    let cancelled = false;
    let timer = null;

    // Restore, and keep trying if the backend is not there yet.
    //
    // The flag used to be set before the request and the catch swallowed everything, so a
    // backend that was restarting looked exactly like a brand new session with no history:
    // the transcript blanked and never came back for the life of the mount. Worse, the
    // handoff check below never ran, so polling never started — which is why an agent's first
    // message stayed invisible until the customer sent something else and the escalation path
    // happened to restart the poll.
    //
    // Marking success is what ends this. A failure leaves the flag alone and tries again.
    const attempt = async (n) => {
      if (cancelled) return;
      restoreBusyRef.current = true;
      try {
        // The customer's whole conversation, not just the session this device happens to be
        // in. A customer accumulates sessions across reinstalls and devices, and loading only
        // the newest made older exchanges look deleted. They were never deleted; they were in
        // a session nobody asked for.
        const data = await careMessages(apiKey, baseUrl, {
          careToken,
          limit: HISTORY_LIMIT,
        });
        if (cancelled) return;
        if (data.cursor) cursorRef.current = data.cursor;
        const history = (data.messages || [])
          .filter((m) => (m.content || "").trim())
          .map((m) => ({
            role: m.role === "user" ? "user" : m.role === "agent" ? "agent" : "assistant",
            content: m.content,
            author: m.role === "agent" ? data.assigned_to : undefined,
            at: m.created_at,
          }));
        if (history.length) setMessages(history);
        // The last thing said was a question waiting on the customer. Without this the
        // message is there and the two buttons are not, so the one thing they need to do has
        // no way to be done.
        const lastMsg = (data.messages || [])[(data.messages || []).length - 1];
        if (pushedActions(lastMsg)) {
          setSuggestedActions(pushedActions(lastMsg));
        }
        // If a person still owns the conversation, pick the polling straight back up — the
        // whole point of persisting the id.
        if (data.handoff_active) {
          startPolling({ reference: data.reference_code, assignedTo: data.assigned_to });
        } else if (!pollTimerRef.current) {
          // No handoff, but still keep watching: the same customer may be talking on another
          // device, and the assistant may push a fraud question in between turns. The cursor is
          // already at the end of the restored history, so the first idle poll returns only
          // what is genuinely new.
          if (data.cursor) cursorRef.current = data.cursor;
          pollTimerRef.current = setTimeout(pollOnce, IDLE_POLL_MS);
        }
        restoredRef.current = true;
      } catch (e) {
        // A brand new session genuinely has no history and the endpoint 404s — that is the
        // normal first-run path and must not be retried forever. Anything else is the backend
        // being unreachable, and the transcript is still there waiting.
        const missing = /\b404\b/.test(String(e?.message || ""));
        if (missing) {
          restoredRef.current = true;
        } else if (n < RESTORE_MAX_ATTEMPTS && !cancelled) {
          timer = setTimeout(() => attempt(n + 1), RESTORE_RETRY_MS * n);
        }
      } finally {
        restoreBusyRef.current = false;
      }
    };

    attempt(1);
    return () => {
      cancelled = true;
      if (timer) clearTimeout(timer);
    };
  }, [sessionId, apiKey, careToken, baseUrl]);

  // Ask for notification permission the first time the customer opens Support, not at launch: a
  // prompt that arrives in the screen whose notifications it is for is one a customer can answer.
  // Silent by design — if they decline, or the package isn't installed, the chat is unaffected.
  useEffect(() => {
    if (!careToken || !hasKey) return;
    registerForPush({ apiKey, baseUrl, careToken });
  }, [careToken, hasKey, apiKey, baseUrl]);

  // Stop both timers if the screen goes away mid-reply.
  useEffect(
    () => () => {
      stopRevealTimer();
      stopStatusTimer();
      stopPolling();
    },
    []
  );

  /**
   * @param displayAs What to show in the customer's own bubble, when that differs from what is
   *   sent. The decline token is machine-readable on purpose, and printing
   *   `__location_declined__` in a chat as though the customer typed it is the kind of detail
   *   that makes an app feel unfinished.
   */
  const send = (text, coords, displayAs, channel) => {
    const toSend = (text || "").trim();
    if (!toSend) return;
    if (!hasKey) {
      Alert.alert("No API key", "Set your API key in Settings first.");
      return;
    }
    if (!careToken) {
      Alert.alert("Not logged in", "Sign in first so Care can access your transactions.");
      return;
    }
    if (!sessionId) return; // still resolving the stored conversation id
    stoppedRef.current = false;
    // A fresh key for the reply this turn is about to type, so it can never be confused with
    // the bubble from the previous one.
    streamKeyRef.current += 1;
    setMessages((prev) => [
      ...prev,
      { role: "user", content: displayAs || toSend, at: nowIso() },
    ]);
    setLoading(true);
    setStreaming(false);
    setStatusLabel("");
    setSuggestedActions([]);
    // The statement link is deliberately NOT cleared here.
    //
    // It used to be reset on every send, so the moment the customer asked a follow-up the
    // "Download PDF statement" button vanished — a document they had just asked for and not yet
    // opened. A generated statement stays available until a newer one replaces it; it is a
    // finished artefact, not a property of the current turn.
    pendingRef.current = "";
    revealedRef.current = "";
    finalRef.current = null;
    stopStatusTimer();
    // Only the spoken turn straight after an interruption carries what was heard.
    const heardBeforeInterrupt = channel === "voice" ? interruptedHeardRef.current : null;
    interruptedHeardRef.current = null;
    // In voice mode every reply is spoken, whoever started the turn (see VoiceDock.onTurnStart),
    // and its text waits for its voice (see onVoiceText).
    if (voiceModeRef.current) voiceRef.current?.onTurnStart?.();
    voiceSched.current = voiceModeRef.current
      ? { base: 0, len: 0, ms: 0, start: Date.now(), all: false, stopped: false, at: Date.now() }
      : { base: 0, len: 0, ms: 0, start: 0, all: true, stopped: false, at: 0 };

    abortRef.current = careChatStream(
      apiKey,
      baseUrl,
      {
        session_id: sessionId,
        customer_id: customerId,
        message: toSend,
        channel: channel || "mobile_app",
        // Only on the turn the customer agreed to. Attaching coordinates to every message
        // would turn one permission into ongoing tracking, which is not what they said yes to.
        ...(coords ? { latitude: coords.latitude, longitude: coords.longitude } : {}),
        ...(heardBeforeInterrupt !== null ? { heard_before_interrupt: heardBeforeInterrupt } : {}),
      },
      {
        careToken,
        onStatus: (label) => {
          voiceRef.current?.onStatus(label);
          enqueueStatus(label);
        },
        onDelta: (chunk) => {
          voiceRef.current?.onDelta(chunk);
          if (voiceSched.current.stopped) return;
          // Buffered, not painted: the reply types itself out of here rather than appearing in
          // whatever lumps the wire delivered, and only once any progress lines have had their
          // turn on screen.
          pendingRef.current += chunk;
          maybeStartReveal();
        },
        // The bank withdrew a partially written reply. Clear the bubble AND the buffer, or the
        // retracted text would keep typing itself out after the retraction.
        onReset: () => {
          voiceRef.current?.onReset();
          pendingRef.current = "";
          revealedRef.current = "";
          setMessages((prev) => prev.filter((m) => m.streamKey !== streamKeyRef.current));
          // Back to the thinking indicator: the bubble just went away and the replacement has
          // not started arriving, so without this the screen shows nothing at all mid-turn.
          setStreaming(false);
          setLoading(true);
        },
        onDone: (data) => {
          voiceRef.current?.onDone(data);
          // Held, not applied: cutting to the full text here is exactly the "appears all at
          // once" behaviour, since `done` follows the last delta almost immediately.
          //
          // The payload is still authoritative. Normally it is precisely what we have plus
          // what is queued, so re-deriving the remainder from it costs nothing and repairs the
          // bubble if a delta was dropped on the wire.
          const target = data?.response ?? "";
          if (voiceSched.current.stopped) {
            // Interrupted: keep the text where the voice stopped.
            finalRef.current = data;
            applyFinal();
            return;
          }
          if (target && target.startsWith(revealedRef.current)) {
            pendingRef.current = target.slice(revealedRef.current.length);
          } else if (target) {
            // It diverges from what is already on screen. Re-typing different text after the
            // fact would read as the assistant correcting itself, so take it in one step.
            revealedRef.current = target;
            pendingRef.current = "";
            paintRevealed();
          }
          finalRef.current = data;

          // Something only the app can do. Today that is the OS location prompt; the field is
          // structured so the next one does not need a new agreement about magic strings.
          if (data.client_action === "request_location") {
            locationAskRef.current = toSend;
            setLocationAsk(true);
          }

          // A person now owns this conversation, so start watching for their messages. The chat
          // stream is per-turn — it closes when this reply finishes — so an agent replying two
          // minutes later has nothing to write to and the customer would never see it. This is the
          // only thing that starts the poll, and it was missing: the loop below existed and nobody
          // called it, so agent replies sat in the database, correctly saved and never delivered.
          //
          // escalate_to_human is the turn that hands over; HUMAN_HANDOFF is every turn after it.
          // NOT keyed on the HUMAN_ESCALATION intent: that intent also covers "you already have
          // open cases — follow one up or raise a new one?", where nobody has been handed over.
          // Keying on it showed "Waiting for a human agent" under a question asking whether to.
          if (data.intent === "HUMAN_HANDOFF" || data.escalate_to_human) {
            startPolling(handoffRef.current || { reference: null, assignedTo: null });
          }

          // Same gate as a delta: a turn can finish without ever sending one, and progress lines
          // may still be showing.
          maybeStartReveal();
        },
        onError: (e) => {
          voiceRef.current?.onError(e);
          pendingRef.current = "";
          finalRef.current = null;
          if (stoppedRef.current) {
            setMessages((prev) => [...prev, { role: "note", content: "Stopped", at: nowIso() }]);
          } else {
            setMessages((prev) => [
              ...prev,
              { role: "assistant", content: "Error: " + e.message, at: nowIso() },
            ]);
          }
          applyFinal();
        },
      }
    );
  };

  // Send the next queued message once the turn fully finishes — request returned AND reply
  // finished revealing. Keyed on `busy` so it fires on the transition, not on every render.
  useEffect(() => {
    if (busy || stoppedRef.current) return;
    if (queueRef.current.length === 0) return;
    const [next, ...rest] = queueRef.current;
    setQueueBoth(rest);
    if (typeof next === "string") send(next);
    else send(next.text, null, null, next.channel);
  }, [busy]);

  // Single entry point for the Send/Queue button and the suggested-action chips: while a
  // turn is running the message is queued instead of sent, so nothing is lost and the
  // customer never has to wait to type.
  /**
   * The customer agreed to share their location. Raise the OS prompt, then re-ask the question
   * that prompted it with coordinates attached.
   *
   * Re-asking the original question rather than sending "Use my location" is the whole point:
   * that chip is a button, not a sentence, and routing those words would have the assistant
   * trying to parse them as a request. The server never sees the tap — it sees "where is the
   * nearest ATM" a second time, this time knowing where the customer is.
   */
  const shareLocation = async () => {
    const original = locationAskRef.current;
    locationAskRef.current = null;
    if (!original) return;
    let Location;
    try {
      Location = require("expo-location");
    } catch {
      // The package is not in this build. Fall back to the question the assistant already
      // offered, rather than a dead button.
      submit("I'll type the area");
      return;
    }
    try {
      const { status } = await Location.requestForegroundPermissionsAsync();
      if (status !== "granted") {
        // A refusal at the OS prompt is the same decision as tapping Deny, and the server has
        // a request open that only an answer closes. Telling it keeps the two in step — and
        // stops it asking again later in the conversation.
        send(LOCATION_DECLINE_TOKEN, null, "Not now");
        return;
      }
      const pos = await Location.getCurrentPositionAsync({
        accuracy: Location.Accuracy.Balanced,
      });
      send(original, {
        latitude: pos.coords.latitude,
        longitude: pos.coords.longitude,
      });
    } catch {
      setMessages((prev) => [
        ...prev,
        { role: "note", content: "Couldn't read your location.", at: nowIso() },
      ]);
      send(LOCATION_DECLINE_TOKEN, null, "Not now");
    }
  };

  // `channel` is "voice" for what the microphone heard, so the server can refuse to treat a
  // spoken "yes" as consent: the mic also hears the room.
  const submit = (text, channel) => {
    const toSend = (text || message || "").trim();
    if (!toSend) return;
    // Typing instead of choosing is itself an answer: the card goes away rather than hanging
    // over a conversation that has moved on.
    if (locationAsk) setLocationAsk(false);
    // The one chip that is not a message. Everything else goes to the assistant as typed.
    if (locationAskRef.current && toSend === LOCATION_CHIP) {
      setMessage("");
      setSuggestedActions([]);
      shareLocation();
      return;
    }
    setMessage("");
    // Stop is one-shot: sending again re-arms the queue drain it suppressed.
    stoppedRef.current = false;
    if (busy) {
      setQueueBoth([...queueRef.current, channel ? { text: toSend, channel } : toSend]);
      return;
    }
    send(toSend, null, null, channel);
  };

  // A spoken turn may be an answer to something on screen: the location card or a suggestion
  // chip. Anything the customer could tap, they can say — "yes, use my location", "not now",
  // "the second one", or the chip's own words. Anything else goes to the assistant as said.
  const voiceAnswer = (text) => {
    const t = String(text || "").toLowerCase().replace(/[^a-z0-9' ]/g, " ").replace(/\s+/g, " ").trim();
    const short = t.split(" ").length <= 3;
    // The transcriber's usual mishearings of the two buttons. Said to a card asking "Allow or
    // Deny?", "allow" came back as "Hello." and the assistant answered a greeting.
    const allowLike = short && ["allow", "allowed", "hello", "hallo", "allo", "a low", "aloud", "alow", "hollow"].includes(t);
    const denyLike = short && ["deny", "denied", "denny", "the night", "deny it", "denai"].includes(t);
    const yes = allowLike || /^(yes|yeah|yep|sure|ok|okay|alright|go ahead|please do|allow|of course)\b|use my location|share (my )?location/.test(t);
    const no = denyLike || /^(no|nope|not now|don't|do not|deny|never mind|no thanks)\b/.test(t);
    if (locationAskRef.current) {
      if (yes && !no) {
        setLocationAsk(false);
        setSuggestedActions([]);
        shareLocation();
        return;
      }
      if (no) {
        setLocationAsk(false);
        locationAskRef.current = null;
        setSuggestedActions([]);
        send(LOCATION_DECLINE_TOKEN, null, text, "voice");
        return;
      }
    }
    const chips = suggestedActionsRef.current || [];
    if (chips.length) {
      const norm = (c) => String(c).toLowerCase().replace(/[^a-z0-9' ]/g, " ").replace(/\s+/g, " ").trim();
      const ordinal = ["first", "second", "third", "fourth", "fifth"].findIndex((w) =>
        new RegExp(`\\b(the )?${w}( one| option)?\\b`).test(t));
      let chip = null;
      if (ordinal >= 0 && ordinal < chips.length && t.split(" ").length <= 5) chip = chips[ordinal];
      if (!chip) {
        chip = chips.find((c) => {
          const n = norm(c);
          return n === t || (n.split(" ").length >= 2 && t.includes(n))
            || (t.split(" ").length >= 2 && n.includes(t));
        }) || null;
      }
      if (!chip && short) {
        // Close enough in spelling to one option, and clearly closer to it than to any other:
        // how a short answer survives a slightly misheard word.
        const scored = chips.map((c) => [c, similarity(norm(c), t)]).sort((a, b) => b[1] - a[1]);
        if (scored.length && scored[0][1] >= 0.75 && (scored.length === 1 || scored[0][1] - scored[1][1] >= 0.15)) {
          chip = scored[0][0];
        }
      }
      if (chip) {
        // Sent as the chip's own words — the same message tapping it sends — but still marked
        // as spoken, so the voice consent lock still applies to it.
        submit(chip, "voice");
        return;
      }
    }
    submit(text, "voice");
  };
  const voiceAnswerRef = useRef(voiceAnswer);
  voiceAnswerRef.current = voiceAnswer;
  const suggestedActionsRef = useRef([]);
  suggestedActionsRef.current = suggestedActions;

  // The voice dock outlives renders; it calls the current submit, not the one it was given.
  const submitRef = useRef(submit);
  submitRef.current = submit;

  const stop = () => {
    stoppedRef.current = true;
    setQueueBoth([]);
    stopStatusTimer();
    // Aborting is the honest action: whatever text has landed stays on screen — it is what the
    // bank actually said — and nothing further is revealed, including anything still buffered.
    abortRef.current?.abort();
    abortRef.current = null;
    stopRevealTimer();
    pendingRef.current = "";
    revealedRef.current = "";
    finalRef.current = null;
    setLoading(false);
    setStreaming(false);
    setStatusLabel("");
    setMessages((prev) => {
      const next = prev.map((m, i) =>
        i === prev.length - 1 && m.streaming ? { ...m, streaming: false } : m
      );
      return [...next, { role: "note", content: "Stopped" }];
    });
  };

  const removeQueued = (idx) => {
    setQueueBoth(queueRef.current.filter((_, i) => i !== idx));
  };

  return (
    <Screen>
      <KeyboardAvoidingView
        style={styles.container}
        behavior={Platform.OS === "ios" ? "padding" : "height"}
        // The old value was a hardcoded 80, which is right on no device. What has to be
        // subtracted is whatever sits between the composer and the bottom of the screen: the
        // floating tab bar on the tab screen, nothing at all inside the sheet. Guess it and the
        // composer either hides under the keyboard or leaves a band of dead space above it,
        // which is what made typing feel like the words were being shoved around.
        keyboardVerticalOffset={
          Platform.OS === "ios" ? (bottomInset ?? tabBarInset) : 0
        }
      >
        <Modal
          visible={showPrivacy}
          animationType="slide"
          presentationStyle="pageSheet"
          onRequestClose={() => setShowPrivacy(false)}
        >
          <PrivacyPolicyScreen onClose={() => setShowPrivacy(false)} />
        </Modal>

        <View style={styles.header}>
          <BotAvatar size={34} active={loading} />
          <View style={styles.headerText}>
            <Text style={styles.title}>Care chat</Text>
            <Text style={styles.subtitle} numberOfLines={1}>
              {customerId}
            </Text>
          </View>
        </View>

        <ScrollView
          ref={scrollRef}
          style={styles.chatArea}
          contentContainerStyle={styles.chatContent}
          // Without this a tap on a suggestion chip is swallowed by the keyboard dismissing,
          // so the first tap does nothing and the second one works.
          keyboardShouldPersistTaps="handled"
          keyboardDismissMode="interactive"
          onContentSizeChange={() => scrollRef.current?.scrollToEnd({ animated: true })}
        >
          {messages.length === 0 && (
            <Text style={styles.placeholder}>Send a message to start. Try "Hello" or "What is my balance?"</Text>
          )}
          {messages.map((m, i) => {
            // A separator whenever the calendar day changes, and above the very first message
            // so a reopened conversation says when it started rather than dropping the reader
            // into undated text.
            const prev = i > 0 ? messages[i - 1] : null;
            const separator =
              m.at && (!prev || !sameDay(prev.at, m.at)) ? (
                <View key={`d-${i}`} style={styles.dayRow}>
                  <View style={styles.dayRule} />
                  <Text style={styles.dayLabel}>{dayLabel(m.at)}</Text>
                  <View style={styles.dayRule} />
                </View>
              ) : null;

            if (m.role === "note") {
              return (
                <React.Fragment key={i}>
                  {separator}
                  <Text style={styles.note}>{m.content}</Text>
                </React.Fragment>
              );
            }
            const isFilling = m.role === "assistant" && m.streaming;
            const isAgent = m.role === "agent";
            const isAssistant = m.role === "assistant";
            return (
              <React.Fragment key={i}>
              {separator}
              <EnteringRow style={m.role === "user" ? styles.userRow : styles.assistantRow}>
                {/* The assistant gets a face; the customer does not need one to recognise
                    themselves. Animated only on the bubble currently being written. */}
                {isAssistant && (
                  <BotAvatar size={30} active={isFilling} style={styles.avatar} />
                )}
                <View style={m.role === "user" ? styles.userCol : styles.assistantCol}>
                  {isAgent && (
                    <Text style={styles.agentName}>
                      {/* Rendered as sent. The server resolves this to a first name (or "Customer
                          care") — splitting an email here was what let a raw user id through. */}
                      {m.author || "Customer care"} · human agent
                    </Text>
                  )}
                  <View
                    style={[
                      styles.bubble,
                      m.role === "user"
                        ? styles.userBubble
                        : isAgent
                        ? styles.agentBubble
                        : styles.assistantBubble,
                    ]}
                  >
                    {/* The caret is a view rather than a text character so it can blink without
                        reflowing the line on every frame. */}
                    <RichText
                      content={isFilling ? `${m.content} ` : m.content}
                      style={[
                        styles.bubbleText,
                        m.role === "user" && styles.userBubbleText,
                        isAgent && styles.agentBubbleText,
                      ]}
                      onLink={(target) => {
                        if (target === "app://privacy") setShowPrivacy(true);
                      }}
                    />
                    {isFilling ? (
                      <View style={styles.caretHolder}>
                        <BlinkingCaret />
                      </View>
                    ) : null}
                  </View>
                  {/* Not while it is still typing: a timestamp appearing under a half-written
                      reply says the message is finished when it is not. */}
                  {m.at && !isFilling ? (
                    <Text
                      style={[
                        styles.stamp,
                        m.role === "user" ? styles.stampRight : styles.stampLeft,
                      ]}
                    >
                      {clockTime(m.at)}
                    </Text>
                  ) : null}
                </View>
              </EnteringRow>
              </React.Fragment>
            );
          })}
          {loading && <ThinkingBubble label={statusLabel} />}
          {queue.map((q, i) => (
            <View key={`q-${i}`} style={styles.userRow}>
              <View style={styles.userCol}>
                <TouchableOpacity onPress={() => removeQueued(i)} activeOpacity={0.7}>
                  <View style={[styles.bubble, styles.userBubble, styles.queuedBubble]}>
                    <Text style={[styles.bubbleText, styles.userBubbleText]}>{typeof q === "string" ? q : q.text}</Text>
                  </View>
                  <Text style={styles.queuedLabel}>Queued · tap to remove</Text>
                </TouchableOpacity>
              </View>
            </View>
          ))}
          {/* A permission request is not a suggestion, so it does not get a suggestion chip.
              Two buttons, one decision, and the reason stated above them — a customer deciding
              whether to hand over their location should be able to see why it is being asked
              for without scrolling back to the message. */}
          {locationAsk && !busy ? (
            <View style={styles.permCard}>
              <View style={styles.permHeadRow}>
                <View style={styles.permIcon}>
                  <Text style={styles.permIconGlyph}>◎</Text>
                </View>
                <View style={{ flex: 1 }}>
                  <Text style={styles.permTitle}>Use your location?</Text>
                  <Text style={styles.permBody}>
                    Only for this search, to work out which is closest. It is not saved.
                  </Text>
                </View>
              </View>
              <View style={styles.permButtons}>
                <TouchableOpacity
                  style={[styles.permBtn, styles.permDeny]}
                  onPress={() => {
                    setLocationAsk(false);
                    locationAskRef.current = null;
                    setSuggestedActions([]);
                    send(LOCATION_DECLINE_TOKEN, null, "Not now");
                  }}
                >
                  <Text style={styles.permDenyText}>Deny</Text>
                </TouchableOpacity>
                <TouchableOpacity
                  style={[styles.permBtn, styles.permAllow]}
                  onPress={() => {
                    setLocationAsk(false);
                    setSuggestedActions([]);
                    shareLocation();
                  }}
                >
                  <Text style={styles.permAllowText}>Allow</Text>
                </TouchableOpacity>
              </View>
            </View>
          ) : suggestedActions.length > 0 && !busy ? (
            <View style={styles.actionsRow}>
              {suggestedActions.map((action, i) => (
                <TouchableOpacity key={i} style={styles.actionChip} onPress={() => submit(action)}>
                  <Text style={styles.actionChipText}>{action}</Text>
                </TouchableOpacity>
              ))}
            </View>
          ) : null}
          {pdfLink && !busy ? (
            <View style={{ marginTop: 10 }}>
              <TouchableOpacity
                style={[styles.actionChip, { backgroundColor: "#007D77", borderColor: "#007D77" }]}
                onPress={() => Linking.openURL(pdfLink)}
              >
                <Text style={[styles.actionChipText, { color: "#fff" }]}>Download PDF statement</Text>
              </TouchableOpacity>
            </View>
          ) : null}
        </ScrollView>

        {handoff && (
          <View style={styles.handoffBanner}>
            <View style={styles.handoffDot} />
            <Text style={styles.handoffText}>
              {handoff.assignedTo
                ? `${handoff.assignedTo} from customer care is on this`
                : "Waiting for a human agent"}
              {handoff.reference ? ` · ${handoff.reference}` : ""}
            </Text>
          </View>
        )}

        {voiceMode ? (
          <View style={styles.voiceRow}>
            <VoiceDock
              ref={voiceRef}
              apiKey={apiKey}
              baseUrl={baseUrl}
              careToken={careToken}
              onUtterance={onVoiceUtterance}
              onClose={onVoiceClose}
              onVoiceText={onVoiceText}
            />
          </View>
        ) : (
        <View style={styles.inputRow}>
          <TextInput
            style={styles.input}
            value={message}
            onChangeText={setMessage}
            placeholder={busy ? "Type to queue a message…" : "Type a message..."}
            placeholderTextColor="#8AA5A3"
            multiline
            maxLength={500}
          />
          {/* One button, three states: Send when idle, Queue while a turn is running and there
              is text to hold, Stop while a turn is running and the box is empty.

              The `key` on each branch is load-bearing, not decoration. Both branches render a
              TouchableOpacity at the same position in the tree, so without distinct keys React
              reconciles them as ONE instance and merely swaps props. Tapping Stop then began the
              press-in opacity animation, `busy` flipped, and the very same instance became the
              Send button — so the press-out never arrived and the button stayed dimmed at
              activeOpacity while remaining perfectly tappable. Distinct keys force an unmount
              and remount, which resets the animation. */}
          {busy && !message.trim() ? (
            <TouchableOpacity key="stop" style={[styles.sendBtn, styles.stopBtn]} onPress={stop}>
              <View style={styles.stopIcon} />
              <Text style={styles.stopBtnText}>Stop</Text>
            </TouchableOpacity>
          ) : (
            <TouchableOpacity key="send" style={styles.sendBtn} onPress={() => submit()}>
              <Text style={styles.sendBtnText}>{busy ? "Queue" : "Send"}</Text>
            </TouchableOpacity>
          )}
          {!message.trim() && (
            <TouchableOpacity
              key="voice"
              style={styles.micBtn}
              onPress={() => {
                if (!careToken) {
                  Alert.alert("Not logged in", "Sign in first so Care can access your account.");
                  return;
                }
                setVoiceMode(true);
              }}
              accessibilityLabel="Talk to the assistant"
            >
              <Svg width={22} height={22} viewBox="0 0 24 24">
                <SvgRect x={9} y={3} width={6} height={11} rx={3} fill="#fff" />
                <SvgPath
                  d="M5.5 11a6.5 6.5 0 0 0 13 0M12 17.5V21M8.5 21h7"
                  stroke="#fff"
                  strokeWidth={2}
                  strokeLinecap="round"
                  fill="none"
                />
              </Svg>
            </TouchableOpacity>
          )}
        </View>
        )}
      </KeyboardAvoidingView>
    </Screen>
  );
}

const styles = StyleSheet.create({
  container: { flex: 1, backgroundColor: "transparent" },
  header: {
    flexDirection: "row",
    alignItems: "center",
    gap: 10,
    paddingHorizontal: 20,
    paddingTop: 12,
    paddingBottom: 8,
    borderBottomWidth: 1,
    borderBottomColor: "rgba(15,43,42,0.05)",
  },
  headerText: { flex: 1 },
  title: { fontSize: 22, fontWeight: "700", color: "#0F2B2A" },
  subtitle: { fontSize: 11, color: "#8AA5A3", marginTop: 2 },
  chatArea: { flex: 1 },
  chatContent: { padding: 16, paddingBottom: 24 },
  placeholder: { fontSize: 14, color: "#8AA5A3", textAlign: "center", marginTop: 24 },
  userRow: { flexDirection: "row", justifyContent: "flex-end", marginBottom: 12 },
  // flex-end so the avatar sits at the foot of the bubble it belongs to, however tall that bubble
  // grows — a top-aligned avatar drifts away from its message on a long reply.
  assistantRow: {
    flexDirection: "row",
    justifyContent: "flex-start",
    alignItems: "flex-end",
    marginBottom: 12,
  },
  avatar: { marginRight: 8, marginBottom: 2 },
  userCol: { maxWidth: "85%", alignItems: "flex-end" },
  // Narrower than the customer's side to leave room for the avatar without the bubble wrapping
  // awkwardly against the screen edge.
  assistantCol: { maxWidth: "80%", alignItems: "flex-start" },
  bubble: { maxWidth: "100%", paddingHorizontal: 14, paddingVertical: 10, borderRadius: 16 },
  userBubble: { backgroundColor: "#00A9A0", borderBottomRightRadius: 4 },
  assistantBubble: { backgroundColor: "rgba(15,43,42,0.05)", borderBottomLeftRadius: 4 },
  bubbleText: { fontSize: 15, color: "#0F2B2A", lineHeight: 22 },
  // The user's bubble is filled with brand teal, so its text cannot use the shared charcoal —
  // that was dark-on-dark on the old crimson fill and would be no better on teal.
  userBubbleText: { color: "#FFFFFF" },
  // A human's message must be unmistakable: its own colour, and a name above it. Sharing the
  // assistant's bubble would let a customer believe the bot said something a person said.
  agentBubble: {
    backgroundColor: "rgba(0,169,160,0.12)",
    borderBottomLeftRadius: 4,
    borderWidth: 1,
    borderColor: "rgba(0,125,119,0.35)",
    // A person is answering, not the assistant. The left edge says so at a glance, without
    // relying on the label above the bubble being read.
    borderLeftWidth: 3,
    borderLeftColor: "#007D77",
  },
  agentBubbleText: { color: "#06322F" },
  permCard: {
    marginTop: 12,
    padding: 14,
    borderRadius: 16,
    backgroundColor: "rgba(0,169,160,0.07)",
    borderWidth: 1,
    borderColor: "rgba(0,125,119,0.28)",
  },
  permHeadRow: { flexDirection: "row", alignItems: "flex-start", gap: 11 },
  permIcon: {
    width: 34,
    height: 34,
    borderRadius: 17,
    backgroundColor: "#00A9A0",
    alignItems: "center",
    justifyContent: "center",
  },
  permIconGlyph: { color: "#FFFFFF", fontSize: 17, lineHeight: 20, fontWeight: "700" },
  permTitle: { fontSize: 15, fontWeight: "700", color: "#0F2B2A", marginBottom: 2 },
  permBody: { fontSize: 13, lineHeight: 18, color: "rgba(15,43,42,0.66)" },
  permButtons: { flexDirection: "row", gap: 10, marginTop: 14 },
  permBtn: {
    flex: 1,
    paddingVertical: 12,
    borderRadius: 12,
    alignItems: "center",
    justifyContent: "center",
  },
  // Equal weight on purpose. Making Deny visually weaker than Allow is a dark pattern in a
  // permission dialog — the customer should be able to refuse as easily as agree.
  permDeny: { backgroundColor: "transparent", borderWidth: 1, borderColor: "rgba(15,43,42,0.22)" },
  permDenyText: { fontSize: 15, fontWeight: "600", color: "#0F2B2A" },
  permAllow: { backgroundColor: "#00A9A0" },
  permAllowText: { fontSize: 15, fontWeight: "700", color: "#FFFFFF" },
  // Quiet by design. A timestamp is reference information a reader looks for deliberately; at
  // full contrast it competes with the message on every single line.
  stamp: { fontSize: 10.5, color: "rgba(15,43,42,0.42)", marginTop: 3 },
  stampLeft: { marginLeft: 6, textAlign: "left" },
  stampRight: { marginRight: 6, textAlign: "right" },
  dayRow: { flexDirection: "row", alignItems: "center", gap: 10, marginVertical: 14, paddingHorizontal: 8 },
  dayRule: { flex: 1, height: 1, backgroundColor: "rgba(15,43,42,0.10)" },
  dayLabel: {
    fontSize: 11,
    fontWeight: "700",
    color: "rgba(15,43,42,0.45)",
    letterSpacing: 0.4,
    textTransform: "uppercase",
  },
  agentName: { fontSize: 11, color: "#007D77", marginBottom: 4, marginLeft: 4, fontWeight: "700" },
  handoffBanner: {
    flexDirection: "row",
    alignItems: "center",
    paddingHorizontal: 16,
    paddingVertical: 8,
    backgroundColor: "#0F2B2A",
    borderTopWidth: 1,
    borderTopColor: "rgba(0,169,160,0.33)",
  },
  handoffDot: { width: 8, height: 8, borderRadius: 4, backgroundColor: "#00A9A0", marginRight: 8 },
  handoffText: { color: "#C7EAE7", fontSize: 12, flex: 1 },
  thinkingBubble: { flexDirection: "row", alignItems: "center", minWidth: 120 },
  thinkingText: { fontSize: 14, color: "#00A9A0", fontStyle: "italic", letterSpacing: 0.3, marginLeft: 10 },
  dotsRow: { flexDirection: "row", alignItems: "flex-end", height: 12 },
  dot: { marginRight: 4 },
  // The caret sits under the text rather than inside it: as a character it re-laid-out the
  // whole paragraph on every blink, and on a wrapping reply that shifted the last line.
  caretHolder: { position: "absolute", right: 10, bottom: 12 },
  caret: { width: 2, height: 16, borderRadius: 1, backgroundColor: "#00A9A0" },
  actionsRow: { flexDirection: "row", flexWrap: "wrap", marginTop: 4 },
  actionChip: { backgroundColor: "rgba(0,169,160,0.18)", paddingHorizontal: 12, paddingVertical: 8, borderRadius: 16, marginRight: 8, marginBottom: 8 },
  actionChipText: { fontSize: 13, color: "#4A6B69" },
  // Clears the floating tab bar. Without this the composer sits behind it and the send button
  // is unreachable — the single worst place in the app for a hidden control.
  inputRow: {
    flexDirection: "row",
    alignItems: "flex-end",
    padding: 12,
    paddingBottom: SCROLL_BOTTOM_INSET,
    backgroundColor: "transparent",
    borderTopWidth: 1,
    borderTopColor: "rgba(0,169,160,0.18)",
  },
  input: {
    flex: 1,
    backgroundColor: "rgba(15,43,42,0.05)",
    borderWidth: 1,
    borderColor: "rgba(0,169,160,0.18)",
    borderRadius: 22,
    paddingHorizontal: 16,
    paddingVertical: 10,
    paddingTop: 10,
    color: "#0F2B2A",
    fontSize: 15,
    maxHeight: 100,
  },
  sendBtn: { backgroundColor: "#00A9A0", marginLeft: 8, paddingHorizontal: 20, paddingVertical: 12, borderRadius: 22, justifyContent: "center", minHeight: 44 },
  sendBtnText: { color: "#fff", fontWeight: "600", fontSize: 15 },
  micBtn: { backgroundColor: "#F58220", marginLeft: 8, width: 44, height: 44, borderRadius: 22, alignItems: "center", justifyContent: "center" },
  voiceRow: {
    paddingBottom: SCROLL_BOTTOM_INSET,
    borderTopWidth: 1,
    borderTopColor: "rgba(0,169,160,0.18)",
  },
  // Stop reads as a neutral control, not a second primary action competing with Send.
  stopBtn: { backgroundColor: "rgba(0,169,160,0.18)", flexDirection: "row", alignItems: "center", paddingHorizontal: 16 },
  stopIcon: { width: 11, height: 11, borderRadius: 2, backgroundColor: "#0F2B2A", marginRight: 8 },
  stopBtnText: { color: "#0F2B2A", fontWeight: "600", fontSize: 15 },
  // A queued message is the customer's own text waiting its turn: same bubble, dimmed.
  queuedBubble: { opacity: 0.45 },
  queuedLabel: { fontSize: 11, color: "#8AA5A3", marginTop: 4, marginRight: 4, textAlign: "right" },
  note: { fontSize: 12, color: "#8AA5A3", textAlign: "center", marginBottom: 12, fontStyle: "italic" },
});
