import os, sys, json, unittest, io, uuid
from pathlib import Path
from unittest.mock import Mock, patch

sys.path[:0] = [".", "functions", "layer/python", "runtime"]
os.environ.update(
    AWS_DEFAULT_REGION="us-east-1",
    AWS_ACCESS_KEY_ID="test",
    AWS_SECRET_ACCESS_KEY="test",
    AWS_SESSION_TOKEN="test",
    TABLE="Jobs",
    BUCKET="files",
    QUEUE="queue",
    FLOW="flow",
    MEMORY="memory",
    GUARD="guard",
    VERSION="1",
    RUNTIME="runtime",
)
from demo import offline
from domain import validate, clean, render
import worker, main


def example():
    return json.loads(Path("examples/request.json").read_text())


class Rules(unittest.TestCase):
    def test_sample(self):
        r = offline(example())
        self.assertEqual(r["proposal"]["ask"], 89300)
        self.assertEqual(r["proposal"]["supplier"], "Bay")
        self.assertEqual(r["ranking"][1]["excluded"], ["late"])
        self.assertEqual(r["ranking"][2]["excluded"], ["over budget"])
        self.assertNotIn("@", render(r))

    def test_review(self):
        r = offline(dict(example(), max_days=1))
        self.assertEqual(r["proposal"]["decision"], "REVIEW")
        self.assertNotIn("ask", r["proposal"])

    def test_volume(self):
        self.assertEqual(
            offline(dict(example(), quantity=99))["proposal"]["discount_pct"], 2
        )

    def test_invalid(self):
        for kw in [
            dict(quantity=True),
            dict(quotes=[]),
            dict(question=""),
            dict(documents=["a" * 601]),
            dict(other=1),
        ]:
            with self.assertRaises(ValueError):
                validate(dict(example(), **kw))

    def test_duplicate(self):
        data = example()
        data["quotes"][0]["supplier"] = "bay"
        with self.assertRaises(ValueError):
            validate(data)

    def test_redaction(self):
        self.assertEqual(clean("a@b.net +91 9876543210"), "[EMAIL] [PHONE]")

    def test_mcp(self):
        with main.market_client() as c:
            self.assertIn(
                "90000",
                c.call_tool_sync("test", "benchmark", {"quantity": 100})["content"][0][
                    "text"
                ],
            )

    def test_block(self):
        br = Mock()
        br.apply_guardrail.return_value = {"action": "GUARDRAIL_INTERVENED"}
        with self.assertRaises(ValueError):
            main.guard(br, "blocked", "INPUT")


class Pipeline(unittest.TestCase):
    def setUp(self):
        self.event = {
            "httpMethod": "POST",
            "body": json.dumps(example()),
            "requestContext": {"identity": {"userArn": "buyer"}},
        }
        self.ctx = Mock(aws_request_id="id", function_version="1")

    def test_invalid_api(self):
        self.assertEqual(
            worker.api(dict(self.event, body="{}"), self.ctx)["statusCode"], 400
        )

    @patch("worker.read", return_value={"actor": "other"})
    def test_isolation(self, read):
        event = dict(
            self.event, httpMethod="GET", pathParameters={"id": str(uuid.uuid4())}
        )
        self.assertEqual(worker.api(event, self.ctx)["statusCode"], 404)

    @patch("worker.boto3.client")
    @patch("worker.table")
    @patch("worker.s3")
    def test_pipeline(self, s3, table, client):
        objects = {}

        def store(Bucket, Key, Body, **kwargs):
            objects[Key] = Body

        s3.put_object.side_effect = store
        s3.get_object.side_effect = lambda Bucket, Key: {
            "Body": io.BytesIO(objects[Key])
        }
        response = worker.api(self.event, self.ctx)
        self.assertEqual(response["statusCode"], 202)
        job = json.loads(response["body"])["job"]
        self.assertNotIn(b"example.org", objects[job + "/input.json"])
        item = table.put_item.call_args.kwargs["Item"]
        table.get_item.return_value = {"Item": item}
        worker.start({"Records": [{"body": job}]}, self.ctx)
        self.assertEqual(
            client.return_value.start_execution.call_args.kwargs["name"], job
        )
        client.return_value.invoke_agent_runtime.return_value = {
            "response": io.BytesIO(json.dumps(offline(example())).encode())
        }
        worker.publish(worker.analyze({"job": job}, self.ctx), self.ctx)
        item["state"] = "DONE"
        output = worker.api(
            dict(self.event, httpMethod="GET", pathParameters={"id": job}), self.ctx
        )
        self.assertIn("89,300", output["body"])

    @patch("main.run_agents", return_value="Buyer draft [D1]")
    @patch("main.boto3.client")
    def test_runtime(self, client, agents):
        svc = client.return_value
        svc.apply_guardrail.return_value = {"action": "NONE"}
        svc.invoke_model.side_effect = lambda **kw: {
            "body": io.BytesIO(b'{"embedding":[1,2]}')
        }
        svc.list_events.return_value = {"events": []}
        svc.retrieve_memory_records.return_value = {"memoryRecordSummaries": []}
        output = main.handle(
            {"job": str(uuid.uuid4()), "actor": "buyer", "data": example()}
        )
        self.assertEqual(output["proposal"]["supplier"], "Bay")
        self.assertIn("90000", output["market"])
        svc.create_event.assert_called_once()
        self.assertEqual(len(output["sources"]), 2)


class Delegation(unittest.TestCase):
    def test_strands_loop(self):
        calls = []

        def converse(client, operation, args):
            self.assertEqual(operation, "Converse")
            self.assertIn("guardrailConfig", args)
            tools = args.get("toolConfig", {}).get("tools", [])
            if tools and len(args["messages"]) == 1:
                name = tools[0]["toolSpec"]["name"]
                calls.append(name)
                block = {"toolUse": dict(name=name, input={}, toolUseId="id_" + name)}
                stop = "tool_use"
            else:
                if tools:
                    self.assertEqual(
                        args["messages"][-1]["content"][0]["toolResult"].get(
                            "status", "success"
                        ),
                        "success",
                    )
                block = {"text": "draft"}
                stop = "end_turn"
            return dict(
                output={"message": dict(role="assistant", content=[block])},
                stopReason=stop,
                usage=dict(inputTokens=10, outputTokens=5, totalTokens=15),
                metrics=dict(latencyMs=1),
            )

        with (
            patch.dict(
                os.environ, AWS_REGION="us-east-1", MODEL="us.amazon.nova-2-lite-v1:0"
            ),
            patch("botocore.client.BaseClient._make_api_call", converse),
        ):
            self.assertIn(
                "draft", main.run_agents(dict(job="job", proposal={"ask": 89300}))
            )
        self.assertEqual(calls, ["negotiation_agent", "approved_terms"])

    @patch("worker.status")
    @patch("worker.read", return_value={"state": "QUEUED"})
    def test_recovery_drill(self, read, status):
        with (
            patch.dict(os.environ, DRILL="once"),
            self.assertRaisesRegex(RuntimeError, "Simulated"),
        ):
            worker.analyze({"job": "test"}, None)
        status.assert_called_with("test", "RETRY_TEST")
