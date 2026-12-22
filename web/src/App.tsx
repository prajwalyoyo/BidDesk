import { useEffect, useMemo, useRef, useState } from "react";
import { api, ApiError, loadConfig, streamEvents, uploadPdf } from "./api";
import {
  AuthError,
  completeLoginIfNeeded,
  configureAuth,
  hasSession,
  signOut,
  startLogin,
} from "./auth";
import { ActivityPanel, ChatThread, Composer, Welcome, deriveActivities } from "./components/Chat";
import { DecisionModal, QuoteReviewModal, SimulationModal, type ReviewItem } from "./components/Modals";
import { ActivityIcon, MenuIcon, PaperclipIcon, PlusIcon, TrashIcon } from "./icons";
import { phaseLabel, relativeTime } from "./format";
import type {
  AppConfig,
  BiddeskEvent,
  Conversation,
  ConversationDetail,
  ConversationSummary,
  DecisionKind,
  QuoteDraft,
} from "./types";

const SAMPLE_SLUGS = ["aster", "bay", "cedar"];
const TERMINAL_EVENTS = new Set(["run_completed", "run_awaiting_approval", "run_failed"]);

function maxSeq(events: BiddeskEvent[]): number {
  return events.reduce((max, event) => Math.max(max, event.seq || 0), 0);
}

function mergeEvents(previous: BiddeskEvent[], incoming: BiddeskEvent[]): BiddeskEvent[] {
  const bySeq = new Map<number, BiddeskEvent>();
  previous.forEach((event) => bySeq.set(event.seq, event));
  incoming.forEach((event) => bySeq.set(event.seq, event));
  return Array.from(bySeq.values()).sort((a, b) => a.seq - b.seq);
}

function phaseTone(phase: string, working: boolean): string {
  if (working) return "phase-working";
  if (phase === "awaiting_approval") return "phase-awaiting";
  if (phase === "approved") return "phase-approved";
  if (phase === "rejected") return "phase-rejected";
  if (phase === "negotiating") return "phase-negotiating";
  if (phase === "quotes_ready") return "phase-ready";
  return "phase-neutral";
}

export default function App() {
  const [config, setConfig] = useState<AppConfig | null>(null);
  const [bootState, setBootState] = useState<"loading" | "login" | "ready" | "error">("loading");
  const [bootError, setBootError] = useState<string | null>(null);
  const [conversations, setConversations] = useState<ConversationSummary[]>([]);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [detail, setDetail] = useState<ConversationDetail | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [streamingRunId, setStreamingRunId] = useState<string | null>(null);
  const [connection, setConnection] = useState<"idle" | "connecting" | "live" | "reconnecting" | "error">("idle");
  const [busyLabel, setBusyLabel] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [toast, setToast] = useState<string | null>(null);
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [activityOpen, setActivityOpen] = useState(false);
  const [reviewQueue, setReviewQueue] = useState<ReviewItem[]>([]);
  const [reviewError, setReviewError] = useState<string | null>(null);
  const [savingQuote, setSavingQuote] = useState(false);
  const [simulationTarget, setSimulationTarget] = useState<{ quoteId: string; supplier: string } | null>(null);
  const [decisionKind, setDecisionKind] = useState<DecisionKind | null>(null);
  const [decisionBusy, setDecisionBusy] = useState(false);
  const [decisionError, setDecisionError] = useState<string | null>(null);
  const [sampleLoading, setSampleLoading] = useState(false);

  const fileInputRef = useRef<HTMLInputElement>(null);
  const activeIdRef = useRef<string | null>(null);
  const lastSeqRef = useRef(0);

  useEffect(() => {
    if (!toast) return;
    const timer = window.setTimeout(() => setToast(null), 4200);
    return () => window.clearTimeout(timer);
  }, [toast]);

  const selectConversation = async (id: string) => {
    activeIdRef.current = id;
    setActiveId(id);
    setDetail(null);
    setStreamingRunId(null);
    setConnection("idle");
    setError(null);
    setSidebarOpen(false);
    setReviewQueue([]);
    setDetailLoading(true);
    lastSeqRef.current = 0;
    try {
      const data = await api.getConversation(id);
      if (activeIdRef.current !== id) return;
      setDetail(data);
      lastSeqRef.current = maxSeq(data.events);
      if (data.conversation.activeRunId) {
        setStreamingRunId(data.conversation.activeRunId);
        setConnection("connecting");
      }
    } catch (err: any) {
      if (activeIdRef.current === id) setError(err.message || "Could not load this conversation.");
    } finally {
      if (activeIdRef.current === id) setDetailLoading(false);
    }
  };

  const refreshConversations = async (autoSelect = false) => {
    try {
      const res = await api.listConversations();
      setConversations(res.conversations);
      if (autoSelect && !activeIdRef.current && res.conversations.length > 0) {
        await selectConversation(res.conversations[0].conversationId);
      }
    } catch (err: any) {
      setError(err.message || "Could not load conversations.");
    }
  };

  const refreshCurrent = async (id: string | null = activeIdRef.current) => {
    if (!id) return;
    try {
      const data = await api.getConversation(id);
      if (activeIdRef.current !== id) return;
      setDetail(data);
      lastSeqRef.current = maxSeq(data.events);
    } catch (err: any) {
      if (activeIdRef.current === id) setError(err.message || "Could not refresh this conversation.");
    }
    await refreshConversations(false);
  };

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const cfg = await loadConfig();
        if (cancelled) return;
        configureAuth(cfg);
        setConfig(cfg);
        if (cfg.authMode === "cognito") {
          await completeLoginIfNeeded();
          if (!(await hasSession())) {
            await startLogin();
            return;
          }
        }
        if (cancelled) return;
        setBootState("ready");
        await refreshConversations(true);
      } catch (err: any) {
        if (cancelled) return;
        setBootError(err?.message || "BidDesk could not start.");
        setBootState(err instanceof AuthError ? "login" : "error");
      }
    })();
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Live activity stream for the currently active run.
  useEffect(() => {
    if (!activeId || !streamingRunId) return;
    let cancelled = false;
    const controller = new AbortController();
    const conversationId = activeId;
    const runId = streamingRunId;
    let after = lastSeqRef.current;
    let terminal = false;
    setConnection("connecting");

    (async () => {
      let failures = 0;
      while (!cancelled) {
        try {
          for await (const event of streamEvents(conversationId, after, runId, controller.signal)) {
            if (cancelled) return;
            after = Math.max(after, event.seq);
            lastSeqRef.current = Math.max(lastSeqRef.current, event.seq);
            failures = 0;
            setConnection("live");
            setDetail((previous) => {
              if (!previous || previous.conversation.conversationId !== conversationId) return previous;
              if (previous.events.some((entry) => entry.seq === event.seq)) return previous;
              return { ...previous, events: mergeEvents(previous.events, [event]) };
            });
            if (TERMINAL_EVENTS.has(event.type) && (!event.runId || event.runId === runId)) {
              terminal = true;
              break;
            }
          }
          if (terminal || cancelled) break;
          failures += 1;
          setConnection(failures > 1 ? "reconnecting" : "connecting");
        } catch (err: any) {
          if (cancelled || err?.name === "AbortError") return;
          failures += 1;
          setConnection(failures >= 2 ? "reconnecting" : "connecting");
          if (failures >= 4) {
            setError(err?.message || "Live updates were interrupted. Retrying while the run continues.");
          }
        }
        await new Promise((resolve) => window.setTimeout(resolve, Math.min(1200 * failures, 5000)));
      }
      if (cancelled || !terminal) return;
      try {
        const data = await api.getConversation(conversationId);
        if (!cancelled && activeIdRef.current === conversationId) {
          setDetail(data);
          lastSeqRef.current = maxSeq(data.events);
        }
      } catch {
        // The terminal event was already applied; a manual refresh will recover the snapshot.
      }
      if (!cancelled) {
        setStreamingRunId(null);
        setConnection("idle");
        await refreshConversations(false);
      }
    })();

    return () => {
      cancelled = true;
      controller.abort();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeId, streamingRunId]);

  const derived = useMemo(
    () => deriveActivities(detail?.events || [], streamingRunId),
    [detail?.events, streamingRunId],
  );

  const newChat = () => {
    activeIdRef.current = null;
    setActiveId(null);
    setDetail(null);
    setStreamingRunId(null);
    setConnection("idle");
    setDetailLoading(false);
    setError(null);
    setReviewQueue([]);
    setSidebarOpen(false);
    lastSeqRef.current = 0;
  };

  const sendMessage = async (text: string, targetId: string | null = activeIdRef.current) => {
    if (busyLabel || streamingRunId || reviewQueue.length > 0) return;
    setError(null);
    setBusyLabel(targetId ? "Sending…" : "Starting conversation…");
    let createdId: string | null = null;
    try {
      let cid = targetId;
      if (!cid) {
        const created = await api.createConversation();
        cid = created.conversation.conversationId;
        createdId = cid;
        activeIdRef.current = cid;
        lastSeqRef.current = 0;
        setActiveId(cid);
        setDetail({ conversation: created.conversation, events: [] });
      }
      const key =
        typeof crypto !== "undefined" && "randomUUID" in crypto
          ? crypto.randomUUID()
          : `${Date.now()}-${Math.random().toString(16).slice(2)}`;
      const res = await api.sendMessage(cid, text, key);
      if (activeIdRef.current === cid) {
        setDetail((previous) =>
          previous && previous.conversation.conversationId === cid
            ? { conversation: res.conversation, events: previous.events }
            : { conversation: res.conversation, events: [] },
        );
        setStreamingRunId(res.runId);
        setConnection("connecting");
      }
      await refreshConversations(false);
    } catch (err: any) {
      setError(err?.message || "The message could not be sent.");
      if (createdId) await refreshConversations(false);
    } finally {
      setBusyLabel(null);
    }
  };

  const handleSamples = async () => {
    const cid = activeIdRef.current;
    if (!cid || streamingRunId || busyLabel) return;
    setSampleLoading(true);
    setError(null);
    setBusyLabel("Loading sample quotations…");
    try {
      let lastRunId: string | null = null;
      for (let index = 0; index < SAMPLE_SLUGS.length; index += 1) {
        const slug = SAMPLE_SLUGS[index];
        const response = await fetch(`/samples/${slug}.pdf`, { cache: "no-store" });
        if (!response.ok) throw new Error("Sample quotation files are missing from the web build.");
        const blob = await response.blob();
        const file = new File([blob], `${slug}.pdf`, { type: "application/pdf" });
        setBusyLabel(`Reading sample ${index + 1} of ${SAMPLE_SLUGS.length}…`);
        const ticket = await api.createUpload(cid, file);
        await uploadPdf(ticket, file);
        const extracted = await api.extractUpload(cid, ticket.uploadId);
        const isLast = index === SAMPLE_SLUGS.length - 1;
        const confirmed = await api.confirmUpload(cid, ticket.uploadId, extracted.quoteDraft, isLast);
        if (activeIdRef.current === cid) {
          setDetail((previous) =>
            previous && previous.conversation.conversationId === cid
              ? { ...previous, conversation: confirmed.conversation }
              : previous,
          );
        }
        if (isLast) lastRunId = confirmed.activeRunId || null;
      }
      if (activeIdRef.current === cid) {
        const data = await api.getConversation(cid);
        setDetail(data);
        lastSeqRef.current = maxSeq(data.events);
        if (lastRunId) {
          setStreamingRunId(lastRunId);
          setConnection("connecting");
          setToast("Three sample quotes loaded. Comparing them now.");
        } else {
          setToast("Three sample quotes loaded. Add your requirement and I'll compare them.");
        }
      }
      await refreshConversations(false);
    } catch (err: any) {
      setError(err?.message || "The sample quotations could not be loaded.");
      if (activeIdRef.current === cid) await refreshCurrent(cid);
    } finally {
      setSampleLoading(false);
      setBusyLabel(null);
    }
  };

  const handleFiles = async (fileList: FileList | null) => {
    const cid = activeIdRef.current;
    if (!cid || !fileList || fileList.length === 0) return;
    const files = Array.from(fileList);
    if (files.length > 8) {
      setError("Attach up to 8 PDF quotations at a time.");
      return;
    }
    setError(null);
    const queue: ReviewItem[] = [];
    try {
      for (let index = 0; index < files.length; index += 1) {
        const file = files[index];
        setBusyLabel(`Reading ${file.name} (${index + 1}/${files.length})…`);
        if (!file.name.toLowerCase().endsWith(".pdf")) {
          setError(`${file.name} was skipped. Only PDF quotation files are accepted.`);
          continue;
        }
        if (file.size > 10 * 1024 * 1024) {
          setError(`${file.name} was skipped. PDF files must be 10 MB or smaller.`);
          continue;
        }
        try {
          const ticket = await api.createUpload(cid, file);
          await uploadPdf(ticket, file);
          const extracted = await api.extractUpload(cid, ticket.uploadId);
          queue.push({ uploadId: ticket.uploadId, filename: file.name, draft: extracted.quoteDraft });
        } catch (err: any) {
          setError(`${file.name}: ${err?.message || "could not be read."}`);
        }
      }
      if (activeIdRef.current === cid) {
        setReviewError(null);
        setReviewQueue(queue);
      }
    } finally {
      setBusyLabel(null);
    }
  };

  const updateReviewDraft = (draft: QuoteDraft) => {
    setReviewQueue((previous) => {
      if (previous.length === 0) return previous;
      return [{ ...previous[0], draft }, ...previous.slice(1)];
    });
  };

  const confirmReview = async () => {
    const cid = activeIdRef.current;
    const current = reviewQueue[0];
    if (!cid || !current) return;
    setSavingQuote(true);
    setReviewError(null);
    try {
      const isLast = reviewQueue.length === 1;
      const res = await api.confirmUpload(cid, current.uploadId, current.draft as unknown as Record<string, unknown>, isLast);
      const remaining = reviewQueue.slice(1);
      setReviewQueue(remaining);
      if (activeIdRef.current === cid) {
        setDetail((previous) =>
          previous && previous.conversation.conversationId === cid
            ? { ...previous, conversation: res.conversation }
            : previous,
        );
      }
      if (remaining.length === 0) {
        const data = await api.getConversation(cid);
        if (activeIdRef.current === cid) {
          setDetail(data);
          lastSeqRef.current = maxSeq(data.events);
          if (res.activeRunId) {
            setStreamingRunId(res.activeRunId);
            setConnection("connecting");
          } else {
            setToast("Quotation added. Add your requirement or ask me to compare the quotes.");
          }
        }
        await refreshConversations(false);
      }
    } catch (err: any) {
      setReviewError(err?.message || "The quotation could not be saved.");
    } finally {
      setSavingQuote(false);
    }
  };

  const skipReview = () => {
    const remaining = reviewQueue.slice(1);
    setReviewQueue(remaining);
    setReviewError(null);
  };

  const handleDecision = async (kind: DecisionKind, payload: Record<string, unknown>) => {
    const pending = detail?.conversation.pendingApproval;
    const cid = activeIdRef.current;
    if (!pending || !cid) return;
    setDecisionBusy(true);
    setDecisionError(null);
    try {
      const res = await api.decide(pending.runId, { decision: kind, ...payload });
      setDecisionKind(null);
      if (res.activeRunId) {
        if (activeIdRef.current === cid) {
          setDetail((previous) =>
            previous && previous.conversation.conversationId === cid
              ? { ...previous, conversation: res.conversation }
              : previous,
          );
          setStreamingRunId(res.activeRunId);
          setConnection("connecting");
        }
      } else {
        await refreshCurrent(cid);
        setToast(
          kind === "approve"
            ? "Approval recorded. The final report is ready."
            : "Rejection recorded. The final report is ready.",
        );
      }
      await refreshConversations(false);
    } catch (err: any) {
      setDecisionError(err?.message || "The decision could not be recorded.");
      if (err instanceof ApiError && [409, 503].includes(err.status)) {
        await refreshCurrent(cid);
        if (activeIdRef.current === cid) {
          try {
            const data = await api.getConversation(cid);
            if (!data.conversation.pendingApproval) setDecisionKind(null);
          } catch {
            // Keep the modal open with the error if the state cannot be refreshed.
          }
        }
      }
    } finally {
      setDecisionBusy(false);
    }
  };

  const handleDownload = async (runId: string, kind: "draft" | "final") => {
    setError(null);
    try {
      const res = await api.report(runId, kind);
      const link = document.createElement("a");
      link.href = res.url;
      link.download = res.filename;
      link.rel = "noopener";
      link.target = "_blank";
      document.body.appendChild(link);
      link.click();
      link.remove();
    } catch (err: any) {
      setError(err?.message || "The report is not available yet.");
    }
  };

  const deleteConversation = async (id: string, title: string) => {
    if (!window.confirm(`Delete "${title}"? Its chat history is removed from your list.`)) return;
    setError(null);
    try {
      await api.deleteConversation(id);
      if (activeIdRef.current === id) newChat();
      await refreshConversations(false);
      setToast("Conversation deleted.");
    } catch (err: any) {
      setError(err?.message || "The conversation could not be deleted.");
    }
  };

  const openFilePicker = () => {
    if (!activeIdRef.current || streamingRunId || busyLabel) return;
    fileInputRef.current?.click();
  };

  // ------------------------------------------------------------------
  // Boot screens
  // ------------------------------------------------------------------

  if (bootState === "loading") {
    return (
      <div className="boot-screen">
        <div className="brand-mark brand-mark-lg">Bd</div>
        <p>Opening your procurement desk…</p>
      </div>
    );
  }
  if (bootState === "login") {
    return (
      <div className="boot-screen">
        <div className="brand-mark brand-mark-lg">Bd</div>
        <h1>Sign in to BidDesk</h1>
        <p>{bootError || "Use your demo account to continue."}</p>
        <button
          className="btn btn-primary btn-lg"
          onClick={() => {
            setBootError(null);
            startLogin().catch((err) => setBootError(err?.message || "Sign-in could not start."));
          }}
        >
          Sign in with Cognito
        </button>
      </div>
    );
  }
  if (bootState === "error" || !config) {
    return (
      <div className="boot-screen">
        <div className="brand-mark brand-mark-lg">Bd</div>
        <h1>BidDesk could not start</h1>
        <p>{bootError || "Unknown startup error."}</p>
        <button className="btn btn-primary" onClick={() => window.location.reload()}>
          Reload
        </button>
      </div>
    );
  }

  // ------------------------------------------------------------------
  // Main workspace
  // ------------------------------------------------------------------

  const conversation = detail?.conversation || null;
  const isStreaming = Boolean(streamingRunId);
  const pending = conversation?.pendingApproval;
  const modalOpen = reviewQueue.length > 0 || simulationTarget !== null || decisionKind !== null;
  const composerDisabled = Boolean(isStreaming || busyLabel || modalOpen || pending);
  const canAttach = Boolean(
    activeId && conversation && !isStreaming && !busyLabel && !pending && !sampleLoading && !modalOpen && !detailLoading,
  );
  const composerPlaceholder = pending
    ? "Respond to the approval request above…"
    : isStreaming
      ? derived.liveLabel || "Agents are working…"
      : busyLabel
        ? busyLabel
        : "Ask about the quotes, set a target, or request a comparison…";
  const phase = conversation?.phase || "collecting";
  const working = isStreaming || Boolean(busyLabel && activeId);

  return (
    <div className="app-shell">
      <input
        ref={fileInputRef}
        type="file"
        accept=".pdf,application/pdf"
        multiple
        hidden
        onChange={(event) => {
          const files = event.target.files;
          handleFiles(files);
          event.target.value = "";
        }}
      />

      <div
        className={`sidebar-scrim ${sidebarOpen ? "show" : ""}`}
        onClick={() => setSidebarOpen(false)}
        aria-hidden="true"
      />
      <aside className={`sidebar ${sidebarOpen ? "open" : ""}`} aria-label="Conversations">
        <div className="sidebar-brand">
          <div className="brand-mark">Bd</div>
          <div>
            <strong>BidDesk</strong>
            <span>Procurement desk</span>
          </div>
        </div>
        <button className="new-chat-button" onClick={newChat}>
          <PlusIcon size={17} /> New procurement
        </button>
        <div className="sidebar-section-label">Recent conversations</div>
        <div className="conversation-list">
          {conversations.length === 0 && (
            <div className="sidebar-empty">No conversations yet. Describe what you need to buy to begin.</div>
          )}
          {conversations.map((item) => {
            const selected = item.conversationId === activeId;
            const active = Boolean(item.activeRunId);
            const awaiting = item.pendingApproval || item.phase === "awaiting_approval";
            return (
              <div key={item.conversationId} className={`conv-item ${selected ? "selected" : ""}`}>
                <button className="conv-main" onClick={() => selectConversation(item.conversationId)}>
                  <span className="conv-title">{item.title}</span>
                  <span className="conv-meta">
                    {active && <i className="mini-spinner" />}
                    {phaseLabel(active ? "negotiating" : item.phase)}
                    <span className="dot-sep">·</span>
                    {relativeTime(item.updatedAt)}
                  </span>
                </button>
                {awaiting && !active && <span className="conv-awaiting" title="Awaiting your approval" />}
                <button
                  className="conv-delete"
                  aria-label={`Delete ${item.title}`}
                  title="Delete conversation"
                  onClick={() => deleteConversation(item.conversationId, item.title)}
                >
                  <TrashIcon size={14} />
                </button>
              </div>
            );
          })}
        </div>
        <div className="sidebar-foot">
          <div className="user-row">
            <div className="user-avatar">{config.authMode === "local" ? "L" : "U"}</div>
            <div>
              <strong>{config.authMode === "local" ? "Local demo buyer" : "Demo buyer"}</strong>
              <span>{config.authMode === "local" ? "Simulated agents · no AWS" : "Cognito session"}</span>
            </div>
          </div>
          {config.authMode === "cognito" && (
            <button className="signout-button" onClick={signOut}>
              Sign out
            </button>
          )}
        </div>
      </aside>

      <main className="main">
        <header className="topbar">
          <div className="topbar-left">
            <button className="icon-button mobile-only" onClick={() => setSidebarOpen(true)} aria-label="Open conversations">
              <MenuIcon />
            </button>
            <div className="topbar-title">
              <span className="eyebrow">{activeId ? "Conversation" : "New procurement"}</span>
              <h1>{conversation?.title || (activeId ? "Loading conversation…" : "Start a procurement")}</h1>
            </div>
          </div>
          <div className="topbar-right">
            {activeId && conversation && (
              <span className={`phase-pill ${phaseTone(phase, working)}`}>
                <i />
                {working ? "Working" : phaseLabel(phase)}
              </span>
            )}
            {activeId && (
              <button className="btn btn-ghost btn-sm topbar-attach" onClick={openFilePicker} disabled={!canAttach}>
                <PaperclipIcon size={15} /> Add PDFs
              </button>
            )}
            <button
              className="icon-button activity-toggle"
              onClick={() => setActivityOpen((open) => !open)}
              aria-label="Toggle agent activity"
              title="Agent activity"
            >
              <ActivityIcon />
            </button>
          </div>
        </header>

        {error && (
          <div className="error-banner" role="alert">
            <span>{error}</span>
            <button onClick={() => setError(null)} aria-label="Dismiss error">
              Dismiss
            </button>
          </div>
        )}

        {!activeId && (
          <Welcome
            busy={Boolean(busyLabel)}
            onPrompt={(text) => {
              void sendMessage(text, null);
            }}
          />
        )}

        {activeId && detailLoading && !detail && (
          <div className="detail-loading">
            <i className="spinner dark" />
            <span>Loading conversation…</span>
          </div>
        )}

        {activeId && detail && (
          <div className="conversation-view">
            <BriefBarInline conversation={conversation as Conversation} />
            <ChatThread
              detail={detail}
              streaming={isStreaming}
              liveLabel={derived.liveLabel}
              canAttach={canAttach}
              sampleLoading={sampleLoading}
              simulationDisabled={Boolean(isStreaming || busyLabel || pending || detailLoading)}
              onAttach={openFilePicker}
              onLoadSamples={handleSamples}
              onOpenSimulation={(quoteId, supplier) => setSimulationTarget({ quoteId, supplier })}
              onDecision={(kind) => {
                setDecisionError(null);
                setDecisionKind(kind);
              }}
              onDownload={handleDownload}
            />
            <Composer
              disabled={composerDisabled}
              placeholder={composerPlaceholder}
              busyLabel={busyLabel}
              onSend={(text) => {
                void sendMessage(text, activeIdRef.current);
              }}
              onAttach={openFilePicker}
              canAttach={canAttach}
            />
          </div>
        )}
      </main>

      <div
        className={`activity-scrim ${activityOpen ? "show" : ""}`}
        onClick={() => setActivityOpen(false)}
        aria-hidden="true"
      />
      <div className={`activity-shell ${activityOpen ? "open" : ""}`}>
        <ActivityPanel
          items={derived.items}
          live={Boolean(streamingRunId && derived.runId === streamingRunId)}
          liveLabel={derived.liveLabel}
          connection={connection}
          config={config}
          hasConversation={Boolean(activeId)}
        />
      </div>

      {reviewQueue.length > 0 && (
        <QuoteReviewModal
          item={reviewQueue[0]}
          onChange={updateReviewDraft}
          onConfirm={confirmReview}
          onSkip={skipReview}
          saving={savingQuote}
          error={reviewError}
        />
      )}

      {simulationTarget && (
        <SimulationModal
          conversationId={activeIdRef.current || ""}
          quoteId={simulationTarget.quoteId}
          supplier={simulationTarget.supplier}
          onClose={() => setSimulationTarget(null)}
          onSaved={() => {
            setSimulationTarget(null);
            setToast("Simulation profile saved. It stays hidden from the Buyer and Assistant agents.");
          }}
        />
      )}

      {pending && decisionKind && (
        <DecisionModal
          pending={pending}
          kind={decisionKind}
          busy={decisionBusy}
          error={decisionError}
          onClose={() => {
            setDecisionKind(null);
            setDecisionError(null);
          }}
          onSubmit={handleDecision}
        />
      )}

      {toast && (
        <div className="toast" role="status">
          {toast}
        </div>
      )}
    </div>
  );
}

function BriefBarInline({ conversation }: { conversation: Conversation }) {
  const req = conversation.requirements;
  const chips: { label: string; value: string; tone?: string }[] = [];
  if (req.category) chips.push({ label: "Item", value: req.category });
  if (req.quantity) chips.push({ label: "Quantity", value: `${req.quantity} units` });
  if (req.budget) chips.push({ label: "Budget", value: formatINRShort(req.budget) });
  if (req.target) chips.push({ label: "Target", value: formatINRShort(req.target), tone: "target" });
  if (req.maxDays) chips.push({ label: "Deadline", value: `${req.maxDays} days` });
  chips.push({ label: "Quotes", value: `${conversation.quotes.length} confirmed` });
  return (
    <div className="brief-bar">
      <span className="brief-label">Buyer brief</span>
      <div className="brief-chips">
        {chips.map((chip) => (
          <span key={chip.label} className={`brief-chip ${chip.tone || ""}`}>
            <small>{chip.label}</small>
            {chip.value}
          </span>
        ))}
      </div>
    </div>
  );
}

function formatINRShort(value: number): string {
  return new Intl.NumberFormat("en-IN", {
    style: "currency",
    currency: "INR",
    maximumFractionDigits: 0,
  }).format(value);
}
