# Demo, operations and release exercises

Use the PowerShell session from SETUP. Each client run creates a new paid job unless you supply --resume. Use the default stack settings below or preserve your approved overrides in cdk.json.

## Five-minute walkthrough for your lead

1. Show examples/request.json. Ask which supplier wins if the buyer looks only at price. Run python demo.py.
2. Submit the same input with client.py. Copy the UUID, open the matching Step Functions execution and show the two task boundaries. While it runs, explain why the caller gets HTTP 202.
3. Open the S3 job prefix. Show the masked input, two evidence scores, benchmark, memory counts and report. Check whether the agent cited actual clauses and correctly excluded both losing quotes. Only claim results you observed.
4. Show the per-agent durations and stop reasons. Change the deadline to 22 and the corresponding document text for a second run. Expect a different supplier, even with buyer history.
5. Show a previously captured recovery execution. Explain why the decision logic, identity checks and financial limits remain outside the model.

## Read evidence with the CLI

```powershell
$stack = aws cloudformation describe-stacks --stack-name BidDesk | ConvertFrom-Json
$o = @{}
$stack.Stacks[0].Outputs | ForEach-Object { $o[$_.OutputKey] = $_.OutputValue }
$job = Read-Host "Paste job UUID"
aws s3 ls "s3://$($o.FilesBucket)/$job/"
aws s3 cp "s3://$($o.FilesBucket)/$job/analysis.json" -
aws stepfunctions list-executions --state-machine-arn $o.FlowArn --max-results 5
aws logs tail "/aws/lambda/$($o.EntryName)" --since 30m
aws logs tail "/aws/lambda/$($o.AnalyzeName)" --since 30m
aws lambda list-aliases --function-name $o.EntryName
```

In CloudWatch Logs Insights select the runtime log group under /aws/bedrock-agentcore/runtimes/. Search by UUID. For JSON agent records run the following query. If your account wraps messages in another field, inspect a raw record first.

```
fields @timestamp, job, agent, ms, stop
| filter ispresent(agent)
| stats count(*) as calls, pct(ms, 95) as p95ms by agent, stop
```

CloudWatch alarms track API Lambda errors, failed executions and DLQ depth. They have no notification subscriptions. Inspect API Gateway 4XXError and 5XXError too, because handled HTTP errors can leave Lambda Errors at zero.

## Model and framework labs

Use two available, approved inference IDs. The second example profile may be unavailable in your account. These isolated experiments send fixed synthetic prompts directly to Bedrock without the application guardrail.

```powershell
& $py labs.py compare us.amazon.nova-2-lite-v1:0 us.amazon.nova-lite-v1:0
& $py labs.py chains us.amazon.nova-2-lite-v1:0
```

Compare exact answers 94000 and Bay, latency and token usage over several runs. Record model ID and median time. A correct answer with extra prose fails the strict format check. The LangChain fixed chain performs one prompt-to-model step. The ReAct-style agent can choose a tool, observe its output and respond. Look for the landed_price call and tool message. Report observable steps, without asking for hidden reasoning.

## Recovery and safety

```powershell
npx cdk deploy -c drill=once
& $py client.py
npx cdk deploy
& $py client.py --blocked
```

The first Evaluate attempt sets RETRY_TEST and throws. The next attempt sees that state and proceeds. Confirm the retry in the execution timeline and DONE in DynamoDB. Remove the drill flag before other labs. For the blocked request, inspect runtime logs for Guardrail intervention and confirm no report exists. FAILED alone does not prove a policy block. Check the input object for [EMAIL]. Set max_days to 1 in a separate file to verify human review without a proposal.

## Versions, deployment and rollback

The gateway resolves a stage variable at invocation. Each stage has permission for its own alias. Initially both aliases target the current entry Lambda. Use the numeric version captured before the change.

```powershell
$old = aws lambda get-alias --function-name $o.EntryName --name prod --query FunctionVersion --output text
npx cdk deploy -c release=two -c "prodVersion=$old"
aws lambda list-aliases --function-name $o.EntryName
& $py client.py
& $py client.py --stage Prod
# Promote after approval
npx cdk deploy -c release=two
# Rehearse rollback of prod only
npx cdk deploy -c release=two -c "prodVersion=$old"
& $py client.py --stage Prod
```

The RELEASE variable forces a new immutable version. Check the version in entry logs. Pinning prod rolls back the entry function only. Both stages share the state machine, resources and runtime. For a whole-stack rollback redeploy the last known good Git commit with the same context after reviewing cdk diff. CloudFormation normally rolls back failed updates. A failed post-deployment smoke test requires a separate rollback decision. Avoid simultaneous manual and pipeline deployments.

## Packaging and concurrency

The default functions use CDK local code assets packaged as ZIPs in bootstrap S3. Inspect the generated Lambda Code.S3Key and Layers in cdk.out/BidDesk.template.json. For the container variant deploy with `npx cdk deploy -c container=true`. Check Publish PackageType Image and repeat the smoke test. The optional publisher image is AMD64, while AgentCore is ARM64. To cap entry concurrency try `npx cdk deploy -c concurrency=3` only with spare regional quota. Compare cold=true on first use with warm requests and CloudWatch REPORT Init Duration. SDK clients are reused at module scope. Reserved concurrency limits throughput and does not prewarm environments.

## GitHub Actions

Create a private approved repository with the contents of BidDesk at its root, including .github. The test job runs on pull requests and pushes to main. Deploy is opt-in. Ask the sandbox owner for an OIDC role trusted for the repository environment with audience sts.amazonaws.com and subject repo:OWNER/REPO:environment:sandbox. Limit it to the required CDK roles and smoke-test permissions. Restrict the sandbox environment to main and configure reviewers as appropriate. Bootstrap first.

Set repository variables AWS_REGION, DEPLOY_ROLE_ARN and DEPLOY_ENABLED=true. Push to main or run the workflow manually on main. The deploy job uses temporary credentials, QEMU, CDK and a signed smoke test. Disable DEPLOY_ENABLED when finished. Credentials and account-specific trust policies are excluded from the project.

## Troubleshooting

| Symptom | Check |
|---|---|
| 403 or expired token | Refresh SSO, check region, clock, execute-api permission, stage and method |
| 404 after re-login | Compare the current caller ARN with the original role session |
| Persistent QUEUED | Inspect starter logs, source mapping and DeadUrl. Redrive after fixing permissions |
| Runtime image fails | Check linux/arm64, local /ping, ECR pull permissions, container logs and image manifest |
| Bedrock access denied | Test verify.py and check the runtime role separately, including inference destinations and guardrail permissions |
| Memory creation rejected | Check regional episodic support, naming conflicts and permissions for managed strategies |
| Unknown boto3 service in Lambda | Check bundled SDK version. Package current boto3 with dependencies in layer/python using a Linux build environment |
| Publisher timeout | Check subnet route tables for both gateway endpoints, security group egress and resource policies |
| Stuck RUNNING or FAILED | Inspect the first failed task and runtime logs. Fix the cause, resubmit a new job and record both IDs |
| Bootstrap or IAM denied | Use the existing sanctioned bootstrap and deployment roles. Avoid widening personal privileges |
