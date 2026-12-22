/**
 * BidDesk v2 — serverless, Docker-free deployment.
 *
 * Compute is ZIP only:
 *   - API, Step Functions workers and the SSE relay run from dist/backend.zip (ARM64 Lambda).
 *   - Assistant, Buyer and Supplier agents run on AgentCore Runtime via CodeZip
 *     (dist/agent-runtime.zip uploaded to S3 as a CDK asset).
 *   - The React single-page app is built to web/dist and deployed to S3 + CloudFront.
 *
 * No Dockerfile, ECR image, QEMU build or container pipeline is used anywhere.
 */
const fs = require("fs");
const path = require("path");
const cdk = require("aws-cdk-lib");
const {
  aws_iam: iam,
  aws_s3: s3,
  aws_s3_deployment: s3deploy,
  aws_s3_assets: s3assets,
  aws_dynamodb: db,
  aws_lambda: lambda,
  aws_stepfunctions: sfn,
  aws_stepfunctions_tasks: tasks,
  aws_apigateway: apigateway,
  aws_cognito: cognito,
  aws_cloudfront: cloudfront,
  aws_cloudfront_origins: origins,
  aws_bedrock: br,
  aws_bedrockagentcore: ac,
  aws_logs: logs,
  aws_cloudwatch: cw,
  Duration: D,
  RemovalPolicy: RP,
} = cdk;

const stackDir = __dirname;
for (const required of ["dist/agent-runtime.zip", "dist/backend.zip", "web/dist/index.html"]) {
  if (!fs.existsSync(path.join(stackDir, required))) {
    throw new Error(
      `Missing build artifact ${required}. Run "npm run build" (builds web/dist, dist/agent-runtime.zip and dist/backend.zip) before cdk synth/deploy.`,
    );
  }
}

const app = new cdk.App();
const opt = (key) => app.node.tryGetContext(key);
const account = process.env.CDK_DEFAULT_ACCOUNT || opt("account");
const region = process.env.CDK_DEFAULT_REGION || opt("region");
if (!account || !region) {
  throw new Error(
    "Set CDK_DEFAULT_ACCOUNT and CDK_DEFAULT_REGION (or -c account=... -c region=...) before synth/deploy.",
  );
}

const stack = new cdk.Stack(app, "BidDesk", {
  env: { account, region },
  description: "BidDesk conversational procurement desk with AgentCore CodeZip agents",
});
const output = (key, value) => new cdk.CfnOutput(stack, key, { value });
const allow = (role, actions, ...resources) =>
  role.addToPrincipalPolicy(new iam.PolicyStatement({ actions, resources }));

const MODEL = opt("model") || "us.amazon.nova-2-lite-v1:0";
const EMBED_MODEL = opt("embedModel") || "amazon.titan-embed-text-v2:0";

// ---------------------------------------------------------------------------
// Data stores
// ---------------------------------------------------------------------------

const dataTable = new db.Table(stack, "Data", {
  partitionKey: { name: "pk", type: db.AttributeType.STRING },
  sortKey: { name: "sk", type: db.AttributeType.STRING },
  billingMode: db.BillingMode.PAY_PER_REQUEST,
  encryption: db.TableEncryption.AWS_MANAGED,
  pointInTimeRecoverySpecification: { pointInTimeRecoveryEnabled: false },
  removalPolicy: RP.DESTROY,
});

// Hidden supplier simulation policies live in a separate table so the Buyer
// and Assistant runtime roles can be denied access at the IAM layer.
const privateTable = new db.Table(stack, "SupplierPrivate", {
  partitionKey: { name: "pk", type: db.AttributeType.STRING },
  sortKey: { name: "sk", type: db.AttributeType.STRING },
  billingMode: db.BillingMode.PAY_PER_REQUEST,
  encryption: db.TableEncryption.AWS_MANAGED,
  removalPolicy: RP.DESTROY,
});

const filesBucket = new s3.Bucket(stack, "Files", {
  blockPublicAccess: s3.BlockPublicAccess.BLOCK_ALL,
  enforceSSL: true,
  encryption: s3.BucketEncryption.S3_MANAGED,
  autoDeleteObjects: true,
  removalPolicy: RP.DESTROY,
  cors: [
    {
      // Pre-signed PUT/POST uploads are short-lived and scoped to one key.
      // The browser PUTs directly to S3 from the CloudFront origin.
      allowedOrigins: ["*"],
      allowedMethods: [s3.HttpMethods.PUT],
      allowedHeaders: ["content-type"],
      exposedHeaders: [],
      maxAge: 300,
    },
  ],
  lifecycleRules: [
    { id: "expire-uploads", prefix: "uploads/", expiration: D.days(30), abortIncompleteMultipartUploadAfter: D.days(1) },
    { id: "expire-extracted-text", prefix: "texts/", expiration: D.days(30) },
    { id: "expire-reports", prefix: "reports/", expiration: D.days(30) },
  ],
});

const webBucket = new s3.Bucket(stack, "Web", {
  blockPublicAccess: s3.BlockPublicAccess.BLOCK_ALL,
  enforceSSL: true,
  encryption: s3.BucketEncryption.S3_MANAGED,
  autoDeleteObjects: true,
  removalPolicy: RP.DESTROY,
});

// ---------------------------------------------------------------------------
// Identity: one local Cognito user pool, admin-created demo users only
// ---------------------------------------------------------------------------

const userPool = new cognito.UserPool(stack, "Users", {
  userPoolName: "BidDeskUsersV2",
  selfSignUpEnabled: false,
  signInAliases: { username: true, email: true },
  autoVerify: { email: true },
  accountRecovery: cognito.AccountRecovery.EMAIL_ONLY,
  mfa: cognito.Mfa.OFF,
  passwordPolicy: {
    minLength: 10,
    requireLowercase: true,
    requireUppercase: true,
    requireDigits: true,
    requireSymbols: false,
  },
  removalPolicy: RP.DESTROY,
});

const domainPrefix = (
  opt("domainPrefix") || `biddesk-${String(region).replace(/[^a-z0-9]/gi, "").toLowerCase()}-${String(account).slice(-6)}`
)
  .toLowerCase()
  .replace(/[^a-z0-9-]/g, "-")
  .replace(/^-+|-+$/g, "")
  .slice(0, 63);
const userPoolDomain = new cognito.UserPoolDomain(stack, "HostedDomain", {
  userPool,
  cognitoDomain: { domainPrefix },
});

// ---------------------------------------------------------------------------
// Bedrock Guardrail and AgentCore Memory
// ---------------------------------------------------------------------------

const guardrail = new br.CfnGuardrail(stack, "PolicyGuard", {
  name: "BidDeskPolicyV2",
  description: "Input/output safety and PII handling for BidDesk procurement conversations.",
  blockedInputMessaging: "This request could not be processed under the BidDesk usage policy.",
  blockedOutputsMessaging: "This response was withheld under the BidDesk usage policy.",
  sensitiveInformationPolicyConfig: {
    // Quotations legitimately contain contact details, so mask rather than block.
    piiEntitiesConfig: ["EMAIL", "PHONE", "CREDIT_DEBIT_CARD_NUMBER"].map((type) => ({
      type,
      action: "ANONYMIZE",
    })),
  },
  contentPolicyConfig: {
    filtersConfig: [{ type: "PROMPT_ATTACK", inputStrength: "HIGH", outputStrength: "NONE" }],
  },
  wordPolicyConfig: { wordsConfig: [{ text: "BIDDESK_BLOCK_TEST" }] },
});
const guardrailVersion = new br.CfnGuardrailVersion(stack, "PolicyGuardVersion", {
  guardrailIdentifier: guardrail.attrGuardrailArn,
  description: "Initial conversational BidDesk guardrail",
});

const memory = new ac.CfnMemory(stack, "Memory", {
  name: "BidDeskMemoryV2",
  description: "Buyer preference facts and episodic summaries for BidDesk conversations.",
  eventExpiryDuration: 30,
  memoryStrategies: [
    { semanticMemoryStrategy: { name: "BuyerFacts", namespaces: ["/facts/{actorId}/"] } },
    { episodicMemoryStrategy: { name: "BuyerEpisodes", namespaces: ["/episodes/{actorId}/"] } },
  ],
});

// ---------------------------------------------------------------------------
// AgentCore Runtime — one CodeZip artifact, three independently permissioned agents
// ---------------------------------------------------------------------------

const agentAsset = new s3assets.Asset(stack, "AgentZip", {
  path: path.join(stackDir, "dist/agent-runtime.zip"),
});

function runtimeRole(id, { withMemory }) {
  const role = new iam.Role(stack, id + "Role", {
    assumedBy: new iam.ServicePrincipal("bedrock-agentcore.amazonaws.com", {
      conditions: { StringEquals: { "aws:SourceAccount": stack.account } },
    }),
    description: `${id} AgentCore CodeZip execution role`,
  });
  allow(
    role,
    [
      "logs:DescribeLogGroups",
      "logs:DescribeLogStreams",
      "logs:CreateLogGroup",
      "logs:CreateLogStream",
      "logs:PutLogEvents",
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
    ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"],
    "arn:aws:bedrock:*::foundation-model/*",
    `arn:aws:bedrock:*:${stack.account}:inference-profile/*`,
  );
  allow(role, ["bedrock:ApplyGuardrail"], guardrail.attrGuardrailArn);
  agentAsset.grantRead(role);
  if (withMemory) {
    allow(
      role,
      ["bedrock-agentcore:ListEvents", "bedrock-agentcore:RetrieveMemoryRecords", "bedrock-agentcore:CreateEvent"],
      memory.attrMemoryArn,
    );
  }
  return role;
}

function agentRuntime(id, name, role, extraEnv) {
  const runtime = new ac.CfnRuntime(stack, id, {
    agentRuntimeName: name,
    description: `${name} — BidDesk CodeZip agent`,
    roleArn: role.roleArn,
    agentRuntimeArtifact: {
      codeConfiguration: {
        code: { s3: { bucket: agentAsset.s3BucketName, prefix: agentAsset.s3ObjectKey } },
        entryPoint: ["main.py"],
        runtime: "PYTHON_3_12",
      },
    },
    networkConfiguration: { networkMode: "PUBLIC" },
    protocolConfiguration: "HTTP",
    lifecycleConfiguration: { idleRuntimeSessionTimeout: 300, maxLifetime: 1800 },
    environmentVariables: {
      MODEL,
      GUARD_ID: guardrail.attrGuardrailId,
      GUARD_VERSION: guardrailVersion.attrVersion,
      ...extraEnv,
    },
  });
  runtime.node.addDependency(role.node.findChild("DefaultPolicy"));
  return runtime;
}

const assistantRole = runtimeRole("Assistant", { withMemory: true });
const buyerRole = runtimeRole("Buyer", { withMemory: false });
const supplierRole = runtimeRole("Supplier", { withMemory: false });

const assistantRuntime = agentRuntime("AssistantRuntime", "BidDeskAssistantV2", assistantRole, {
  MEMORY_ID: memory.attrMemoryId,
});
const buyerRuntime = agentRuntime("BuyerRuntime", "BidDeskBuyerV2", buyerRole, {});
const supplierRuntime = agentRuntime("SupplierRuntime", "BidDeskSupplierV2", supplierRole, {});

// ---------------------------------------------------------------------------
// Lambda code and shared environment (ZIP, ARM64, no containers)
// ---------------------------------------------------------------------------

const backendCode = lambda.Code.fromAsset(path.join(stackDir, "dist/backend.zip"));
const commonEnv = {
  TABLE: dataTable.tableName,
  PRIVATE_TABLE: privateTable.tableName,
  BUCKET: filesBucket.bucketName,
  MODEL,
  EMBED_MODEL,
  GUARD_ID: guardrail.attrGuardrailId,
  GUARD_VERSION: guardrailVersion.attrVersion,
  MEMORY_ID: memory.attrMemoryId,
  RUNTIME_ASSISTANT: assistantRuntime.attrAgentRuntimeArn,
  RUNTIME_BUYER: buyerRuntime.attrAgentRuntimeArn,
  RUNTIME_SUPPLIER: supplierRuntime.attrAgentRuntimeArn,
};

function lambdaFn(id, handler, options = {}) {
  return new lambda.Function(stack, id, {
    runtime: lambda.Runtime.PYTHON_3_12,
    architecture: lambda.Architecture.ARM64,
    code: backendCode,
    handler,
    memorySize: 1024,
    timeout: D.seconds(300),
    environment: { ...commonEnv, ...(options.environment || {}) },
    ...(options.role ? { role: options.role } : {}),
    description: options.description || `BidDesk ${id} (ZIP)`,
  });
}

// Shared worker role: can read/write conversation data and invoke all agents,
// but is the only compute role allowed to read hidden supplier profiles.
const workerRole = new iam.Role(stack, "WorkerRole", {
  assumedBy: new iam.ServicePrincipal("lambda.amazonaws.com"),
  description: "BidDesk Step Functions worker role",
});
allow(
  workerRole,
  ["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents"],
  `arn:aws:logs:${region}:${account}:log-group:/aws/lambda/*`,
  `arn:aws:logs:${region}:${account}:log-group:/aws/lambda/*:*`,
);
dataTable.grantReadWriteData(workerRole);
privateTable.grantReadWriteData(workerRole);
filesBucket.grantReadWrite(workerRole);
allow(
  workerRole,
  ["bedrock:InvokeModel"],
  "arn:aws:bedrock:*::foundation-model/*",
  `arn:aws:bedrock:*:${account}:inference-profile/*`,
);
allow(
  workerRole,
  ["bedrock-agentcore:ListEvents", "bedrock-agentcore:RetrieveMemoryRecords", "bedrock-agentcore:CreateEvent"],
  memory.attrMemoryArn,
);
for (const runtime of [assistantRuntime, buyerRuntime, supplierRuntime]) {
  allow(workerRole, ["bedrock-agentcore:InvokeAgentRuntime"], runtime.attrAgentRuntimeArn, runtime.attrAgentRuntimeArn + "/*");
}

// ---------------------------------------------------------------------------
// Step Functions workflow: Plan -> bounded negotiation loop -> approval gate
// ---------------------------------------------------------------------------

const workerFn = (id, handler) =>
  lambdaFn(id, `backend.workers.${handler}`, {
    role: workerRole,
    timeout: D.seconds(240),
    memorySize: 1024,
    description: `BidDesk workflow step: ${handler}`,
  });

const planFn = workerFn("PlanFn", "plan");
const prepareRoundFn = workerFn("PrepareRoundFn", "prepare_round");
const invokeBuyerFn = workerFn("InvokeBuyerFn", "invoke_buyer");
const checkBuyerFn = workerFn("CheckBuyerFn", "check_buyer");
const invokeSupplierFn = workerFn("InvokeSupplierFn", "invoke_supplier");
const checkSupplierFn = workerFn("CheckSupplierFn", "check_supplier");
const summarizeFn = workerFn("SummarizeFn", "summarize");
const failRunFn = workerFn("FailRunFn", "fail_run");

const invoke = (id, fn, extra = {}) =>
  new tasks.LambdaInvoke(stack, id, {
    lambdaFunction: fn,
    payloadResponseOnly: true,
    retryOnServiceExceptions: false,
    ...extra,
  });

const failTask = invoke("FailRun", failRunFn);
failTask.next(new sfn.Fail(stack, "WorkflowFailed", { error: "BidDeskRunFailed", cause: "A workflow step failed; the run was released for retry." }));

function step(id, fn) {
  return invoke(id, fn)
    .addRetry({
      errors: ["States.TaskFailed", "States.Timeout", "Lambda.ServiceException", "Lambda.AWSLambdaException", "Lambda.TooManyRequestsException"],
      interval: D.seconds(2),
      backoffRate: 2,
      maxAttempts: 2,
      jitterStrategy: sfn.JitterType.FULL,
    })
    .addCatch(failTask, { resultPath: "$.error" });
}

const plan = step("Plan", planFn);
const prepareRound = step("PrepareRound", prepareRoundFn);
const invokeBuyer = step("InvokeBuyer", invokeBuyerFn);
const checkBuyer = step("CheckBuyer", checkBuyerFn);
const invokeSupplier = step("InvokeSupplier", invokeSupplierFn);
const checkSupplier = step("CheckSupplier", checkSupplierFn);
const summarize = step("Summarize", summarizeFn);

prepareRound.next(invokeBuyer).next(checkBuyer);
checkBuyer.next(
  new sfn.Choice(stack, "BuyerDecision")
    .when(sfn.Condition.stringEquals("$.next", "supplier"), invokeSupplier)
    .otherwise(summarize),
);
invokeSupplier.next(checkSupplier);
checkSupplier.next(
  new sfn.Choice(stack, "SupplierDecision")
    .when(sfn.Condition.stringEquals("$.next", "continue"), prepareRound)
    .otherwise(summarize),
);
summarize.next(new sfn.Succeed(stack, "RunFinished"));
plan.next(
  new sfn.Choice(stack, "HasNegotiation")
    .when(sfn.Condition.booleanEquals("$.negotiate", true), prepareRound)
    .otherwise(new sfn.Succeed(stack, "ConversationFinished")),
);

const flowLogs = new logs.LogGroup(stack, "FlowLogs", {
  logGroupName: "/aws/vendedlogs/states/BidDeskTurnFlow",
  retention: logs.RetentionDays.ONE_WEEK,
  removalPolicy: RP.DESTROY,
});
const flow = new sfn.StateMachine(stack, "TurnFlow", {
  stateMachineName: "BidDeskTurnFlow",
  definitionBody: sfn.DefinitionBody.fromChainable(plan),
  timeout: D.minutes(12),
  logs: { destination: flowLogs, level: sfn.LogLevel.ERROR, includeExecutionData: false },
});

// ---------------------------------------------------------------------------
// REST API (Cognito authorizer, proxy Lambda, ZIP)
// ---------------------------------------------------------------------------

const apiFn = lambdaFn("ApiFn", "backend.api.handler", {
  timeout: D.seconds(29),
  memorySize: 768,
  description: "BidDesk authenticated REST API",
});
dataTable.grantReadWriteData(apiFn);
privateTable.grantReadWriteData(apiFn);
filesBucket.grantReadWrite(apiFn);
flow.grantStartExecution(apiFn);
allow(
  apiFn.role,
  ["bedrock-agentcore:InvokeAgentRuntime"],
  assistantRuntime.attrAgentRuntimeArn,
  assistantRuntime.attrAgentRuntimeArn + "/*",
);

const rest = new apigateway.RestApi(stack, "Api", {
  restApiName: "BidDeskApiV2",
  description: "BidDesk conversational procurement API",
  endpointConfiguration: { types: [apigateway.EndpointType.REGIONAL] },
  // Metrics work without changing the account-level API Gateway CloudWatch role.
  cloudWatchRole: false,
  deployOptions: {
    stageName: "prod",
    metricsEnabled: true,
    throttlingRateLimit: 20,
    throttlingBurstLimit: 40,
  },
});
const integration = new apigateway.LambdaIntegration(apiFn, { proxy: true });
const authorizer = new apigateway.CognitoUserPoolsAuthorizer(stack, "CognitoAuthorizer", {
  cognitoUserPools: [userPool],
  authorizerName: "BidDeskCognitoAuthorizer",
});
const authed = { authorizationType: apigateway.AuthorizationType.COGNITO, authorizer };
const addMethod = (resource, method, secure = true) =>
  resource.addMethod(method, integration, secure ? authed : { authorizationType: apigateway.AuthorizationType.NONE });

const apiRoot = rest.root.addResource("api");
addMethod(apiRoot.addResource("config"), "GET", false);

const conversations = apiRoot.addResource("conversations");
addMethod(conversations, "GET");
addMethod(conversations, "POST");

const conversation = conversations.addResource("{id}");
addMethod(conversation, "GET");
addMethod(conversation, "DELETE");
addMethod(conversation.addResource("messages"), "POST");

const uploads = conversation.addResource("uploads");
addMethod(uploads, "POST");
const upload = uploads.addResource("{uploadId}");
addMethod(upload.addResource("extract"), "POST");
addMethod(upload.addResource("confirm"), "POST");

const quotes = conversation.addResource("quotes");
const quote = quotes.addResource("{quoteId}");
const simulation = quote.addResource("simulation");
addMethod(simulation, "GET");
addMethod(simulation, "PUT");

const runs = apiRoot.addResource("runs");
const run = runs.addResource("{runId}");
addMethod(run, "GET");
addMethod(run.addResource("decision"), "POST");
addMethod(run.addResource("report"), "GET");

// ---------------------------------------------------------------------------
// SSE relay: Lambda Function URL response streaming -> CloudFront /stream
// ---------------------------------------------------------------------------

const streamFn = lambdaFn("StreamFn", "backend.stream.handler", {
  timeout: D.seconds(870),
  memorySize: 256,
  description: "BidDesk SSE relay for conversation events",
});
dataTable.grantReadData(streamFn);
allow(streamFn.role, ["cognito-idp:GetUser"], "*");

const streamUrl = streamFn.addFunctionUrl({
  authType: lambda.FunctionUrlAuthType.NONE,
  invokeMode: lambda.InvokeMode.RESPONSE_STREAM,
});

// ---------------------------------------------------------------------------
// CloudFront: static SPA + /api/* + /stream* on one origin
// ---------------------------------------------------------------------------

const distribution = new cloudfront.Distribution(stack, "WebDistribution", {
  comment: "BidDesk React SPA and same-origin API/SSE paths",
  defaultRootObject: "index.html",
  httpVersion: cloudfront.HttpVersion.HTTP2_AND_3,
  defaultBehavior: {
    origin: origins.S3BucketOrigin.withOriginAccessControl(webBucket),
    viewerProtocolPolicy: cloudfront.ViewerProtocolPolicy.REDIRECT_TO_HTTPS,
    cachePolicy: cloudfront.CachePolicy.CACHING_OPTIMIZED,
    compress: true,
  },
  additionalBehaviors: {
    "/api/*": {
      origin: new origins.RestApiOrigin(rest, { readTimeout: D.seconds(60) }),
      viewerProtocolPolicy: cloudfront.ViewerProtocolPolicy.HTTPS_ONLY,
      allowedMethods: cloudfront.AllowedMethods.ALLOW_ALL,
      cachedMethods: cloudfront.CachedMethods.CACHE_GET_HEAD_OPTIONS,
      cachePolicy: cloudfront.CachePolicy.CACHING_DISABLED,
      originRequestPolicy: cloudfront.OriginRequestPolicy.ALL_VIEWER_EXCEPT_HOST_HEADER,
      compress: false,
    },
    "/stream*": {
      origin: new origins.FunctionUrlOrigin(streamUrl, { readTimeout: D.seconds(60) }),
      viewerProtocolPolicy: cloudfront.ViewerProtocolPolicy.HTTPS_ONLY,
      allowedMethods: cloudfront.AllowedMethods.ALLOW_GET_HEAD_OPTIONS,
      cachedMethods: cloudfront.CachedMethods.CACHE_GET_HEAD_OPTIONS,
      cachePolicy: cloudfront.CachePolicy.CACHING_DISABLED,
      originRequestPolicy: cloudfront.OriginRequestPolicy.ALL_VIEWER_EXCEPT_HOST_HEADER,
      compress: false,
    },
  },
});

const webUrl = `https://${distribution.distributionDomainName}`;
const userPoolClient = new cognito.UserPoolClient(stack, "WebClient", {
  userPool,
  userPoolClientName: "BidDeskWebV2",
  generateSecret: false,
  supportedIdentityProviders: [cognito.UserPoolClientIdentityProvider.COGNITO],
  authFlows: { userSrp: true },
  oAuth: {
    flows: { authorizationCodeGrant: true, implicitCodeGrant: false },
    scopes: [cognito.OAuthScope.OPENID, cognito.OAuthScope.EMAIL, cognito.OAuthScope.PROFILE],
    callbackUrls: [`${webUrl}/`],
    logoutUrls: [`${webUrl}/`],
  },
  accessTokenValidity: D.minutes(60),
  idTokenValidity: D.minutes(60),
  refreshTokenValidity: D.days(7),
  preventUserExistenceErrors: true,
});

// One deployment writes the SPA and the runtime Cognito config together.
// The local-only config.json shipped in web/public is excluded from the SPA
// source; Source.jsonData writes the deployed config.json with the same key,
// avoiding both an overwrite race between two deployments and a CloudFormation
// dependency cycle through the shared BucketDeployment custom resource.
new s3deploy.BucketDeployment(stack, "WebDeployment", {
  destinationBucket: webBucket,
  sources: [
    s3deploy.Source.asset(path.join(stackDir, "web/dist"), { exclude: ["config.json"] }),
    s3deploy.Source.jsonData("config.json", {
      authMode: "cognito",
      region,
      userPoolId: userPool.userPoolId,
      clientId: userPoolClient.userPoolClientId,
      hostedDomain: userPoolDomain.baseUrl(),
      streamUrl: "/stream",
    }),
  ],
  distribution,
  distributionPaths: ["/*"],
  prune: false,
  memoryLimit: 256,
});

// ---------------------------------------------------------------------------
// Monitoring (no notification subscriptions; inspect in the console)
// ---------------------------------------------------------------------------

for (const [id, metric] of [
  ["FlowFailureAlarm", flow.metricFailed({ statistic: "Sum" })],
  ["ApiServerErrorAlarm", rest.metricServerError({ statistic: "Sum" })],
  ["StreamErrorAlarm", streamFn.metricErrors({ statistic: "Sum" })],
]) {
  new cw.Alarm(stack, id, {
    metric,
    threshold: 1,
    evaluationPeriods: 1,
    treatMissingData: cw.TreatMissingData.NOT_BREACHING,
    description: `${id}: investigate the BidDesk ${id.replace("Alarm", "")}`,
  });
}

// ---------------------------------------------------------------------------
// Outputs
// ---------------------------------------------------------------------------

for (const [key, value] of Object.entries({
  WebUrl: webUrl,
  ApiUrl: rest.url + "api",
  StreamUrl: streamUrl.url,
  UserPoolId: userPool.userPoolId,
  UserPoolClientId: userPoolClient.userPoolClientId,
  CognitoHostedDomain: userPoolDomain.baseUrl(),
  DataTableName: dataTable.tableName,
  PrivateTableName: privateTable.tableName,
  FilesBucketName: filesBucket.bucketName,
  StateMachineArn: flow.stateMachineArn,
  AssistantRuntimeArn: assistantRuntime.attrAgentRuntimeArn,
  BuyerRuntimeArn: buyerRuntime.attrAgentRuntimeArn,
  SupplierRuntimeArn: supplierRuntime.attrAgentRuntimeArn,
})) {
  output(key, value);
}

app.synth();
