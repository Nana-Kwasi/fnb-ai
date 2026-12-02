"""Which language the customer is writing in.

Detection is local and lexical, not a model call. Three reasons, in order of importance:

  1. **A false positive is expensive and silent.** Deciding an English message is French sends it
     through a translator and back, and what returns is a paraphrase of a paraphrase. The bank's
     own wording — the wording the compliance team signed off — is gone, and nobody finds out.
  2. It runs on every single turn. A network round trip to classify "hi" would cost more than
     the answer.
  3. It has to be inspectable. When a customer complains their French was answered in English,
     somebody has to be able to read the rule that decided.

So this looks for words that only really occur in one language, requires a clear margin over
English, and abstains whenever the evidence is thin. Abstaining means "carry on in English",
which is the current behaviour and is safe.
"""
from __future__ import annotations

import re
import unicodedata

EN = "en"
FR = "fr"
PT = "pt"
SUPPORTED = (FR, PT)

LANGUAGE_NAMES = {EN: "English", FR: "French", PT: "Portuguese"}

# Function words, not vocabulary. Nouns borrow across languages ("transaction", "credit") and a
# banking message is full of them; articles and pronouns do not travel, so they are what actually
# separates the three.
_MARKERS = {
    FR: {
        "je", "j'ai", "jai", "moi", "mon", "ma", "mes", "vous", "votre", "vos", "nous", "notre",
        "le", "la", "les", "un", "une", "des", "du", "au", "aux", "ce", "cette", "ces",
        "est", "sont", "etait", "était", "avec", "pour", "pas", "plus", "mais", "donc",
        "qui", "que", "quoi", "quand", "pourquoi", "comment", "ou", "où", "sur", "dans",
        "bonjour", "bonsoir", "merci", "sil", "s'il", "plait", "plaît", "oui", "non",
        "carte", "compte", "argent", "virement", "paiement", "banque", "solde", "aide",
        "voudrais", "veux", "peux", "pouvez", "faire", "aider", "besoin", "probleme", "problème",
        "beaucoup", "tres", "très", "bien", "salut", "coucou", "alors", "encore", "toujours",
    },
    PT: {
        "eu", "meu", "minha", "meus", "minhas", "voce", "você", "seu", "sua", "nos", "nós",
        "o", "a", "os", "as", "um", "uma", "uns", "umas", "do", "da", "dos", "das", "no", "na",
        "e", "é", "sao", "são", "com", "para", "nao", "não", "mais", "mas", "porque",
        "que", "quem", "quando", "como", "onde", "sobre", "em", "por", "isso", "este", "esta",
        "ola", "olá", "bom", "obrigado", "obrigada", "sim", "favor", "ajuda",
        "cartao", "cartão", "conta", "dinheiro", "transferencia", "transferência", "pagamento",
        "banco", "saldo", "quero", "queria", "posso", "preciso", "problema", "fazer", "ajudar",
        "muito", "bem", "tudo", "ainda", "entao", "então", "agora", "tambem", "também",
    },
}

# Words common in English banking chat that also appear in the lists above. Counting them would
# make "a card on my account" look Portuguese, since "a", "o" and "e" are Portuguese function
# words and English filler at the same time.
_AMBIGUOUS = {"a", "o", "e", "as", "os", "no", "na", "em", "que", "un", "la", "le", "ou", "sim",
              "non", "mais", "ma", "me", "so", "do", "da", "is", "as"}

_EN_MARKERS = {
    "the", "is", "are", "was", "were", "my", "your", "our", "i", "you", "we", "it", "this",
    "that", "and", "but", "for", "with", "have", "has", "had", "can", "could", "would", "will",
    "please", "thanks", "thank", "hello", "hi", "hey", "what", "when", "where", "why", "how",
    "card", "account", "money", "payment", "transfer", "balance", "bank", "help", "block",
    "show", "send", "need", "want", "check", "did", "not", "dont", "cant",
    # Bare affirmations. "yes" is unambiguously English; "ok", "sure" and "no" are left out
    # because they are used verbatim in French and Portuguese chat too, and claiming them for
    # English would answer a French conversation in English on the follow-up.
    "yes",
}

_WORD = re.compile(r"[^\W\d_]+(?:'[^\W\d_]+)?", re.UNICODE)

#: Letters that essentially do not occur in English text.
_DIACRITICS = set("àâäçéèêëîïôöùûüÿœãõáíóúñ")


def _words(text: str) -> list[str]:
    return [w.lower() for w in _WORD.findall(text or "")]


def _has_diacritics(text: str) -> bool:
    return any(ch in _DIACRITICS for ch in (text or "").lower())


def _strip_accents(word: str) -> str:
    return "".join(
        c for c in unicodedata.normalize("NFD", word) if unicodedata.category(c) != "Mn"
    )


def detect(text: str) -> str:
    """``fr``, ``pt`` or ``en``. Never None — callers that need the difference use `detect_or_none`."""
    return detect_or_none(text) or EN


def detect_or_none(text: str) -> str | None:
    """``fr``, ``pt``, ``en``, or **None when there is genuinely nothing to go on**.

    The three-way answer is the whole point, and collapsing it to two caused a real bug.

    "en" must mean *this message is English* — it has English words in it. None must mean *this
    message could be anything*: "ok", "123", ":)". They need different handling, because the
    caller falls back to the language of the conversation when it cannot tell. With both cases
    reported as "en", a customer who had been speaking French and then typed "Hello" was given
    the remembered French, since "Hello" is short. English in, French out.

    So positive English evidence now returns ``en`` and stops the fallback dead.
    """
    # Addresses, links and references are not language. "franciskontoh4@gmail.com" scored as
    # Portuguese — "com" is the Portuguese for "with" — and a booking confirmation was sent back
    # in Portuguese to a customer who had only typed their email address.
    text = re.sub(r"\S+@\S+|https?://\S+|www\.\S+|\b[\w-]*\d[\w-]*\b", " ", str(text or ""))
    words = _words(text)
    if not words:
        return None

    en_hits = sum(1 for w in words if w in _EN_MARKERS)
    #: Positive evidence of English, as opposed to an absence of evidence for anything.
    en_confident = en_hits > 0
    scores: dict[str, int] = {}
    for lang, markers in _MARKERS.items():
        hits = 0
        for w in words:
            if w in _AMBIGUOUS:
                continue
            if w in markers or _strip_accents(w) in markers:
                hits += 1
        scores[lang] = hits

    best = max(SUPPORTED, key=lambda l: scores[l])
    best_hits = scores[best]
    if best_hits == 0:
        return EN if en_confident else None

    # Accented characters are strong evidence on their own: an English banking message does not
    # contain "é" or "ã". Without them, a single marker word in a long English sentence must not
    # be enough to flip the language.
    accented = _has_diacritics(text)
    if not accented:
        if len(words) <= 3:
            # Short and unambiguous is fine: one marker is enough, provided nothing in the
            # message looks English. Requiring *every* word to be a marker was too strict —
            # "merci beaucoup" has one marker and two words, and was read as English.
            if best_hits < 1 or en_hits > 0:
                return EN if en_confident else None
        elif best_hits < 2 or best_hits <= en_hits:
            return EN if en_confident else None
    elif best_hits <= en_hits and best_hits < 2:
        return EN if en_confident else None

    return best


def name_for(code: str) -> str:
    return LANGUAGE_NAMES.get(code, "English")


# ── "Do you speak French?" ──────────────────────────────────────────────────────────────────
#
# Answered from a rule, never by the model. The care LLM has no way to know which languages the
# platform wraps around it, so asked directly it guessed — and guessed wrong in all four
# phrasings tested, denying a capability it had just been given. One reply managed to say, in
# fluent French, that it could not help in French.
#
# What the assistant can do is a fact about the deployment, so it is stated as one.

_ASKS_LANGUAGE = (
    "what language", "which language", "what languages", "which languages",
    "do you speak", "can you speak", "can you talk in", "can you help me in",
    "can you write in", "do you understand", "can you understand",
    "parlez vous", "parlez-vous", "tu parles", "vous parlez",
    "voce fala", "você fala", "fala ", "falas ",
)

#: Language names as a customer might write them, mapped to what we do about them.
_NAMED = {
    FR: ("french", "francais", "français", "frances", "francês"),
    PT: ("portuguese", "portugues", "português", "portugais"),
    EN: ("english", "anglais", "ingles", "inglês"),
}

_UNSUPPORTED = {
    "spanish": "Spanish", "espanol": "Spanish", "español": "Spanish", "espagnol": "Spanish",
    "german": "German", "deutsch": "German", "allemand": "German",
    "italian": "Italian", "italiano": "Italian",
    "arabic": "Arabic", "chinese": "Chinese", "mandarin": "Chinese",
    "twi": "Twi", "ewe": "Ewe", "ga": "Ga", "hausa": "Hausa", "dagbani": "Dagbani",
    "pidgin": "Pidgin",
}


def asks_about_languages(message: str) -> bool:
    t = " ".join(str(message or "").lower().split())
    return any(p in t for p in _ASKS_LANGUAGE)


def language_capability_reply(message: str) -> str | None:
    """What to say when asked which languages are available, or None if that is not the question.

    Names the unsupported language explicitly when one was asked for. "I speak English, French
    and Portuguese" in answer to "do you speak Twi" is a non-answer dressed as an answer; the
    customer asked about Twi and deserves to be told about Twi.
    """
    if not asks_about_languages(message):
        return None
    t = " ".join(str(message or "").lower().split())

    for word, proper in _UNSUPPORTED.items():
        if re.search(rf"\b{re.escape(word)}\b", t):
            return (
                f"I cannot help in {proper}, I am sorry. I can help in English, French and "
                "Portuguese — write in any of those and I will reply in the same one. For "
                f"{proper}, ask for a human agent and I will put you through."
            )

    for code, names in _NAMED.items():
        if any(re.search(rf"\b{re.escape(n)}\b", t) for n in names):
            proper = LANGUAGE_NAMES[code]
            return (
                f"Yes, I can help in {proper}. Write to me in {proper} and I will answer in "
                f"{proper}. I also handle "
                + " and ".join(LANGUAGE_NAMES[c] for c in (EN, FR, PT) if c != code)
                + "."
            )

    return (
        "I can help in English, French and Portuguese. Write in whichever you prefer and I will "
        "reply in the same language."
    )
