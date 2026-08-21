import React, { useState, useRef, useEffect } from "react";
import {
  View,
  Text,
  TextInput,
  TouchableOpacity,
  StyleSheet,
  ScrollView,
  Alert,
  KeyboardAvoidingView,
  Platform,
  Linking,
  Animated,
  Easing,
} from "react-native";
import { useApiKey } from "../context/ApiKeyContext";
import { useAuth } from "../context/AuthContext";
import { careChatStream, careSessionMessages } from "../api";
import { registerForPush } from "../push";
import * as SecureStore from "expo-secure-store";

// ── Reveal pacing ───────────────────────────────────────────────────────────────────────────
// The server sends the reply as fast as it can, which is not the speed anyone wants to read it
// at: a scripted answer arrives as ~30 deltas inside one second, and an LLM turn sits silent
// for several seconds and then lands almost whole. Both paint as a wall of text appearing at
// once. XHR compounds it by handing over several SSE frames per progress tick.
//
// How fast text *arrives* is a transport detail; how it is *revealed* is a presentation choice,
// so the pacing lives here rather than as sleeps in the API — which would slow every other
// consumer of /care/chat/stream down to reading speed for no reason.
const REVEAL_TICK_MS = 24;
const REVEAL_MIN_CHARS = 2;
// Each tick takes this fraction of whatever is still waiting, with the floor above, so the
// type-out starts brisk and settles — and long replies speed up instead of trickling. Measured
// end to end: a 40-character line takes ~0.5s, the 420-character topic list ~2.7s, and a
// 3,000-character statement ~5s, rather than the 35s a fixed 85 chars/sec would take.
const REVEAL_TARGET_MS = 1200;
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

// While a human owns the conversation the assistant stops replying, so nothing arrives on the
// send-response path — the agent's messages have to be fetched. Three seconds is fast enough that
// a reply feels like chat and slow enough to be free: it only runs during a handoff, which is rare
// and short, and it stops the moment the case is closed.
const HANDOFF_POLL_MS = 3000;

// Three dots that rise in sequence — the conventional "writing…" cue, and calmer than text
// that pulses. Shown with the server's own status line, so the wait says what is happening
// ("Looking at your account…") instead of just that something is.
function TypingDots({ color = "#93c5fd", size = 6 }) {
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
      <View style={[styles.bubble, styles.assistantBubble, styles.thinkingBubble]}>
        <TypingDots />
        {label ? <Text style={styles.thinkingText}>{label}</Text> : null}
      </View>
    </EnteringRow>
  );
}

export default function CareTestScreen() {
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
  const [suggestedActions, setSuggestedActions] = useState([]);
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
      const next = [...prev];
      const last = next[next.length - 1];
      if (last && last.role === "assistant" && last.streaming) {
        next[next.length - 1] = { ...last, content };
      } else {
        next.push({ role: "assistant", content, streaming: true });
      }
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

  // Ask for anything new, render only what this app could not already know about — the agent's
  // messages. The customer's own turns and the assistant's replies are on screen from the send
  // path, so filtering by role is what keeps this from duplicating the conversation.
  const pollOnce = async () => {
    try {
      const data = await careSessionMessages(apiKey, baseUrl, sessionId, cursorRef.current, {
        careToken,
      });
      if (data.cursor) cursorRef.current = data.cursor;
      const fromAgent = (data.messages || []).filter((m) => m.role === "agent");
      if (fromAgent.length) {
        setMessages((prev) => [
          ...prev,
          ...fromAgent.map((m) => ({ role: "agent", content: m.content, author: data.assigned_to })),
        ]);
      }
      if (data.handoff_active) {
        const next = { reference: data.reference_code, assignedTo: data.assigned_to };
        handoffRef.current = next;
        setHandoff(next);
      } else if (handoffRef.current) {
        // The case was closed — the assistant is answering again, so stop asking.
        handoffRef.current = null;
        setHandoff(null);
        stopPolling();
        setMessages((prev) => [...prev, { role: "note", content: "Your case was closed. I'm back with you." }]);
        return;
      }
    } catch {
      // A failed poll is not worth telling the customer about; the next one is 3s away.
    }
    if (handoffRef.current) pollTimerRef.current = setTimeout(pollOnce, HANDOFF_POLL_MS);
  };

  const startPolling = (state) => {
    handoffRef.current = state;
    setHandoff(state);
    // Fire once straight away, then settle into the interval. An agent can have replied while the
    // customer was still reading the handoff message, and a three-second blank start looks broken.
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
      if (data.suggested_actions?.length) setSuggestedActions(data.suggested_actions);
      if (data.pdf_url) {
        setPdfLink(`${(baseUrl || "http://localhost:8000").replace(/\/$/, "")}${data.pdf_url}`);
      }
    }
    abortRef.current = null;
    setLoading(false);
    setStreaming(false);
    setStatusLabel("");
    // Drop the streaming marker so the next turn starts a new bubble and the caret goes away.
    setMessages((prev) =>
      prev.map((m, i) => (i === prev.length - 1 && m.streaming ? { ...m, streaming: false } : m))
    );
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
    const n = Math.max(REVEAL_MIN_CHARS, Math.ceil(pendingRef.current.length / REVEAL_TICKS_PER_PASS));
    revealedRef.current += pendingRef.current.slice(0, n);
    pendingRef.current = pendingRef.current.slice(n);
    paintRevealed();
  };

  const startRevealTimer = () => {
    if (!revealTimerRef.current) revealTimerRef.current = setInterval(tick, REVEAL_TICK_MS);
  };

  useEffect(() => {
    let cancelled = false;
    (async () => {
      if (!customerId) return;
      // SecureStore keys allow letters, digits, ".", "-" and "_" only.
      const key = `care_session_${String(customerId).replace(/[^A-Za-z0-9._-]/g, "_")}`;
      let id = null;
      try {
        id = await SecureStore.getItemAsync(key);
      } catch {
        id = null;
      }
      if (!id) {
        id = `sess-${Date.now()}`;
        try {
          await SecureStore.setItemAsync(key, id);
        } catch {
          // Storage unavailable: carry on with an in-memory id. A conversation that does not
          // survive a restart is worse than none, but it is not a reason to break the chat.
        }
      }
      if (!cancelled) setSessionId(id);
    })();
    return () => {
      cancelled = true;
    };
  }, [customerId]);

  // Bring the conversation back. Without this a resumed session is a blank screen with a backend
  // that remembers everything — the customer would repeat themselves to an assistant that already
  // knew, and would not see the agent messages waiting for them.
  useEffect(() => {
    if (!sessionId || !apiKey || !careToken || restoredRef.current) return;
    restoredRef.current = true;
    (async () => {
      try {
        const data = await careSessionMessages(apiKey, baseUrl, sessionId, null, { careToken });
        if (data.cursor) cursorRef.current = data.cursor;
        const history = (data.messages || [])
          .filter((m) => (m.content || "").trim())
          .map((m) => ({
            role: m.role === "user" ? "user" : m.role === "agent" ? "agent" : "assistant",
            content: m.content,
            author: m.role === "agent" ? data.assigned_to : undefined,
          }));
        if (history.length) setMessages(history);
        // If a person still owns the conversation, pick the polling straight back up — the whole
        // point of persisting the id.
        if (data.handoff_active) {
          startPolling({ reference: data.reference_code, assignedTo: data.assigned_to });
        }
      } catch {
        // A new session has no history and the endpoint 404s; that is the normal first-run path.
      }
    })();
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

  const send = (text) => {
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
    setMessages((prev) => [...prev, { role: "user", content: toSend }]);
    setLoading(true);
    setStreaming(false);
    setStatusLabel("");
    setSuggestedActions([]);
    setPdfLink(null);
    pendingRef.current = "";
    revealedRef.current = "";
    finalRef.current = null;
    stopStatusTimer();

    abortRef.current = careChatStream(
      apiKey,
      baseUrl,
      {
        session_id: sessionId,
        customer_id: customerId,
        message: toSend,
        channel: "mobile_app",
      },
      {
        careToken,
        onStatus: (label) => enqueueStatus(label),
        onDelta: (chunk) => {
          // Buffered, not painted: the reply types itself out of here rather than appearing in
          // whatever lumps the wire delivered, and only once any progress lines have had their
          // turn on screen.
          pendingRef.current += chunk;
          maybeStartReveal();
        },
        // The bank withdrew a partially written reply. Clear the bubble AND the buffer, or the
        // retracted text would keep typing itself out after the retraction.
        onReset: () => {
          pendingRef.current = "";
          revealedRef.current = "";
          setMessages((prev) => {
            const next = [...prev];
            const last = next[next.length - 1];
            if (last && last.role === "assistant" && last.streaming) next.pop();
            return next;
          });
          // Back to the thinking indicator: the bubble just went away and the replacement has
          // not started arriving, so without this the screen shows nothing at all mid-turn.
          setStreaming(false);
          setLoading(true);
        },
        onDone: (data) => {
          // Held, not applied: cutting to the full text here is exactly the "appears all at
          // once" behaviour, since `done` follows the last delta almost immediately.
          //
          // The payload is still authoritative. Normally it is precisely what we have plus
          // what is queued, so re-deriving the remainder from it costs nothing and repairs the
          // bubble if a delta was dropped on the wire.
          const target = data?.response ?? "";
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

          // A person now owns this conversation, so start watching for their messages. The chat
          // stream is per-turn — it closes when this reply finishes — so an agent replying two
          // minutes later has nothing to write to and the customer would never see it. This is the
          // only thing that starts the poll, and it was missing: the loop below existed and nobody
          // called it, so agent replies sat in the database, correctly saved and never delivered.
          //
          // HUMAN_ESCALATION is the turn that hands over; HUMAN_HANDOFF is every turn after it.
          // Also keyed on escalate_to_human so a handoff raised by any other path still polls.
          if (
            data.intent === "HUMAN_ESCALATION" ||
            data.intent === "HUMAN_HANDOFF" ||
            data.escalate_to_human
          ) {
            startPolling(handoffRef.current || { reference: null, assignedTo: null });
          }

          // Same gate as a delta: a turn can finish without ever sending one, and progress lines
          // may still be showing.
          maybeStartReveal();
        },
        onError: (e) => {
          pendingRef.current = "";
          finalRef.current = null;
          if (stoppedRef.current) {
            setMessages((prev) => [...prev, { role: "note", content: "Stopped" }]);
          } else {
            setMessages((prev) => [...prev, { role: "assistant", content: "Error: " + e.message }]);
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
    send(next);
  }, [busy]);

  // Single entry point for the Send/Queue button and the suggested-action chips: while a
  // turn is running the message is queued instead of sent, so nothing is lost and the
  // customer never has to wait to type.
  const submit = (text) => {
    const toSend = (text || message || "").trim();
    if (!toSend) return;
    setMessage("");
    // Stop is one-shot: sending again re-arms the queue drain it suppressed.
    stoppedRef.current = false;
    if (busy) {
      setQueueBoth([...queueRef.current, toSend]);
      return;
    }
    send(toSend);
  };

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
    <KeyboardAvoidingView
      style={styles.container}
      behavior={Platform.OS === "ios" ? "padding" : undefined}
      keyboardVerticalOffset={80}
    >
      <View style={styles.header}>
        <Text style={styles.title}>Care chat</Text>
        <Text style={styles.subtitle}>Session: {(sessionId || "…").slice(0, 18)}… · Customer: {customerId}</Text>
      </View>

      <ScrollView
        ref={scrollRef}
        style={styles.chatArea}
        contentContainerStyle={styles.chatContent}
        onContentSizeChange={() => scrollRef.current?.scrollToEnd({ animated: true })}
      >
        {messages.length === 0 && (
          <Text style={styles.placeholder}>Send a message to start. Try "Hello" or "What is my balance?"</Text>
        )}
        {messages.map((m, i) => {
          if (m.role === "note") {
            return (
              <Text key={i} style={styles.note}>
                {m.content}
              </Text>
            );
          }
          const isFilling = m.role === "assistant" && m.streaming;
          const isAgent = m.role === "agent";
          return (
            <EnteringRow key={i} style={m.role === "user" ? styles.userRow : styles.assistantRow}>
              <View style={m.role === "user" ? styles.userCol : styles.assistantCol}>
                {isAgent && (
                  <Text style={styles.agentName}>
                    {(m.author || "").split("@")[0] || "Customer care"} · human agent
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
                  <Text style={styles.bubbleText}>
                    {m.content}
                    {isFilling ? " " : ""}
                  </Text>
                  {isFilling ? (
                    <View style={styles.caretHolder}>
                      <BlinkingCaret />
                    </View>
                  ) : null}
                </View>
              </View>
            </EnteringRow>
          );
        })}
        {loading && <ThinkingBubble label={statusLabel} />}
        {queue.map((q, i) => (
          <View key={`q-${i}`} style={styles.userRow}>
            <View style={styles.userCol}>
              <TouchableOpacity onPress={() => removeQueued(i)} activeOpacity={0.7}>
                <View style={[styles.bubble, styles.userBubble, styles.queuedBubble]}>
                  <Text style={styles.bubbleText}>{q}</Text>
                </View>
                <Text style={styles.queuedLabel}>Queued · tap to remove</Text>
              </TouchableOpacity>
            </View>
          </View>
        ))}
        {suggestedActions.length > 0 && !busy && (
          <View style={styles.actionsRow}>
            {suggestedActions.map((action, i) => (
              <TouchableOpacity key={i} style={styles.actionChip} onPress={() => submit(action)}>
                <Text style={styles.actionChipText}>{action}</Text>
              </TouchableOpacity>
            ))}
          </View>
        )}
        {pdfLink && !busy ? (
          <View style={{ marginTop: 10 }}>
            <TouchableOpacity
              style={[styles.actionChip, { backgroundColor: "#0f4c75", borderColor: "#0f4c75" }]}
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
              ? `${handoff.assignedTo.split("@")[0]} from customer care is on this`
              : "Waiting for a human agent"}
            {handoff.reference ? ` · ${handoff.reference}` : ""}
          </Text>
        </View>
      )}

      <View style={styles.inputRow}>
        <TextInput
          style={styles.input}
          value={message}
          onChangeText={setMessage}
          placeholder={busy ? "Type to queue a message…" : "Type a message..."}
          placeholderTextColor="#64748b"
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
      </View>
    </KeyboardAvoidingView>
  );
}

const styles = StyleSheet.create({
  container: { flex: 1, backgroundColor: "#0f172a" },
  header: { paddingHorizontal: 20, paddingTop: 12, paddingBottom: 8, borderBottomWidth: 1, borderBottomColor: "#1e293b" },
  title: { fontSize: 22, fontWeight: "700", color: "#f1f5f9" },
  subtitle: { fontSize: 11, color: "#64748b", marginTop: 2 },
  chatArea: { flex: 1 },
  chatContent: { padding: 16, paddingBottom: 24 },
  placeholder: { fontSize: 14, color: "#64748b", textAlign: "center", marginTop: 24 },
  userRow: { flexDirection: "row", justifyContent: "flex-end", marginBottom: 12 },
  assistantRow: { flexDirection: "row", justifyContent: "flex-start", marginBottom: 12 },
  userCol: { maxWidth: "85%", alignItems: "flex-end" },
  assistantCol: { maxWidth: "85%", alignItems: "flex-start" },
  bubble: { maxWidth: "100%", paddingHorizontal: 14, paddingVertical: 10, borderRadius: 16 },
  userBubble: { backgroundColor: "#c9184a", borderBottomRightRadius: 4 },
  assistantBubble: { backgroundColor: "#1e293b", borderBottomLeftRadius: 4 },
  bubbleText: { fontSize: 15, color: "#e2e8f0", lineHeight: 22 },
  // A human's message must be unmistakable: its own colour, and a name above it. Sharing the
  // assistant's bubble would let a customer believe the bot said something a person said.
  agentBubble: { backgroundColor: "#134e4a", borderBottomLeftRadius: 4, borderWidth: 1, borderColor: "#2dd4bf55" },
  agentName: { fontSize: 11, color: "#5eead4", marginBottom: 4, marginLeft: 4, fontWeight: "600" },
  handoffBanner: {
    flexDirection: "row",
    alignItems: "center",
    paddingHorizontal: 16,
    paddingVertical: 8,
    backgroundColor: "#134e4a",
    borderTopWidth: 1,
    borderTopColor: "#2dd4bf55",
  },
  handoffDot: { width: 8, height: 8, borderRadius: 4, backgroundColor: "#2dd4bf", marginRight: 8 },
  handoffText: { color: "#99f6e4", fontSize: 12, flex: 1 },
  thinkingBubble: { flexDirection: "row", alignItems: "center", minWidth: 120 },
  thinkingText: { fontSize: 14, color: "#93c5fd", fontStyle: "italic", letterSpacing: 0.3, marginLeft: 10 },
  dotsRow: { flexDirection: "row", alignItems: "flex-end", height: 12 },
  dot: { marginRight: 4 },
  // The caret sits under the text rather than inside it: as a character it re-laid-out the
  // whole paragraph on every blink, and on a wrapping reply that shifted the last line.
  caretHolder: { position: "absolute", right: 10, bottom: 12 },
  caret: { width: 2, height: 16, borderRadius: 1, backgroundColor: "#93c5fd" },
  actionsRow: { flexDirection: "row", flexWrap: "wrap", marginTop: 4 },
  actionChip: { backgroundColor: "#334155", paddingHorizontal: 12, paddingVertical: 8, borderRadius: 8, marginRight: 8, marginBottom: 8 },
  actionChipText: { fontSize: 13, color: "#94a3b8" },
  inputRow: { flexDirection: "row", alignItems: "flex-end", padding: 12, paddingBottom: 24, backgroundColor: "#0f172a", borderTopWidth: 1, borderTopColor: "#1e293b" },
  input: {
    flex: 1,
    backgroundColor: "#1e293b",
    borderWidth: 1,
    borderColor: "#334155",
    borderRadius: 22,
    paddingHorizontal: 16,
    paddingVertical: 10,
    paddingTop: 10,
    color: "#e2e8f0",
    fontSize: 15,
    maxHeight: 100,
  },
  sendBtn: { backgroundColor: "#c9184a", marginLeft: 8, paddingHorizontal: 20, paddingVertical: 12, borderRadius: 22, justifyContent: "center", minHeight: 44 },
  sendBtnText: { color: "#fff", fontWeight: "600", fontSize: 15 },
  // Stop reads as a neutral control, not a second primary action competing with Send.
  stopBtn: { backgroundColor: "#334155", flexDirection: "row", alignItems: "center", paddingHorizontal: 16 },
  stopIcon: { width: 11, height: 11, borderRadius: 2, backgroundColor: "#e2e8f0", marginRight: 8 },
  stopBtnText: { color: "#e2e8f0", fontWeight: "600", fontSize: 15 },
  // A queued message is the customer's own text waiting its turn: same bubble, dimmed.
  queuedBubble: { opacity: 0.45 },
  queuedLabel: { fontSize: 11, color: "#64748b", marginTop: 4, marginRight: 4, textAlign: "right" },
  note: { fontSize: 12, color: "#64748b", textAlign: "center", marginBottom: 12, fontStyle: "italic" },
});
