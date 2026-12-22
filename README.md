# BidDesk · Conversational procurement desk

BidDesk lets a buyer describe a purchase in plain language, attach supplier quotation PDFs, compare them on delivered cost, and let a **Buyer agent** negotiate with a **simulated Supplier agent** inside an explicit mandate. Every offer is validated by deterministic rules, live agent activity is streamed over SSE, and nothing is final until the buyer approves it.

It is built for a training sandbox: fully serverless, **ZIP-only** (AgentCore CodeZip + ARM64 Lambda ZIPs + a static React SPA), with no Docker requirement.

## What is in this version

- React + TypeScript chat interface with streaming agent activity, quote comparison tables, negotiation transcript, approval card and PDF download.
- PDF quotation uploads: text-layer PDFs only, with extraction → buyer review/edit → confirmation before use. Contact details are redacted before model access.
- Independent **Assistant**, **Buyer** and **Supplier** agents on AgentCore Runtime, deployed from one CodeZip artifact with separate IAM roles.
- Bounded multi-round negotiation in Step Functions: the Buyer cannot exceed its mandate; the Supplier cannot accept below its private reservation; both agents' output is checked before it is recorded.
- Human-in-the-loop approval: Approve, Reject, or Request changes (which reopens negotiation under a revised mandate).
- Persistent conversations, quotes, runs, events, rounds and approval records in DynamoDB; documents and PDF reports in S3.
- Downloadable draft and final PDF reports generated from stored structured data, not model prose.
- Local demo mode with deterministic simulated agents and no AWS account required.

## Run it locally

Prerequisites: Python 3.12 and Node 22 or 24.

```powershell
python -m venv .venv
$py = ".\.venv\Scripts\python.exe"
& $py -m pip install -r requirements.txt
npm --prefix web install
npm --prefix web run build
& $py -m backend.local
```

Open <http://127.0.0.1:8000>. Data persists in `.biddesk-data/` (delete it to reset; set `BIDDESK_EPHEMERAL=1` to keep nothing).

1. Click **Start the laptop demo** (or type your own requirement).
2. Click **Load 3 sample quotes** — this uploads the three PDFs from `web/public/samples/`.
3. After the comparison, send: `Yes, try to bring it below ₹40 lakh.`
4. Review the Buyer/Supplier rounds in the transcript and **Agent activity** rail.
5. Choose **Approve final offer**, **Request changes**, or **Reject** on the approval card, then download the draft or final PDF.

You can also attach your own PDFs with the paperclip / **Add PDFs** button. Local PDFs must have 10 pages or fewer and 10 MB or less. Extraction in local mode is a deterministic parser for the sample layout; the deployed system uses Bedrock through AgentCore. Both paths put every extracted quote through the same review form.

Run the tests with:

```powershell
& $py -m unittest discover -s tests -v
```

The suite uses deterministic simulated agents and makes no AWS calls.

## Architecture

```mermaid
flowchart LR
    B["Browser<br/>React SPA"] -->|static files| CF["CloudFront"]
    CF -->|/api/*| GW["API Gateway + Cognito JWT"]
    CF -->|/stream*| SR["SSE relay Lambda<br/>(Function URL response streaming)"]
    GW --> API["API Lambda (ZIP)"]
    API --> DB[("DynamoDB<br/>conversations, runs, events")]
    API --> S3[("S3<br/>PDFs, text, reports")]
    API --> SF["Step Functions<br/>TurnFlow"]
    SF --> W["Worker Lambdas (ZIP)"]
    W --> AR["AgentCore Runtime — CodeZip"]
    W --> DB
    W --> S3
    W --> MEM["AgentCore Memory"]
    SR --> DB
    AR --> A["Assistant runtime"]
    AR --> BU["Buyer runtime"]
    AR --> SU["Supplier runtime"]
    A --> BR["Bedrock models + Guardrails"]
    BU --> BR
    SU --> BR
    A --> MCP["MCP market benchmark (stdio)"]
```

- **Frontend:** React 19, TypeScript, Vite. Built to `web/dist`, served privately from S3 through CloudFront with OAC. `/api/*` and `/stream*` are additional CloudFront behaviors on the same domain, so there is no CORS or separate API base URL.
- **API:** API Gateway REST + Cognito user-pool authorizer → `backend.api.handler`. It creates conversations, accepts messages, issues short-lived pre-signed S3 uploads, extracts quotes, takes approval decisions and returns pre-signed report URLs.
- **Workflow:** Step Functions `TurnFlow`: `Plan → [PrepareRound → InvokeBuyer → CheckBuyer → InvokeSupplier → CheckSupplier → loop] → Summarize → End`. Non-negotiation turns end after `Plan`. The approval gate is a persisted conversation state, not an open callback; the decision starts a continuation run when terms are revised.
- **Agents:** One agent code package, three runtimes: `BidDeskAssistantV2`, `BidDeskBuyerV2`, `BidDeskSupplierV2`. Buyer and Assistant have no IAM access to the private supplier-policy table. The Supplier runtime receives only its own private policy and the public negotiation context. The Orchestrator worker filters what each agent sees.
- **Rules:** `biddesk_core/domain.py` owns all money math, eligibility, mandates, private policy checks and offer validation. An agent proposing terms outside its limits is re-asked once and then the run fails safely; invalid terms are never recorded.
- **Events/SSE:** Workers write user-safe events to the conversation event log. The SSE relay verifies a Cognito access token via `GetUser`, checks conversation ownership, tails events after the client's cursor, sends heartbeats and closes on the run's terminal event. The client reconnects using the last sequence number.
- **Auth:** Cognito Hosted UI, authorization code + PKCE, no client secret. API calls use the ID token; the SSE relay uses the access token. Conversation ownership is always the token's `sub`. Self-signup is disabled.

## The sample scenario

The three synthetic PDF quotes in `examples/quotes/` are for 100 laptops, budget ₹45,00,000, deadline 14 days:

| Supplier | Delivered total | Lead time | Result |
|---|---:|---:|---|
| Bay Technologies | ₹42,20,000 | 10 days | Eligible |
| Aster Systems | ₹43,50,000 | 21 days | Excluded: late |
| Cedar Devices | ₹45,50,000 | 12 days | Excluded: over budget |

With the default private supplier profile, Bay's synthetic agent can go no lower than ₹40,56,000 at 100 units; larger orders unlock a volume concession. The sample negotiation runs two rounds: Buyer offers ₹39,99,900 at 100 units, Supplier counters ₹41,09,000, Buyer raises the order to 110 units at ₹39,99,920, and Supplier accepts. The buyer then sees an approval card with a ₹2,20,080 simulated saving. See `examples/sample-conversation.md`.

## Deploy to AWS

Full steps, IAM expectations, user creation and teardown are in [docs/SETUP.md](docs/SETUP.md).

Short version (PowerShell, after `aws sso login` / credentials are configured and CDK is bootstrapped):

```powershell
$env:CDK_DEFAULT_ACCOUNT = (aws sts get-caller-identity --query Account --output text)
$env:CDK_DEFAULT_REGION = "us-east-1"
npm install
npm ci --prefix web
npm run build          # web build + dist/backend.zip + dist/agent-runtime.zip
npx cdk deploy
```

Create a demo user after deploy:

```powershell
aws cognito-idp admin-create-user --user-pool-id <UserPoolId> --username buyer --user-attributes Name=email,Value=buyer@example.com --message-action SUPPRESS
aws cognito-idp admin-set-user-password --user-pool-id <UserPoolId> --username buyer --password "<strong-password>" --permanent
```

Open the `WebUrl` stack output, sign in through the Cognito Hosted UI and use the same workflow as local mode. The deployed extraction and agent turns use Bedrock; the sample PDFs are also served at `/samples/aster.pdf`, `/samples/bay.pdf`, `/samples/cedar.pdf`.

Teardown is `npx cdk destroy BidDesk` (plus the Cognito domain/prefix, CDK bootstrap assets, log groups and any retained custom resources you want removed). The stack uses `DESTROY` removal policies for disposable training data.

## Docker-free packaging

`python scripts/build.py` creates both artifacts and manifest files under `dist/`:

| Artifact | Used by | Notes |
|---|---|---|
| `dist/agent-runtime.zip` | All three AgentCore Runtime CodeZip deployments | `main.py` + `biddesk_agents/` + `biddesk_core/` + Linux ARM64 dependencies. Uploaded as a CDK S3 asset; `AWS::BedrockAgentCore::Runtime` uses `CodeConfiguration`. |
| `dist/backend.zip` | API, SSE relay and all Step Functions worker Lambdas | `backend/` + `biddesk_core/` + Linux ARM64 dependencies for `boto3`, `pypdf`, `fpdf2`. |

Both are built with `uv pip install --python-platform aarch64-manylinux2014 --python-version 3.12 --only-binary=:all: --target <dir> -r <requirements-file>`; no Docker, ECR, CodeBuild or QEMU is involved. AgentCore direct code deployment accepts ZIPs up to 250 MB (zipped) and 750 MB (unzipped); the current build is roughly 32 MB each. `npx cdk synth` and `deploy` require `dist/` and `web/dist/` to exist, so run `npm run build` first.

## Scope and honest limits

- **Supplier agents are simulations.** The private reservation policy is synthetic and editable by the buyer-operator under **Simulation** on an eligible quote. No supplier is emailed, no purchase order is created and no payment is taken. Reports and the UI label this clearly.
- **Text-layer PDFs only.** Password-protected, scanned/image-only, empty and larger-than-10-page PDFs are rejected with a clear message. OCR is not included.
- **No OCR, no real vendor network, no payments, no PII vault.** Email/phone/card patterns are redacted before storage/model use, and the guardrail masks PII rather than blocking legitimate quotes. Treat this as a training sandbox, not a production procurement system.
- **The local demo bypasses Cognito and uses deterministic agents.** The deployed stack validates Cognito tokens and calls Bedrock/AgentCore. Always confirm model access, runtime regional availability, quotas and cost budgets in your own sandbox before a live demo.
- **Retention:** uploaded PDFs, extracted text and reports expire from S3 after 30 days; conversations, runs and events stay until deleted. Deleting a conversation removes its metadata and event log; derived artifacts expire by lifecycle. AgentCore Memory events expire after 30 days.
- **Costs:** Bedrock calls, AgentCore sessions/memory, Lambda, DynamoDB, S3, CloudFront and Cognito are billed in your account. There is no idle NAT gateway or container registry. SSE relay connections are Lambda duration while open (close the tab to stop one early); negotiation rounds are capped.

## Repository map

```text
agents/                  AgentCore entrypoint + prompts/runtime + deterministic simulations + MCP market server
backend/                 shared service/engine, AWS adapters, Lambda handlers, SSE relay, PDF/report code, local server
biddesk_core/            pure deterministic rules and policy corpus
web/                     React + TypeScript + Vite app (public samples live here)
scripts/                 make_samples.py, build.py (CodeZip and Lambda ZIPs)
tests/                   domain, simulation, service, local HTTP, Lambda handlers, SSE and AWS adapter tests
examples/                sample quote PDFs and a sample conversation
docs/                    setup, design, labs, training evidence checklist
infra.js                 single CDK stack (ZIP only)
```

More detail: [docs/DESIGN.md](docs/DESIGN.md) · [docs/SETUP.md](docs/SETUP.md) · [docs/LABS.md](docs/LABS.md) · [docs/CHECKLIST.md](docs/CHECKLIST.md)
