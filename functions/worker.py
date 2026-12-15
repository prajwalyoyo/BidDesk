import os, json, uuid, hashlib, time
import boto3
from botocore.config import Config
from botocore.exceptions import ClientError
from domain import validate, render

env = os.environ
table = boto3.resource("dynamodb").Table(env["TABLE"])
s3 = boto3.client("s3")
cold = True


def read(job):
    return table.get_item(Key={"job": job}, ConsistentRead=True).get("Item")


def status(job, state):
    table.update_item(
        Key={"job": job},
        UpdateExpression="SET #s=:s",
        ExpressionAttributeNames={"#s": "state"},
        ExpressionAttributeValues={":s": state},
    )


def response(code, data):
    return dict(
        statusCode=code,
        headers={"Content-Type": "application/json"},
        body=json.dumps(data),
    )


def api(event, ctx):
    global cold
    print(
        json.dumps(
            dict(request=ctx.aws_request_id, cold=cold, version=ctx.function_version)
        )
    )
    cold = False
    identity = event["requestContext"]["identity"]["userArn"]
    actor = hashlib.sha256(identity.encode()).hexdigest()[:32]
    try:
        if event["httpMethod"] == "POST":
            data = validate(json.loads(event["body"]))
            job = str(uuid.uuid4())
            s3.put_object(
                Bucket=env["BUCKET"],
                Key=job + "/input.json",
                Body=json.dumps(data).encode(),
            )
            table.put_item(
                Item=dict(
                    job=job,
                    actor=actor,
                    state="QUEUED",
                    expires=int(time.time()) + 604800,
                )
            )
            try:
                boto3.client("sqs").send_message(QueueUrl=env["QUEUE"], MessageBody=job)
            except ClientError:
                status(job, "QUEUE_ERROR")
                return response(503, dict(job=job, state="QUEUE_ERROR"))
            return response(202, dict(job=job))
        job = str(uuid.UUID(event["pathParameters"]["id"]))
        item = read(job)
        if not item or item["actor"] != actor:
            return response(404, {"error": "Unknown job"})
        out = dict(job=job, state=item["state"])
        if item["state"] == "DONE":
            out["report"] = (
                s3.get_object(Bucket=env["BUCKET"], Key=job + "/report.md")["Body"]
                .read()
                .decode()
            )
        return response(200, out)
    except (ValueError, TypeError, KeyError):
        return response(400, {"error": "Check request schema"})
    except ClientError as exc:
        print(exc.response["Error"]["Code"])
        return response(503, {"error": "AWS dependency unavailable"})


def start(event, ctx):
    client = boto3.client("stepfunctions")
    for record in event["Records"]:
        job = str(uuid.UUID(record["body"]))
        try:
            client.start_execution(
                stateMachineArn=env["FLOW"], name=job, input=json.dumps({"job": job})
            )
        except client.exceptions.ExecutionAlreadyExists:
            pass


def analyze(event, ctx):
    job = event["job"]
    if env.get("DRILL") == "once" and read(job)["state"] == "QUEUED":
        status(job, "RETRY_TEST")
        raise RuntimeError("Simulated transient error")
    status(job, "RUNNING")
    data = json.load(
        s3.get_object(Bucket=env["BUCKET"], Key=job + "/input.json")["Body"]
    )
    client = boto3.client(
        "bedrock-agentcore",
        config=Config(read_timeout=245, retries={"total_max_attempts": 1}),
    )
    res = client.invoke_agent_runtime(
        agentRuntimeArn=env["RUNTIME"],
        runtimeSessionId=str(uuid.uuid4()),
        contentType="application/json",
        accept="application/json",
        payload=json.dumps(dict(job=job, data=data, actor=read(job)["actor"])).encode(),
    )
    result = json.load(res["response"])
    if (
        not isinstance(result, dict)
        or not {"notes", "proposal", "ranking", "sources"} <= result.keys()
    ):
        raise RuntimeError("Unexpected runtime response")
    s3.put_object(
        Bucket=env["BUCKET"],
        Key=job + "/analysis.json",
        Body=json.dumps(result).encode(),
    )
    return {"job": job}


def publish(event, ctx):
    job = event["job"]
    result = json.load(
        s3.get_object(Bucket=env["BUCKET"], Key=job + "/analysis.json")["Body"]
    )
    s3.put_object(
        Bucket=env["BUCKET"],
        Key=job + "/report.md",
        Body=render(result).encode(),
        ContentType="text/markdown",
    )
    status(job, "DONE")
    print(json.dumps(dict(job=job, state="DONE")))
    return {"job": job}


def failed(event, ctx):
    status(event["job"], "FAILED")
    print(
        json.dumps(
            dict(
                job=event["job"],
                state="FAILED",
                kind=event.get("error", {}).get("Error"),
            )
        )
    )
    return {"job": event["job"]}
