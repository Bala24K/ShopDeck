import type { AttributeSchema, Constraint } from "./types";

const UPPER = new Set(["rtx", "rx", "gtx", "ips", "va", "tn", "oled", "fhd", "qhd", "uhd", "hd", "eva", "tpu", "pu", "uk", "ai", "xl", "xs", "1d", "2d", "3d", "4d"]);

export function enumLabel(value: string): string {
  if (/^[A-Z0-9]+$/.test(value)) return value; // sizes like "M", "XL"
  return value
    .split("_")
    .map((w) => (UPPER.has(w) ? w.toUpperCase() : w === "i3" || w === "i5" || w === "i7" || w === "i9" ? w : w.charAt(0).toUpperCase() + w.slice(1)))
    .join(" ")
    .replace(/^Intel Core (I\d)/, (_m, g: string) => `Intel Core ${g.toLowerCase()}`);
}

function numberLabel(n: number, dimension: string | null): string {
  const r = (x: number) => (Number.isInteger(x) ? String(x) : x.toFixed(x < 10 ? 1 : 0));
  switch (dimension) {
    case "data_size": return n >= 1024 && n % 1024 === 0 ? `${n / 1024} TB` : `${r(n)} GB`;
    case "display": return `${r(n)}″`;
    case "frequency": return `${r(n)} Hz`;
    case "mass": return n >= 1000 ? `${r(n / 1000)} kg` : `${r(n)} g`;
    case "period": return n % 12 === 0 ? `${n / 12} year${n === 12 ? "" : "s"}` : `${r(n)} months`;
    case "duration": return `${r(n)} h`;
    case "energy": return `${r(n)} Wh`;
    case "density": return `${r(n)} GSM`;
    case "length": return `${r(n)} mm`;
    case "count": return r(n);
    default: return r(n);
  }
}

export function valueLabel(value: unknown, attr?: AttributeSchema | null): string {
  if (value === null || value === undefined) return "—";
  if (typeof value === "boolean") return value ? "Yes" : "No";
  if (typeof value === "number") return numberLabel(value, attr?.dimension ?? null);
  if (Array.isArray(value)) return value.map((v) => valueLabel(v, attr)).join(", ");
  if (typeof value === "object") {
    return Object.entries(value as Record<string, number>).map(([k, pct]) => `${pct}% ${enumLabel(k).toLowerCase()}`).join(", ");
  }
  return enumLabel(String(value));
}

const OP_LABEL: Record<string, string> = { gte: "≥", lte: "≤", eq: "", in: "", contains: "", between: "", composition_min: "" };

export function constraintLabel(c: Constraint, attr?: AttributeSchema | null): string {
  const name = attr?.label ?? c.attribute.replace(/_/g, " ");
  if (c.op === "is_true") return name;
  if (c.op === "is_false") return `No ${name.toLowerCase()}`;
  if (c.op === "in") return `${name}: ${(c.value as unknown[]).map((v) => valueLabel(v, attr)).join(" or ")}`;
  if (c.op === "between") return `${name}: ${valueLabel((c.value as number[])[0], attr)}–${valueLabel((c.value as number[])[1], attr)}`;
  const op = OP_LABEL[c.op] ?? "";
  return op ? `${name} ${op} ${valueLabel(c.value, attr)}` : `${name}: ${valueLabel(c.value, attr)}`;
}

export function money(amount: number | string | null | undefined, currency: string | null | undefined): string {
  if (amount === null || amount === undefined || amount === "") return "Price unknown";
  const n = typeof amount === "string" ? Number(amount) : amount;
  if ((currency ?? "INR") === "INR") return `₹${n.toLocaleString("en-IN", { maximumFractionDigits: 0 })}`;
  return `${currency} ${n.toLocaleString(undefined, { maximumFractionDigits: 2 })}`;
}

export function ago(iso: string | null | undefined, now = Date.now()): string {
  if (!iso) return "never";
  const s = Math.max(0, (now - Date.parse(iso)) / 1000);
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} d ago`;
}

export const RETAILER_STATUS: Record<string, { label: string; tone: "ok" | "warn" | "bad" | "muted" | "busy" }> = {
  searching: { label: "Searching…", tone: "busy" },
  ok: { label: "Done", tone: "ok" },
  empty: { label: "No matches", tone: "muted" },
  failed: { label: "Failed", tone: "bad" },
  timeout: { label: "Timed out", tone: "warn" },
  cancelled: { label: "Cancelled", tone: "muted" },
  awaiting_credentials: { label: "Awaiting credentials", tone: "muted" },
  blocked_by_policy: { label: "Not permitted", tone: "muted" },
  disabled: { label: "Disabled", tone: "muted" },
};

export const CACHE_LABEL: Record<string, string> = { live: "Live", fresh: "Cached", stale: "Stale (refreshing)", mixed: "Live + cached" };
