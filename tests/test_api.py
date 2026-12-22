import base64
import io
import json
import unittest
from unittest.mock import Mock, patch

from tests.helpers import (
    SAMPLE_REQUEST,
    cleanup,
    make_hold_service,
    make_sync_service,
    make_thread_service,
    quote_bytes,
    wait_idle,
)

from backend import api, stream, workers
from backend.aws import AgentCoreInvoker, StepFunctionsLauncher, TitanEmbedder
from backend.local import create_app


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def fake_jwt(payload: dict) -> str:
    header = b64url(json.dumps({"alg": "RS256", "typ": "JWT", "kid": "k1"}).encode())
    body = b64url(json.dumps(payload).encode())
    return f"{header}.{body}.signature"


class FakeStream:
    def __init__(self):
        self.data = bytearray()

    def write(self, value: bytes):
        self.data.extend(value)

    def flush(self):
        pass


class LocalAppTests(unittest.TestCase):
    def setUp(self):
        self.service, self.blobs, self.engine, self.store, self.agents, self.tmp = make_sync_service()
        self.app = create_app(self.service, self.blobs, static_dir=self.tmp / "no-web-build")
        from fastapi.testclient import TestClient

        self.client = TestClient(self.app)

    def tearDown(self):
        cleanup(self.tmp)

    def test_config_root_and_conversation_flow(self):
        config = self.client.get("/api/config")
        self.assertEqual(config.status_code, 200)
        self.assertEqual(config.json()["authMode"], "local")
        self.assertEqual(config.json()["streamUrl"], "/stream")
        self.assertIn("BidDesk backend is running", self.client.get("/").text)

        created = self.client.post("/api/conversations", json={})
        self.assertEqual(created.status_code, 201)
        cid = created.json()["conversation"]["conversationId"]
        listed = self.client.get("/api/conversations").json()["conversations"]
        self.assertEqual([item["conversationId"] for item in listed], [cid])

        sent = self.client.post(
            f"/api/conversations/{cid}/messages",
            json={"text": SAMPLE_REQUEST, "idempotencyKey": "local-key-1"},
        )
        self.assertEqual(sent.status_code, 202)
        run_id = sent.json()["runId"]
        # Sync launcher finished the run inside the request; replaying SSE from zero closes immediately.
        sse = self.client.get(f"/stream?conversationId={cid}&after=0&runId={run_id}")
        self.assertEqual(sse.status_code, 200)
        self.assertTrue(sse.headers["content-type"].startswith("text/event-stream"))
        self.assertIn("event: user_message", sse.text)
        self.assertIn("event: run_completed", sse.text)

        detail = self.client.get(f"/api/conversations/{cid}").json()
        self.assertEqual(len(detail["events"]), 6)
        self.assertEqual(detail["conversation"]["phase"], "collecting")
        self.assertEqual(detail["conversation"]["requirements"]["quantity"], 100)
        self.assertEqual(detail["conversation"]["requirements"]["budget"], 4_500_000)
        self.assertEqual(detail["conversation"]["requirements"]["maxDays"], 14)
        self.assertNotIn("activeRunId", detail["conversation"])

        bad = self.client.post(f"/api/conversations/{cid}/messages", content=b"{not-json", headers={"Content-Type": "application/json"})
        self.assertEqual(bad.status_code, 400)
        self.assertIn("valid JSON", bad.json()["error"])

    def test_upload_extract_confirm_simulation_and_reports_over_http(self):
        cid = self.client.post("/api/conversations", json={}).json()["conversation"]["conversationId"]
        self.assertEqual(
            self.client.post(f"/api/conversations/{cid}/messages", json={"text": SAMPLE_REQUEST}).status_code, 202
        )

        ticket = self.client.post(
            f"/api/conversations/{cid}/uploads", json={"filename": "bay.pdf", "contentType": "application/pdf"}
        )
        self.assertEqual(ticket.status_code, 201)
        payload = ticket.json()
        self.assertIn("/api/local-uploads/", payload["uploadUrl"])
        self.assertEqual(payload["method"], "PUT")

        # Missing upload -> clear 400 from extract.
        missing = self.client.post(f"/api/conversations/{cid}/uploads/{payload['uploadId']}/extract", json={})
        self.assertEqual(missing.status_code, 400)
        self.assertIn("Upload the PDF", missing.json()["error"])

        uploaded = self.client.put(payload["uploadUrl"], content=quote_bytes("bay"), headers={"Content-Type": "application/pdf"})
        self.assertEqual(uploaded.status_code, 200)
        extracted = self.client.post(f"/api/conversations/{cid}/uploads/{payload['uploadId']}/extract", json={})
        self.assertEqual(extracted.status_code, 200)
        draft = extracted.json()["quoteDraft"]
        self.assertEqual(draft["supplier"], "Bay Technologies")
        self.assertEqual(draft["unit"], 41_000)

        rejected = self.client.post(
            f"/api/conversations/{cid}/uploads/{payload['uploadId']}/confirm",
            json={"quote": dict(draft, unit=0), "autoAnalyze": False},
        )
        self.assertEqual(rejected.status_code, 400)
        confirmed = self.client.post(
            f"/api/conversations/{cid}/uploads/{payload['uploadId']}/confirm",
            json={"quote": draft, "autoAnalyze": True},
        )
        self.assertEqual(confirmed.status_code, 201)
        quote_id = confirmed.json()["quote"]["quoteId"]
        # The agent run launched by confirmation completes synchronously with SyncLauncher.
        detail = self.client.get(f"/api/conversations/{cid}").json()
        self.assertEqual(len(detail["conversation"]["quotes"]), 1)
        self.assertEqual(detail["conversation"]["phase"], "quotes_ready")
        self.assertNotIn("activeRunId", detail["conversation"])
        messages = [e["payload"]["content"] for e in detail["events"] if e["type"] == "assistant_message"]
        self.assertIn("best eligible option", messages[-1])

        simulation = self.client.get(f"/api/conversations/{cid}/quotes/{quote_id}/simulation")
        self.assertEqual(simulation.status_code, 200)
        self.assertEqual(simulation.json()["profile"]["maxDiscountPct"], 4)
        updated = self.client.put(
            f"/api/conversations/{cid}/quotes/{quote_id}/simulation",
            json={"profile": {"maxDiscountPct": 5, "maxRounds": 3}},
        )
        self.assertEqual(updated.status_code, 200)
        self.assertEqual(updated.json()["profile"]["maxDiscountPct"], 5)
        bad_update = self.client.put(
            f"/api/conversations/{cid}/quotes/{quote_id}/simulation", json={"profile": {"maxQty": 9999}}
        )
        self.assertEqual(bad_update.status_code, 400)

        runs = [e["runId"] for e in detail["events"] if e["type"] == "run_completed"]
        comparison_run = runs[-1]
        missing_report = self.client.get(f"/api/runs/{comparison_run}/report?kind=final")
        self.assertEqual(missing_report.status_code, 404)
        run = self.client.get(f"/api/runs/{comparison_run}")
        self.assertEqual(run.status_code, 200)
        self.assertEqual(run.json()["run"]["status"], "completed")

    def test_http_errors_for_missing_resources(self):
        missing = self.client.get("/api/conversations/does-not-exist")
        self.assertEqual(missing.status_code, 404)
        self.assertEqual(self.client.delete("/api/conversations/does-not-exist").status_code, 404)
        self.assertEqual(self.client.get("/api/nope").status_code, 404)
        self.assertEqual(self.client.delete("/api/config").status_code, 405)

    def test_delete_conversation(self):
        cid = self.client.post("/api/conversations", json={}).json()["conversation"]["conversationId"]
        deleted = self.client.delete(f"/api/conversations/{cid}")
        self.assertEqual(deleted.status_code, 200)
        self.assertEqual(self.client.get(f"/api/conversations/{cid}").status_code, 404)
        self.assertEqual(self.client.get("/api/conversations").json()["conversations"], [])


class LambdaHandlerTests(unittest.TestCase):
    def setUp(self):
        self.service, self.blobs, self.engine, self.store, self.agents, self.tmp = make_sync_service()
        api.set_service_for_tests(self.service)

    def tearDown(self):
        api.set_service_for_tests(None)
        cleanup(self.tmp)

    def event(self, method="GET", path="/api/conversations", body=None, owner="cognito-user-1"):
        return {
            "httpMethod": method,
            "path": path,
            "body": json.dumps(body) if body is not None else None,
            "isBase64Encoded": False,
            "headers": {},
            "queryStringParameters": None,
            "requestContext": {"authorizer": {"claims": {"sub": owner}}} if owner else {},
        }

    def test_api_gateway_event_flow_and_auth(self):
        context = Mock(aws_request_id="req-1", function_version="1")
        no_auth = api.handler(self.event(owner=None), context)
        self.assertEqual(no_auth["statusCode"], 401)
        self.assertEqual(json.loads(no_auth["body"])["error"], "Authentication is required.")

        created = api.handler(self.event("POST", body={}), context)
        self.assertEqual(created["statusCode"], 201)
        cid = json.loads(created["body"])["conversation"]["conversationId"]

        sent = api.handler(
            self.event(
                "POST",
                f"/api/conversations/{cid}/messages",
                {"text": SAMPLE_REQUEST, "idempotencyKey": "lambda-key"},
            ),
            context,
        )
        self.assertEqual(sent["statusCode"], 202)
        self.assertIn("runId", json.loads(sent["body"]))

        fetched = api.handler(self.event("GET", f"/api/conversations/{cid}"), context)
        self.assertEqual(fetched["statusCode"], 200)
        self.assertEqual(fetched["headers"]["Cache-Control"], "no-store")
        self.assertTrue(any(e["type"] == "assistant_message" for e in json.loads(fetched["body"])["events"]))

        # Another Cognito subject sees a 404, not the conversation.
        foreign = api.handler(self.event("GET", f"/api/conversations/{cid}", owner="cognito-user-2"), context)
        self.assertEqual(foreign["statusCode"], 404)

        invalid = api.handler(self.event("POST", "/api/conversations", body={"title": 7}), context)
        self.assertEqual(invalid["statusCode"], 400)
        self.assertIn("error", json.loads(invalid["body"]))

        config = api.handler(self.event("GET", "/api/config", owner=None), context)
        self.assertEqual(config["statusCode"], 200)
        self.assertIn("authMode", json.loads(config["body"]))

        import os

        with patch.dict(os.environ, AUTH_MODE="local"):
            local_config = api.handler(self.event("GET", "/api/config", owner=None), context)
            self.assertEqual(json.loads(local_config["body"])["authMode"], "local")

    def test_cors_headers_not_needed_but_security_headers_present(self):
        response = api.handler(self.event("GET", "/api/conversations"), Mock(aws_request_id="r"))
        self.assertEqual(response["headers"]["X-Content-Type-Options"], "nosniff")
        self.assertEqual(response["headers"]["Content-Type"], "application/json; charset=utf-8")


class WorkerHandlerTests(unittest.TestCase):
    def setUp(self):
        self.service, self.blobs, self.engine, self.store, self.agents, self.launcher, self.tmp = make_hold_service()
        workers.set_engine_for_tests(self.engine)

    def tearDown(self):
        workers.set_engine_for_tests(None)
        cleanup(self.tmp)

    def test_worker_functions_call_the_same_engine(self):
        owner = "worker-owner"
        cid = self.service.create_conversation(owner)["conversationId"]
        sent = self.service.post_message(owner, cid, SAMPLE_REQUEST)
        result = workers.plan({"runId": sent["runId"]}, None)
        self.assertEqual(result, {"runId": sent["runId"], "negotiate": False})
        detail = self.service.get_conversation_detail(owner, cid)
        self.assertEqual(service_phase(detail), "collecting")
        self.assertNotIn("activeRunId", detail["conversation"])
        with self.assertRaises(ValueError):
            workers.plan({}, None)
        failed = workers.fail_run({"runId": sent["runId"]}, None)
        self.assertEqual(failed, {"runId": sent["runId"]})

    def test_worker_failure_step_marks_run_failed(self):
        owner = "worker-owner"
        cid = self.service.create_conversation(owner)["conversationId"]
        sent = self.service.post_message(owner, cid, SAMPLE_REQUEST)
        # Simulate Step Functions catching Plan and invoking FailRun with the error merged in.
        workers.fail_run({"runId": sent["runId"], "error": {"Error": "Lambda.Unknown"}}, None)
        run = self.service._get_run(sent["runId"])
        self.assertEqual(run["status"], "failed")
        detail = self.service.get_conversation_detail(owner, cid)
        self.assertNotIn("activeRunId", detail["conversation"])
        self.assertEqual([e["type"] for e in detail["events"]][-1], "run_failed")


def service_phase(detail):
    return detail["conversation"]["phase"]


class StreamAuthTests(unittest.TestCase):
    def setUp(self):
        stream._owner_cache.clear()
        self.service, self.blobs, self.engine, self.store, self.agents, self.tmp = make_sync_service()
        stream.set_service_for_tests(self.service)

    def tearDown(self):
        stream.set_service_for_tests(None)
        stream._owner_cache.clear()
        cleanup(self.tmp)

    def test_access_token_validation_uses_cognito_get_user_and_cache(self):
        token = fake_jwt({"sub": "sub-123", "token_use": "access", "username": "buyer"})
        fake = Mock()
        fake.get_user.return_value = {"Username": "buyer"}
        with patch("boto3.client", return_value=fake) as factory:
            self.assertEqual(stream.owner_from_access_token(token), "sub-123")
            self.assertEqual(stream.owner_from_access_token(token), "sub-123")
            self.assertEqual(factory.call_count, 1)
            fake.get_user.assert_called_once_with(AccessToken=token)

        id_token = fake_jwt({"sub": "sub-123", "token_use": "id"})
        with patch("boto3.client", return_value=fake):
            with self.assertRaises(ValueError):
                stream.owner_from_access_token(id_token)
        with self.assertRaises(ValueError):
            stream.owner_from_access_token("short")
        with self.assertRaises(ValueError):
            stream.decode_jwt_payload("not-a-jwt")

    def test_stream_impl_rejects_missing_auth_and_missing_parameters(self):
        out = FakeStream()
        stream._stream_impl({"requestContext": {"http": {"method": "GET"}}, "headers": {}}, None, out)
        self.assertIn(b"Authentication is required", bytes(out.data))

        out = FakeStream()
        with patch.object(stream, "owner_from_access_token", return_value="owner-1"):
            stream._stream_impl(
                {
                    "requestContext": {"http": {"method": "GET"}},
                    "headers": {"Authorization": "Bearer opaque-token"},
                    "queryStringParameters": {},
                },
                None,
                out,
            )
        self.assertIn(b"conversationId is required", bytes(out.data))

    def test_stream_impl_emits_owned_conversation_and_rejects_other_owner(self):
        cid = self.service.create_conversation("owner-1")["conversationId"]
        sent = self.service.post_message("owner-1", cid, SAMPLE_REQUEST)
        event = {
            "requestContext": {"http": {"method": "GET"}},
            "headers": {"authorization": "Bearer token"},
            "queryStringParameters": {"conversationId": cid, "after": "0", "runId": sent["runId"]},
        }
        out = FakeStream()
        with patch.object(stream, "owner_from_access_token", return_value="owner-1"):
            stream._stream_impl(event, None, out)
        text = bytes(out.data).decode("utf-8")
        self.assertIn("event: user_message", text)
        self.assertIn("event: run_completed", text)
        self.assertTrue(text.rstrip().endswith("}"))

        foreign = FakeStream()
        with patch.object(stream, "owner_from_access_token", return_value="owner-2"):
            stream._stream_impl(event, None, foreign)
        self.assertIn(b"Conversation not found", bytes(foreign.data))

        preflight = FakeStream()
        stream._stream_impl({"requestContext": {"http": {"method": "OPTIONS"}}}, None, preflight)
        self.assertEqual(bytes(preflight.data), b"")

    def test_threaded_service_streams_events_as_they_arrive(self):
        service, _blobs, _engine, _store, _launcher, tmp = make_thread_service(delay=0.01)
        try:
            cid = service.create_conversation("owner-t")["conversationId"]
            sent = service.post_message("owner-t", cid, SAMPLE_REQUEST)
            chunks = list(service.stream_events("owner-t", cid, after=0, run_id=sent["runId"], max_seconds=8))
            self.assertGreaterEqual(len(chunks), 4)
            self.assertTrue(any("event: run_completed" in chunk for chunk in chunks))
            self.assertFalse(any("event: user_message" in chunk for chunk in chunks[1:]))
            wait_idle(service, "owner-t", cid)
        finally:
            cleanup(tmp)


class AwsAdapterTests(unittest.TestCase):
    def test_agentcore_invoker_parses_response_and_unwraps_result(self):
        client = Mock()
        client.invoke_agent_runtime.return_value = {"response": io.BytesIO(json.dumps({"message": "ok", "count": 2}).encode())}
        invoker = AgentCoreInvoker({"buyer": "arn:buyer", "assistant": "arn:assistant"}, region="us-east-1", client=client)
        result = invoker.invoke("buyer", {"flow": "buyer_turn", "conversationId": "c" * 36, "role": "buyer"})
        self.assertEqual(result, {"message": "ok", "count": 2})
        kwargs = client.invoke_agent_runtime.call_args.kwargs
        self.assertEqual(kwargs["agentRuntimeArn"], "arn:buyer")
        self.assertEqual(kwargs["accept"], "application/json")
        self.assertEqual(kwargs["contentType"], "application/json")
        self.assertGreaterEqual(len(kwargs["runtimeSessionId"]), 33)
        self.assertLessEqual(len(kwargs["runtimeSessionId"]), 256)
        self.assertEqual(json.loads(kwargs["payload"])["role"], "buyer")

        client.invoke_agent_runtime.return_value = {"response": io.BytesIO(json.dumps({"result": {"action": "offer", "message": "x"}}).encode())}
        self.assertEqual(invoker.invoke("buyer", {"conversationId": "conv-buyer"})["action"], "offer")

        with self.assertRaises(RuntimeError):
            invoker.invoke("supplier", {"conversationId": "conv-supplier"})
        client.invoke_agent_runtime.return_value = {"response": io.BytesIO(b"not json")}
        with self.assertRaises(ValueError):
            invoker.invoke("assistant", {"conversationId": "conv-assistant"})

    def test_step_functions_launcher_is_idempotent_on_duplicate_execution(self):
        from botocore.exceptions import ClientError

        client = Mock()
        launcher = StepFunctionsLauncher("arn:flow", client=client)
        launcher.start("abc-123")
        kwargs = client.start_execution.call_args.kwargs
        self.assertEqual(kwargs["stateMachineArn"], "arn:flow")
        self.assertEqual(kwargs["name"], "run-abc-123")
        self.assertEqual(json.loads(kwargs["input"]), {"runId": "abc-123"})

        client.start_execution.side_effect = ClientError(
            {"Error": {"Code": "ExecutionAlreadyExists", "Message": "exists"}}, "StartExecution"
        )
        launcher.start("abc-123")  # duplicate delivery is absorbed

        client.start_execution.side_effect = ClientError(
            {"Error": {"Code": "AccessDeniedException", "Message": "denied"}}, "StartExecution"
        )
        with self.assertRaises(ClientError):
            launcher.start("def-456")

    def test_titan_embedder_caches(self):
        client = Mock()
        client.invoke_model.return_value = {"body": io.BytesIO(json.dumps({"embedding": [1.0, 2.0, 3.0]}).encode())}
        embedder = TitanEmbedder("amazon.titan-embed-text-v2:0", region="us-east-1", client=client)
        self.assertEqual(embedder("delivered cost"), [1.0, 2.0, 3.0])
        self.assertEqual(embedder("delivered cost"), [1.0, 2.0, 3.0])
        self.assertEqual(client.invoke_model.call_count, 1)
        self.assertEqual(client.invoke_model.call_args.kwargs["modelId"], "amazon.titan-embed-text-v2:0")


if __name__ == "__main__":
    unittest.main()
