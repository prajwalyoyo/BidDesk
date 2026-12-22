"""AWS adapters for the service layer."""

from __future__ import annotations

import json
import os
import time
import uuid
from datetime import datetime, timezone

from backend.blobs import S3BlobStore
from backend.service import BidDeskService
from backend.store import DynamoStore

_runtime_clients: dict = {}


class AgentCoreInvoker:
    """Invoke one of the role-scoped AgentCore Runtime ZIP deployments."""

    def __init__(self, arns: dict[str, str], region: str | None = None, client=None):
        self.arns = arns
        self.region = region or os.getenv("AWS_REGION") or "us-east-1"
        self._client = client

    def _make_client(self):
        if self._client is None:
            import boto3
            from botocore.config import Config

            self._client = boto3.client(
                "bedrock-agentcore",
                region_name=self.region,
                config=Config(read_timeout=115, connect_timeout=8, retries={"total_max_attempts": 1}),
            )
        return self._client

    def invoke(self, role: str, payload: dict) -> dict:
        arn = self.arns.get(role)
        if not arn:
            raise RuntimeError(f"No runtime ARN configured for role {role}")
        conversation_id = payload.get("conversationId") or str(uuid.uuid4())
        session = f"{conversation_id}-{role}"[:120]
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        client = self._make_client()
        response = client.invoke_agent_runtime(
            agentRuntimeArn=arn,
            runtimeSessionId=session,
            contentType="application/json",
            accept="application/json",
            payload=body,
        )
        raw = response.get("response")
        if hasattr(raw, "read"):
            raw = raw.read()
        if isinstance(raw, (bytes, bytearray)):
            raw = raw.decode("utf-8", "replace")
        if isinstance(raw, str):
            raw = raw.strip()
            if not raw:
                raise RuntimeError("Agent runtime returned an empty response")
            parsed = json.loads(raw)
        else:
            parsed = raw
        if not isinstance(parsed, dict):
            raise RuntimeError("Agent runtime returned an unexpected response")
        # Some AgentCore SDK versions wrap a dict result under "result".
        if isinstance(parsed.get("result"), dict) and not ({"message", "action", "assistantMessage", "quote"} & set(parsed)):
            parsed = parsed["result"]
        return parsed


class StepFunctionsLauncher:
    def __init__(self, state_machine_arn: str | None = None, client=None):
        self.arn = state_machine_arn or os.getenv("FLOW")
        self._client = client

    def _make_client(self):
        if self._client is None:
            import boto3

            self._client = boto3.client("stepfunctions")
        return self._client

    def start(self, run_id: str) -> None:
        from botocore.exceptions import ClientError

        client = self._make_client()
        try:
            client.start_execution(stateMachineArn=self.arn, name="run-" + run_id, input=json.dumps({"runId": run_id}))
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ExecutionAlreadyExists":
                return
            raise


class TitanEmbedder:
    """Titan Text Embeddings V2 with an in-process cache for the small policy corpus."""

    def __init__(self, model_id: str | None = None, region: str | None = None, client=None):
        self.model_id = model_id or os.getenv("EMBED_MODEL") or "amazon.titan-embed-text-v2:0"
        self.region = region or os.getenv("AWS_REGION") or "us-east-1"
        self._client = client
        self._cache: dict[str, list[float]] = {}

    def _make_client(self):
        if self._client is None:
            import boto3

            self._client = boto3.client("bedrock-runtime", region_name=self.region)
        return self._client

    def __call__(self, text: str) -> list[float]:
        key = str(text)[:4000]
        if key in self._cache:
            return self._cache[key]
        response = self._make_client().invoke_model(
            modelId=self.model_id,
            body=json.dumps({"inputText": key}),
            contentType="application/json",
            accept="application/json",
        )
        body = response["body"]
        if hasattr(body, "read"):
            body = body.read()
        vector = json.loads(body)["embedding"]
        self._cache[key] = vector
        return vector


def memory_writer_from_env():
    """Best-effort AgentCore Memory writer for completed assistant turns."""

    def write(*, actor: str, session: str, user_text: str, assistant_text: str) -> None:
        memory_id = os.getenv("MEMORY_ID")
        if not (memory_id and actor and session and assistant_text):
            return
        try:
            import boto3

            client = boto3.client("bedrock-agentcore", region_name=os.getenv("AWS_REGION") or "us-east-1")

            def message(role, text):
                return {"conversational": {"role": role, "content": {"text": text}}}

            client.create_event(
                memoryId=memory_id,
                actorId=actor,
                sessionId=session,
                eventTimestamp=datetime.now(timezone.utc),
                payload=[message("USER", (user_text or "Conversation turn")[:1200]), message("ASSISTANT", assistant_text[:2400])],
            )
        except Exception as exc:
            print(json.dumps({"level": "WARN", "event": "memory_write_failed", "error": type(exc).__name__}))

    return write


def service_from_env(env=None, *, invoker: AgentCoreInvoker | None = None) -> BidDeskService:
    env = env or os.environ
    region = env.get("AWS_REGION") or env.get("AWS_DEFAULT_REGION") or "us-east-1"
    store = DynamoStore(env["TABLE"])
    private = DynamoStore(env.get("PRIVATE_TABLE") or env["TABLE"])
    blobs = S3BlobStore(env["BUCKET"], region=region)
    arns = {
        "assistant": env.get("RUNTIME_ASSISTANT", ""),
        "buyer": env.get("RUNTIME_BUYER", ""),
        "supplier": env.get("RUNTIME_SUPPLIER", ""),
    }
    invoker = invoker or AgentCoreInvoker(arns, region=region)
    launcher = StepFunctionsLauncher(env.get("FLOW"))
    embedder = TitanEmbedder(env.get("EMBED_MODEL"), region=region)
    return BidDeskService(
        store,
        blobs,
        invoker,
        launcher=launcher,
        private_store=private,
        embedder=embedder,
        memory_writer=memory_writer_from_env(),
    )
