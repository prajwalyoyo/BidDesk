# Setup and deployment

BidDesk is tested with Python 3.12, Node 22/24, `uv` and AWS CDK v2. No Docker is required at any point.

## 1. Local demo (no AWS account)

From `D:\BidDesk` in PowerShell:

```powershell
python --version                      # 3.12.x
node --version                        # 22 or 24
python -m venv .venv
$py = ".\.venv\Scripts\python.exe"
& $py -m pip install -r requirements.txt
& $py -m unittest discover -s tests -v
npm --prefix web install
npm --prefix web run build
& $py -m backend.local
```

Open <http://127.0.0.1:8000>. The local server:

- uses deterministic simulated agents (`agents/biddesk_agents/simulation.py`), not Bedrock;
- bypasses Cognito (fixed owner `local-user`);
- persists conversations to `.biddesk-data/store.json` and files under `.biddesk-data/files/`;
- serves the built SPA from `web/dist/`.

Try the walkthrough:

1. **Start the laptop demo** → the Assistant saves 100 laptops / ₹45,00,000 budget / 14-day deadline.
2. **Load 3 sample quotes** → three PDFs from `web/public/samples/` are uploaded, extracted, reviewed automatically for the demo, confirmed and compared.
3. Send `Yes, try to bring it below ₹40 lakh.` → the Buyer and simulated Supplier negotiate for two rounds; watch the **Agent activity** rail update live.
4. **Approve final offer**, **Request changes** (try target `4050000` and max quantity `105`), or **Reject**.
5. Download the draft or final PDF. **Simulation** on the Bay Technologies row opens the private supplier profile; changing it before negotiating changes the supplier's hidden floor.

Useful local controls:

| Variable | Default | Purpose |
|---|---|---|
| `PORT` | `8000` | HTTP port |
| `LOCAL_AGENT_DELAY` | `0.45` | Seconds each simulated agent call sleeps, so SSE is visible; set `0` for tests |
| `BIDDESK_EPHEMERAL` | unset | Set `1` to avoid writing `.biddesk-data/` |
| `BIDDESK_DATA_DIR` | `.biddesk-data` | Where local state is stored |

To reset local state, stop the server and delete `.biddesk-data/`. For frontend iteration run the backend and `npm --prefix web run dev` separately; Vite proxies `/api` and `/stream` to port 8000.

### Local PDF limits

- `.pdf` only, correct MIME type, ≤10 MB, ≤10 pages.
- Must be a text-layer PDF. Blank, image-only/scanned, password-protected and malformed PDFs are rejected with a specific message.
- OCR is intentionally out of scope.
- `examples/quotes/*.pdf` and the copies under `web/public/samples/` are generated with `python scripts/make_samples.py` (requires `fpdf2`).

## 2. Build the ZIP artifacts before any AWS command

`infra.js` requires these files; `cdk synth` fails early with a clear message if any is missing:

- `web/dist/index.html`
- `dist/backend.zip`
- `dist/agent-runtime.zip`

```powershell
npm install
npm ci --prefix web
npm run build
```

`npm run build` runs `npm --prefix web run build` (TypeScript check + Vite build) then `python scripts/build.py`. The packaging script needs [`uv`](https://docs.astral.sh/uv/) on `PATH`. It installs `aarch64-manylinux2014` wheels for Python 3.12 into a temporary directory and creates deterministic manifest files in `dist/`:

- `dist/agent-runtime.zip` — `main.py`, `biddesk_agents/`, `biddesk_core/`, and the Linux ARM64 dependencies from `agents/requirements.txt` (`bedrock-agentcore`, `strands-agents`, `mcp`, `boto3`).
- `dist/backend.zip` — `backend/` (excluding `local.py`), `biddesk_core/`, and dependencies from `backend/requirements-lambda.txt` (`boto3`, `pypdf`, `fpdf2`).

The accepted limits for AgentCore CodeZip are 250 MB zipped and 750 MB unzipped; the build script checks both and aborts if exceeded. Lambda's ZIP limit via S3 assets is 250 MB. Typical builds here are around 32 MB each.

No Dockerfiles, ECR repositories, QEMU steps or container build flags remain in the project.

## 3. AWS prerequisites

- AWS CLI v2 with a sandbox profile or SSO session. Never commit credentials.
- An AWS account/region where the following are available and permitted:
  - Amazon Bedrock model access/inference profile for the model (default `us.amazon.nova-2-lite-v1:0`), Titan Text Embeddings V2 (`amazon.titan-embed-text-v2:0`), and Guardrails.
  - Bedrock AgentCore Runtime with **direct code deployment** (CodeZip), Memory with semantic and episodic strategies, and the runtime IAM permissions.
  - Lambda (Python 3.12, ARM64), API Gateway REST, Step Functions, DynamoDB, S3, SQS not required, CloudFront, Cognito user pools/domains, CloudWatch.
- CDK bootstrap already present or permission to run it once:
  ```powershell
  aws cloudformation describe-stacks --stack-name CDKToolkit --query "Stacks[0].StackStatus"
  # only if missing and permitted:
  npx cdk bootstrap "aws://$account/$env:AWS_DEFAULT_REGION"
  ```
- Deployment role permissions for the resources above, including IAM role/policy creation, `iam:PassRole`, CloudFormation, CDK asset publishing (S3/ECR bootstrap assets), Cognito, CloudFront, Bedrock and AgentCore. The stack does not bundle an administrator policy.

Confirm the intended account and region before deploying:

```powershell
$env:AWS_PROFILE = "sandbox"
aws sso login --profile sandbox
$env:AWS_DEFAULT_REGION = "us-east-1"
$env:AWS_REGION = $env:AWS_DEFAULT_REGION
aws sts get-caller-identity
$env:CDK_DEFAULT_ACCOUNT = (aws sts get-caller-identity --query Account --output text)
$env:CDK_DEFAULT_REGION = $env:AWS_DEFAULT_REGION
```

CDK context used by `infra.js`:

| Context key | Default | When to change |
|---|---|---|
| `-c model=<id>` | `us.amazon.nova-2-lite-v1:0` | Use another approved chat model/inference profile in your region |
| `-c embedModel=<id>` | `amazon.titan-embed-text-v2:0` | Use another approved embedding model |
| `-c domainPrefix=<prefix>` | `biddesk-<region>-<last6 of account>` | The generated Cognito domain prefix is already taken or invalid |
| `-c account=<id>` / `-c region=<r>` | `CDK_DEFAULT_ACCOUNT` / `CDK_DEFAULT_REGION` | Alternative to environment variables for synth only |

The stack is environment-specific and fails early if the account/region are missing. Do not use `-c private=...`; the old VPC flag was removed.

If you already deployed the old v1 BidDesk training stack in the same account/region, destroy it first (`npx cdk destroy BidDesk`) or deploy v2 under a fresh stack name/account. Nearly every resource changes in v2 (API routes, auth, tables, runtimes and web hosting), so an in-place update is not a supported upgrade path and old DDB items are not migrated.

## 4. Synthesize and deploy

```powershell
npx cdk synth --quiet
npx cdk diff
npx cdk deploy --require-approval never
```

The default stack name is `BidDesk`. If you use another region, confirm AgentCore Runtime CodeZip, Memory and your chosen model are available there before deploying.

Stack outputs:

| Output | Use |
|---|---|
| `WebUrl` | Open the app in a browser |
| `ApiUrl` | API Gateway URL (optional direct testing with a Cognito ID token) |
| `StreamUrl` | Function URL behind CloudFront; not normally needed by the browser |
| `UserPoolId` | Admin-create demo users |
| `UserPoolClientId`, `CognitoHostedDomain` | Written into `/config.json` for the SPA |
| `DataTableName`, `PrivateTableName`, `FilesBucketName` | Storage inspection |
| `StateMachineArn` | Step Functions execution trace |
| `AssistantRuntimeArn`, `BuyerRuntimeArn`, `SupplierRuntimeArn` | AgentCore runtimes |

### How CloudFront routes requests

- `/` and static assets come from the private S3 web bucket through Origin Access Control.
- `/api/*` maps to the API Gateway `prod` stage. The API resource tree starts with `/api`, so `/api/conversations` reaches the Lambda as `event.path = /api/conversations`.
- `/stream*` maps to the streaming Lambda Function URL. The browser sends a Cognito **access** token in `Authorization`; the Lambda validates it via `GetUser`, checks conversation ownership and streams SSE chunks.
- `/config.json` is written by the same `WebDeployment` custom resource as the SPA: the local-only `config.json` from `web/public` is excluded from the SPA asset and `Source.jsonData` writes the deployed Cognito config under the same key. This avoids both an overwrite race between two bucket deployments and a CloudFormation cycle through the shared deployment custom resource. A `/*` invalidation clears cached config and assets at deploy time.

### Local-only differences on AWS

Nothing in the frontend changes between modes. `loadConfig()` reads `/config.json` first (local config in local mode; Cognito config in AWS). In AWS mode the app redirects to Cognito Hosted UI, stores tokens in `sessionStorage`, calls `/api/*` with the ID token and `/stream` with the access token. API/SSE CORS is unnecessary because both are same-origin through CloudFront.

## 5. Create demo users

Self-registration is disabled. Create users with the AWS CLI (or the Cognito console). Use a unique strong temporary password; avoid saving it in shell history on shared machines.

```powershell
$pool = (aws cloudformation describe-stacks --stack-name BidDesk --query "Stacks[0].Outputs[?OutputKey=='UserPoolId'].OutputValue" --output text)

aws cognito-idp admin-create-user `
  --user-pool-id $pool `
  --username buyer `
  --user-attributes Name=email,Value=buyer@example.com Name=email_verified,Value=true `
  --message-action SUPPRESS

aws cognito-idp admin-set-user-password `
  --user-pool-id $pool `
  --username buyer `
  --password "Use-A-Unique-Strong-Demo-Password-2026" `
  --permanent
```

Open `WebUrl`, choose **Sign in with Cognito**, and sign in as `buyer` (or the verified email) with that password. If the Hosted UI shows a callback mismatch, verify that the browser is on the exact `WebUrl` domain (`https://<distribution>.cloudfront.net/`) and that the app client callback and logout URLs in Cognito match that root URL.

## 6. Smoke test in AWS

1. Sign in. Confirm the sidebar shows the user and a new procurement page loads.
2. Click **Start the laptop demo**. The plan call goes to the Assistant runtime; the answer should appear with a `run_completed` event. Open the Step Functions execution (one per message, named `run-<runId>`) and verify the `Plan` state succeeded.
3. Click **Load 3 sample quotes**. Confirm each PDF lands under `uploads/<conversationId>/<uploadId>.pdf` in the files bucket, extracted redacted text lands under `texts/...`, and `quote_confirmed` events appear. Extraction uses the Assistant runtime (`extract_quote`); confirm Bedrock model access for that runtime role if extraction fails.
4. Send `Yes, try to bring it below ₹40 lakh.`. Watch the execution pass through `PrepareRound`, `InvokeBuyer`, `CheckBuyer`, `InvokeSupplier`, `CheckSupplier` and `Summarize`. SSE should show each step; the approval card should appear.
5. Approve, reject or request changes. Confirm `runs/<runId>` status and the final PDF under `reports/<negotiationId>/<runId>-final.pdf`.
6. Cross-check the buyer/supplier isolation: in the execution history, `InvokeBuyer` input must contain `mandate` and never `profile`/`maxDiscountPct`/`floorTotalAtBase`; `InvokeSupplier` input contains `privatePolicy` and no buyer mandate. `SupplierPrivate` is readable only by the worker/API roles, not Buyer/Assistant runtime roles.

If the browser sign-in cannot complete, check:

- `/config.json` at the CloudFront URL returns Cognito values, `authMode: "cognito"`.
- Cognito app client has the exact callback/logout URL `https://<distribution>.cloudfront.net/`.
- The Cognito Hosted UI domain is active and the user status is `CONFIRMED` (`admin-set-user-password --permanent` does this).
- Browser pop-ups are not blocked; tokens are written to `sessionStorage` after the redirect.

## 7. Evidence commands

Useful while collecting training evidence:

```powershell
# Stack outputs
aws cloudformation describe-stacks --stack-name BidDesk --query "Stacks[0].Outputs" --output table

# Recent workflow executions
aws stepfunctions list-executions --state-machine-arn $flowArn --max-results 10

# API logs (API Gateway is fronted by a proxy Lambda)
$api = aws cloudformation describe-stacks --stack-name BidDesk --query "Stacks[0].Outputs[?OutputKey=='ApiUrl'].OutputValue" --output text
aws logs tail "/aws/lambda/<ApiFunctionName>" --since 20m

# Files for one conversation
aws s3 ls "s3://$bucket/uploads/<conversationId>/" --recursive
aws s3 ls "s3://$bucket/reports/" --recursive

# One conversation item and its events
aws dynamodb get-item --table-name $table --key '{"pk":{"S":"OWNER#<sub>"},"sk":{"S":"CONV#<conversationId>"}}'
aws dynamodb query --table-name $table --key-condition-expression "pk = :p AND begins_with(sk, :s)" --expression-attribute-values '{":p":{"S":"CONV#<conversationId>"},":s":{"S":"EVT#"}}'

# CodeZip runtime details
aws bedrock-agentcore-control get-agent-runtime --agent-runtime-id <id>
```

AgentCore runtime logs live in `/aws/bedrock-agentcore/runtimes/...` in CloudWatch. Step Functions execution history shows task inputs/outputs; the worker/agent code deliberately does not log prompts or private policy values.

## 8. Rollback and teardown

**Rollback:** there are no Lambda aliases/containers in this version. To roll back the whole stack, check out the last known good commit, rebuild the ZIP artifacts and SPA (`npm run build`), then `npx cdk deploy --require-approval never`. A previously synthesized CloudFormation template can also be deployed from the CloudFormation console if you need to restore exact resources. Review replacement changes for DynamoDB tables, Cognito, CloudFront and AgentCore runtimes before accepting; existing conversations may not survive a replacement.

**Teardown:**

```powershell
npx cdk destroy BidDesk
```

The stack uses `DESTROY` and `autoDeleteObjects` on its web/files buckets and `DESTROY` on DynamoDB tables, the user pool, log groups and KMS-managed resources for disposable training use. Check for retained CDK bootstrap assets (ZIPs in the bootstrap bucket / ECR assets), CloudWatch log groups created by AgentCore or Step Functions, and the CDK bootstrap stack. Do not delete `CDKToolkit` if other sandbox stacks depend on it.

## 9. Troubleshooting

| Symptom | Check |
|---|---|
| `Missing build artifact ...` on synth | Run `npm run build`; `web/dist`, `dist/backend.zip`, `dist/agent-runtime.zip` must exist. |
| CDK deploy fails creating AgentCore Runtime | Confirm the region supports direct code deployment (CodeZip), the package is Linux ARM64 and <250 MB zipped, the S3 artifact object key is present, and the runtime role has S3 read access. Look at runtime events/logs. |
| `AccessDenied` invoking Bedrock | Verify model access and inference-profile permissions for the model ID, plus the guardrail ARN permission. The runtime and worker roles have foundation-model and account inference-profile invoke permissions; narrow these for production. |
| `Memory creation rejected` | Check regional support for semantic + episodic strategies and IAM permissions on the Memory ARN. Event expiry is 30 days. |
| API calls return 401 | In AWS mode the SPA sends the Cognito ID token; make sure the client callback matches `WebUrl` and the session has not expired. Re-sign in. |
| SSE stays "Reconnecting" | Check CloudFront `/stream*` behavior, Function URL invoke mode `RESPONSE_STREAM`, `GET` method, and the `cognito-idp:GetUser` permission for the stream Lambda. Open the browser network tab for `/stream` status. |
| `Only PDF` / `no selectable text` errors | The file is not a standard text-layer PDF, is encrypted, has no text, or is >10 pages / >10 MB. Re-export from the source application; OCR is not supported. |
| Pre-signed upload fails from browser | S3 CORS on the files bucket must allow `PUT` with `Content-Type`; confirm the bucket policy/SSL settings and that the upload URL is <5 minutes old. Local mode uses `/api/local-uploads/` instead. |
| Runtime session id errors | API calls must include a session ID between 33 and 256 characters; the invoker builds `<conversationId>-<role>`. |
| Agent answer rejected / run failed | Inspect the Step Functions `FailRun` input and runtime logs; the validator re-asks once for policy-breaking buyer/supplier or malformed JSON, then fails the run safely without recording invalid terms. |
| Negotiation approval card shows "No agreement" | No accepted offer was produced inside the mandate. Approve is disabled; use Request changes to reopen with a revised target/quantity or Reject. |
| CloudFront 404 on `/api/...` | Verify API Gateway stage and resource path (`/api/...`) and the `/api/*` behavior's `RestApiOrigin`; confirm the Lambda permission/integration exists. |
