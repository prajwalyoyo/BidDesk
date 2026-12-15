# How the system makes a recommendation

## Request and persistence

POST /jobs takes JSON matching examples/request.json. Use whole INR, positive integer quantity, maximum days, budget and unit price, nonnegative freight, unique alphabetic supplier aliases, and passages and question up to 600 characters each. The Lambda rejects unknown keys. The service returns HTTP 202 with a UUID. GET /jobs/{id} checks the hash of the caller ARN and returns status and, once ready, Markdown. A different caller gets 404. Use the same role session for a demonstration. A changed SSO session name can change the hash. Shared role identities are unsuitable for isolating end users.

| Access | Storage | Design choice |
|---|---|---|
| Read one job by UUID | DynamoDB partition key job | Consistent GetItem, no scans or sort key |
| Change state | UpdateItem on the same job | Status, actor hash and seven-day TTL only |
| Fetch input, analysis and report | S3 keys under the job UUID | Small queue messages, no document text in workflow state |
| Retrieve similar clauses | Per-job in-memory vectors | Titan embeds each passage and question, cosine similarity selects two |
| Recall buyer history | AgentCore Memory | Actor derived from caller, independent of compute session |

There is no list-by-user endpoint. To add one, store createdAt and use an index with actor partition and createdAt sort keys. The S3 lifecycle and DynamoDB TTL are asynchronous. Neither guarantees immediate erasure.

## Orchestration

SQS decouples the API from long inference. The starter Lambda uses the job UUID as the Standard Step Functions execution name, absorbing duplicate deliveries for that job. Evaluate invokes AgentCore and writes analysis.json. WriteReport reads that file, creates report.md and sets DONE inside isolated subnets. The publisher uses S3 and DynamoDB gateway endpoints. Runtime uses public networking and IAM authentication. The VPC exercise covers the publisher only.

Step Functions retries failed tasks twice with exponential backoff and jitter, then marks FAILED and enters a Fail state. This includes permanent model refusals, so a blocked test can incur three attempts. A starter that fails repeatedly goes to the SQS dead-letter queue. Queue failures and workflow failures have different recovery paths. If marking failure also fails, inspect execution history. A workflow timeout or starter DLQ may leave a stale status. A repeated POST creates a new job. The API, storage and queue writes are not transactional, and retries may duplicate memory events or inference charges.

## Agent responsibilities

1. The entry Lambda masks common email and phone patterns before saving text. Runtime runs ApplyGuardrail on each passage and question before embedding. A blocked response stops analysis.
2. The runtime embeds pre-split policy text with Titan V2. A Strands MCPClient launches runtime/market.py over stdio, calls benchmark and checks the tool result. The simulated ₹900 per unit at volume is a reference, never a binding price. This MCP server runs in the same container. No AgentCore Gateway is required.
3. Python computes total = unit × quantity + freight. Eligibility requires both deadline and budget. Sort by eligibility, total, delivery days and supplier name. A 5% ask applies at 100 units or more, 2% otherwise. Savings round down to whole INR. No eligible quote means REVIEW.
4. The reader identifies cited constraints. The analyst receives the reader output, ranked table and market context. The supervisor can invoke the negotiation specialist through a Strands tool. The specialist has an approved_terms tool. A fallback invokes the specialist if the supervisor skipped it. No tool can place an order.
5. Each model uses the versioned Bedrock guardrail. Runtime checks the final notes again. The report renders authoritative amounts from Python separately from model advice. Compare citations and draft language with original passages manually. A retrieved clause cannot override structured limits.

## Memory experiment

Run two jobs with the same signed identity and inspect the recalled counts in the second analysis.json. The compute session is a fresh UUID per invocation. The memory session is stable per actor for the lab.

| Kind | Implementation | What to observe |
|---|---|---|
| Short-term | ListEvents and CreateEvent | Up to two recent exchanges from that memory session |
| Semantic long-term | /facts/{actorId}/ | Extracted facts retrieved by meaning |
| Episodic | /episodes/{actorId}/ | Past events and outcomes grouped into experiences |

Only the question and structured proposal are written as conversation events. A request such as "I prefer shorter lead times. Which offer qualifies?" gives the extractor a fact to consider. The built-in strategies process asynchronously. Empty long-term results on short conversations are valid. Inspect records in the AgentCore console after additional runs. Long-term extraction and retention are separate from event expiry. For real deployments split sessions by conversation and use stable, authenticated tenant and user IDs.

## Security and cost boundaries

Use fictional quotes and passages. The local regex can miss names, addresses, payment details or unusual phone formats. Text reaches S3 before cloud filtering. Guardrails reduce risk but can miss sensitive text or block benign content. Treat generated Markdown as untrusted. Limit access to logs, storage, runtime invocation and memory. Runtime callers with direct invocation rights could submit a different actor, so restrict that permission to the analysis role. Narrow the example model-family permissions and account-wide telemetry permissions before wider use.

There is no idle NAT gateway or provisioned concurrency. Each successful sample typically uses four embedding calls, several guarded model calls, memory operations and a container session. Repeated agent tools and retries can add cost. Check quotas and budgets. Change PolicyV1 in infra.js to a fresh logical ID when publishing changed guardrail rules so the runtime uses a new snapshot.

## Reference material

- [AgentCore execution roles](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-permissions.html)
- [AgentCore runtime troubleshooting](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-troubleshooting.html)
- [Episodic memory](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/episodic-memory-strategy.html)
- [Strands MCP transports](https://strandsagents.com/docs/user-guide/sdk/tools/mcp-transports/)
- [Nova 2 Lite model card](https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-amazon-nova-2-lite.html)
