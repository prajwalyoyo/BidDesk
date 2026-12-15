const c = require("aws-cdk-lib");
const {
  aws_iam: iam,
  aws_s3: s3,
  aws_sqs: sqs,
  aws_dynamodb: db,
  aws_lambda: l,
  aws_ec2: ec2,
  aws_bedrockagentcore: ac,
  aws_bedrock: br,
  aws_ecr_assets: assets,
  aws_stepfunctions: sf,
  aws_stepfunctions_tasks: tasks,
  aws_apigateway: api,
  aws_cloudwatch: cw,
  Duration: D,
  RemovalPolicy: RP,
} = c;
const app = new c.App();
const s = new c.Stack(app, "BidDesk", {
  env: {
    account: process.env.CDK_DEFAULT_ACCOUNT,
    region: process.env.CDK_DEFAULT_REGION,
  },
});
const opt = (k) => app.node.tryGetContext(k);
const output = (k, v) => new c.CfnOutput(s, k, { value: v });
const allow = (role, actions, ...resources) =>
  role.addToPrincipalPolicy(new iam.PolicyStatement({ actions, resources }));
const bucket = new s3.Bucket(s, "Files", {
  blockPublicAccess: s3.BlockPublicAccess.BLOCK_ALL,
  enforceSSL: true,
  encryption: s3.BucketEncryption.S3_MANAGED,
  lifecycleRules: [{ expiration: D.days(7) }],
  removalPolicy: RP.DESTROY,
  autoDeleteObjects: true,
});
const table = new db.Table(s, "Jobs", {
  partitionKey: { name: "job", type: db.AttributeType.STRING },
  billingMode: db.BillingMode.PAY_PER_REQUEST,
  timeToLiveAttribute: "expires",
  removalPolicy: RP.DESTROY,
});
const dead = new sqs.Queue(s, "Dead", { retentionPeriod: D.days(14) });
const queue = new sqs.Queue(s, "Queue", {
  visibilityTimeout: D.seconds(180),
  deadLetterQueue: { queue: dead, maxReceiveCount: 4 },
});
const guard = new br.CfnGuardrail(s, "Guard", {
  name: "BidDeskPolicy",
  blockedInputMessaging: "Request blocked",
  blockedOutputsMessaging: "Response blocked",
  sensitiveInformationPolicyConfig: {
    piiEntitiesConfig: ["EMAIL", "PHONE", "CREDIT_DEBIT_CARD_NUMBER"].map(
      (type) => ({ type, action: "BLOCK" }),
    ),
  },
  contentPolicyConfig: {
    filtersConfig: [
      { type: "PROMPT_ATTACK", inputStrength: "HIGH", outputStrength: "NONE" },
    ],
  },
  wordPolicyConfig: { wordsConfig: [{ text: "BIDDESK_BLOCK_TEST" }] },
});
const version = new br.CfnGuardrailVersion(s, "PolicyV1", {
  guardrailIdentifier: guard.attrGuardrailArn,
});
const memory = new ac.CfnMemory(s, "Memory", {
  name: "BidDeskMemory",
  eventExpiryDuration: 7,
  memoryStrategies: [
    {
      semanticMemoryStrategy: {
        name: "BuyerFacts",
        namespaces: ["/facts/{actorId}/"],
      },
    },
    {
      episodicMemoryStrategy: {
        name: "BuyerEpisodes",
        namespaces: ["/episodes/{actorId}/"],
      },
    },
  ],
});
const role = new iam.Role(s, "RuntimeRole", {
  assumedBy: new iam.ServicePrincipal("bedrock-agentcore.amazonaws.com", {
    conditions: { StringEquals: { "aws:SourceAccount": s.account } },
  }),
});
const imageOpts = (file) => ({
  file,
  ignoreMode: c.IgnoreMode.DOCKER,
  exclude: require("fs")
    .readFileSync(".dockerignore", "utf8")
    .trim()
    .split(/\r?\n/),
});
const image = new assets.DockerImageAsset(s, "AgentImage", {
  directory: ".",
  ...imageOpts("runtime/Dockerfile"),
  platform: assets.Platform.LINUX_ARM64,
});
image.repository.grantPull(role);
allow(
  role,
  [
    "logs:DescribeLogGroups",
    "xray:PutTraceSegments",
    "xray:PutTelemetryRecords",
    "xray:GetSamplingRules",
    "xray:GetSamplingTargets",
    "cloudwatch:PutMetricData",
  ],
  "*",
);
allow(
  role,
  [
    "logs:CreateLogGroup",
    "logs:DescribeLogStreams",
    "logs:CreateLogStream",
    "logs:PutLogEvents",
  ],
  "arn:aws:logs:" +
    s.region +
    ":" +
    s.account +
    ":log-group:/aws/bedrock-agentcore/runtimes/*",
);
allow(
  role,
  ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"],
  "arn:aws:bedrock:*::foundation-model/*",
  "arn:aws:bedrock:*:" + s.account + ":inference-profile/*",
);
allow(role, ["bedrock:ApplyGuardrail"], guard.attrGuardrailArn);
allow(
  role,
  [
    "bedrock-agentcore:ListEvents",
    "bedrock-agentcore:RetrieveMemoryRecords",
    "bedrock-agentcore:CreateEvent",
  ],
  memory.attrMemoryArn,
);
const runtime = new ac.CfnRuntime(s, "Runtime", {
  agentRuntimeName: "BidDeskAgents",
  roleArn: role.roleArn,
  agentRuntimeArtifact: {
    containerConfiguration: { containerUri: image.imageUri },
  },
  networkConfiguration: { networkMode: "PUBLIC" },
  environmentVariables: {
    MODEL: opt("model") || "us.amazon.nova-2-lite-v1:0",
    MEMORY: memory.attrMemoryId,
    GUARD: guard.attrGuardrailId,
    VERSION: version.attrVersion,
  },
});
runtime.node.addDependency(role.node.findChild("DefaultPolicy"));
const layer = new l.LayerVersion(s, "Shared", {
  code: l.Code.fromAsset("layer"),
});
const common = { TABLE: table.tableName, BUCKET: bucket.bucketName };
function fn(id, handler, environment, extra = {}) {
  return new l.Function(s, id, {
    runtime: l.Runtime.PYTHON_3_12,
    code: l.Code.fromAsset("functions"),
    handler: "worker." + handler,
    layers: [layer],
    environment: { ...common, ...environment },
    timeout: D.seconds(25),
    memorySize: 512,
    ...extra,
  });
}
const analyze = fn(
  "Analyze",
  "analyze",
  { RUNTIME: runtime.attrAgentRuntimeArn, DRILL: opt("drill") || "off" },
  { timeout: D.seconds(280) },
);
allow(
  analyze.role,
  ["bedrock-agentcore:InvokeAgentRuntime"],
  runtime.attrAgentRuntimeArn,
  runtime.attrAgentRuntimeArn + "/*",
);
const failed = fn("Failed", "failed", {});
table.grantWriteData(failed);
let net = {};
if (opt("private") !== "false") {
  const vpc = new ec2.Vpc(s, "Internal", {
    maxAzs: 2,
    natGateways: 0,
    subnetConfiguration: [
      {
        name: "Private",
        subnetType: ec2.SubnetType.PRIVATE_ISOLATED,
        cidrMask: 24,
      },
    ],
    gatewayEndpoints: {
      S3: { service: ec2.GatewayVpcEndpointAwsService.S3 },
      Dynamo: { service: ec2.GatewayVpcEndpointAwsService.DYNAMODB },
    },
  });
  net = { vpc, vpcSubnets: { subnetType: ec2.SubnetType.PRIVATE_ISOLATED } };
}
const publish =
  opt("container") === "true"
    ? new l.DockerImageFunction(s, "Publish", {
        code: l.DockerImageCode.fromImageAsset(".", {
          ...imageOpts("functions/Dockerfile"),
          platform: assets.Platform.LINUX_AMD64,
        }),
        environment: common,
        timeout: D.seconds(25),
        memorySize: 512,
        ...net,
      })
    : fn("Publish", "publish", {}, net);
for (const f of [publish, analyze]) {
  table.grantReadWriteData(f);
  bucket.grantReadWrite(f);
}
const invoke = (name, f) =>
  new tasks.LambdaInvoke(s, name, {
    lambdaFunction: f,
    payloadResponseOnly: true,
    retryOnServiceExceptions: false,
  });
const fail = invoke("MarkFailed", failed)
  .addRetry({ maxAttempts: 2 })
  .next(new sf.Fail(s, "ReviewRequired"));
function step(name, f) {
  return invoke(name, f)
    .addRetry({
      errors: ["States.TaskFailed", "States.Timeout"],
      interval: D.seconds(5),
      backoffRate: 2,
      maxAttempts: 2,
      jitterStrategy: sf.JitterType.FULL,
    })
    .addCatch(fail, { resultPath: "$.error" });
}
const flow = new sf.StateMachine(s, "Orchestration", {
  definitionBody: sf.DefinitionBody.fromChainable(
    step("Evaluate", analyze).next(step("WriteReport", publish)),
  ),
  timeout: D.minutes(20),
});
const start = fn("Start", "start", { FLOW: flow.stateMachineArn });
flow.grantStartExecution(start);
start.addEventSource(
  new c.aws_lambda_event_sources.SqsEventSource(queue, { batchSize: 1 }),
);
const entry = fn(
  "Entry",
  "api",
  { QUEUE: queue.queueUrl, RELEASE: opt("release") || "one" },
  opt("concurrency")
    ? { reservedConcurrentExecutions: Number(opt("concurrency")) }
    : {},
);
table.grantReadWriteData(entry);
bucket.grantReadWrite(entry);
queue.grantSendMessages(entry);
const latest = entry.currentVersion;
latest.applyRemovalPolicy(RP.RETAIN);
const rest = new api.RestApi(s, "Api", {
  deployOptions: {
    stageName: "dev",
    variables: { alias: "dev" },
    metricsEnabled: true,
    throttlingRateLimit: 5,
    throttlingBurstLimit: 10,
  },
});
const prod = new api.Stage(s, "ProdStage", {
  deployment: rest.latestDeployment,
  stageName: "prod",
  variables: { alias: "prod" },
  metricsEnabled: true,
  throttlingRateLimit: 5,
  throttlingBurstLimit: 10,
});
const uri =
  "arn:aws:apigateway:" +
  s.region +
  ":lambda:path/2015-03-31/functions/" +
  entry.functionArn +
  ":${stageVariables.alias}/invocations";
const integration = new api.Integration({
  type: api.IntegrationType.AWS_PROXY,
  integrationHttpMethod: "POST",
  uri,
});
const jobs = rest.root.addResource("jobs");
jobs.addMethod("POST", integration, {
  authorizationType: api.AuthorizationType.IAM,
});
jobs
  .addResource("{id}")
  .addMethod("GET", integration, {
    authorizationType: api.AuthorizationType.IAM,
  });
for (const name of ["dev", "prod"]) {
  const v =
    name === "prod" && opt("prodVersion")
      ? l.Version.fromVersionArn(
          s,
          "Pinned",
          entry.functionArn + ":" + opt("prodVersion"),
        )
      : latest;
  const alias = new l.Alias(s, name + "Alias", { aliasName: name, version: v });
  alias.addPermission("Gateway", {
    principal: new iam.ServicePrincipal("apigateway.amazonaws.com"),
    sourceArn: rest.arnForExecuteApi("*", "/" + "jobs*", name),
  });
}
for (const [name, metric] of [
  ["DeadLetter", dead.metricApproximateNumberOfMessagesVisible()],
  ["FlowFailure", flow.metricFailed()],
  ["ApiError", entry.metricErrors()],
]) {
  new cw.Alarm(s, name + "Alarm", {
    metric,
    threshold: 1,
    evaluationPeriods: 1,
    treatMissingData: cw.TreatMissingData.NOT_BREACHING,
  });
}
for (const [k, v] of Object.entries({
  Dev: rest.url,
  Prod: prod.urlForPath("/"),
  EntryName: entry.functionName,
  FlowArn: flow.stateMachineArn,
  FilesBucket: bucket.bucketName,
  JobsTable: table.tableName,
  RuntimeArn: runtime.attrAgentRuntimeArn,
  MemoryId: memory.attrMemoryId,
  DeadUrl: dead.queueUrl,
  AnalyzeName: analyze.functionName,
  PublishName: publish.functionName,
  ApiVersion: latest.version,
}))
  output(k, v);
app.synth();
