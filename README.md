# BidDesk · AWS procurement training project

Can a buyer meet a 14-day deadline and a ₹95,000 budget for 100 units? Compare three offers, retrieve relevant purchasing clauses, check a market benchmark and prepare a nonbinding negotiation draft. No vendor is contacted.

**Try this first** from the extracted BidDesk folder in Windows PowerShell. Python 3.12 is the tested version. The demo needs no account or packages.

```powershell
python demo.py
```

| Supplier | Delivered price | Result |
|---|---:|---|
| Aster | ₹86,000 | 21 days, too late |
| Bay | ₹94,000 | 10 days, eligible |
| Cedar | ₹95,500 | ₹500 over budget |

The target is ₹89,300. The ₹4,700 saving depends on supplier acceptance. The sample discount is a training rule. Change max_days to 22 in a copy of examples/request.json and run `python demo.py examples/alternate.json`. Aster then wins at ₹86,000. Update the delivery clause too for a consistent policy, or leave it unchanged to see whether the reader flags the conflict in AWS.

## Where to start

1. [Deploy from Windows](docs/SETUP.md) covers credentials, dependencies, CDK, approvals, signed calls and teardown.
2. [Understand the design](docs/DESIGN.md) explains agents, memory, controls and service boundaries.
3. [Run the exercises](docs/LABS.md) covers model evaluation, recovery, aliases, CI and troubleshooting.
4. [Track training evidence](docs/CHECKLIST.md) maps the readable tasks in both photos. Fill in actual run IDs and evidence after deploying.

## Workflow

```mermaid
flowchart TD
    A["Signed POST /jobs"] --> B["REST API and entry Lambda"]
    B --> C["S3 input and DynamoDB job"]
    B --> D["SQS and starter Lambda"]
    D --> E["Step Functions"]
    E --> F["Analysis Lambda"]
    F --> G["AgentCore Runtime"]
    G --> H["Guardrails and Titan retrieval"]
    H --> I["Strands agents with MCP and memory"]
    I --> J["S3 analysis via Lambda"]
    J --> K["Private report Lambda"]
    K --> L["S3 report and job status"]
    M["Signed GET /jobs/{id}"] --> B
    B --> L
```

The local rehearsal uses term overlap and fixed rules. Only the deployed workflow uses Titan, Guardrails, AgentCore and generative agents. A real local MCP subprocess and simulated model responses are exercised by the tests. See examples/report.md for the offline output.

## Scope

Use synthetic text only. One job handles 2–8 structured quotes and 1–6 short policy passages. This is a sandbox exercise with no payment, email, supplier network, PDF parser or persistent vector database. The two API stages share the same backend. Costs apply for cloud calls, storage, monitoring and deployed infrastructure. Cloud deployment, container builds and live inference still need to be verified in your account.
