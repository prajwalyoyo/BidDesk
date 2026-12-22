export function formatINR(value: number | null | undefined): string {
  if (value === null || value === undefined) return "—";
  return new Intl.NumberFormat("en-IN", {
    style: "currency",
    currency: "INR",
    maximumFractionDigits: 0,
  }).format(value);
}

export function formatLakh(value: number | null | undefined): string {
  if (value === null || value === undefined) return "—";
  return `₹${(value / 100_000).toFixed(2)} lakh`;
}

export function formatCompactINR(value: number | null | undefined): string {
  if (value === null || value === undefined) return "—";
  if (value >= 10_000_000) return `₹${(value / 10_000_000).toFixed(2)} cr`;
  if (value >= 100_000) return `₹${(value / 100_000).toFixed(2)} L`;
  return formatINR(value);
}

export function phaseLabel(phase: string): string {
  switch (phase) {
    case "collecting":
      return "Gathering requirement";
    case "quotes_ready":
      return "Quotes compared";
    case "negotiating":
      return "Negotiating";
    case "awaiting_approval":
      return "Awaiting approval";
    case "approved":
      return "Approved";
    case "rejected":
      return "Rejected";
    case "closed":
      return "Closed";
    default:
      return phase;
  }
}

export function relativeTime(iso: string | undefined): string {
  if (!iso) return "";
  const then = new Date(iso).getTime();
  if (Number.isNaN(then)) return "";
  const seconds = Math.max(0, Math.round((Date.now() - then) / 1000));
  if (seconds < 60) return "just now";
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `${minutes}m ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `${hours}h ago`;
  const days = Math.round(hours / 24);
  if (days < 7) return `${days}d ago`;
  return new Date(then).toLocaleDateString("en-IN", { day: "numeric", month: "short" });
}

export function shortDate(iso: string | undefined): string {
  if (!iso) return "";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  return date.toLocaleString("en-IN", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
}

export function quoteTotal(quote: { unit: number; quantity: number; freight: number; taxPercent?: number; taxIncluded?: boolean }, quantity?: number): number {
  const qty = quantity ?? quote.quantity;
  let total = quote.unit * qty + quote.freight;
  if (quote.taxIncluded === false && quote.taxPercent) {
    total += Math.round((total * quote.taxPercent) / 100);
  }
  return total;
}

export function offerTotal(offer: { unit: number; quantity: number; freight: number; taxPercent?: number; taxIncluded?: boolean }): number {
  return quoteTotal(offer, offer.quantity);
}

export function agentLabel(agent: string): string {
  switch (agent) {
    case "buyer":
      return "Buyer agent";
    case "supplier":
      return "Supplier agent";
    case "assistant":
      return "BidDesk assistant";
    default:
      return "Workflow";
  }
}

export function agentInitial(agent: string): string {
  switch (agent) {
    case "buyer":
      return "B";
    case "supplier":
      return "S";
    case "assistant":
      return "A";
    default:
      return "•";
  }
}
