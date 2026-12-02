/**
 * How anything outside the signed-in shell opens the assistant.
 *
 * Support is not a tab any more, so there is nothing to navigate to: the shell registers its
 * opener here while it is mounted, and callers invoke it. A call that arrives before the shell
 * has mounted, or after sign-out, finds nothing registered and is ignored — which is right,
 * because there is no conversation to show a signed-out user.
 *
 * `draft` is put in the composer rather than sent. A payment held for checking is exactly the
 * case where the customer should see what they are about to say before they say it.
 */
const careOpener = { open: null, draft: "" };

export function openCare(draft = "") {
  careOpener.draft = draft || "";
  careOpener.open?.();
}

export function takeCareDraft() {
  const d = careOpener.draft;
  careOpener.draft = "";
  return d;
}

export default careOpener;
