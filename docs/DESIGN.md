# How BidDesk works

## 1. Building blocks

| Concern | Implementation | Why |
|---|---|---|
| Conversation UI | React SPA in `web/`, S3 + CloudFront | No server-rendered UI, no Docker, one origin for static files, `/api/*` and `/stream*` |
| Sign-in | Cognito User Pool with Hosted UI, auth code + PKCE, public client | No secrets in the browser; admin-created demo users only |
| API | API Gateway REST + Cognito authorizer → API Lambda (`backend.api`) | Authenticated CRUD, upload tickets, extraction, decisions, report URLs |
| Orchestration | Step Functions `BidDeskTurnFlow` | Durable retries and a visible round loop; no long-running agent call holds an HTTP request |
| Agents | Three AgentCore Runtime resources from one CodeZip package | Independent role prompts and execution roles; no Docker/ECR |
| Math and rules | `biddesk_core/domain.py` | One deterministic authority for totals, eligibility, mandates and supplier policy |
| Persistence | DynamoDB tables `Data` and `SupplierPrivate`, S3 files bucket | Single table for logs/state; separate table for hidden supplier profiles |
| Memory | AgentCore Memory (semantic + episodic, 30-day expiry) | Long-term buyer preferences and summaries; never the source of truth for turns |
| PDF ingestion | `pypdf` in Lambda, selectable-text PDFs only | No OCR or containerised parser needed; explicit limits |
| Reports | `fpdf2` from stored structured records | PDFs contain authoritative totals and approval records, not generated prose alone |
| Agent extras | Bedrock Guardrail, Titan Text Embeddings V2, MCP stdio market tool | Retains the training objectives (RAG, guardrails, memory, MCP) without Docker |

## 2. One turn

```text
POST /api/conversations/{id}/messages
  -> append user_message + run_started, create run (QUEUED), start execution "run-<runId>"
Step Functions:
  Plan           (worker.plan)          assistant plan -> save requirements -> reply | analyze | negotiate
  PrepareRound   (worker.prepare_round) create round, emit round_started / buyer activity
  InvokeBuyer    (worker.invoke_buyer)  call Buyer runtime, validate with domain rules (one re-ask)
  CheckBuyer     (worker.check_buyer)   record buyer offer, or finish accepted/no-deal
  InvokeSupplier (worker.invoke_supplier) call Supplier runtime with its private profile only
  CheckSupplier  (worker.check_supplier) record counter / accept / reject; loop or summarize
  Summarize      (worker.summarize)     summary message, draft PDF, pendingApproval, AWAITING_APPROVAL
```

Non-negotiation turns finish inside `Plan` and go to the `ConversationFinished` terminal state. Negotiation turns finish at `RunFinished`. Any task failure goes to a `FailRun` Lambda via a catch path, which clears `activeRunId`, marks the negotiation failed if it was running, appends an explanatory assistant message and a `run_failed` terminal event. Step Functions retries transient task failures twice with exponential backoff before catching them.

Every task except `Plan` takes the same input (`{runId}` or the previous task's result); state lives in DynamoDB, not in the Step Functions payload. This keeps payloads under DynamoDB item limits and lets the local runner and Step Functions call the exact same `TurnEngine` methods (`backend/turns.py`).

## 3. Conversation and requirement handling

A conversation stores `requirements`, confirmed `quotes`, `phase`, `activeRunId`, optional `pendingApproval` and a version counter. Requirements are:

- `category`, `quantity`, `budget` (hard delivered-total ceiling), optional `target` (desired outcome) and optional `maxDays`.
- Saved only from an assistant plan's `requirements` patch after validation with `merge_requirements`.
- The Assistant sees the recent chat text, the current requirements and public quote summaries. It does not compute totals or decide eligibility.

Plan actions and what the worker does with them:

| Action | Worker behaviour |
|---|---|
| `reply` | Save nothing (unless a requirement patch is valid), send the assistant's message, finish the run. |
| `save_requirements` | Apply a valid patch, send the message (or a deterministic prompt for missing fields), finish. |
| `analyze` | Apply a valid patch, compute `compare_quotes`, retrieve up to two policy passages, call the Assistant runtime again for a narrative, attach the authoritative ranking to the `assistant_message` event's metadata, finish. |
| `negotiate` | Apply a valid patch, resolve one eligible confirmed quote, build the private supplier profile (if needed) and the buyer mandate, persist a negotiation, send a mandate summary, then hand off to `PrepareRound`. |

If the model omits information, deterministic fallbacks ask for the missing fields. If it chooses `negotiate` for a supplier that is not a confirmed eligible quote, the worker replies with an explanation and does not start a negotiation.

## 4. Deterministic rules

All money is whole INR (`int`), with Indian digit grouping. A quote has unit price, fixed freight, tax percentage, `taxIncluded` flag, available quantity, lead time, payment terms, validity and warranty. Delivered total is `unit × requestedQuantity + freight`, plus tax when prices are tax-exclusive. No floating point is used for money.

Eligibility requires:

1. available quantity ≥ requested quantity,
2. lead time ≤ `maxDays` when a deadline was stated,
3. delivered total ≤ `budget`.

Ranking puts eligible quotes first by delivered total, then lead time, then supplier name. Ineligible quotes remain visible with reasons: `insufficient quantity`, `late`, `over budget`.

### Mandate

Created by `make_mandate` only for an eligible quote:

- `supplier`, `quoteId`
- `targetTotal` ≤ `ceilingTotal` (the buyer's budget)
- `quantityMin` = requested quantity; `quantityMax` = requested quantity +10%, capped by the quote's available quantity (or an explicit cap from the buyer's instruction)
- `maxDays` = min(requirement deadline, quoted lead time)
- `allowedPaymentTerms` from the private profile
- `maxRounds` from the private profile (default 4, hard cap 6)

`mandate_errors` rejects any offer above the ceiling, outside the quantity range, slower than the allowed lead time, with payment terms outside the list, above quoted unit/freight, or for a different quote.

### Private supplier simulation policy

Stored in `SupplierPrivate` under `SUP#<quoteId>/PROFILE`. The Buyer and Assistant runtime roles have **no IAM permission** on that table. Defaults:

- `maxDiscountPct = 4` off unit price at the base quantity
- `quotedFreight` as the freight floor
- `maxQty = quoted availability`
- `maxRounds = 4`
- `maxDays = quoted lead time`
- payment terms = quoted term plus Net 30 and Net 45
- volume concession: for every full 5% increase above base quantity, the floor unit falls by an extra 7% of the base floor unit, capped at 14%

The policy can be inspected and edited by the signed-in operator before negotiation starts (`GET/PUT .../quotes/{quoteId}/simulation`). It is frozen once the negotiation record is created. The buyer/operator UI can see it; the Buyer agent never receives it.

`check_supplier_response` enforces the policy on both acceptance and counteroffers: an acceptance is valid only when the buyer's current offer satisfies the policy; a counter must stay at or above `supplier_floor_total(profile, quantity)` and at or below the original quote's delivered total at that quantity. A supplier response that is "accept" when the buyer offer is below the floor is rejected by the validator, even if the model said accept. The runtime also gives the supplier model a computed `_policyCheck` helper but never trusts it without the worker-side check.

### Volume and sample numbers

For Bay at ₹41,000/unit plus ₹1,20,000 freight, 100 units = ₹42,20,000. The base floor unit is ₹39,360 and the floor at 100 units is ₹40,56,000. At 105 units the floor is ₹39,63,525; at 110 units it is ₹38,43,500 (two volume steps). This makes the sample negotiation's 110-unit, ₹39,99,920 deal rational and inside policy.

## 5. Agents

The AgentCore Runtime package is built from `agents/main.py`, `agents/biddesk_agents/` and `biddesk_core/`. `main.py` wraps `handle_payload` in `BedrockAgentCoreApp`. The deployed path uses Strands `Agent` + `BedrockModel` with the versioned guardrail; JSON-only prompts are in `agents/biddesk_agents/runtime.py`.

- **Assistant** (`plan`, `compose_analysis`, `summarize_negotiation`, `extract_quote`): converts a turn to an action, writes comparison prose from the computed ranking, summarizes negotiation outcomes, and extracts quote fields from redacted PDF text. It also recalls relevant facts/episodes and writes one memory event pair when a final user-visible message is produced. For comparisons it calls the read-only MCP `benchmark` tool over stdio for a synthetic market reference.
- **Buyer** (`buyer_turn`): receives requirements, mandate, public quote snapshot, public round history and the last supplier offer. It returns `offer`, `accept` or `walk_away`. It never sees the private supplier profile. It may raise quantity up to `quantityMax` to trade for price. Re-asked once with validation errors before failing.
- **Supplier** (`supplier_turn`): receives its private policy, the public quote snapshot, public history, the current buyer offer and a computed `_policyCheck`. It returns `accept`, `counter` or `reject`. The prompt forbids revealing the floor; the validator enforces it. Re-asked once on violation.

Public history is built by `domain.public_history` and contains only offers, totals, actions and messages — never private fields. Events and the pending approval payload are built from public data only. Tests assert that no Buyer/Assistant payload contains private keys and that no public state contains the profile.

`extract_json` tolerates markdown fences and surrounding prose. Model calls are bounded by `max_tokens` and the Lambda/Step Functions timeouts. A failed model call finishes the run safely rather than hanging the conversation.

## 6. Approval, revisions and reports

`Summarize` writes a draft PDF to `reports/<negotiationId>/<runId>-draft.pdf`, sets `pendingApproval` on the conversation and the run to `awaiting_approval`, and closes the SSE run with `run_awaiting_approval`. For a no-deal outcome the pending card has `accepted: false`; approval is disabled in the UI and rejected by `decide_run` with 409, while Reject and Request changes remain available.

`POST /api/runs/{runId}/decision` accepts:

- `approve` — only when the outcome is `accepted`; conditions on the run still being `awaiting_approval`; writes a final PDF and a persistent approval record; appends `approval_recorded` and an assistant message with report metadata.
- `reject` — closes the attempt as rejected and writes a final report.
- `revise` — validates a new target and quantity cap inside the original ceiling/availability, records a decision, supersedes the negotiation, creates a new negotiation/run with a revised mandate and launches it. Requires a new explicit approval when it finishes.

The run-status condition makes decisions idempotent under concurrent clicks; a second decision returns 409. No purchase order or payment is ever created.

PDFs are rendered by `backend/reports.py` with core Helvetica fonts, using `INR 42,20,000` formatting because the built-in PDF fonts have no rupee glyph. Draft reports show the comparison, mandate, round transcript and outcome; final reports add the decision, decider subject, timestamp and comment. The PDF includes a simulation/non-binding notice.

## 7. PDF uploads and extraction

1. `POST .../uploads` validates the filename and MIME type, creates an upload record under the owner's partition and returns a 5-minute pre-signed S3 PUT URL targeting `uploads/<conversationId>/<uploadId>.pdf`.
2. The browser uploads the file directly to S3 (or the local stand-in endpoint in local mode).
3. `POST .../uploads/{uploadId}/extract` downloads the file, checks PDF magic bytes, size (≤10 MB), encryption (rejected), page count (≤10) and selectable text (≥20 non-whitespace characters). Scanned/empty PDFs return an explicit "no selectable text" message.
4. The extracted text is redacted for email/phone patterns, stored under `texts/<conversationId>/<uploadId>.txt`, and only the redacted text is sent to the extraction agent.
5. The draft is returned to the browser for review; fields remain editable. `confirm` re-validates on the server, rejects duplicate supplier names in the same conversation, stores the confirmed quote and optionally starts an analysis run (`autoAnalyze`, true for the last file in a multi-file review or a single upload).
6. The raw PDF and text expire after 30 days by S3 lifecycle. The local demo enforces the same rules through `backend/pdfs.py`.

The S3 bucket is private with SSL enforced; uploads bucket CORS allows `PUT` with `Content-Type` from any origin because the pre-signed URL is already scoped to one key and a short expiry. For a production system, restrict CORS to the CloudFront origin and add malware scanning/quarantine.

## 8. Events, SSE and the client

Each event item uses `pk = CONV#<conversationId>`, `sk = EVT#<10-digit seq>`. Appending an event is a DynamoDB transaction that advances the conversation's counter item (`sk = COUNTER`) and puts the event atomically, retrying on transaction cancellation. This produces a dense, ordered event stream.

Event types used by the UI:

| Event | Purpose |
|---|---|
| `user_message`, `assistant_message` | Chat bubbles; assistant metadata may carry `analysis`, `approvalRequired`, `report`, `kind: mandate`, or `error` |
| `run_started`, `run_completed`, `run_awaiting_approval`, `run_failed` | Run lifecycle; the last three are terminal for the SSE relay |
| `agent_activity` | `agent`, `status` (`started`/`completed`), `label`, optional `round` — short status labels, no hidden chain-of-thought |
| `round_started` | Negotiation round boundary |
| `offer_proposed` | Buyer or Supplier action, public offer terms, total, message |
| `negotiation_started` | Mandate summary and supplier at negotiation start |
| `quote_confirmed` | Quote added to the conversation |
| `approval_required` | Draft report/approval gate ready |
| `approval_recorded` | Buyer decision (approve, reject, revise) with optional comment |

The relay is a Lambda Function URL with `InvokeMode.RESPONSE_STREAM`, exposed only through CloudFront at `/stream*`. The handler (`backend/stream.py`) validates a Cognito **access** token by calling Cognito `GetUser`, decodes the `sub` claim, verifies the conversation belongs to that user, then writes `text/event-stream` chunks from `service.stream_events`. Polling DynamoDB every 350 ms is deliberately simple and low-traffic for a demo; a heartbeat comment is sent every 10 seconds so CloudFront's 60-second origin read timeout is never hit. The relay holds for at most 840 seconds per connection and closes on a terminal event for the requested `runId`. The browser uses `fetch` + `ReadableStream` (not `EventSource`) so it can send the bearer header; it reconnects from the last sequence number if the stream drops, and refetches the conversation snapshot once the run ends.

The SPA derives the activity list from persisted events. In a live run, only the latest `started` activity shows a spinner; earlier ones and finished runs render as completed. The list is therefore consistent across reloads.

## 9. Identity and tenancy

- Cognito is configured with self-signup disabled, username/email sign-in, optional admin-created demo users, and no MFA (demo). The SPA opens the Hosted UI with PKCE and exchanges the code at `/oauth2/token` without a client secret. Tokens are kept in `sessionStorage`.
- API Gateway's Cognito authorizer validates ID tokens before the Lambda runs. `backend.api` reads only `requestContext.authorizer.claims.sub` and never accepts an owner ID from the body.
- Every conversation is stored under `OWNER#<sub>`. Another subject gets 404 for conversations, runs, reports, simulations and decisions.
- The SSE relay validates the access token through `GetUser` and also checks ownership before starting the stream. Its runtime IAM role can only `GetUser` and read the events table; it cannot read the private supplier table or S3.
- Cognito Hosted UI callback/logout URLs are set to the CloudFront distribution root. No custom domain is required for the demo.

## 10. IAM boundaries

| Principal | Main table | Private supplier table | Files bucket | Runtime invoke | Notes |
|---|---|---|---|---|---|
| API Lambda | read/write | read/write | read/write | Assistant only | Extraction invokes Assistant; decisions revise/create negotiation profiles |
| SSE relay Lambda | read | no | no | no | `GetUser` only |
| Shared worker role | read/write | read/write | read/write | all three | Only Step Functions workers |
| Assistant runtime | no | **no** | artifact read | — | Bedrock, guardrail, memory, MCP local process |
| Buyer runtime | no | **no** | artifact read | — | Bedrock + guardrail only |
| Supplier runtime | no | no direct access in code | artifact read | — | Receives its policy in the invocation payload from the worker; Bedrock + guardrail |

The private table is additional defence in depth: even if a Buyer prompt were compromised, its execution role cannot read the supplier profiles and its invocation payload never contains them. Secrets do not appear in logs or events. CloudWatch alarms cover failed state-machine executions, API 5xx errors and stream Lambda errors; no notification subscriptions are created.

## 11. Local mode vs deployed mode

| Aspect | Local (`backend.local`) | Deployed |
|---|---|---|
| Auth | Fixed local owner, no sign-in | Cognito Hosted UI + PKCE |
| Store | `MemoryStore` persisted to `.biddesk-data/store.json` | DynamoDB single tables |
| Files | `LocalBlobStore` under `.biddesk-data/files` with local PUT/GET routes | S3 with pre-signed URLs |
| Runtime orchestration | `ThreadLauncher` runs `TurnEngine.run_turn` in a thread | Step Functions calls the same engine methods through workers |
| Agents | Deterministic `simulation.py` (no network) | AgentCore CodeZip + Strands + Bedrock |
| Memory / guardrail | Not used | AgentCore Memory, Bedrock Guardrail, Titan embeddings, MCP benchmark |
| SSE | FastAPI `StreamingResponse` over the same event log | Function URL response streaming via CloudFront |

Both paths share `BidDeskService`, `TurnEngine`, `routes.dispatch`, `domain.py`, PDF extraction and report generation, so the tests exercise the business logic that the Lambda workers and API handlers call.

## 12. Known limits and sensible next steps

- OCR for scanned quotes (Textract), duplicate invoice/quote detection across conversations, and richer specification matching (category versus item text) are not implemented. Eligibility checks stock, deadline and budget; the buyer reviews that the extracted item matches the need.
- The deployed agent prompts and Bedrock calls have not been exercised against a live AWS account in this repository's local checks. Run the setup guide and capture evidence in your sandbox.
- S3 upload CORS uses a wildcard origin for short-lived pre-signed PUTs. Add malware scanning/quarantine and a CloudFront-only origin policy before production.
- One negotiation is for one supplier at a time. Running parallel negotiations with multiple eligible suppliers would be a natural extension using Step Functions Map.
- The local deterministic planner understands a focused set of procurement phrases. It is a demo/test double; the deployed Assistant uses the model-driven planner with the same action schema and deterministic fallbacks.
