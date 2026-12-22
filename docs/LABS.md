# Labs and exercises

Use these after the local walkthrough in [SETUP.md](SETUP.md). The local labs need no AWS account. The deployed labs assume `npx cdk deploy` succeeded and you created a demo user.

## Local labs

### L1 · Read the rules behind the sample negotiation

1. Run `python -m unittest tests.test_domain tests.test_simulation -v`.
2. Open `biddesk_core/domain.py` and find `make_supplier_profile`, `supplier_floor_total`, `make_mandate` and `check_supplier_response`.
3. In the local UI, open **Simulation** on the Bay Technologies row. Confirm the default `maxDiscountPct` is 4, base quantity 100, reservation at base ₹40,56,000 and quoted availability 150.
4. Explain why the Buyer's first offer of ₹39,99,900 at 100 units is below the supplier's reservation, and why the 110-unit offer of ₹39,99,920 is above the reservation at that quantity (₹38,43,500).

### L2 · Change the hidden supplier policy

1. Start a new conversation, run the demo up to the comparison, open **Simulation** on Bay and set:
   - maximum discount `0%`
   - maximum rounds `2`
   - maximum quantity `105`
2. Save, then negotiate with the target ₹40 lakh. Observe the different rounds and final total. The Buyer's payloads never contain the private profile values.
3. Re-run with `maxDiscountPct = 15`. The supplier floor falls and the Buyer can achieve a better simulated outcome. This is a synthetic policy, not a market fact.

### L3 · PDF limits and PII redaction

1. Upload one of `examples/quotes/bay.pdf` through the paperclip. Choose **Skip** to see it is not added.
2. Upload a scanned/image-only PDF (or print a web page to an image PDF) and confirm the explicit "no selectable text" error. Password-protect a PDF and confirm the encryption error. Create an 11-page PDF and confirm the page limit.
3. Upload `bay.pdf` and confirm it. In `.biddesk-data/files/texts/<conversationId>/<uploadId>.txt`, verify `demo@example.org` and the phone number were replaced by `[EMAIL]` and `[PHONE]` before extraction. The original PDF remains under `uploads/`.
4. Confirm the same supplier twice; the second confirmation is rejected with 409.

### L4 · Approval paths and audit trail

1. Run the sample negotiation. Choose **Request changes**, target `4050000`, max quantity `105`. The old run becomes `revision_requested`; a new negotiation starts under a revised mandate and ends with an accepted 105-unit offer.
2. Reject the revised offer with a comment; download the final report and find the comment and decider subject in the PDF.
3. Re-open the conversation after a page reload: messages, comparison, rounds, approval record and final report button are restored from `.biddesk-data/store.json`.
4. Try double-clicking **Record approval** (or call `decide_run` twice in tests); the second decision is rejected as already decided.

### L5 · Streaming and failure behaviour

1. Set `LOCAL_AGENT_DELAY=1.0`, start the negotiation, and watch the activity rail update step by step. Use the browser Network tab to confirm `/stream` stays open and receives `event:` chunks until `run_awaiting_approval`.
2. Refresh during a live run; the UI reconnects from the conversation's last event and finishes the stream.
3. Run `python -m unittest tests.test_service.TenancyAndReliability -v`. The failure test injects a planning error, observes the friendly failure message, release of `activeRunId`, and a successful next turn.

## Deployed labs

### D1 · Step Functions and event-driven flow

- Send a message and locate the execution named `run-<runId>` in Step Functions.
- Capture the state timeline for a comparison turn (only `Plan`) and a negotiation turn (`Plan → PrepareRound → InvokeBuyer → CheckBuyer → InvokeSupplier → CheckSupplier → Summarize → RunFinished`).
- Cause one failure (for example, revoke a runtime permission temporarily in a sandbox) and capture `FailRun` plus the cleared `activeRunId`.

### D2 · DynamoDB access patterns

- Conversation metadata: `pk = OWNER#<sub>`, `sk = CONV#<conversationId>`.
- Event log: `pk = CONV#<conversationId>`, `sk = EVT#<seq>`, sequence counter at `sk = COUNTER`.
- Run: `pk = RUN#<runId>`, `sk = META`.
- Negotiation: `pk = NEG#<negotiationId>`, `sk = META`; rounds at `sk = ROUND#0001`.
- Uploads: `pk = OWNER#<sub>`, `sk = UPLOAD#<uploadId>`.
- Private profile: `SupplierPrivate`, `pk = SUP#<quoteId>`, `sk = PROFILE`.
- Capture one event item and explain why events use a transaction with the counter.

### D3 · S3 and reports

- Show `uploads/<conversationId>/<uploadId>.pdf`, `texts/<conversationId>/<uploadId>.txt`, `reports/<negotiationId>/<runId>-draft.pdf` and `...-final.pdf`.
- Show that the bucket blocks public access and that the browser receives pre-signed URLs, not public objects.
- Open a final PDF and compare its totals with DynamoDB and the UI approval card.

### D4 · AgentCore CodeZip and role isolation

- In the AgentCore console or CLI, confirm three runtimes (`BidDeskAssistantV2`, `BidDeskBuyerV2`, `BidDeskSupplierV2`) use code configuration (S3 ZIP), Python 3.12, `main.py`, not container URIs.
- Show `dist/agent-runtime.zip` and its manifest; explain `--python-platform aarch64-manylinux2014`.
- Inspect IAM: Buyer/Assistant runtime roles have no `dynamodb` actions on `SupplierPrivate`; the shared worker role invokes all three. Capture one `InvokeBuyer` Step Functions task input and show it has no `profile`, `maxDiscountPct` or `floorTotalAtBase`.
- Trigger a guardrail sentinel request containing `BIDDESK_BLOCK_TEST` in a message and confirm the run fails safely with a guardrail error in logs and no assistant recommendation.
- Inspect Bedrock Guardrail PII action: `ANONYMIZE`, not `BLOCK`, so legitimate supplier contact details do not block quote extraction.

### D5 · Memory, MCP and models

- Run two conversations with the same Cognito user. In the runtime logs or memory console look for recall/write activity; the Assistant remembers facts such as preferred lead times over time. Memory is advisory; conversation state still lives in DynamoDB.
- Confirm the MCP benchmark is included in comparison prose in deployed mode. If stdio MCP fails inside CodeZip, inspect runtime logs for `market_benchmark_failed`; comparisons still work without it.
- Run `labs.py`-style model comparisons manually with Bedrock if your training requires model comparison evidence; the old repository script was removed. Record model IDs, latency and extraction quality yourself. Try an alternate approved model with `npx cdk deploy -c model=<id>` after confirming access and IAM.

### D6 · Approvals under concurrency and retention

- From two browser tabs, have both attempt a decision on the same approval card. Exactly one should succeed; the other receives 409.
- Delete a conversation from the sidebar. Confirm metadata and events are gone and the artifacts remain only until the 30-day S3 lifecycle expires.
- Inspect CloudWatch alarms (`FlowFailureAlarm`, `ApiServerErrorAlarm`, `StreamErrorAlarm`) and log groups.

### D7 · Releases and rollback

- Push to a private repo, set environment variables `AWS_REGION`, `DEPLOY_ROLE_ARN` and `DEPLOY_ENABLED=true`, and confirm the GitHub OIDC workflow runs tests, builds ZIPs and deploys.
- Deploy an older commit after rebuilding and record the rollback. Because this version uses ZIP assets directly and no Lambda aliases, rollback means redeploying the previous build/commit or template.

## Recording evidence

Use [CHECKLIST.md](CHECKLIST.md). Prefer sanitized screenshots, execution ARNs, log excerpts, `cdk diff` output and object keys over pasting credentials, tokens or private supplier-policy values into shared documents.
