import os

os.environ.setdefault("AWS_REGION", os.environ.get("AWS_DEFAULT_REGION", "us-east-1"))

from bedrock_agentcore.runtime import BedrockAgentCoreApp

from biddesk_agents.runtime import handle_payload

app = BedrockAgentCoreApp()


@app.entrypoint
def handle(payload):
    return handle_payload(payload)


if __name__ == "__main__":
    app.run()
