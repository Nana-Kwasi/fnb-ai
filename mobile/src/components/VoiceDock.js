import React, { memo, useCallback, useEffect, useImperativeHandle, useRef, useState, forwardRef } from "react";
import { StyleSheet, Text, TouchableOpacity, View } from "react-native";
import {
  RecordingPresets,
  createAudioPlayer,
  requestRecordingPermissionsAsync,
  setAudioModeAsync,
  useAudioRecorder,
  useAudioRecorderState,
} from "expo-audio";
import * as FileSystem from "expo-file-system/legacy";
import VoiceIo from "../../modules/voice-io";
import VoiceOrb from "./VoiceOrb";
import { careVoiceSpeak, careVoiceTranscribe } from "../api";
import { ALL_PHRASES, DIDNT_CATCH, NO_CONNECTION, chooseAck } from "../voiceAcks";
import { ALL_BACKCHANNELS, classifyTurn, pickBackchannel } from "../voiceTurn";
import { brand, palette } from "../theme";

/**
 * Voice mode, docked where the composer sits. The chat above keeps the record: what the
 * customer said lands as their bubble, the reply types itself out as it is spoken.
 *
 * One turn:
 *   listening -> (customer stops talking) -> transcribing -> onUtterance(text)
 *   -> thinking (the chat screen streams the reply and forwards it here)
 *   -> speaking, sentence by sentence as the reply arrives -> listening
 *
 * The reply is whatever the chat path wrote. This component never talks to the care engine
 * itself, so a spoken request gets the same consent gate, emergency flow and grounding as a
 * typed one.
 *
 * Two audio paths:
 *   - VoiceIo (development build, iOS): one engine with the phone's echo canceller, so the mic
 *     stays open while the assistant speaks and the customer can simply talk over it.
 *   - expo-audio (Expo Go, Android): no echo cancellation, so the mic is closed while the
 *     assistant speaks — it would hear itself — and interrupting is a tap on the orb.
 */

const NATIVE = !!VoiceIo;
// iOS 17+: the voice processor can say "the customer is talking" while the mic is muted.
const MUTED_BARGE = (() => {
  try {
    return NATIVE && !!VoiceIo.supportsMutedSpeechDetection?.();
  } catch {
    return false;
  }
})();

// Voice-activity detection on the input level (dBFS). Runs on the phone: sending silence to the
// server just to learn it was silence would cost time and money.
//
// Tuned after the first device test, where a quiet room started turns on its own. Someone
// holding the phone and talking is far louder than a TV or a conversation across the room, so
// the bar is set for close speech: well above the room, and sustained.
const METER_MS = 100;
const SPEECH_MIN_DB = -35;
const SPEECH_OVER_FLOOR_DB = 15;
// "Hi" is about a third of a second, so a half-second bar never let a greeting start a turn.
// The server's no-speech check is what stops short noises from becoming words.
const SPEECH_START_MS = 300;
// How long a pause ends the turn. Every millisecond here is added to every reply, and 0.7s is
// still longer than the gap between words in normal speech.
const END_SILENCE_MS = 700;
const MAX_TURN_MS = 30000;
// While nobody speaks (expo-audio path) the recording is restarted on this cycle, so the clip
// eventually uploaded holds the customer's words and not minutes of room noise before them.
const IDLE_RESTART_MS = 15000;
// Talking over the assistant (native path). The canceller removes most of the reply from the
// mic, not all of it, so the bar is higher than for a normal turn and a little shorter: a person
// cutting in is loud and immediate.
// While the assistant plays, the phone's echo canceller turns the microphone right down (the
// recording showed -88 to -100 dB under playback), so a customer saying "wait" never reached the
// old -30 dB bar and the reply ran on to the end. The bar is now set against what is left of
// the echo, not against normal speaking level.
const BARGE_MIN_DB = -42;
const BARGE_OVER_FLOOR_DB = 12;
const BARGE_START_MS = 300;
// Audio kept from before speech was detected, so the first word survives detection.
// Generous on purpose: a clip that starts mid-word ("…balance") came back from the
// transcriber as nothing at all. The native buffer holds 2s.
const PRE_ROLL_MS = 1500;
const BARGE_PRE_ROLL_MS = 1500;

// Transcribing while the customer is still talking (native path). The transcriber only takes
// finished recordings, so the recording so far is sent at every short pause and the newest
// result kept: when the turn ends, the words are usually already back, and in the meantime they
// are shown as a live caption.
const SPEC_PAUSE_MS = 250;        // a pause this long triggers a transcription of what was said
const LIVE_CAPTION_MS = 2000;     // and during long unbroken speech, one this often for the caption
// Nothing is sent until this much speech exists. A snapshot taken at the first syllable held
// 0.4s of speech and came back as nonsense ("Homeloo", "I am a ssqh"), which then showed as the
// caption.
const SPEC_MIN_SPEECH_MS = 800;
// Turn-taking (native path). At a pause the words so far decide whether the turn is over. If the
// customer stopped mid-thought ("If I'm to build,") the assistant says "Mm-hmm" and waits this
// much longer, up to MAX_HOLDS times, before taking what it has as the turn.
const HOLD_SILENCE_MS = 2500;
const MAX_HOLDS = 2;
// Only "um"s and no words: they are thinking. Wait this long in silence before quietly starting
// over, rather than answering a hesitation or saying "I didn't catch that".
const HESITATION_GIVE_UP_MS = 9000;
// Speech-rate estimate for the text pace when the real clip length is unknown (expo-audio).
const CHARS_PER_SECOND = 15;

// Speech is chunked at sentence ends so the first sentence plays while the rest is written.
// Tiny chunks would each pay the ~1s synthesis round trip, so later ones are batched.
const FIRST_CHUNK_MIN = 1;
const CHUNK_MIN = 80;
// Long replies (a transaction list) are for reading. Say the start, point at the screen.
const SPOKEN_LIMIT = 650;
const REST_ON_SCREEN = "I've put the rest on your screen.";

const SENTENCE_END = /[.!?](?=\s|$)|\n/g;

const dbToLevel = (db) => Math.max(0, Math.min(1, (db + 55) / 45));

// The room's level is carried between turns rather than re-learnt from the first reading of
// each one. Re-learning it was the cause of clipped sentences: when listening resumed while the
// customer was already talking, their voice became "the room", speech then had to be 15 dB
// louder than itself, and recording only began at the next pause — "Which balance is the model
// talking about?" arrived as "…are you talking about?".
const QUIET_ROOM_DB = -60;
const roomFloor = { db: null };
const freshVad = () => ({
  floor: roomFloor.db ?? QUIET_ROOM_DB,
  speechMs: 0, heard: false, heardAt: 0, lastSpeechAt: 0, startedAt: Date.now(),
});

// Into the device log next to the audio levels (read with `devicectl ... --console`).
const dlog = (msg) => {
  if (!NATIVE) return;
  try {
    VoiceIo.log?.(msg);
  } catch {
    /* diagnostics only */
  }
};

const VoiceDock = forwardRef(function VoiceDock(
  { apiKey, baseUrl, careToken, onUtterance, onClose, onVoiceText },
  ref,
) {
  // "warming" until the microphone has actually delivered sound: tapping the mic and being told
  // "Listening…" before anything can be heard reads as broken when the first words are lost.
  const [phase, setPhase] = useState("warming");
  const [caption, setCaption] = useState("Getting ready…");
  const phaseRef = useRef("warming");
  const gotLevel = useRef(false);
  const levelRef = useRef(0);

  // Hooks cannot be conditional, so the expo-audio recorder exists on both paths; the native
  // path simply never starts it.
  const recorder = useAudioRecorder({ ...RecordingPresets.HIGH_QUALITY, isMeteringEnabled: true });
  const recState = useAudioRecorderState(recorder, METER_MS);

  const vad = useRef(freshVad());
  const barge = useRef({ floor: null, speechMs: 0 });

  // Reply -> speech state. Refs, because deltas arrive from the chat screen's stream callbacks.
  const replyBuf = useRef("");
  const spokenChars = useRef(0);
  const capped = useRef(false);
  const replyDone = useRef(false);
  const ignoreReply = useRef(false);
  const clips = useRef([]);          // [{ text, audio: Promise<uri|null> }]
  const playing = useRef(false);
  const player = useRef(null);       // expo-audio player
  const nativeEnd = useRef(null);    // resolves the native clip that is playing
  // Transcriptions taken while the customer is speaking. `takenAt` says how much of the turn a
  // result covers: one taken after the last moment of speech covers all of it.
  const spec = useRef(null);         // { takenAt, promise }
  const lastSnapAt = useRef(0);
  const heardSoFar = useRef("");     // newest partial transcript, for the caption and the ack
  const turnSeq = useRef(0);
  // Acknowledgements, synthesised once per voice session and played from the phone.
  const ackAudio = useRef({});       // phrase -> Promise<uri|null>
  const lastAck = useRef(null);
  const alive = useRef(true);
  const clipSeq = useRef(0);
  const deciding = useRef(false);
  const lastBackchannel = useRef(null);

  const go = (p) => {
    const prev = phaseRef.current;
    if (NATIVE && prev !== p) {
      try {
        VoiceIo.log?.(`phase ${prev} -> ${p}`);
        // While the assistant speaks the microphone is muted and the voice processor listens
        // for the customer instead: under playback the echo canceller turns a normal voice down
        // to almost nothing, so a level threshold only ever caught a raised one.
        if (MUTED_BARGE && p === "speaking") VoiceIo.setInputMuted(true);
        else if (MUTED_BARGE && prev === "speaking") VoiceIo.setInputMuted(false);
      } catch {
        /* diagnostics only */
      }
    }
    phaseRef.current = p;
    setPhase(p);
  };

  // ── Listening ─────────────────────────────────────────────────────────────────────────

  const startListening = useCallback(async () => {
    if (!alive.current) return;
    try {
      if (!NATIVE) {
        await setAudioModeAsync({ allowsRecording: true, playsInSilentMode: true });
        await recorder.prepareToRecordAsync();
        recorder.record();
      }
      // Native: the microphone is always running; nothing is written until speech starts.
      vad.current = freshVad();
      spec.current = null;
      heardSoFar.current = "";
      turnSeq.current += 1;
      levelRef.current = 0;
      if (gotLevel.current) {
        setCaption("Listening…");
        go("listening");
      } else {
        // The first level reading flips this to listening (see onMeter).
        setCaption("Getting ready…");
        go("warming");
      }
    } catch (e) {
      setCaption("Couldn't start the microphone.");
      go("error");
    }
  }, [recorder]);

  const stopRecording = async () => {
    levelRef.current = 0;
    if (NATIVE) {
      try {
        return await VoiceIo.endCapture();
      } catch {
        return null;
      }
    }
    try {
      await recorder.stop();
    } catch {
      /* already stopped */
    }
    return recorder.uri;
  };

  // Send the recording so far to the transcriber without stopping it.
  const snapshot = async (now) => {
    lastSnapAt.current = now;
    const turn = turnSeq.current;
    let uri = null;
    try {
      uri = await VoiceIo.snapshotCapture();
    } catch {
      return;
    }
    if (!uri) return;
    const promise = careVoiceTranscribe(apiKey, baseUrl, uri, { careToken })
      // A failed request is not "nothing was said": marked so the turn can retry and, if the
      // network really is down, say so rather than "I didn't catch that".
      .catch(() => ({ failed: true, text: "", confidence: null }))
      .then((result) => {
        FileSystem.deleteAsync(uri, { idempotent: true }).catch(() => {});
        // Only the newest snapshot of the current turn may update the caption.
        if (!result?.failed && result?.text && turn === turnSeq.current && spec.current?.promise === promise) {
          heardSoFar.current = result.text;
          if (phaseRef.current === "listening") setCaption(result.text);
        }
        return result;
      });
    spec.current = { takenAt: now, promise, turn };
  };

  // Play one of the pre-synthesised phrases ahead of anything queued after it.
  const speakPhrase = (phrase) => {
    const audio = ackAudio.current[phrase];
    if (!audio) {
      setCaption(phrase);
      return;
    }
    clips.current.unshift({ text: phrase, audio, keep: true });
    playNext();
  };

  const finishTurn = useCallback(async (decided) => {
    if (phaseRef.current !== "listening") return;
    go("transcribing");
    const v = vad.current;
    const ready = decided && !decided.retry
      ? { promise: Promise.resolve(decided) }
      : !decided && NATIVE && spec.current && spec.current.takenAt >= v.lastSpeechAt ? spec.current : null;
    const uri = await stopRecording();
    if (!v.heard || !uri) {
      startListening();
      return;
    }
    // A fresh reply is coming; forget everything about the last one.
    replyBuf.current = "";
    spokenChars.current = 0;
    capped.current = false;
    replyDone.current = false;
    ignoreReply.current = false;
    clips.current = [];

    setCaption(heardSoFar.current || "…");

    let text = "";
    try {
      // A transcription taken after the last moment of speech already covers the whole turn.
      const early = ready ? await ready.promise : null;
      text = early?.text ?? "";
      // No usable early result (none taken, or its request failed): transcribe the whole turn.
      if (!early || early.failed) text = (await careVoiceTranscribe(apiKey, baseUrl, uri, { careToken })).text;
    } catch (e) {
      // A rejected login is not a hearing problem, and retrying cannot fix it: every care call
      // fails the same way until the customer signs in again.
      if (/token|unauthori[sz]ed|bearer/i.test(e?.message || "")) {
        setCaption("Your session has expired. Sign out and sign in again to keep talking.");
        go("error");
        return;
      }
      // The words could not be sent. Say so — it is the connection, not the customer.
      replyDone.current = true;
      speakPhrase(NO_CONNECTION);
      if (!ackAudio.current[NO_CONNECTION]) setTimeout(startListening, 1500);
      return;
    } finally {
      if (NATIVE) FileSystem.deleteAsync(uri, { idempotent: true }).catch(() => {});
    }
    if (!alive.current) return;
    if (!text.trim()) {
      // Never fail silently, and say it rather than only show it: someone who spoke and got
      // nothing back assumes it is broken. Listening resumes when it has been said.
      replyDone.current = true;
      speakPhrase(DIDNT_CATCH);
      if (!ackAudio.current[DIDNT_CATCH]) setTimeout(startListening, 1500);
      return;
    }
    setCaption(text);
    // Now that the words are known, acknowledge them — only with a phrase that fits what was
    // said, and only while the answer and its voice are still being made.
    const ack = chooseAck(text, lastAck.current);
    if (ack) {
      lastAck.current = ack;
      speakPhrase(ack);
    }
    if (phaseRef.current === "transcribing") go("thinking");
    onUtterance?.(text.trim());
  }, [apiKey, baseUrl, careToken, onUtterance, startListening]);

  // Say a short phrase while still listening ("Mm-hmm."). Not queued with the reply: the
  // customer is mid-turn, and the microphone stays open under the echo canceller.
  const playAside = async (phrase) => {
    const uri = (await ackAudio.current[phrase])?.uri;
    if (!uri || !alive.current || phaseRef.current !== "listening") return;
    try {
      nativeEnd.current = null;
      const seconds = await VoiceIo.play(uri);
      // Its own leftover echo must not count as the customer resuming.
      vad.current.muteUntil = Date.now() + (seconds || 0.8) * 1000;
    } catch {
      /* a missed "mm-hmm" costs nothing */
    }
  };

  // At a pause: has the customer finished, or only stopped for breath? Decided from the words
  // heard so far, using the same transcription the reply needs anyway — so it adds no wait.
  const decideTurn = async () => {
    if (deciding.current) return;
    deciding.current = true;
    const v = vad.current;
    try {
      if (!spec.current || spec.current.takenAt < v.lastSpeechAt) await snapshot(Date.now());
      const s = spec.current;
      if (!s) {
        // No snapshot possible: fall back to transcribing the turn as a whole.
        finishTurn();
        return;
      }
      const result = await s.promise;
      if (phaseRef.current !== "listening" || s.turn !== turnSeq.current) return;
      // They started talking again while this was being worked out: not a turn end after all.
      if (v.lastSpeechAt > s.takenAt) return;
      if (!result || result.failed) {
        // The transcription request failed; the normal path retries it and reports properly.
        finishTurn({ retry: true });
        return;
      }

      const kind = classifyTurn(result.text, result.confidence);
      const now = Date.now();
      // "unclear" (nothing usable) goes the normal way too: "Sorry, I didn't catch that."
      if (kind === "complete" || kind === "unclear" || now - v.heardAt >= MAX_TURN_MS) {
        finishTurn(result);
        return;
      }
      if (kind === "hesitation") {
        if (now - v.lastSpeechAt >= HESITATION_GIVE_UP_MS) {
          // Only "um"s, and then silence. Start the turn over quietly.
          try {
            VoiceIo.cancelCapture();
          } catch {
            /* nothing open */
          }
          startListening();
          return;
        }
        if (!v.holds) {
          const phrase = pickBackchannel("hesitation", lastBackchannel.current);
          lastBackchannel.current = phrase;
          playAside(phrase);
        }
        v.holds = (v.holds || 0) + 1;
        v.endSilence = HOLD_SILENCE_MS;
        return;
      }
      // Incomplete: "If I'm to build," — acknowledge and wait for the rest, a limited number
      // of times; after that, what was said is the turn.
      if ((v.holds || 0) >= MAX_HOLDS) {
        finishTurn(result);
        return;
      }
      if (!v.holds) {
        const phrase = pickBackchannel("incomplete", lastBackchannel.current);
        lastBackchannel.current = phrase;
        playAside(phrase);
      }
      v.holds = (v.holds || 0) + 1;
      v.endSilence = HOLD_SILENCE_MS;
    } finally {
      deciding.current = false;
    }
  };

  // One level reading from either path.
  const onMeter = (db) => {
    if (typeof db !== "number") return;
    if (!gotLevel.current) {
      gotLevel.current = true;
      if (phaseRef.current === "warming") {
        setCaption("Listening…");
        go("listening");
      }
    }
    // Speaking, or waiting between sentences of a reply (playing.current with nothing yet to
    // play): the customer can cut in either way. In the wait the mic is open, so their whole
    // first word is kept.
    if (phaseRef.current === "speaking" || (phaseRef.current === "thinking" && playing.current)) {
      levelRef.current = dbToLevel(db);
      if (NATIVE) detectBargeIn(db);
      return;
    }
    if (phaseRef.current !== "listening") return;
    const v = vad.current;
    const now = Date.now();
    levelRef.current = dbToLevel(db);
    // The room's own level, learnt from the quietest moments and drifting up slowly, so a
    // fan or traffic doesn't count as the customer talking.
    // Learnt only from moments that are not themselves loud, so a voice can never become it.
    if (db < SPEECH_MIN_DB) {
      v.floor = db < v.floor ? db : v.floor + (db - v.floor) * 0.02;
      roomFloor.db = v.floor;
    }
    const isSpeech =
      db > SPEECH_MIN_DB && db > v.floor + SPEECH_OVER_FLOOR_DB && !(v.muteUntil > now);
    if (isSpeech) {
      v.speechMs += METER_MS;
      v.lastSpeechAt = now;
      // Speaking again after a hold: back to the normal pause length.
      v.endSilence = END_SILENCE_MS;
      if (v.speechMs >= SPEECH_START_MS && !v.heard) {
        v.heard = true;
        v.heardAt = now;
        if (NATIVE) VoiceIo.beginCapture(PRE_ROLL_MS);
      }
    } else if (!v.heard) {
      // Until a turn has started, evidence decays: a door bang now and a cough a minute later
      // must not add up to "the customer spoke".
      v.speechMs = Math.max(0, v.speechMs - METER_MS / 2);
    }
    if (!v.heard) {
      // Nothing yet. Keep the meter for the orb, but never upload the room.
      if (!NATIVE && now - v.startedAt >= IDLE_RESTART_MS) {
        phaseRef.current = "restarting";
        stopRecording().then(startListening);
      }
      return;
    }
    const quietFor = now - v.lastSpeechAt;
    if (quietFor >= (v.endSilence || END_SILENCE_MS) || now - v.heardAt >= MAX_TURN_MS) {
      if (NATIVE) decideTurn();
      else finishTurn();
      return;
    }
    if (NATIVE && now - v.heardAt >= SPEC_MIN_SPEECH_MS) {
      const paused = now - v.lastSpeechAt >= SPEC_PAUSE_MS;
      const uncovered = !spec.current || spec.current.takenAt < v.lastSpeechAt;
      const captionDue = now - Math.max(lastSnapAt.current, v.heardAt) >= LIVE_CAPTION_MS;
      if ((paused && uncovered) || captionDue) snapshot(now);
    }
  };

  // The customer started talking over the reply: stop speaking and take their turn, keeping
  // the words that triggered this so nothing they said is lost.
  const detectBargeIn = (db) => {
    const b = barge.current;
    // Same rule as the listening floor: start from the room, and learn only from quiet moments
    // (the canceller's leftover echo), never from the customer's own voice.
    if (b.floor === null) b.floor = roomFloor.db ?? QUIET_ROOM_DB;
    if (db < BARGE_MIN_DB) b.floor = db < b.floor ? db : b.floor + (db - b.floor) * 0.02;
    if (db > BARGE_MIN_DB && db > b.floor + BARGE_OVER_FLOOR_DB) {
      b.speechMs += METER_MS;
      if (b.speechMs >= BARGE_START_MS) interrupt({ byVoice: true });
    } else {
      b.speechMs = Math.max(0, b.speechMs - METER_MS / 2);
    }
  };

  // expo-audio path: the recorder's own meter.
  useEffect(() => {
    if (!NATIVE) onMeter(recState.metering);
  }, [recState.metering]);

  // Native path: level and end-of-clip events. Re-subscribed each render so the handlers see
  // current callbacks; the module keeps no state about listeners.
  const onMeterRef = useRef(onMeter);
  onMeterRef.current = onMeter;
  useEffect(() => {
    if (!NATIVE) return undefined;
    const lv = VoiceIo.addListener("onLevel", (e) => onMeterRef.current(e.db));
    const end = VoiceIo.addListener("onPlaybackEnd", () => {
      const done = nativeEnd.current;
      nativeEnd.current = null;
      done?.();
    });
    const cutIn = VoiceIo.addListener("onSpeechWhileMuted", () => {
      if (phaseRef.current === "speaking") interruptRef.current({ byVoice: true });
    });
    return () => {
      lv.remove();
      end.remove();
      cutIn.remove();
    };
  }, []);

  // ── Speaking ──────────────────────────────────────────────────────────────────────────

  // Resolves to { uri, marks } — marks being [char offset, seconds] pairs saying when each
  // part of the text is spoken — or null if synthesis failed.
  const fetchClip = (text) => {
    const started = Date.now();
    return careVoiceSpeak(apiKey, baseUrl, text, { careToken })
      .then(async ({ audio_base64, marks }) => {
        clipSeq.current += 1;
        const path = `${FileSystem.cacheDirectory}care-voice-${clipSeq.current}.mp3`;
        await FileSystem.writeAsStringAsync(path, audio_base64, {
          encoding: FileSystem.EncodingType.Base64,
        });
        dlog(`speak ${Date.now() - started}ms for ${text.length} chars`);
        return { uri: path, marks: Array.isArray(marks) ? marks : [] };
      })
      .catch((e) => {
        dlog(`speak FAILED after ${Date.now() - started}ms: ${e?.message}`);
        return null;
      });
  };

  const stopPlayer = () => {
    if (NATIVE) {
      nativeEnd.current = null;
      try {
        VoiceIo.stopPlayback();
      } catch {
        /* not playing */
      }
      return;
    }
    const p = player.current;
    player.current = null;
    if (p) {
      try {
        p.pause();
        p.remove();
      } catch {
        /* gone */
      }
    }
  };

  // Play one clip to the end. Resolves when it finishes; never resolves if stopped, which is
  // fine — whoever stopped it has already moved the turn on.
  // `onStart(ms)` is called when sound begins, with the clip's length.
  const playClip = (uri, onStart) =>
    new Promise((resolve) => {
      if (NATIVE) {
        nativeEnd.current = resolve;
        VoiceIo.play(uri)
          .then((seconds) => onStart?.(seconds ? seconds * 1000 : null))
          .catch(() => {
            nativeEnd.current = null;
            onStart?.(0);
            resolve();
          });
        return;
      }
      onStart?.(null);
      const p = createAudioPlayer(uri);
      player.current = p;
      p.addListener("playbackStatusUpdate", (s) => {
        if (!s.didJustFinish || player.current !== p) return;
        stopPlayer();
        resolve();
      });
      p.play();
    });

  const afterSpeaking = () => {
    if (!alive.current || ignoreReply.current) return;
    if (replyDone.current && clips.current.length === 0) {
      // Anything not spoken (a long list past the spoken limit) appears now.
      onVoiceText?.({ type: "all" });
      setTimeout(startListening, NATIVE ? 0 : 250);
    } else if (!replyDone.current && phaseRef.current === "speaking") {
      // The acknowledgement has been said and the answer is still on its way.
      go("thinking");
    }
  };

  const playNext = async () => {
    if (playing.current || !alive.current) return;
    const next = clips.current.shift();
    if (!next) {
      afterSpeaking();
      return;
    }
    playing.current = true;
    // Waiting for this clip's audio is not speaking. Stay (or go back to) thinking — microphone
    // open — until there is sound: on a slow connection the dock sat in "speaking" for 20s with
    // the mic muted and nothing playing, and the customer's "Allow" lost its first syllable to
    // the mute and arrived as "Oh".
    if (phaseRef.current === "speaking") go("thinking");
    const waitedFrom = Date.now();
    const clip = await next.audio;
    const uri = clip?.uri;
    dlog(`clip ${clip ? "ready" : "FAILED"} after ${Date.now() - waitedFrom}ms: "${next.text.slice(0, 40)}"`);
    if (!alive.current || ignoreReply.current) {
      playing.current = false;
      return;
    }
    if (!uri) {
      // One sentence failed to synthesise. Show it at once and carry on with the rest.
      if (next.reply) onVoiceText?.({ type: "chunk", text: next.text, ms: 0 });
      playing.current = false;
      playNext();
      return;
    }
    if (phaseRef.current !== "speaking") {
      if (!NATIVE) {
        // Loudspeaker, not the earpiece: iOS routes to the earpiece while recording is allowed.
        await setAudioModeAsync({ allowsRecording: false, playsInSilentMode: true });
      }
      barge.current = { floor: null, speechMs: 0 };
      go("speaking");
    }
    await playClip(uri, (ms) => {
      // The words on screen follow the voice word by word, from the synthesiser's own timings.
      if (next.reply) {
        // Marks are offsets into the trimmed text that was synthesised; the screen counts from
        // the untrimmed chunk, so shift by any leading whitespace.
        const lead = next.text.length - next.text.trimStart().length;
        onVoiceText?.({
          type: "chunk",
          text: next.text,
          ms: ms ?? (next.text.length / CHARS_PER_SECOND) * 1000,
          marks: (clip.marks || []).map(([off, sec]) => [off + lead, sec * 1000]),
        });
      }
    });
    if (!next.keep) FileSystem.deleteAsync(uri, { idempotent: true }).catch(() => {});
    if (ignoreReply.current) return;
    playing.current = false;
    playNext();
  };

  // `reply` marks text that is part of the bank's answer (and so on screen), as opposed to an
  // aside like "I've put the rest on your screen."
  const enqueue = (text, { reply = false } = {}) => {
    if (!text.trim()) return;
    dlog(`enqueue ${reply ? "reply" : "aside"} ${text.length} chars`);
    // Spoken trimmed; reported to the screen exactly as received, so the character counts match.
    clips.current.push({ text: reply ? text : text.trim(), audio: fetchClip(text.trim()), reply });
    playNext();
  };

  // Take complete sentences off the front of the buffer and queue them for speech.
  const drain = (final) => {
    if (capped.current) return;
    const buf = replyBuf.current;
    let cut = -1;
    SENTENCE_END.lastIndex = 0;
    let m;
    const min = spokenChars.current === 0 ? FIRST_CHUNK_MIN : CHUNK_MIN;
    while ((m = SENTENCE_END.exec(buf))) {
      cut = m.index + 1;
      if (cut >= min) break;
    }
    if (final) cut = buf.length;
    if (cut <= 0 || (!final && cut < min)) return;
    const chunk = buf.slice(0, cut);
    replyBuf.current = buf.slice(cut);
    if (spokenChars.current + chunk.length > SPOKEN_LIMIT && spokenChars.current > 0) {
      capped.current = true;
      enqueue(REST_ON_SCREEN);
      return;
    }
    spokenChars.current += chunk.length;
    enqueue(chunk, { reply: true });
    if (!final && replyBuf.current) drain(false);
  };

  const interrupt = ({ byVoice = false } = {}) => {
    // The text stops where the voice stopped.
    onVoiceText?.({ type: "stop" });
    ignoreReply.current = true;
    clips.current = [];
    playing.current = false;
    stopPlayer();
    if (byVoice && NATIVE) {
      // They are already talking: start their turn now, from just before they began.
      VoiceIo.beginCapture(BARGE_PRE_ROLL_MS);
      const now = Date.now();
      vad.current = { ...freshVad(), heard: true, heardAt: now, lastSpeechAt: now, speechMs: SPEECH_START_MS };
      setCaption("Listening…");
      go("listening");
      return;
    }
    startListening();
  };

  const interruptRef = useRef(interrupt);
  interruptRef.current = interrupt;

  // The chat screen forwards its stream here.
  useImperativeHandle(ref, () => ({
    // A turn began that the microphone did not start — a chip tapped, "Use my location". Its
    // reply must be spoken too. Without this the dock, still listening, discarded every delta:
    // after sharing a location the ATM list was never said, and the customer, hearing nothing,
    // started talking over a reply they could not hear.
    onTurnStart() {
      if (!["listening", "warming", "muted", "error"].includes(phaseRef.current)) return;
      if (NATIVE) {
        try {
          VoiceIo.cancelCapture();
        } catch {
          /* nothing open */
        }
      }
      replyBuf.current = "";
      spokenChars.current = 0;
      capped.current = false;
      replyDone.current = false;
      ignoreReply.current = false;
      clips.current = [];
      turnSeq.current += 1;
      setCaption("…");
      go("thinking");
    },
    onDelta(chunk) {
      if (ignoreReply.current || phaseRef.current === "listening") return;
      replyBuf.current += chunk;
      drain(false);
    },
    onReset() {
      // The bank withdrew a partial reply. Stop saying it.
      replyBuf.current = "";
      spokenChars.current = 0;
      clips.current = [];
      stopPlayer();
      playing.current = false;
      if (!ignoreReply.current) go("thinking");
    },
    onStatus(text) {
      if (phaseRef.current === "thinking" && text) setCaption(text);
    },
    onDone() {
      if (ignoreReply.current) return;
      replyDone.current = true;
      drain(true);
      if (!playing.current && clips.current.length === 0) afterSpeaking();
    },
    onError() {
      if (ignoreReply.current) return;
      replyDone.current = true;
      clips.current = [];
      onVoiceText?.({ type: "all" });
      setCaption("Something went wrong. Say that again?");
      setTimeout(startListening, 1200);
    },
  }));

  // ── Lifecycle ─────────────────────────────────────────────────────────────────────────

  useEffect(() => {
    alive.current = true;
    (async () => {
      const perm = await requestRecordingPermissionsAsync();
      if (!perm.granted) {
        setCaption("Allow microphone access in Settings to talk to the assistant.");
        go("error");
        return;
      }
      if (NATIVE) {
        try {
          await VoiceIo.start();
        } catch (e) {
          console.log(`[voice] native start failed: ${e?.message}`);
          setCaption("Couldn't start the microphone.");
          go("error");
          return;
        }
      }
      // Every acknowledgement synthesised up front, in the background: they must be instant
      // when needed, and each is a second or two to fetch.
      for (const phrase of [...ALL_PHRASES, ...ALL_BACKCHANNELS]) {
        ackAudio.current[phrase] = fetchClip(phrase);
      }
      startListening();
    })();
    return () => {
      // Leaving voice mode mid-reply: the rest of the text appears rather than freezing.
      onVoiceText?.({ type: "all" });
        alive.current = false;
      ignoreReply.current = true;
      clips.current = [];
      stopPlayer();
      if (NATIVE) {
        try {
          VoiceIo.cancelCapture();
          if (MUTED_BARGE) VoiceIo.setInputMuted(false);
        } catch {
          /* nothing open */
        }
        VoiceIo.stop().catch(() => {});
      } else {
        recorder.stop().catch(() => {});
        setAudioModeAsync({ allowsRecording: false, playsInSilentMode: true }).catch(() => {});
      }
    };
  }, []);

  const onOrb = () => {
    if (phaseRef.current === "speaking") interrupt();
    else if (phaseRef.current === "listening") {
      // Done talking; don't wait out the silence.
      if (vad.current.heard) finishTurn();
    } else if (phaseRef.current === "error" || phaseRef.current === "muted") startListening();
  };

  const toggleMute = async () => {
    if (phaseRef.current === "muted") {
      startListening();
      return;
    }
    if (phaseRef.current === "listening") {
      if (NATIVE) {
        try {
          VoiceIo.cancelCapture();
        } catch {
          /* nothing open */
        }
      } else {
        await stopRecording();
      }
      setCaption("Muted");
      go("muted");
    }
  };

  const orbState =
    phase === "speaking" ? "speaking"
      : phase === "thinking" || phase === "transcribing" || phase === "warming" ? "thinking"
        : phase === "muted" || phase === "error" ? "muted"
          : "listening";

  // Only a short status under the orb. The words — the customer's and the reply — belong in the
  // chat above; repeating them here ran ahead of the chat and split the customer's attention.
  // `caption` still carries the messages that need reading: permissions, an expired session.
  const statusLine =
    phase === "warming" ? "Getting ready…"
      : phase === "listening" ? "Listening…"
        : phase === "transcribing" || phase === "thinking" ? "Thinking…"
          : phase === "speaking" ? ""
            : phase === "muted" ? "Muted"
              : caption;

  const hint =
    phase === "speaking" ? (NATIVE ? "Just start talking to interrupt" : "Tap to interrupt")
      : phase === "listening" ? "Speak naturally — I'll answer when you pause"
        : phase === "muted" ? "Tap the orb to talk"
          : "";

  return (
    <View style={styles.dock}>
      <VoiceOrb state={orbState} levelRef={levelRef} onPress={onOrb} />
      <Text style={styles.caption} numberOfLines={3}>
        {statusLine}
      </Text>
      <Text style={styles.hint}>{hint}</Text>
      <View style={styles.controls}>
        <TouchableOpacity
          style={[styles.ctrl, phase === "muted" && styles.ctrlActive]}
          onPress={toggleMute}
          accessibilityLabel={phase === "muted" ? "Unmute" : "Mute"}
        >
          <Text style={[styles.ctrlText, phase === "muted" && styles.ctrlTextActive]}>
            {phase === "muted" ? "Unmute" : "Mute"}
          </Text>
        </TouchableOpacity>
        <TouchableOpacity style={[styles.ctrl, styles.end]} onPress={onClose} accessibilityLabel="End voice">
          <Text style={[styles.ctrlText, styles.endText]}>End</Text>
        </TouchableOpacity>
      </View>
    </View>
  );
});

// Memoised: the chat screen re-renders on every reply tick, and none of that concerns the dock.
export default memo(VoiceDock);

const styles = StyleSheet.create({
  dock: { alignItems: "center", paddingTop: 4, paddingBottom: 8, paddingHorizontal: 16 },
  caption: {
    marginTop: 2,
    minHeight: 40,
    fontSize: 16,
    lineHeight: 21,
    color: palette.text,
    textAlign: "center",
  },
  hint: { fontSize: 12, color: palette.textFaint, marginTop: 2, minHeight: 16 },
  controls: { flexDirection: "row", marginTop: 10 },
  ctrl: {
    paddingHorizontal: 22,
    paddingVertical: 10,
    borderRadius: 22,
    marginHorizontal: 6,
    backgroundColor: "rgba(0,169,160,0.10)",
    minHeight: 44,
    justifyContent: "center",
  },
  ctrlActive: { backgroundColor: brand.teal },
  ctrlText: { color: brand.tealDeep, fontWeight: "600", fontSize: 15 },
  ctrlTextActive: { color: "#fff" },
  end: { backgroundColor: brand.orange },
  endText: { color: "#fff" },
});
