# Training evidence register

The rows below follow the visible task descriptions in both photos. Some right-hand notes were cropped. The three groups are suggested milestones. Mark each row only after collecting its evidence in your own sandbox.

## 1 · Serverless application

| Done | Training task | Implementation and evidence |
|---|---|---|
| [ ] | REST API with Lambda | infra.js and worker.api. Capture signed POST 202 and GET 200 |
| [ ] | Event-driven flow | Worker sends a UUID to SQS. Show event source mapping and queue metrics |
| [ ] | DynamoDB access patterns | Jobs partition key job, read and status update. Capture one sanitized item |
| [ ] | S3 integration | Show input.json, analysis.json and report.md under one UUID |
| [ ] | Logging and monitoring | Entry request ID, version, cold flag and three alarms |
| [ ] | API and Lambda failures | Invalid body 400, wrong actor 404, queue error 503, DLQ and retry drill |
| [ ] | Layer | Shared layer contains domain.py. Verify on a ZIP Lambda |
| [ ] | Version, alias and stage | Pin prod and compare dev/prod logs in LABS |
| [ ] | Concurrency and cold start | Exercise concurrency context, compare Init Duration and warm logs |
| [ ] | Deployment variants | Inspect CDK ZIP/S3, then deploy publisher image and capture PackageType |
| [ ] | Private Lambda | Publisher subnets and both gateway endpoint routes. Verify DONE |
| [ ] | Serverless practices | Explain validation, IAM, TTL, correlation IDs, retries and duplicate delivery |

## 2 · Workflow and delivery

| Done | Training task | Implementation and evidence |
|---|---|---|
| [ ] | Multi-step workflow | Show Evaluate and WriteReport execution timeline |
| [ ] | Infrastructure as code | Save CDK diff and successful stack events |
| [ ] | GitHub Actions | Record test, OIDC deployment and smoke run link |
| [ ] | Deployment and rollback | Record original, promoted and restored prod versions |
| [ ] | Integrate serverless workflow | Match SQS job UUID to Step Functions execution and S3 prefix |
| [ ] | Self-healing | Capture drill=once failed attempt followed by success |
| [ ] | Weekly deliverable | Provide commit SHA, pipeline run and end-to-end execution ID |

## 3 · Bedrock and AgentCore

| Done | Training task | Implementation and evidence |
|---|---|---|
| [ ] | RAG assistant | Compare question, top two passages and answer citations |
| [ ] | Document ingestion and retrieval | Inspect masked S3 passages and Titan cosine scores |
| [ ] | PII redaction | Show fake email replaced in input and report, review guardrail configuration |
| [ ] | Compare models | labs.py compare, record accuracy, tokens and latency for both tasks |
| [ ] | Multi-agent orchestration | Trace reader, analyst, supervisor and negotiator using one UUID |
| [ ] | Autonomous document analysis | Change delivery policy and inspect conflicts in advisory notes |
| [ ] | Guardrails and agent monitoring | Verify blocked sentinel in runtime logs plus per-agent timings |
| [ ] | Strands tool calling | Explain approved_terms and negotiation_agent. Inspect delegation test |
| [ ] | MCP | Show real stdio test and market reference in analysis.json |
| [ ] | LangChain chain and ReAct | Compare single call with tool observation in labs.py chains |
| [ ] | Short, long and episodic memory | Inspect recent events, facts and episodes. Record actual recall counts |
| [ ] | Combined solution | Show signed submission, stored ranking and final report |
| [ ] | Deployment, testing and troubleshooting | Record one failure, diagnosis, fix and repeat test |

## Run record

| Region | Commit | Job UUID | Execution result | Evidence location | Follow-up |
|---|---|---|---|---|---|
| | | | | | |

## Checks performed before delivery

Python 3.12, Node 24. Local demo and 14 unit/integration tests passed. Tests use real Strands orchestration and MCP stdio with simulated AWS responses. CDK synthesis and cfn-lint ran with dummy account information for default, container plus pinned alias and reserved concurrency, and VPC-free variants. No lint errors. W3005 covers redundant CDK dependencies and W3010 covers dummy availability zones used in offline synthesis. The MCP subprocess emitted a Pydantic settings warning about the lifespan annotation but completed the calls.

No live model, AWS resource creation, container build, Windows execution or GitHub deployment was verified. The sandbox checklist remains open.
