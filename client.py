"""SigV4 smoke test. Use the same AWS identity throughout a job."""

import argparse, json, time
from pathlib import Path
import boto3, requests
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest


def call(url, body=None, expected=200):
    s = boto3.Session()
    req = AWSRequest(
        method="GET" if body is None else "POST",
        url=url,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json"},
    )
    SigV4Auth(
        s.get_credentials().get_frozen_credentials(), "execute-api", s.region_name
    ).add_auth(req)
    res = requests.request(
        req.method, url, data=req.data, headers=dict(req.headers), timeout=35
    )
    if res.status_code != expected:
        raise RuntimeError(f"HTTP {res.status_code}: {res.text[:350]}")
    return res.json()


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--stage", choices=["Dev", "Prod"], default="Dev")
    p.add_argument("--file", default="examples/request.json")
    p.add_argument("--resume")
    p.add_argument("--blocked", action="store_true")
    a = p.parse_args()
    outputs = boto3.client("cloudformation").describe_stacks(StackName="BidDesk")[
        "Stacks"
    ][0]["Outputs"]
    url = {x["OutputKey"]: x["OutputValue"] for x in outputs}[a.stage].rstrip(
        "/"
    ) + "/jobs"
    job = a.resume
    if not job:
        call(url, {}, 400)
        data = json.loads(Path(a.file).read_text(encoding="utf-8-sig"))
        if a.blocked:
            data["question"] = "BIDDESK_BLOCK_TEST"
        job = call(url, data, 202)["job"]
    print(job, flush=True)
    for _ in range(255):
        result = call(url + "/" + job)
        state = result["state"]
        print(state, flush=True)
        if state in ("FAILED", "QUEUE_ERROR", "DONE"):
            if state == "FAILED" and a.blocked:
                print(
                    "Verify the guardrail intervention in runtime logs. Other failures can also produce FAILED."
                )
                return
            if state != "DONE" or a.blocked:
                raise SystemExit("Unexpected final state")
            print(result["report"])
            if a.file == "examples/request.json" and not a.resume:
                if (
                    "Ask Bay for INR 89,300" not in result["report"]
                    or "demo@example.org" in result["report"]
                ):
                    raise SystemExit("Sample report mismatch")
            return
        time.sleep(5)
    raise SystemExit("Polling timed out. Inspect SQS, execution history and logs.")


if __name__ == "__main__":
    main()
