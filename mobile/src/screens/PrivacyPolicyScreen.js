import React from "react";
import { ScrollView, StyleSheet, Text, TouchableOpacity, View } from "react-native";
import { SafeAreaView } from "react-native-safe-area-context";
import { Screen } from "../components/Glass";
import { SCROLL_BOTTOM_INSET } from "../theme";

// The policy the customer is pointed at before they type anything into the support chat.
//
// It is reachable from the first message in the conversation rather than buried in Settings,
// because the disclosure and the thing it discloses should not be in different places. The
// contents are specific to what this app actually does — a chat assistant, card controls, fraud
// checks — rather than a generic template, since a policy that describes processing the bank does
// not do is worth less than no policy at all.
//
// Presented as a full-screen view over the chat instead of a route so the customer returns to the
// conversation exactly where they left it, mid-sentence if need be.

const SECTIONS = [
  {
    title: "What information we collect",
    body: [
      "Account and profile. Your name, account and customer number, phone number and email address, and the country your account is held in. These come from the bank's own records when you sign in — the app does not ask you to type them again.",
      "Your banking activity. Transactions on your accounts and cards, balances, statements, standing instructions and payment history, so we can answer questions about them and check them for fraud.",
      "Customer support activity. When you use the support chat, we keep your messages and the assistant's replies, together with anything a member of our customer care team says to you. If your conversation is passed to a person, that transcript is what they read. Files you attach to a conversation are stored with it.",
      "Device and usage information. The type of device you use, app version, approximate location derived from your network address, and how you move through the app. This is used for security and to fix faults.",
      "Fraud and security signals. Details about the device and network a payment is made from, and how a payment compares with your usual pattern.",
    ],
  },
  {
    title: "How and why we use your information",
    body: [
      "To run your accounts. Showing balances and transactions, making payments, issuing statements, and blocking or replacing cards when you ask.",
      "To answer you in the support chat. The assistant reads your account information so it can answer questions about your own money — your balance, a specific payment, a card. It only sees the accounts you hold with us.",
      "To detect and prevent fraud. Payments are checked automatically against your usual behaviour. A payment may be held for a one-time passcode, or declined, where the risk is high. This is an automated check; you can ask for any decision to be reviewed by a person.",
      "To improve the assistant. Conversations may be reviewed, including by our staff, to correct wrong answers and improve how the assistant handles requests.",
      "To meet our legal obligations. Identity verification, anti-money-laundering checks, record keeping, and responding to lawful requests from regulators and authorities.",
    ],
  },
  {
    title: "How and why we share your information",
    body: [
      "Within the bank. With the teams who need it to serve you — customer care, fraud operations, and complaints.",
      "Service providers. With companies that process information on our behalf, such as hosting, messaging, notification delivery and the technology behind the assistant. They act on our instructions and may not use your information for their own purposes.",
      "Regulators and authorities. Including the Bank of Ghana and law enforcement, where we are required or permitted by law to do so.",
      "We do not sell your personal information.",
    ],
  },
  {
    title: "Your rights and choices",
    body: [
      "You can ask for a copy of the personal information we hold about you, ask us to correct it if it is wrong, and ask us to delete information we no longer need to keep.",
      "You can object to an automated fraud decision and ask for a person to review it.",
      "You can turn notifications off on your device, or in the app's settings, at any time. Security alerts about your account may still be sent by other means.",
      "You can ask for a copy of your support conversations.",
    ],
  },
  {
    title: "Children",
    body: [
      "Accounts on this app are for customers aged 18 and over, or for minors' accounts operated by a parent or guardian. We do not knowingly collect information directly from children.",
    ],
  },
  {
    title: "Data security and retention",
    body: [
      "Information is encrypted in transit and at rest, and access by staff is restricted to those who need it and is recorded.",
      "We keep account and transaction records for as long as the law requires banks to keep them, and support conversations for as long as they are needed to handle your query, resolve a complaint, or meet a legal obligation.",
    ],
  },
  {
    title: "Changes to this policy",
    body: [
      "We may update this policy. When we make a material change we will update the date at the top and tell you in the app.",
    ],
  },
  {
    title: "Contact us",
    body: [
      "Questions about this policy, or about how your information is handled, can be sent to our Data Protection Officer.",
      "You also have the right to complain to Ghana's Data Protection Commission.",
    ],
  },
];

export default function PrivacyPolicyScreen({ onClose, bankName = "First National Bank Ghana", contactEmail = "dataprotection@fnbghana.com", lastUpdated = "21 August 2026" }) {
  return (
    <Screen>
      <SafeAreaView style={styles.safe} edges={["top", "bottom"]}>
        <View style={styles.header}>
          <Text style={styles.headerTitle} numberOfLines={1}>
            Privacy Policy
          </Text>
          <TouchableOpacity onPress={onClose} hitSlop={{ top: 12, bottom: 12, left: 12, right: 12 }}>
            <Text style={styles.close}>Done</Text>
          </TouchableOpacity>
        </View>

        <ScrollView style={styles.body} contentContainerStyle={styles.bodyContent}>
          <Text style={styles.bank}>{bankName}</Text>
          <Text style={styles.updated}>Last updated: {lastUpdated}</Text>

          <Text style={styles.intro}>
            This policy describes how {bankName} handles your personal information in this mobile app,
            including the customer support chat. Please read it before using the support chat. By
            continuing to use the app, you acknowledge the practices described here.
          </Text>

          {SECTIONS.map((section) => (
            <View key={section.title} style={styles.section}>
              <Text style={styles.sectionTitle}>{section.title}</Text>
              {section.body.map((para, i) => (
                <Text key={i} style={styles.para}>
                  {para}
                </Text>
              ))}
            </View>
          ))}

          <View style={styles.section}>
            <Text style={styles.contact}>{contactEmail}</Text>
          </View>

          <Text style={styles.footnote}>
            This policy covers the app. Products you hold with the bank are also covered by the terms
            you were given when you opened them.
          </Text>
        </ScrollView>
      </SafeAreaView>
    </Screen>
  );
}

const styles = StyleSheet.create({
  safe: { flex: 1, backgroundColor: "transparent" },
  header: {
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "space-between",
    paddingHorizontal: 16,
    paddingVertical: 14,
    borderBottomWidth: 1,
    borderBottomColor: "rgba(15,43,42,0.05)",
    backgroundColor: "transparent",
  },
  headerTitle: { color: "#0F2B2A", fontSize: 18, fontWeight: "600" },
  close: { color: "#00A9A0", fontSize: 16, fontWeight: "600" },
  body: { flex: 1 },
  bodyContent: { padding: 20, paddingBottom: 48 },
  bank: { color: "#FAFCFC", fontSize: 22, fontWeight: "700" },
  updated: { color: "#8AA5A3", fontSize: 13, marginTop: 4, marginBottom: 18 },
  intro: { color: "#8AA5A3", fontSize: 15, lineHeight: 23, marginBottom: 8 },
  section: { marginTop: 24 },
  sectionTitle: {
    color: "#00A9A0",
    fontSize: 16,
    fontWeight: "700",
    marginBottom: 10,
  },
  para: { color: "#8AA5A3", fontSize: 15, lineHeight: 23, marginBottom: 12 },
  contact: { color: "#00A9A0", fontSize: 15, fontWeight: "600" },
  footnote: {
    color: "#8AA5A3",
    fontSize: 13,
    lineHeight: 20,
    marginTop: 28,
    fontStyle: "italic",
  },
});
