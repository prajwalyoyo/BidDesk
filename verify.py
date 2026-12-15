"""Check sandbox identity and synthetic inference before deploying."""

import boto3, json, sys

s = boto3.Session()
if not s.region_name:
    raise SystemExit("Set AWS_DEFAULT_REGION")
print(s.region_name, s.client("sts").get_caller_identity()["Arn"])
control = s.client("bedrock-agentcore-control")
control.list_agent_runtimes(maxResults=1)
control.list_memories(maxResults=1)
br = s.client("bedrock-runtime")
model = sys.argv[1] if len(sys.argv) > 1 else "us.amazon.nova-2-lite-v1:0"
print(
    model,
    br.converse(
        modelId=model,
        messages=[{"role": "user", "content": [{"text": "Reply OK"}]}],
        inferenceConfig={"maxTokens": 32},
    )["stopReason"],
)
res = br.invoke_model(
    modelId="amazon.titan-embed-text-v2:0",
    body=json.dumps({"inputText": "delivery deadline"}),
)
print("Titan dimensions", len(json.load(res["body"])["embedding"]))
