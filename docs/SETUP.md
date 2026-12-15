# Windows deployment guide

Run from the extracted folder containing infra.js. Keep the folder outside OneDrive if file locking interferes. Use an approved Python 3.12 installation, Node 22 or 24, AWS CLI v2 and Git. Docker Desktop with Linux containers and ARM64 build support is needed for the AgentCore image. If corporate policy prevents Docker on your laptop, use the approved GitHub runner path in LABS after an administrator bootstraps the region.

## 1 · Local rehearsal

```powershell
python --version
node --version
aws --version
python demo.py
python -m venv .venv
$py = ".\.venv\Scripts\python.exe"
& $py -m pip install -r requirements.txt
& $py -m pip check
npm ci
& $py -m unittest discover -s tests -v
npx cdk synth --quiet -c private=false
```

If python is a different version use `py -3.12 -m venv .venv`. Use npm.cmd and npx.cmd if PowerShell blocks .ps1 files. Reassign $py after reopening the terminal. The last command tests the VPC-free template only. Local tests install dummy credentials inside the test process. They never submit an order or invoke paid APIs.

## 2 · Confirm the sandbox

Use the profile your company supplied. Replace sandbox and us-east-1 below. For IAM Identity Center use `aws configure sso --profile sandbox` only if the profile does not already exist, then log in. For temporary environment credentials skip the profile and SSO lines. Never put keys in Git or the Docker context.

```powershell
$env:AWS_PROFILE = "sandbox"
aws sso login --profile sandbox
$env:AWS_DEFAULT_REGION = "us-east-1"
$env:AWS_REGION = $env:AWS_DEFAULT_REGION
aws sts get-caller-identity
$account = aws sts get-caller-identity --query Account --output text
docker version
docker buildx inspect --bootstrap
& $py verify.py
```

Check the account ID against your sandbox. Confirm linux/arm64 appears under Platforms. verify.py makes two small paid calls and lists AgentCore runtimes and memories. A list denial may be separate from runtime permissions. Confirm the region supports Runtime, semantic and episodic Memory, Bedrock Guardrails, Titan Text Embeddings V2 and the selected chat model with tool use. The default US inference profile can route across US regions. Confirm company data-residency rules before using it. For another approved profile run `& $py verify.py $model` with its actual ID and add `-c "model=$model"` to CDK commands. The model identifier must also match the runtime IAM resources in infra.js.

The sandbox deployer needs CDK bootstrap access or permission to assume its deployment roles, ECR asset publishing, IAM role creation and PassRole, CloudFormation, Lambda, API Gateway, S3, DynamoDB, SQS, Step Functions, EC2 networking, CloudWatch, Bedrock and AgentCore provisioning. Check any service control policy, mandatory permissions boundary or required tags with the sandbox owner. The client needs cloudformation:DescribeStacks and execute-api:Invoke on this API. The runtime and Lambda execution permissions are created separately by CDK. No administrator policy is bundled.

## 3 · Deploy

Check whether CDKToolkit already exists. Bootstrap only if needed and allowed. Bootstrap creates shared account resources.

```powershell
aws cloudformation describe-stacks --stack-name CDKToolkit --query "Stacks[0].StackStatus"
# Only if there is no bootstrap stack and the sandbox permits it
npx cdk bootstrap "aws://$account/$env:AWS_DEFAULT_REGION"
```

```powershell
npx cdk synth --quiet
npx cdk diff
npx cdk deploy
aws cloudformation describe-stacks --stack-name BidDesk --query "Stacks[0].Outputs" --output table
```

Review IAM and replacement changes before accepting. Use one stack per account/region with these fixed names. The default includes a VPC with isolated subnets, no NAT and S3/DynamoDB gateway endpoints. If VPC creation is denied, append `-c private=false` consistently to synth, diff and deploy. Mark the private networking exercise pending. To persist overrides for CI, set the corresponding string keys in the context object of cdk.json. Keep each subsequent deploy consistent.

CDK builds the ARM64 image and pushes it to bootstrap ECR. If the runtime cannot start, isolate the build locally with the following command. A local image run needs no credentials for the health endpoint.

```powershell
docker buildx build --platform linux/arm64 --provenance=false --load -f runtime/Dockerfile -t biddesk-agent .
docker run --rm -p 127.0.0.1:8080:8080 biddesk-agent
# In another terminal
curl.exe http://127.0.0.1:8080/ping
```

If a registry rejects an image index, set `$env:BUILDX_NO_DEFAULT_ATTESTATIONS="1"` before rebuilding with CDK. Do not copy credentials into an image.

## 4 · Signed smoke test

```powershell
& $py client.py
& $py client.py --stage Prod
```

Each run checks HTTP 400 on an empty object, submits the example with SigV4, prints the job UUID, polls and checks the target and email removal. Expect QUEUED, RUNNING and DONE, possibly skipping intermediate states. Save the job ID. Resume with `& $py client.py --resume YOUR-UUID` using the same caller ARN. A direct browser request will generally return 403. Use `--file examples/alternate.json` for custom synthetic data. The client reads stack outputs automatically.

## 5 · Clean up

Collect sanitized evidence first. Stop CI deployments, then run the command below only for your disposable BidDesk stack. This deletes the training bucket contents, job table and stack resources.

```powershell
npx cdk destroy BidDesk
```

Check CloudFormation deletion status, log groups, retained versions and bootstrap ECR/S3 assets. Some logs and assets may remain billable. Follow the sandbox retention policy. Leave shared CDKToolkit resources alone.
