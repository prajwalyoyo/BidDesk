import { useEffect, useMemo, useRef, useState } from "react";
import { formatINR, formatLakh, agentInitial, agentLabel, offerTotal, shortDate } from "../format";
import {
  ActivityIcon,
  ArrowUpRightIcon,
  CheckIcon,
  DownloadIcon,
  FileIcon,
  LockIcon,
  PaperclipIcon,
  SendIcon,
  SettingsIcon,
  ShieldIcon,
} from "../icons";
import type {
  Analysis,
  AppConfig,
  BiddeskEvent,
  Conversation,
  ConversationDetail,
  DecisionKind,
  Offer,
  PendingApproval,
} from "../types";

const SAMPLE_REQUEST =
  "I want to purchase 100 laptops within ₹45 lakh, delivered within 14 days. Find me the best supplier.";

const PROMPT_IDEAS = [
  "I want to purchase 100 laptops within ₹45 lakh, delivered within 14 days. Find me the best supplier.",
  "We need 40 monitors delivered within 10 days, with a budget of ₹6 lakh.",
  "Compare the attached quotes and tell me which supplier I should shortlist.",
];

export interface ActivityItem {
  key: number;
  agent: string;
  status: string;
  label: string;
  round?: number;
}

export function deriveActivities(
  events: BiddeskEvent[],
  streamingRunId: string | null,
): { items: ActivityItem[]; runId: string | null; liveLabel: string | null } {
  let runId = streamingRunId;
  if (!runId) {
    for (let i = events.length - 1; i >= 0; i -= 1) {
      if (events[i].runId) {
        runId = events[i].runId as string;
        break;
      }
    }
  }
  if (!runId) return { items: [], runId: null, liveLabel: null };
  const items: ActivityItem[] = [];
  for (const event of events) {
    if (event.runId !== runId) continue;
    const payload = event.payload || {};
    if (event.type === "agent_activity") {
      items.push({
        key: event.seq,
        agent: String(payload.agent || "system"),
        status: String(payload.status || "completed"),
        label: String(payload.label || "Working"),
        round: typeof payload.round === "number" ? payload.round : undefined,
      });
    } else if (event.type === "approval_required") {
      items.push({
        key: event.seq,
        agent: "system",
        status: "waiting",
        label: "Draft report and approval card prepared",
      });
    } else if (event.type === "approval_recorded") {
      const decision = String(payload.decision || "");
      items.push({
        key: event.seq,
        agent: "system",
        status: "completed",
        label:
          decision === "approve"
            ? "Buyer approved the final offer"
            : decision === "reject"
              ? "Buyer rejected the offer"
              : "Buyer requested revised terms",
      });
    } else if (event.type === "run_completed") {
      items.push({ key: event.seq, agent: "system", status: "completed", label: "Response delivered" });
    } else if (event.type === "run_awaiting_approval") {
      items.push({ key: event.seq, agent: "system", status: "waiting", label: "Paused for buyer approval" });
    } else if (event.type === "run_failed") {
      items.push({ key: event.seq, agent: "system", status: "error", label: "Run stopped with an error" });
    }
  }
  const activeRun = Boolean(streamingRunId && streamingRunId === runId);
  let liveIndex = -1;
  if (activeRun) {
    for (let i = items.length - 1; i >= 0; i -= 1) {
      if (items[i].status === "started") {
        liveIndex = i;
        break;
      }
    }
  }
  // Only the most recent "started" step of a live run can still be in progress.
  // Earlier started entries and all entries of finished runs are historical.
  items.forEach((item, index) => {
    if (item.status === "started" && index !== liveIndex) item.status = "completed";
  });
  const liveLabel = activeRun ? items[liveIndex]?.label || "Agents are working" : null;
  return { items, runId, liveLabel };
}

export function Welcome({ onPrompt, busy }: { onPrompt: (text: string) => void; busy: boolean }) {
  const [text, setText] = useState("");
  const submit = () => {
    const value = text.trim();
    if (value && !busy) onPrompt(value);
  };
  return (
    <div className="welcome">
      <div className="welcome-inner">
        <div className="welcome-kicker">Conversational procurement desk</div>
        <h1>
          Buy with a mandate.
          <br />
          <em>Not a hope.</em>
        </h1>
        <p className="welcome-lede">
          Describe what you need in plain language. BidDesk reads your quotation PDFs, compares them on
          delivered cost, and lets a Buyer agent negotiate with a simulated supplier inside limits you set.
          You approve the final terms.
        </p>

        <form
          className="welcome-composer"
          onSubmit={(e) => {
            e.preventDefault();
            submit();
          }}
        >
          <textarea
            rows={3}
            value={text}
            onChange={(e) => setText(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                submit();
              }
            }}
            placeholder="I want to purchase 100 laptops within ₹45 lakh, delivered within 14 days. Find me the best supplier."
            aria-label="Describe your procurement requirement"
          />
          <div className="welcome-composer-foot">
            <span>Indian rupees · delivered totals · PDF quotes</span>
            <button type="submit" className="send-button" disabled={!text.trim() || busy} aria-label="Send message">
              <SendIcon size={18} />
            </button>
          </div>
        </form>

        <div className="welcome-actions">
          <button className="btn btn-primary btn-lg" disabled={busy} onClick={() => onPrompt(SAMPLE_REQUEST)}>
            <span>Start the laptop demo</span>
            <ArrowUpRightIcon size={17} />
          </button>
          <div className="idea-chips">
            {PROMPT_IDEAS.slice(1).map((idea) => (
              <button key={idea} className="idea-chip" onClick={() => setText(idea)} disabled={busy}>
                {idea}
              </button>
            ))}
          </div>
        </div>

        <div className="welcome-steps">
          <div className="welcome-step">
            <span className="step-num">01</span>
            <h3>State the requirement</h3>
            <p>Quantity, category, total budget and deadline. The assistant keeps these as structured data.</p>
          </div>
          <div className="welcome-step">
            <span className="step-num">02</span>
            <h3>Drop in quote PDFs</h3>
            <p>Each quotation is extracted, redacted and shown to you for confirmation before it is used.</p>
          </div>
          <div className="welcome-step">
            <span className="step-num">03</span>
            <h3>Negotiate, then decide</h3>
            <p>The buyer and simulated supplier trade bounded offers. Nothing is final until you approve it.</p>
          </div>
        </div>
        <p className="welcome-footnote">
          <ShieldIcon size={15} /> Supplier agents are synthetic and non-binding. BidDesk never emails vendors,
          places orders or takes payments.
        </p>
      </div>
    </div>
  );
}

function Avatar({ role }: { role: "user" | "assistant" | "buyer" | "supplier" | "system" }) {
  if (role === "user") return <div className="avatar avatar-user">You</div>;
  if (role === "buyer") return <div className="avatar avatar-buyer">B</div>;
  if (role === "supplier") return <div className="avatar avatar-supplier">S</div>;
  if (role === "assistant") return <div className="avatar avatar-assistant">Bd</div>;
  return <div className="avatar avatar-system">•</div>;
}

function RequirementChips({ conversation }: { conversation: Conversation }) {
  const req = conversation.requirements;
  const chips: { label: string; value: string }[] = [];
  if (req.category) chips.push({ label: "Item", value: req.category });
  if (req.quantity) chips.push({ label: "Quantity", value: `${req.quantity} units` });
  if (req.budget) chips.push({ label: "Budget", value: formatINR(req.budget) });
  if (req.target) chips.push({ label: "Target", value: formatINR(req.target) });
  if (req.maxDays) chips.push({ label: "Deadline", value: `${req.maxDays} days` });
  chips.push({ label: "Quotes", value: `${conversation.quotes.length} confirmed` });
  return (
    <div className="brief-bar">
      <span className="brief-label">Buyer brief</span>
      <div className="brief-chips">
        {chips.map((chip) => (
          <span key={chip.label} className={`brief-chip ${chip.label === "Target" ? "target" : ""}`}>
            <small>{chip.label}</small>
            {chip.value}
          </span>
        ))}
      </div>
    </div>
  );
}

function OfferCard({ payload }: { payload: Record<string, any> }) {
  const actor = payload.actor === "supplier" ? "supplier" : "buyer";
  const action = String(payload.action || "");
  const labels: Record<string, string> = {
    offer: "proposes",
    counter: "counteroffers",
    accept: "accepts",
    reject: "rejects",
    walk_away: "walks away",
  };
  const offer = payload.offer as Offer | undefined;
  return (
    <div className={`offer-row offer-${actor}`}>
      <Avatar role={actor} />
      <div className="offer-card">
        <div className="offer-head">
          <div className="offer-who">
            <strong>{actor === "supplier" ? "Supplier agent" : "Buyer agent"}</strong>
            {actor === "supplier" && <span className="sim-tag">simulated</span>}
          </div>
          <span className="offer-action">{labels[action] || action}</span>
          {typeof payload.total === "number" && <span className="offer-total">{formatINR(payload.total)}</span>}
        </div>
        {offer && (
          <div className="offer-terms">
            <span>{offer.quantity} units</span>
            <span>{formatINR(offer.unit)} / unit</span>
            <span>{formatINR(offer.freight)} freight</span>
            <span>{offer.days}-day delivery</span>
            <span>{offer.paymentTerms}</span>
          </div>
        )}
        {payload.message && <p className="offer-message">{payload.message}</p>}
      </div>
    </div>
  );
}

function ComparisonCard({
  analysis,
  conversationId,
  simulationDisabled,
  onOpenSimulation,
}: {
  analysis: Analysis;
  conversationId: string;
  simulationDisabled: boolean;
  onOpenSimulation: (quoteId: string, supplier: string) => void;
}) {
  const ranking = analysis.ranking || [];
  return (
    <div className="artifact-card comparison-card">
      <div className="artifact-head">
        <div>
          <div className="eyebrow">Deterministic comparison</div>
          <h3>
            {analysis.requirements.quantity} {analysis.requirements.category} · delivered total
          </h3>
        </div>
        <span className="artifact-stamp">Rules, not model arithmetic</span>
      </div>
      <div className="table-scroll">
        <table className="compare-table">
          <thead>
            <tr>
              <th>Supplier</th>
              <th className="num">Delivered total</th>
              <th>Lead time</th>
              <th>Terms</th>
              <th>Eligibility</th>
            </tr>
          </thead>
          <tbody>
            {ranking.map((row, index) => (
              <tr key={row.quoteId || row.supplier} className={row.eligible ? "" : "ineligible"}>
                <td>
                  <div className="supplier-cell">
                    <span className="rank">{String(index + 1).padStart(2, "0")}</span>
                    <div>
                      <strong>{row.supplier}</strong>
                      <small>{row.item}</small>
                    </div>
                  </div>
                </td>
                <td className="num strong">{formatINR(row.total)}</td>
                <td>
                  {row.days} days
                  <small className="cell-sub">{formatINR(row.unit)} / unit + {formatINR(row.freight)}</small>
                </td>
                <td>
                  {row.paymentTerms}
                  <small className="cell-sub">{row.warrantyMonths}-month warranty</small>
                </td>
                <td>
                  {row.eligible ? (
                    <div className="status-cell">
                      <span className="pill pill-ok">Eligible</span>
                      {row.quoteId && (
                        <button
                          className="mini-button"
                          disabled={simulationDisabled}
                          onClick={() => onOpenSimulation(row.quoteId, row.supplier)}
                          title="Inspect or edit the private supplier simulation limits"
                        >
                          <SettingsIcon size={13} /> Simulation
                        </button>
                      )}
                    </div>
                  ) : (
                    <div className="status-cell">
                      <span className="pill pill-muted">Excluded</span>
                      <small className="reason">{row.reasons.join(" · ")}</small>
                    </div>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="artifact-foot">
        <span>
          Tax treatment is included in each delivered total. Only eligible quotes can be negotiated.
        </span>
        {analysis.sources?.length > 0 && (
          <details className="sources">
            <summary>Policy citations ({analysis.sources.length})</summary>
            {analysis.sources.map((source) => (
              <div key={source.id} className="source-row">
                <strong>[{source.id}] {source.title}</strong>
                <p>{source.text}</p>
              </div>
            ))}
          </details>
        )}
      </div>
    </div>
  );
}

function ApprovalCard({
  pending,
  disabled,
  onDecision,
  onDownload,
}: {
  pending: PendingApproval;
  disabled: boolean;
  onDecision: (kind: DecisionKind) => void;
  onDownload: (runId: string, kind: "draft" | "final") => void;
}) {
  const final = pending.finalOffer;
  const saving = pending.saving ?? 0;
  const targetDelta = pending.accepted && pending.finalTotal != null ? pending.finalTotal - pending.mandate.targetTotal : null;
  return (
    <div className={`artifact-card approval-card ${pending.accepted ? "" : "no-deal"}`}>
      <div className="approval-top">
        <div>
          <div className="eyebrow">{pending.accepted ? "Awaiting your approval" : "No agreement reached"}</div>
          <h3>
            {pending.accepted ? `${pending.supplier} · revised offer` : `${pending.supplier} · mandate expired`}
          </h3>
        </div>
        <span className={`approval-badge ${pending.accepted ? "ok" : "warn"}`}>
          {pending.accepted ? <CheckIcon size={14} /> : null}
          {pending.accepted ? "Inside mandate" : "Needs a decision"}
        </span>
      </div>

      {pending.accepted && final ? (
        <>
          <div className="approval-figures">
            <div className="figure-main">
              <span>Final delivered total</span>
              <strong>{formatINR(pending.finalTotal)}</strong>
              <small>
                {formatLakh(pending.finalTotal)} · {final.quantity} units
              </small>
            </div>
            <div>
              <span>Original quote</span>
              <strong>{formatINR(pending.initialTotal)}</strong>
            </div>
            <div>
              <span>Simulated change</span>
              <strong className={saving >= 0 ? "good" : "warn"}>
                {saving >= 0 ? "−" : "+"}
                {formatINR(Math.abs(saving))}
              </strong>
              <small>{saving >= 0 ? "below" : "above"} the original quote</small>
            </div>
            <div>
              <span>Vs your target</span>
              <strong className={targetDelta != null && targetDelta <= 0 ? "good" : "warn"}>
                {targetDelta != null && targetDelta <= 0
                  ? `${formatINR(Math.abs(targetDelta))} under`
                  : `${formatINR(targetDelta ?? 0)} over`}
              </strong>
              <small>Target {formatINR(pending.mandate.targetTotal)}</small>
            </div>
          </div>
          <div className="approval-terms">
            <div>
              <span>Unit price</span>
              <strong>{formatINR(final.unit)}</strong>
            </div>
            <div>
              <span>Freight</span>
              <strong>{formatINR(final.freight)}</strong>
            </div>
            <div>
              <span>Delivery</span>
              <strong>{final.days} days</strong>
            </div>
            <div>
              <span>Payment</span>
              <strong>{final.paymentTerms}</strong>
            </div>
            <div>
              <span>Warranty</span>
              <strong>{final.warrantyMonths ?? "—"} months</strong>
            </div>
            <div>
              <span>Rounds</span>
              <strong>{pending.roundCount} of {pending.mandate.maxRounds}</strong>
            </div>
          </div>
          <p className="approval-mandate">
            <LockIcon size={14} /> Mandate: target {formatINR(pending.mandate.targetTotal)} · hard ceiling{" "}
            {formatINR(pending.mandate.ceilingTotal)} · quantity {pending.mandate.quantityMin}–{pending.mandate.quantityMax} ·
            delivery ≤ {pending.mandate.maxDays} days
          </p>
        </>
      ) : (
        <div className="no-deal-box">
          <p>
            The simulated supplier and Buyer agent did not reach an agreement inside the mandate within{" "}
            {pending.roundCount} round{pending.roundCount === 1 ? "" : "s"}. There is no accepted offer to approve.
          </p>
          <p>
            Last supplier position:{" "}
            <strong>
              {pending.outcome?.lastSupplierTotal != null
                ? formatINR(pending.outcome.lastSupplierTotal)
                : "none"}
            </strong>
            {pending.outcome?.lastSupplierOffer
              ? ` for ${pending.outcome.lastSupplierOffer.quantity} units`
              : ""}
            . Request revised terms with a wider target or quantity range, or reject.
          </p>
        </div>
      )}

      <div className="approval-actions">
        <button
          className="btn btn-primary"
          disabled={disabled || !pending.accepted}
          onClick={() => onDecision("approve")}
          title={pending.accepted ? "Approve the exact final terms" : "Approval is disabled without an accepted offer"}
        >
          Approve final offer
        </button>
        <button className="btn btn-ghost" disabled={disabled} onClick={() => onDecision("revise")}>
          Request changes
        </button>
        <button className="btn btn-ghost" disabled={disabled} onClick={() => onDecision("reject")}>
          Reject
        </button>
        <button className="btn btn-quiet approval-download" disabled={disabled} onClick={() => onDownload(pending.runId, "draft")}>
          <DownloadIcon size={15} /> Draft report
        </button>
      </div>
      <p className="approval-note">
        Approving records your decision only. No purchase order, payment or vendor contact is created.
      </p>
    </div>
  );
}

function MessageBubble({
  role,
  content,
  metadata,
  onDownload,
}: {
  role: "user" | "assistant";
  content: string;
  metadata?: Record<string, any>;
  onDownload?: (runId: string, kind: "draft" | "final") => void;
}) {
  const isError = Boolean(metadata?.error);
  const mandate = metadata?.kind === "mandate";
  const report = metadata?.report as { runId: string; kind: string } | undefined;
  return (
    <div className={`message-row message-${role}`}>
      {role === "assistant" && <Avatar role="assistant" />}
      <div className={`bubble bubble-${role} ${isError ? "bubble-error" : ""}`}>
        {role === "assistant" && (
          <div className="bubble-label">
            BidDesk
            {mandate && <span className="bubble-tag">mandate</span>}
          </div>
        )}
        <p>{content}</p>
        {report && onDownload && (
          <button className="report-button" onClick={() => onDownload(report.runId, "final")}>
            <DownloadIcon size={15} />
            Download final report
          </button>
        )}
      </div>
      {role === "user" && <Avatar role="user" />}
    </div>
  );
}

function WorkingBubble({ label }: { label: string }) {
  return (
    <div className="message-row message-assistant">
      <Avatar role="assistant" />
      <div className="bubble bubble-assistant working-bubble">
        <span className="typing-dots" aria-hidden="true">
          <i />
          <i />
          <i />
        </span>
        <span>{label}</span>
      </div>
    </div>
  );
}

export function ChatThread({
  detail,
  streaming,
  liveLabel,
  canAttach,
  sampleLoading,
  simulationDisabled,
  onAttach,
  onLoadSamples,
  onOpenSimulation,
  onDecision,
  onDownload,
}: {
  detail: ConversationDetail;
  streaming: boolean;
  liveLabel: string | null;
  canAttach: boolean;
  sampleLoading: boolean;
  simulationDisabled: boolean;
  onAttach: () => void;
  onLoadSamples: () => void;
  onOpenSimulation: (quoteId: string, supplier: string) => void;
  onDecision: (kind: DecisionKind) => void;
  onDownload: (runId: string, kind: "draft" | "final") => void;
}) {
  const { conversation, events } = detail;
  const pending = conversation.pendingApproval;
  const bottomRef = useRef<HTMLDivElement>(null);
  const lastRoundRef = useRef(0);

  const visible = useMemo(
    () => events.filter((event) => ["user_message", "assistant_message", "offer_proposed"].includes(event.type)),
    [events],
  );
  lastRoundRef.current = 0;

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [events.length, pending?.runId, streaming]);

  return (
    <div className="thread-scroll">
      <div className="thread">
        {visible.length === 0 && !streaming && (
          <div className="thread-intro">
            <div className="eyebrow">New conversation</div>
            <h2>What are we buying?</h2>
            <p>Tell me the item, quantity, total budget and delivery deadline. Then attach supplier PDFs.</p>
          </div>
        )}

        {visible.map((event) => {
          const payload = event.payload || {};
          if (event.type === "user_message") {
            return <MessageBubble key={event.seq} role="user" content={String(payload.content || "")} />;
          }
          if (event.type === "assistant_message") {
            const metadata = payload.metadata as Record<string, any> | undefined;
            return (
              <div key={event.seq} className="assistant-block">
                <MessageBubble
                  role="assistant"
                  content={String(payload.content || "")}
                  metadata={metadata}
                  onDownload={onDownload}
                />
                {metadata?.analysis && (
                  <ComparisonCard
                    analysis={metadata.analysis as Analysis}
                    conversationId={conversation.conversationId}
                    simulationDisabled={simulationDisabled}
                    onOpenSimulation={onOpenSimulation}
                  />
                )}
              </div>
            );
          }
          const round = Number(payload.round || 0);
          const showRound = round !== lastRoundRef.current;
          if (showRound) lastRoundRef.current = round;
          return (
            <div key={event.seq}>
              {showRound && (
                <div className="round-marker">
                  <span>Round {round}</span>
                </div>
              )}
              <OfferCard payload={payload} />
            </div>
          );
        })}

        {conversation.quotes.length === 0 && !streaming && !pending && visible.length > 0 && (
          <div className="artifact-card upload-prompt">
            <div className="upload-prompt-icon">
              <FileIcon size={22} />
            </div>
            <div className="upload-prompt-copy">
              <h3>Add supplier quotations</h3>
              <p>
                Upload selectable-text PDF quotes. Each one is extracted, with contact details redacted, and shown
                to you for review before it is compared.
              </p>
            </div>
            <div className="upload-prompt-actions">
              <button className="btn btn-primary" onClick={onAttach} disabled={!canAttach}>
                <PaperclipIcon size={15} /> Choose PDFs
              </button>
              <button className="btn btn-ghost" onClick={onLoadSamples} disabled={!canAttach || sampleLoading}>
                {sampleLoading ? "Loading samples…" : "Load 3 sample quotes"}
              </button>
            </div>
          </div>
        )}

        {pending && (
          <ApprovalCard
            pending={pending}
            disabled={streaming}
            onDecision={onDecision}
            onDownload={onDownload}
          />
        )}

        {streaming && <WorkingBubble label={liveLabel || "Agents are working…"} />}
        <div ref={bottomRef} className="thread-end" />
      </div>
    </div>
  );
}

export function Composer({
  disabled,
  placeholder,
  busyLabel,
  onSend,
  onAttach,
  canAttach,
}: {
  disabled: boolean;
  placeholder: string;
  busyLabel?: string | null;
  onSend: (text: string) => void;
  onAttach: () => void;
  canAttach: boolean;
}) {
  const [text, setText] = useState("");
  const ref = useRef<HTMLTextAreaElement>(null);
  const send = () => {
    const value = text.trim();
    if (!value || disabled) return;
    onSend(value);
    setText("");
    if (ref.current) ref.current.style.height = "auto";
  };
  return (
    <div className="composer-wrap">
      <div className={`composer ${disabled ? "disabled" : ""}`}>
        <button className="composer-attach" onClick={onAttach} disabled={!canAttach} aria-label="Attach quotation PDF" title="Attach quotation PDF">
          <PaperclipIcon size={18} />
        </button>
        <textarea
          ref={ref}
          rows={1}
          value={text}
          disabled={disabled}
          placeholder={placeholder}
          aria-label="Message BidDesk"
          onChange={(e) => {
            setText(e.target.value);
            e.target.style.height = "auto";
            e.target.style.height = `${Math.min(e.target.scrollHeight, 160)}px`;
          }}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey) {
              e.preventDefault();
              send();
            }
          }}
        />
        <button className="send-button" onClick={send} disabled={disabled || !text.trim()} aria-label="Send message">
          <SendIcon size={18} />
        </button>
      </div>
      <div className="composer-hint">
        {busyLabel ? <span className="busy-label">{busyLabel}</span> : <span>Enter to send · Shift+Enter for a new line</span>}
        <span>Simulated suppliers · No real vendor contact</span>
      </div>
    </div>
  );
}

export function ActivityPanel({
  items,
  live,
  liveLabel,
  connection,
  config,
  hasConversation,
}: {
  items: ActivityItem[];
  live: boolean;
  liveLabel: string | null;
  connection: string;
  config: AppConfig;
  hasConversation: boolean;
}) {
  const statusText =
    connection === "live"
      ? "Live"
      : connection === "connecting"
        ? "Connecting"
        : connection === "reconnecting"
          ? "Reconnecting"
          : connection === "error"
            ? "Stream issue"
            : live
              ? "Live"
              : "Idle";
  return (
    <aside className="activity-panel" aria-label="Agent activity">
      <div className="activity-head">
        <div>
          <div className="eyebrow">Agent activity</div>
          <h3>{live ? "Working now" : "Run trace"}</h3>
        </div>
        <span className={`live-badge ${live ? "on" : connection === "reconnecting" || connection === "error" ? "warn" : ""}`}>
          <i />
          {statusText}
        </span>
      </div>

      {live && liveLabel && (
        <div className="live-callout">
          <span className="pulse-dot" />
          <span>{liveLabel}</span>
        </div>
      )}

      <div className="activity-list">
        {items.length === 0 && (
          <div className="activity-empty">
            <ActivityIcon size={22} />
            <p>
              {hasConversation
                ? "No agent run yet. Send a message to see each planning, policy, buyer and supplier step here."
                : "Start a conversation to watch the workflow in real time."}
            </p>
          </div>
        )}
        {items.map((item) => (
          <div key={item.key} className={`activity-item status-${item.status}`}>
            <div className={`activity-avatar actor-${item.agent}`}>{item.agent === "system" ? "•" : agentInitial(item.agent)}</div>
            <div className="activity-copy">
              <div className="activity-meta">
                <span>{agentLabel(item.agent)}</span>
                {item.round ? <em>Round {item.round}</em> : null}
              </div>
              <p>{item.label}</p>
            </div>
            <span className={`activity-state state-${item.status}`} aria-label={item.status}>
              {item.status === "started" ? <i className="spinner" /> : item.status === "waiting" ? <i className="pause" /> : item.status === "error" ? "!" : <CheckIcon size={13} />}
            </span>
          </div>
        ))}
      </div>

      <div className="activity-foot">
        <div className="guardrail-note">
          <ShieldIcon size={16} />
          <div>
            <strong>Guardrails on this run</strong>
            <p>
              The Buyer only sees the mandate and public offers. Supplier limits stay private. Totals and
              mandate checks are computed by rules, not by the models.
            </p>
          </div>
        </div>
        <div className="mode-note">
          <span className={`mode-dot ${config.authMode === "local" ? "local" : "aws"}`} />
          {config.authMode === "local" ? "Local demo · simulated agents" : `AWS · AgentCore + Bedrock${config.region ? ` · ${config.region}` : ""}`}
        </div>
      </div>
    </aside>
  );
}
