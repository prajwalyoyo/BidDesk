export type AuthMode = "local" | "cognito";

export interface AppConfig {
  authMode: AuthMode;
  streamUrl: string;
  region?: string;
  userPoolId?: string;
  clientId?: string;
  hostedDomain?: string;
}

export interface Requirements {
  category: string | null;
  quantity: number | null;
  budget: number | null;
  target: number | null;
  maxDays: number | null;
}

export interface Offer {
  unit: number;
  quantity: number;
  freight: number;
  days: number;
  paymentTerms: string;
  taxPercent?: number;
  taxIncluded?: boolean;
  warrantyMonths?: number;
}

export interface Quote {
  quoteId: string;
  supplier: string;
  item: string;
  quantity: number;
  unit: number;
  freight: number;
  taxPercent: number;
  taxIncluded: boolean;
  days: number;
  paymentTerms: string;
  validityDays: number;
  warrantyMonths: number;
  sourceUploadId?: string;
}

export interface QuoteDraft {
  supplier: string;
  item: string;
  quantity: number;
  unit: number;
  freight: number;
  taxPercent: number;
  taxIncluded: boolean;
  days: number;
  paymentTerms: string;
  validityDays: number;
  warrantyMonths: number;
}

export interface RankingRow extends Quote {
  total: number;
  eligible: boolean;
  reasons: string[];
}

export interface PolicySource {
  id: string;
  title: string;
  text: string;
  score?: number;
}

export interface Analysis {
  requirements: Requirements;
  ranking: RankingRow[];
  sources: PolicySource[];
}

export interface Mandate {
  supplier: string;
  quoteId: string;
  targetTotal: number;
  ceilingTotal: number;
  quantityMin: number;
  quantityMax: number;
  maxDays: number;
  allowedPaymentTerms: string[];
  maxRounds: number;
}

export interface NegotiationOutcome {
  status: "accepted" | "no_deal";
  acceptedBy?: "buyer" | "supplier";
  finalOffer?: Offer;
  finalTotal?: number;
  round?: number;
  reason?: string;
  lastSupplierOffer?: Offer;
  lastSupplierTotal?: number;
}

export interface PendingApproval {
  runId: string;
  negotiationId: string;
  supplier: string;
  status: "accepted" | "no_deal";
  accepted: boolean;
  outcome: NegotiationOutcome;
  mandate: Mandate;
  initialTotal: number;
  finalOffer?: Offer;
  finalTotal?: number;
  saving?: number;
  roundCount: number;
  summary: string;
  draftReportAvailable: boolean;
}

export type Phase =
  | "collecting"
  | "quotes_ready"
  | "negotiating"
  | "awaiting_approval"
  | "approved"
  | "rejected"
  | "closed";

export interface Conversation {
  conversationId: string;
  title: string;
  phase: Phase;
  requirements: Requirements;
  quotes: Quote[];
  activeRunId?: string;
  lastRunId?: string;
  pendingApproval?: PendingApproval;
  messageCount?: number;
  createdAt: string;
  updatedAt: string;
  version: number;
}

export interface ConversationSummary {
  conversationId: string;
  title: string;
  phase: Phase;
  updatedAt: string;
  createdAt: string;
  activeRunId?: string;
  pendingApproval: boolean;
  quoteCount: number;
}

export interface BiddeskEvent {
  seq: number;
  type: string;
  payload: Record<string, any>;
  runId?: string;
  createdAt: string;
}

export interface ConversationDetail {
  conversation: Conversation;
  events: BiddeskEvent[];
}

export interface SimulationProfile {
  quoteId: string;
  supplier: string;
  profile: {
    supplier: string;
    baseQty: number;
    quotedUnit: number;
    quotedFreight: number;
    quotedDays: number;
    quotedPaymentTerms: string;
    quotedTotalAtBase: number;
    quotedAvailability: number;
    maxDiscountPct: number;
    maxQty: number;
    maxRounds: number;
    freightFloor: number;
    maxDays: number;
    allowedPaymentTerms: string[];
    floorTotalAtBase: number;
    floorUnitBase: number;
    [key: string]: unknown;
  };
}

export interface UploadTicket {
  uploadId: string;
  uploadUrl: string;
  method: string;
  headers: Record<string, string>;
  expiresIn: number;
}

export interface ExtractedUpload {
  uploadId: string;
  pages: number;
  quoteDraft: QuoteDraft;
}

export type DecisionKind = "approve" | "reject" | "revise";

export interface DecisionResult {
  decision: DecisionKind;
  runId: string;
  activeRunId?: string;
  report?: { kind: string; runId: string };
  conversation: Conversation;
}
