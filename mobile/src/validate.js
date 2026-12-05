/**
 * Input checks shared by every form. The server checks everything again — these exist so the
 * customer hears what's wrong before pressing a button, in the same words everywhere.
 *
 * Each `check*` returns an error message, or "" when the value is fine.
 * Each `format*` cleans typing as it happens (digits only, dashes in the right places).
 */

const GH_PREFIXES = ["020", "023", "024", "025", "026", "027", "028", "050", "053", "054", "055", "056", "057", "059"];

export const digits = (t, max = 20) => String(t || "").replace(/\D/g, "").slice(0, max);

/** "0244123456" or "+233 24 412 3456" → "0244123456". */
export function localPhone(t) {
  let d = digits(t, 15);
  if (d.startsWith("233")) d = `0${d.slice(3)}`;
  return d.slice(0, 10);
}
export function formatPhone(t) {
  const d = localPhone(t);
  return [d.slice(0, 3), d.slice(3, 6), d.slice(6, 10)].filter(Boolean).join(" ");
}
export function checkPhone(t) {
  const d = localPhone(t);
  if (!d) return "Enter a mobile number";
  if (d.length !== 10 || !GH_PREFIXES.includes(d.slice(0, 3))) return "Enter a valid Ghana mobile number, e.g. 024 123 4567";
  return "";
}

/** Ghana Card: GHA-123456789-0, formatted as the customer types. */
export function formatGhanaCard(t) {
  const d = digits(String(t || "").replace(/^GHA/i, ""), 10);
  if (!d) return "GHA-";
  return d.length <= 9 ? `GHA-${d}` : `GHA-${d.slice(0, 9)}-${d.slice(9)}`;
}
export function checkGhanaCard(t) {
  return /^GHA-\d{9}-\d$/.test(String(t || "")) ? "" : "Ghana Card number looks like GHA-123456789-0";
}

const NAME = /^[A-Za-zÀ-ÿ][A-Za-zÀ-ÿ'-]*(\s+[A-Za-zÀ-ÿ][A-Za-zÀ-ÿ'-]*)+$/;
export function checkFullName(t) {
  const n = String(t || "").trim().replace(/\s+/g, " ");
  if (!n) return "Enter your full name";
  if (n.length > 120 || !NAME.test(n)) return "First and last name, letters only — as on your Ghana Card";
  return "";
}

export function checkEmail(t, required = false) {
  const e = String(t || "").trim();
  if (!e) return required ? "Enter your email address" : "";
  return /^[^@\s]{1,64}@[^@\s]{1,190}\.[A-Za-z]{2,24}$/.test(e) ? "" : "That email address doesn't look right";
}

/** GhanaPost GPS digital address: GA-123-4567. */
export function formatGps(t) {
  const raw = String(t || "").toUpperCase().replace(/[^A-Z0-9]/g, "");
  const letters = (raw.match(/^[A-Z]{0,2}/) || [""])[0];
  const nums = raw.slice(letters.length).replace(/\D/g, "").slice(0, 8);
  if (!letters) return "";
  if (!nums) return letters;
  if (nums.length <= 3) return `${letters}-${nums}`;
  const split = nums.length === 8 ? 4 : 3;
  return `${letters}-${nums.slice(0, split)}-${nums.slice(split)}`;
}
export function checkGps(t) {
  return /^[A-Z]{2}-\d{3,4}-\d{4}$/.test(String(t || "")) ? "" : "Digital address looks like GA-123-4567";
}

/** Money: digits with at most two decimals; never negative. */
export function formatAmount(t) {
  const s = String(t || "").replace(/[^0-9.]/g, "");
  const [i, ...rest] = s.split(".");
  const dec = rest.join("").slice(0, 2);
  const int = i.replace(/^0+(?=\d)/, "").slice(0, 9);
  return rest.length ? `${int || "0"}.${dec}` : int;
}
export function checkAmount(t, { min = 0.01, max = Infinity, balance } = {}) {
  const n = Number(t);
  if (!t || !Number.isFinite(n) || n <= 0) return "Enter an amount";
  if (n < min) return `The smallest amount is GHS ${min.toLocaleString()}`;
  if (n > max) return `The most you can send here is GHS ${max.toLocaleString()}`;
  if (balance != null && n > Number(balance)) return "That's more than the available balance";
  return "";
}

export function checkUsername(t) {
  return /^[a-zA-Z0-9_.]{4,30}$/.test(String(t || "")) ? "" : "4–30 letters, numbers, dots or underscores";
}
export function checkPassword(t) {
  const p = String(t || "");
  if (p.length < 8) return "At least 8 characters";
  if (!/[A-Za-z]/.test(p) || !/\d/.test(p)) return "Mix letters and numbers";
  if (/^(.)\1+$/.test(p) || /password|12345678|qwerty/i.test(p)) return "Choose something harder to guess";
  return "";
}
export function checkCode(t, len = 6) {
  return digits(t).length === len ? "" : `Enter the ${len}-digit code`;
}

/** Date of birth from day / month / year pickers → "YYYY-MM-DD", or "" if not a real date. */
export function isoDate(y, m, d) {
  if (!y || !m || !d) return "";
  const dt = new Date(Date.UTC(Number(y), Number(m) - 1, Number(d)));
  if (dt.getUTCMonth() !== Number(m) - 1) return "";
  return dt.toISOString().slice(0, 10);
}
export function ageOn(iso) {
  if (!iso) return null;
  const b = new Date(iso);
  const n = new Date();
  let a = n.getFullYear() - b.getFullYear();
  if (n.getMonth() < b.getMonth() || (n.getMonth() === b.getMonth() && n.getDate() < b.getDate())) a -= 1;
  return a;
}
