import { getAuthHeader, refreshAuthHeaderIfPossible } from "./auth";
import type {
  AppConfig,
  BiddeskEvent,
  Conversation,
  ConversationDetail,
  ConversationSummary,
  DecisionResult,
  ExtractedUpload,
  Quote,
  SimulationProfile,
  UploadTicket,
} from "./types";

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

export async function loadConfig(): Promise<AppConfig> {
  try {
    const response = await fetch("/config.json", { cache: "no-store" });
    if (response.ok) {
      return (await response.json()) as AppConfig;
    }
  } catch {
    // Fall through to the local backend config endpoint.
  }
  const fallback = await fetch("/api/config", { cache: "no-store" });
  if (!fallback.ok) throw new Error("Could not load app configuration.");
  return (await fallback.json()) as AppConfig;
}

async function request<T>(path: string, init: RequestInit = {}, retry = true): Promise<T> {
  const headers = new Headers(init.headers || {});
  if (init.body && !(init.body instanceof FormData) && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  const auth = await getAuthHeader("api");
  Object.entries(auth).forEach(([key, value]) => headers.set(key, value));
  let response: Response;
  try {
    response = await fetch(path, { ...init, headers });
  } catch {
    throw new ApiError(0, "Cannot reach the BidDesk server. Check that the local server or deployment is running.");
  }
  if (response.status === 401 && retry) {
    const refreshed = await refreshAuthHeaderIfPossible("api");
    if (refreshed) return request<T>(path, init, false);
    throw new ApiError(401, "Your session has expired. Please sign in again.");
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new ApiError(response.status, (data as any).error || `Request failed (${response.status})`);
  }
  return data as T;
}

export const api = {
  listConversations: () => request<{ conversations: ConversationSummary[] }>("/api/conversations"),
  createConversation: (title?: string) =>
    request<{ conversation: Conversation }>("/api/conversations", {
      method: "POST",
      body: JSON.stringify(title ? { title } : {}),
    }),
  getConversation: (conversationId: string, after = 0) =>
    request<ConversationDetail>(`/api/conversations/${encodeURIComponent(conversationId)}?after=${after}`),
  deleteConversation: (conversationId: string) =>
    request<{ deleted: boolean }>(`/api/conversations/${encodeURIComponent(conversationId)}`, { method: "DELETE" }),
  sendMessage: (conversationId: string, text: string, idempotencyKey: string) =>
    request<{ runId: string; activeRunId: string; conversation: Conversation }>(
      `/api/conversations/${encodeURIComponent(conversationId)}/messages`,
      { method: "POST", body: JSON.stringify({ text, idempotencyKey }) },
    ),
  createUpload: (conversationId: string, file: File) =>
    request<UploadTicket>(`/api/conversations/${encodeURIComponent(conversationId)}/uploads`, {
      method: "POST",
      body: JSON.stringify({ filename: file.name, contentType: "application/pdf" }),
    }),
  extractUpload: (conversationId: string, uploadId: string) =>
    request<ExtractedUpload>(
      `/api/conversations/${encodeURIComponent(conversationId)}/uploads/${encodeURIComponent(uploadId)}/extract`,
      { method: "POST", body: "{}" },
    ),
  confirmUpload: (conversationId: string, uploadId: string, quote: Omit<Quote, "quoteId"> | Record<string, unknown>, autoAnalyze: boolean) =>
    request<{ quote: Quote; conversation: Conversation; activeRunId?: string }>(
      `/api/conversations/${encodeURIComponent(conversationId)}/uploads/${encodeURIComponent(uploadId)}/confirm`,
      { method: "POST", body: JSON.stringify({ quote, autoAnalyze }) },
    ),
  getSimulation: (conversationId: string, quoteId: string) =>
    request<SimulationProfile>(
      `/api/conversations/${encodeURIComponent(conversationId)}/quotes/${encodeURIComponent(quoteId)}/simulation`,
    ),
  saveSimulation: (conversationId: string, quoteId: string, profile: Record<string, unknown>) =>
    request<SimulationProfile>(
      `/api/conversations/${encodeURIComponent(conversationId)}/quotes/${encodeURIComponent(quoteId)}/simulation`,
      { method: "PUT", body: JSON.stringify({ profile }) },
    ),
  decide: (runId: string, body: Record<string, unknown>) =>
    request<DecisionResult>(`/api/runs/${encodeURIComponent(runId)}/decision`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  report: (runId: string, kind: "draft" | "final") =>
    request<{ url: string; filename: string }>(`/api/runs/${encodeURIComponent(runId)}/report?kind=${kind}`),
};

export async function uploadPdf(ticket: UploadTicket, file: File): Promise<void> {
  let response: Response;
  try {
    response = await fetch(ticket.uploadUrl, {
      method: ticket.method || "PUT",
      headers: ticket.headers,
      body: file,
    });
  } catch {
    throw new ApiError(0, "The PDF upload could not reach storage. Check your connection and try again.");
  }
  if (!response.ok) {
    throw new ApiError(response.status, "The PDF upload failed. Please try again.");
  }
}

function parseSseBlock(raw: string): BiddeskEvent | null {
  const dataLines = raw
    .split(/\r?\n/)
    .filter((line) => line.startsWith("data:"))
    .map((line) => line.slice(5).trimStart());
  if (!dataLines.length) return null;
  try {
    const parsed = JSON.parse(dataLines.join("\n"));
    return parsed && typeof parsed.seq === "number" && typeof parsed.type === "string" ? (parsed as BiddeskEvent) : null;
  } catch {
    return null;
  }
}

export async function* streamEvents(
  conversationId: string,
  after: number,
  runId: string | null,
  signal: AbortSignal,
): AsyncGenerator<BiddeskEvent, void, unknown> {
  const params = new URLSearchParams({ conversationId, after: String(after) });
  if (runId) params.set("runId", runId);
  const open = async (forceRefresh = false) => {
    const auth = await getAuthHeader("stream", forceRefresh);
    return fetch(`/stream?${params.toString()}`, {
      headers: { Accept: "text/event-stream", ...auth },
      signal,
      cache: "no-store",
    });
  };
  let response = await open();
  if (response.status === 401) {
    const refreshed = await refreshAuthHeaderIfPossible("stream");
    if (refreshed) response = await open(true);
  }
  if (!response.ok || !response.body) {
    const data = await response.json().catch(() => ({}));
    throw new ApiError(response.status, (data as any).error || "The live activity stream could not be opened.");
  }
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let separator = buffer.indexOf("\n\n");
      while (separator >= 0) {
        const block = buffer.slice(0, separator);
        buffer = buffer.slice(separator + 2);
        const event = parseSseBlock(block);
        if (event) yield event;
        separator = buffer.indexOf("\n\n");
      }
    }
  } finally {
    try {
      reader.releaseLock();
    } catch {
      // Reader already released by cancellation.
    }
  }
}
