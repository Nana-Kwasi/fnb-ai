/**
 * The short phrase said once the customer's words are known, while the bank works out the
 * answer and the voice for it is made.
 *
 * Chosen from what the customer actually said — the final transcript — and nothing else. The
 * first version also guessed from a half-heard partial and from where the conversation had
 * been, and answered "Are you there?" with "Noted." because a booking had been open: a phrase
 * that does not fit the question is worse than silence.
 *
 * Rules:
 *   - Fit or stay quiet. Anything not clearly one of the kinds below gets no phrase.
 *   - Never sound like agreement to an action. A "yes" gets a neutral "Okay.", never "Got it,
 *     blocking your card" — the consent gate may refuse it.
 *   - Quiet when the reply is instant anyway: greetings, thanks, goodbyes, "are you there?".
 */

const SETS = {
  lookup: ["Let me check that for you.", "One moment, I'll pull that up.", "Sure, let me have a look."],
  urgent: ["Okay. I'm on it.", "Right. Let me deal with that now."],
  upset: ["I understand. Let me look into that.", "I hear you. Give me a moment."],
  time: ["Noted.", "Okay, one moment."],
  answer: ["Okay.", "Alright."],
  request: ["Sure, one moment.", "Okay, let me see."],
  connect: ["Sure, one moment.", "Of course. One moment."],
};

/** Said, not shown, when nothing intelligible came back. Synthesised with the rest. */
export const DIDNT_CATCH = "Sorry, I didn't catch that. Could you say it again?";

/**
 * Said when the words could not be sent at all (the network, not the customer). Kept apart from
 * DIDNT_CATCH: on a dropped hotspot every turn was answered "I didn't catch that", which tells
 * someone speaking clearly that the problem is them.
 */
export const NO_CONNECTION = "Sorry, I'm having trouble with the connection. Could you say that again in a moment?";

export const ALL_PHRASES = [...new Set([...Object.values(SETS).flat(), DIDNT_CATCH, NO_CONNECTION])];

const has = (t, words) => words.some((w) => t.includes(w));

const URGENT = ["fraud", "stolen", "scam", "hack", "lost my card", "lost card", "someone took", "didn't make",
  "did not make", "not me", "wasn't me", "unauthor", "missing money", "money is gone", "emergency"];
const UPSET = ["complain", "angry", "upset", "terrible", "useless", "not happy", "frustrat", "ridiculous"];
const LOOKUP = ["balance", "transaction", "statement", "spent", "spend", "payment", "transfer", "account",
  "loan", "card", "branch", "atm", "how much", "when did", "history", "rate", "fee", "interest"];
const QUIET = ["hi", "hello", "hey", "good morning", "good afternoon", "good evening", "thanks", "thank you",
  "bye", "goodbye", "cool", "are you there", "can you hear me", "you there", "hello are you there"];
const YES_NO = /^(yes|yeah|yep|no|nope|sure|okay|ok|not now|please do|go ahead)\b/;
const TIME = /\b(monday|tuesday|wednesday|thursday|friday|saturday|sunday|today|tomorrow|tonight|morning|afternoon|evening|next week|this week|\d{1,2}(:\d\d)?\s*(am|pm)|january|february|march|april|may|june|july|august|september|october|november|december)\b/;
// Asking for a person or an appointment: "let me have a look" would be the wrong promise.
const CONNECT = ["speak to", "talk to", "connect me", "agent", "manager", "adviser", "advisor", "human",
  "book a", "appointment", "meeting"];
const REQUEST = /^(can|could|would|will|please|i want|i'd like|i would like|i need|help|show|tell|send|book|let me|how|what|when|where|why|which)\b/;

/**
 * @param text    what the customer said (final transcript)
 * @param lastAck the phrase used last time, so it is not repeated back to back
 * @returns a phrase, or null for "say nothing"
 */
export function chooseAck(text, lastAck) {
  const t = String(text || "").toLowerCase().replace(/[^a-z0-9:' ]/g, " ").replace(/\s+/g, " ").trim();
  if (!t || QUIET.includes(t)) return null;
  const words = t.split(" ").length;

  let set = null;
  if (has(t, URGENT)) set = SETS.urgent;
  else if (has(t, UPSET)) set = SETS.upset;
  else if (YES_NO.test(t) && words <= 4) set = SETS.answer;
  else if (TIME.test(t) && words <= 8) set = SETS.time;
  else if (has(t, CONNECT)) set = SETS.connect;
  else if (has(t, LOOKUP)) set = SETS.lookup;
  else if (REQUEST.test(t) && words >= 4) set = SETS.request;
  if (!set) return null;

  const options = set.filter((p) => p !== lastAck);
  const pool = options.length ? options : set;
  return pool[Math.floor(Math.random() * pool.length)];
}
