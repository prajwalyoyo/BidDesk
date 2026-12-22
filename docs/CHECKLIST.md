# Training evidence register

This register maps the original training tasks to the conversational BidDesk v2. Rows that existed only to demonstrate a container/Docker/legacy pattern were intentionally retired after the agreed CodeZip-only scope. Mark a row only after collecting evidence in your own sandbox. Nothing below was marked complete from local tests alone.

## 1 · Serverless application

| Done | Training task | Implementation and evidence |
|---|---|---|
| [ ] | REST API with Lambda | API Gateway REST + Cognito authorizer → `backend.api.handler`; capture signed-in `POST /api/conversations` 201, `POST .../messages` 202, GET detail 200 |
| [ ] | Event-driven flow | API Lambda starts Step Functions `run-<runId>` (`flow.grantStartExecution`); show the execution history, not SQS (SQS/DLQ removed in v2) |
| [ ] | DynamoDB access patterns | `Data` table: `OWNER#<sub>/CONV#<id>`, `CONV#<id>/EVT#<seq>`, `COUNTER`, `RUN#<id>/META`, `NEG#<id>/META`, `ROUND#0001`; capture one sanitized event item and show atomic append |
| [ ] | S3 integration | Capture `uploads/<cid>/<uid>.pdf`, `texts/<cid>/<uid>.txt`, draft and final reports under `reports/<negId>/` |
| [ ] | Logging and monitoring | Worker/API structured logs, Step Functions execution logs and three CloudWatch alarms (flow failure, API 5xx, stream errors) |
| [ ] | API and Lambda failures | Invalid JSON 400, cross-user 404, concurrent decision 409, run failure handled by `FailRun` with released conversation; capture evidence |
| [ ] | Layer | **Retired / replaced:** shared pure-Python code now ships in each ZIP as `biddesk_core`; no Lambda Layer. Capture `dist/backend.zip` contents instead |
| [ ] | Version, alias and stage | **Scope changed:** one API `prod` stage, no API stages/aliases. Capture the stage and a `cdk diff` preview; rollback by redeploying the previous build |
| [ ] | Concurrency and cold start | **Retired:** no reserved-concurrency or cold-start lab. Capture Lambda `Init Duration` and report if your training requires it |
| [ ] | Deployment variants | **Retired:** container Publisher image removed. Capture both ZIP variants instead: Lambda ZIP (`dist/backend.zip`) and AgentCore CodeZip (`dist/agent-runtime.zip` + S3 asset + `CodeConfiguration`) |
| [ ] | Private Lambda | **Retired:** VPC/NAT/private Lambda lab removed; no idle network cost. Capture the same-origin CloudFront architecture instead if required |
| [ ] | Serverless practices | Explain validation, least-privilege roles, conditional writes, idempotent messages/decisions, retries in Step Functions, SSE cursor reconnect |

## 2 · Workflow and delivery

| Done | Training task | Implementation and evidence |
|---|---|---|
| [ ] | Multi-step workflow | Show `Plan → PrepareRound → InvokeBuyer → CheckBuyer → InvokeSupplier → CheckSupplier → Summarize` in one negotiation execution and a Plan-only comparison execution |
| [ ] | Infrastructure as code | Save `npx cdk synth` template/diff and successful CloudFormation stack events |
| [ ] | GitHub Actions | Record test job (tests, web build, ZIP builds, synth) and OIDC deploy job from `.github/workflows/sandbox.yml` |
| [ ] | Deployment and rollback | Record original deploy, a changed build deploy and a rollback to the previous commit/template; note that rollback replaces assets/runtime rather than aliasing a Lambda version |
| [ ] | Integrate serverless workflow | Match conversation `runId` to Step Functions execution name `run-<runId>`, event log `runId`, and S3 report prefix `<runId>` |
| [ ] | Self-healing | Inject one worker failure or timeout in the sandbox and capture retry/catch behaviour (`FailRun`) and safe release |
| [ ] | Weekly deliverable | Provide commit SHA, pipeline run URL and an end-to-end execution ARN plus conversation ID |

## 3 · Bedrock and AgentCore

| Done | Training task | Implementation and evidence |
|---|---|---|
| [ ] | RAG assistant | Capture comparison answer with retrieved policy citations `[D1] [D2]`; compare question, top two passages and answer |
| [ ] | Document ingestion and retrieval | Show redacted PDF text in S3, extracted quote preview, review/confirm, then comparison; show Titan embeddings scored policy passages in worker code/logs |
| [ ] | PII redaction | Show fake email/phone replaced in stored text and runtime inputs; review Guardrail PII `ANONYMIZE` config and PDF upload validation |
| [ ] | Compare models | Compare at least two approved models for quote extraction or negotiation using the same sample; record model IDs, latency, tokens/cost, schema-validity and negotiation quality. `labs.py` was retired with v1 |
| [ ] | Multi-agent orchestration | Trace Assistant plan, Buyer offers and simulated Supplier counters/acceptance using one run ID; include step inputs/outputs showing role boundaries |
| [ ] | Autonomous document analysis | Change a quote field or policy profile before negotiation and show the recommendation/negotiation adapt while deterministic totals stay authoritative |
| [ ] | Guardrails and agent monitoring | Trigger `BIDDESK_BLOCK_TEST` sentinel or another guardrail intervention; capture runtime logs and per-agent latency events (`agent_turn` JSON logs) |
| [ ] | Strands tool/structured output | Inspect the deployed runtime prompts and JSON-only response handling (`agents/biddesk_agents/runtime.py`); show a response that violates policy being re-asked once and then safely failing |
| [ ] | MCP | Capture the read-only stdio MCP `benchmark` call in deployed comparison prose (or its warning fallback). The MCP server is `agents/biddesk_agents/market.py` |
| [ ] | LangChain chain and ReAct | **Retired/replaced:** v2 uses Strands agents + deterministic planner actions instead of the old LangChain lab. If the training still requires this evidence, run it as a separate notebook/script outside the app |
| [ ] | Short, long and episodic memory | Inspect AgentCore Memory events created after assistant turns and semantic/episodic records after extractor runs; record actual recall counts. Local mode has no AgentCore Memory |
| [ ] | Combined solution | Show chat requirement → PDF uploads → comparison → Buyer/Supplier rounds → approval card → draft/final PDF |
| [ ] | Deployment, testing and troubleshooting | Record at least one real deployment failure, diagnosis, fix and repeat test in the sandbox |
| [ ] | **New:** AgentCore CodeZip deployment | Show `AWS::BedrockAgentCore::Runtime` with `CodeConfiguration`, S3 artifact key/size, `PYTHON_3_12` entrypoint, three runtime names, `/ping` health/AgentCore invocation logs |

## Local checks performed while building this version

- Python 3.12 unit/integration suite: 62 tests pass (domain rules, simulated agents, service flow, local HTTP app, API Gateway handler, Step Functions worker handlers, SSE relay/auth and AWS adapter mocks).
- Local browser walkthrough at 1440×1000 completed: welcome → laptop demo → three sample PDFs → comparison → two-round negotiation → approval modal → final report button.
- `npm --prefix web run build` succeeds (TypeScript + Vite).
- `python scripts/build.py` produces `dist/agent-runtime.zip` and `dist/backend.zip` (ARM64 wheels, ~32 MB each).
- `npx cdk synth` succeeds offline with dummy `CDK_DEFAULT_ACCOUNT=123456789012`, `CDK_DEFAULT_REGION=us-east-1`.
- No live AWS deployment, Bedrock model call, AgentCore runtime invocation, Cognito sign-in or GitHub Actions run was performed in this workspace. Confirm regional AgentCore CodeZip availability, model access and quotas in your sandbox before treating any cloud row as evidenced.

## Run record

| Region | Commit | Conversation / execution | Evidence location | Follow-up |
|---|---|---|---|---|
| | | | | |
