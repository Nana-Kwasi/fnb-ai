import React from "react";
import { Text, Linking } from "react-native";

// The assistant writes in a small amount of markdown — **bold** for the things that matter in a
// banking answer (an amount, a card, a reference code) and [label](target) for links. A plain
// <Text> renders those as literal asterisks and brackets, so the emphasis the reply was written
// with arrived as visual noise.
//
// Deliberately not a markdown library: this renders exactly two constructs, inside a chat bubble,
// on a screen where a stray dependency has to be justified. Anything it does not recognise falls
// through as plain text, which is the correct behaviour for a bubble — an unrenderable character
// should never cost the customer the sentence around it.

// One pass, alternating between the two constructs so their order in the string is preserved.
const TOKEN = /(\[[^\]]+\]\([^)\s]+\))|(\*\*[^*]+\*\*)/g;
const LINK = /^\[([^\]]+)\]\(([^)\s]+)\)$/;

/**
 * @param content  the raw message text
 * @param onLink   called with the target for in-app links (app://…). Anything else opens
 *                 externally, because a real URL in a bank chat is usually the bank's own site and
 *                 the customer expects a browser.
 */
export default function RichText({ content, style, linkStyle, boldStyle, onLink }) {
  const text = String(content || "");
  const parts = [];
  let last = 0;
  let match;

  TOKEN.lastIndex = 0;
  while ((match = TOKEN.exec(text)) !== null) {
    if (match.index > last) parts.push({ kind: "text", value: text.slice(last, match.index) });
    const token = match[0];
    const link = LINK.exec(token);
    if (link) {
      parts.push({ kind: "link", value: link[1], target: link[2] });
    } else {
      parts.push({ kind: "bold", value: token.slice(2, -2) });
    }
    last = match.index + token.length;
  }
  if (last < text.length) parts.push({ kind: "text", value: text.slice(last) });

  return (
    <Text style={style}>
      {parts.map((part, i) => {
        if (part.kind === "bold") {
          return (
            <Text key={i} style={[{ fontWeight: "700" }, boldStyle]}>
              {part.value}
            </Text>
          );
        }
        if (part.kind === "link") {
          return (
            <Text
              key={i}
              style={[{ color: "#007D77", textDecorationLine: "underline" }, linkStyle]}
              onPress={() => {
                const target = part.target || "";
                if (target.startsWith("app://")) {
                  if (onLink) onLink(target);
                  return;
                }
                // Never throw out of a tap handler inside a chat bubble.
                Linking.openURL(target).catch(() => {});
              }}
              // Announced as a link so it is reachable without sight of the underline.
              accessibilityRole="link"
            >
              {part.value}
            </Text>
          );
        }
        return <Text key={i}>{part.value}</Text>;
      })}
    </Text>
  );
}
