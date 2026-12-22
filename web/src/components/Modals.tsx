import { useEffect, useState } from "react";
import { api } from "../api";
import { formatINR } from "../format";
import { CloseIcon, LockIcon } from "../icons";
import type { DecisionKind, PendingApproval, QuoteDraft, SimulationProfile } from "../types";

export function Modal({
  title,
  eyebrow,
  onClose,
  children,
  size = "md",
}: {
  title: string;
  eyebrow?: string;
  onClose: () => void;
  children: React.ReactNode;
  size?: "md" | "lg";
}) {
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  return (
    <div
      className="modal-backdrop"
      role="presentation"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <div className={`modal-card modal-${size}`} role="dialog" aria-modal="true" aria-label={title}>
        <header className="modal-head">
          <div>
            {eyebrow && <div className="eyebrow">{eyebrow}</div>}
            <h2>{title}</h2>
          </div>
          <button className="icon-button" onClick={onClose} aria-label="Close dialog">
            <CloseIcon />
          </button>
        </header>
        <div className="modal-body">{children}</div>
      </div>
    </div>
  );
}

export interface ReviewItem {
  uploadId: string;
  filename: string;
  draft: QuoteDraft;
}

export function QuoteReviewModal({
  item,
  onChange,
  onConfirm,
  onSkip,
  saving,
  error,
}: {
  item: ReviewItem;
  onChange: (draft: QuoteDraft) => void;
  onConfirm: () => void;
  onSkip: () => void;
  saving: boolean;
  error: string | null;
}) {
  const d = item.draft;
  const set = (patch: Partial<QuoteDraft>) => onChange({ ...d, ...patch });
  const num = (value: string) => {
    const parsed = Number(value);
    return Number.isFinite(parsed) ? Math.max(0, Math.round(parsed)) : 0;
  };
  return (
    <Modal title="Review extracted quotation" eyebrow={item.filename} onClose={saving ? () => undefined : onSkip} size="lg">
      <p className="modal-lede">
        PDFs are untrusted source documents. Check every field before this quote enters the comparison — the
        extracting agent can misread layout or omit a commercial term.
      </p>
      <div className="form-grid">
        <label className="field span-2">
          <span>Supplier</span>
          <input value={d.supplier} onChange={(e) => set({ supplier: e.target.value })} placeholder="e.g. Bay Technologies" />
        </label>
        <label className="field span-2">
          <span>Item or description</span>
          <input value={d.item} onChange={(e) => set({ item: e.target.value })} placeholder="What exactly is being quoted?" />
        </label>
        <label className="field">
          <span>Available quantity</span>
          <input type="number" min={1} value={d.quantity || ""} onChange={(e) => set({ quantity: num(e.target.value) })} />
        </label>
        <label className="field">
          <span>Unit price (INR)</span>
          <input type="number" min={1} value={d.unit || ""} onChange={(e) => set({ unit: num(e.target.value) })} />
        </label>
        <label className="field">
          <span>Freight (INR)</span>
          <input type="number" min={0} value={d.freight || ""} onChange={(e) => set({ freight: num(e.target.value) })} />
        </label>
        <label className="field">
          <span>Lead time (days)</span>
          <input type="number" min={1} value={d.days || ""} onChange={(e) => set({ days: num(e.target.value) })} />
        </label>
        <label className="field">
          <span>GST / tax (%)</span>
          <input type="number" min={0} max={28} value={d.taxPercent} onChange={(e) => set({ taxPercent: Math.min(28, num(e.target.value)) })} />
        </label>
        <label className="field">
          <span>Payment terms</span>
          <input value={d.paymentTerms} onChange={(e) => set({ paymentTerms: e.target.value })} placeholder="e.g. Net 30" />
        </label>
        <label className="field">
          <span>Quote validity (days)</span>
          <input type="number" min={1} max={365} value={d.validityDays} onChange={(e) => set({ validityDays: num(e.target.value) || 1 })} />
        </label>
        <label className="field">
          <span>Warranty (months)</span>
          <input type="number" min={0} max={120} value={d.warrantyMonths} onChange={(e) => set({ warrantyMonths: num(e.target.value) })} />
        </label>
        <label className="check-field span-2">
          <input type="checkbox" checked={d.taxIncluded} onChange={(e) => set({ taxIncluded: e.target.checked })} />
          <span>
            <strong>Quoted prices include tax</strong>
            <small>Uncheck if the supplier quoted prices exclusive of GST. Delivered totals will then add tax.</small>
          </span>
        </label>
      </div>
      {error && <div className="inline-error">{error}</div>}
      <div className="modal-actions">
        <button className="btn btn-ghost" onClick={onSkip} disabled={saving}>
          Skip this file
        </button>
        <button className="btn btn-primary" onClick={onConfirm} disabled={saving}>
          {saving ? "Saving quotation…" : "Confirm and add quotation"}
        </button>
      </div>
    </Modal>
  );
}

export function SimulationModal({
  conversationId,
  quoteId,
  supplier,
  onClose,
  onSaved,
}: {
  conversationId: string;
  quoteId: string;
  supplier: string;
  onClose: () => void;
  onSaved: (profile: SimulationProfile) => void;
}) {
  const [data, setData] = useState<SimulationProfile | null>(null);
  const [maxDiscountPct, setMaxDiscountPct] = useState("4");
  const [maxQty, setMaxQty] = useState("");
  const [maxRounds, setMaxRounds] = useState("4");
  const [freightFloor, setFreightFloor] = useState("");
  const [maxDays, setMaxDays] = useState("");
  const [terms, setTerms] = useState("");
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    api
      .getSimulation(conversationId, quoteId)
      .then((res) => {
        if (cancelled) return;
        setData(res);
        const p = res.profile;
        setMaxDiscountPct(String(p.maxDiscountPct));
        setMaxQty(String(p.maxQty));
        setMaxRounds(String(p.maxRounds));
        setFreightFloor(String(p.freightFloor));
        setMaxDays(String(p.maxDays));
        setTerms(p.allowedPaymentTerms.join(", "));
      })
      .catch((err) => !cancelled && setError(err.message || "Could not load the simulation profile."))
      .finally(() => !cancelled && setLoading(false));
    return () => {
      cancelled = true;
    };
  }, [conversationId, quoteId]);

  const p = data?.profile;
  const save = async () => {
    setSaving(true);
    setError(null);
    try {
      const saved = await api.saveSimulation(conversationId, quoteId, {
        maxDiscountPct: Number(maxDiscountPct),
        maxQty: Number(maxQty),
        maxRounds: Number(maxRounds),
        freightFloor: Number(freightFloor),
        maxDays: Number(maxDays),
        allowedPaymentTerms: terms.split(",").map((v) => v.trim()).filter(Boolean),
      });
      onSaved(saved);
    } catch (err: any) {
      setError(err.message || "Could not save the simulation profile.");
    } finally {
      setSaving(false);
    }
  };

  return (
    <Modal title="Supplier simulation profile" eyebrow={`${supplier} · operator only`} onClose={saving ? () => undefined : onClose}>
      <div className="privacy-note">
        <LockIcon size={17} />
        <div>
          <strong>Private to the simulated supplier</strong>
          <p>
            These limits are never sent to the Buyer or Assistant agents, streamed to the chat, or included in
            reports. The supplier agent may only accept or counter inside them. They describe a synthetic
            negotiation, not a real vendor's walk-away price.
          </p>
        </div>
      </div>
      {loading && <p className="muted">Loading profile…</p>}
      {error && !loading && <div className="inline-error">{error}</div>}
      {p && (
        <>
          <div className="sim-facts">
            <div>
              <span>Base quantity</span>
              <strong>{p.baseQty} units</strong>
            </div>
            <div>
              <span>Original quote at base</span>
              <strong>{formatINR(p.quotedTotalAtBase)}</strong>
            </div>
            <div>
              <span>Reservation at base</span>
              <strong>{formatINR(p.floorTotalAtBase)}</strong>
            </div>
            <div>
              <span>Quoted availability</span>
              <strong>{p.quotedAvailability} units</strong>
            </div>
          </div>
          <div className="form-grid">
            <label className="field">
              <span>Maximum discount off unit price (%)</span>
              <input type="number" min={0} max={30} value={maxDiscountPct} onChange={(e) => setMaxDiscountPct(e.target.value)} />
            </label>
            <label className="field">
              <span>Maximum quantity available</span>
              <input type="number" min={p.baseQty} max={p.quotedAvailability} value={maxQty} onChange={(e) => setMaxQty(e.target.value)} />
            </label>
            <label className="field">
              <span>Maximum negotiation rounds</span>
              <input type="number" min={1} max={6} value={maxRounds} onChange={(e) => setMaxRounds(e.target.value)} />
            </label>
            <label className="field">
              <span>Freight floor (INR)</span>
              <input type="number" min={0} max={p.quotedFreight} value={freightFloor} onChange={(e) => setFreightFloor(e.target.value)} />
            </label>
            <label className="field">
              <span>Maximum lead time (days)</span>
              <input type="number" min={1} max={365} value={maxDays} onChange={(e) => setMaxDays(e.target.value)} />
            </label>
            <label className="field">
              <span>Allowed payment terms (comma-separated)</span>
              <input value={terms} onChange={(e) => setTerms(e.target.value)} placeholder="Net 30, Net 45" />
            </label>
          </div>
          <p className="field-hint">
            Larger orders can unlock an additional volume concession automatically (7% off the floor for every 5%
            more units, capped at 14%). The buyer's own ceiling and target are separate and are set from the chat.
          </p>
          <div className="modal-actions">
            <button className="btn btn-ghost" onClick={onClose} disabled={saving}>
              Cancel
            </button>
            <button className="btn btn-primary" onClick={save} disabled={saving}>
              {saving ? "Saving…" : "Save simulation profile"}
            </button>
          </div>
        </>
      )}
    </Modal>
  );
}

export function DecisionModal({
  pending,
  kind,
  busy,
  error,
  onClose,
  onSubmit,
}: {
  pending: PendingApproval;
  kind: DecisionKind;
  busy: boolean;
  error: string | null;
  onClose: () => void;
  onSubmit: (kind: DecisionKind, payload: Record<string, unknown>) => void;
}) {
  const [comment, setComment] = useState("");
  const [target, setTarget] = useState(String(pending.mandate.targetTotal));
  const [qtyMax, setQtyMax] = useState(String(pending.mandate.quantityMax));
  const titles: Record<DecisionKind, string> = {
    approve: "Approve final offer",
    reject: "Reject offer",
    revise: "Request revised terms",
  };
  const submit = () => {
    if (kind === "revise") {
      onSubmit(kind, { comment, targetTotal: Number(target), quantityMax: Number(qtyMax) });
    } else {
      onSubmit(kind, { comment });
    }
  };
  return (
    <Modal title={titles[kind]} eyebrow="Human decision" onClose={busy ? () => undefined : onClose}>
      {kind === "revise" ? (
        <>
          <p className="modal-lede">
            Reopen negotiation with {pending.supplier} under a revised mandate. The hard ceiling stays at{" "}
            {formatINR(pending.mandate.ceilingTotal)}.
          </p>
          <div className="form-grid">
            <label className="field">
              <span>New target total (INR)</span>
              <input type="number" min={1} max={pending.mandate.ceilingTotal} value={target} onChange={(e) => setTarget(e.target.value)} />
            </label>
            <label className="field">
              <span>Maximum quantity the buyer may offer</span>
              <input type="number" min={pending.mandate.quantityMin} value={qtyMax} onChange={(e) => setQtyMax(e.target.value)} />
            </label>
            <label className="field span-2">
              <span>Instructions for the record (optional)</span>
              <textarea rows={3} maxLength={500} value={comment} onChange={(e) => setComment(e.target.value)} placeholder="e.g. Try holding quantity at 100 if the price can still reach ₹40.5 lakh." />
            </label>
          </div>
        </>
      ) : (
        <>
          <div className={`decision-summary ${kind === "reject" ? "reject" : ""}`}>
            <div>
              <span>Supplier</span>
              <strong>{pending.supplier}</strong>
            </div>
            <div>
              <span>Decision</span>
              <strong>{kind === "approve" ? "Approve" : "Reject"}</strong>
            </div>
            {pending.accepted && (
              <>
                <div>
                  <span>Final delivered total</span>
                  <strong>{formatINR(pending.finalTotal)}</strong>
                </div>
                <div>
                  <span>Quantity</span>
                  <strong>{pending.finalOffer?.quantity} units</strong>
                </div>
              </>
            )}
          </div>
          <p className="modal-lede">
            {kind === "approve"
              ? "This records your approval of the exact simulated terms shown on the card. It does not create a purchase order, payment or message to a real supplier."
              : "This closes the simulated negotiation and records your rejection. Nothing is ordered or sent."}
          </p>
          <label className="field">
            <span>Comment for the approval record (optional)</span>
            <textarea rows={3} maxLength={500} value={comment} onChange={(e) => setComment(e.target.value)} placeholder={kind === "approve" ? "e.g. Approved for the training demo." : "e.g. Price is above the target."} />
          </label>
        </>
      )}
      {error && <div className="inline-error">{error}</div>}
      <div className="modal-actions">
        <button className="btn btn-ghost" onClick={onClose} disabled={busy}>
          Cancel
        </button>
        <button className={`btn ${kind === "reject" ? "btn-danger" : "btn-primary"}`} onClick={submit} disabled={busy}>
          {busy ? "Recording decision…" : kind === "approve" ? "Record approval" : kind === "reject" ? "Record rejection" : "Reopen negotiation"}
        </button>
      </div>
    </Modal>
  );
}
