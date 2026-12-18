# AI Diagnostics: backend integration plan (msil-iot-augmaint)

Status: design only. Nothing in `msil-iot-augmaint` has been changed. Read from the local clone on 2026-12-18.

## How the MSIL backend deploys today
- Repo `msil-iot-augmaint`: CDK app in `cdk/`, Lambda code in `augmaint/cloud/augmaint/lambdas`.
- One pipeline per branch (`cdk/lib/pipeline-stack.ts`, source = GitHub through the secret `Github-Qpulse-token`):

| Branch | Account | Stage key in the JSON files |
|---|---|---|
| `developaugmaint` | 881345909107 (dev) | `msildevaugmaint` |
| `QAaugmaint` | 893425503184 (UAT) | `msilqaaugmaint` |
| `productionaugmaint` | 942247193103 (PROD) | `msilprodaugmaint` |

  QA and PROD have a manual approval step before the stack changes.
- API: one HTTP API `msil-iot-augmaint-apis` (id from `AUGMAINT_API_GATEWAY_ID`), stage `v2`, Cognito authorizer `augmaintCognitoAuthorizer` (user pool `msil-iot-users-new-1`), throttle 1000 rps.
- Routes are rows in `cdk/lib/http_api/augmaint_http_api_routes.json`: `routeName`, `lambdaName`, `methodType`, authorizer. The helper `createHttpApiRoutes` supports Lambda integrations only.
- Lambdas run in a VPC per stage (`cdk/lib/lambda_vpc/augmaint_vpc.json`; UAT: `rds_lambda_vpc`, SG `IoT-SPACE-uat-Server-SG`).
- The front end already calls `{APP_HTTP_API}/v2/<vendor>/augmaint/diagnostics/...` (commit 420f17a on `feature/ai-diagnostic-dev` in `msil-iot-ui-augmaint`).

## Why our service does not drop in as a Lambda
- The service keeps jobs in background threads (deep analysis, custom graph, report) and polls for status. Lambda freezes after the response, so those jobs would stop.
- HTTP API integrations time out at 30 s.
- Dependencies (pandas, matplotlib, Pillow, LangGraph, psycopg2) are large. A zip Lambda would not fit; a container image would.
- State is local files today (cards, feedback, approvals, ledger, index, chart cache).

## Options
| | A. Lambda container (Mangum) | B. ECS Fargate service behind the same HTTP API (recommended for the UAT month) |
|---|---|---|
| Code change | Needs an async job pattern (SQS or self-invoke) and a store for state | None for the app. State on S3 or EFS |
| CDK work | ECR image + Lambda + route row | ECR image, ECS service, ALB or Cloud Map, VPC link, an HTTP-API proxy route `augmaint/diagnostics/{proxy+}` |
| Existing helper reuse | Route row only | New nested stack: the route helper has no VPC-link support |
| Cost | Pay per call | About one small task running all month |
| Fit for long jobs | Poor | Good |

## Common to both
1. Route `augmaint/diagnostics/{proxy+}` (ANY) through `augmaintCognitoAuthorizer`. Add it to the JSON for the dev, QA and prod keys, but enable QA first.
2. Identity: take user id, role and shop from the Cognito token. Remove the `X-User-Role` header path outside local mode.
3. The task or function role is read-only on the Augmaint buckets and the augmaint DB, may call Bedrock (Opus 5.5, Sonnet 5.5, Haiku 5.5, all available in UAT), and may write only to its own `ai-diagnostic/` prefix.
4. No data migration. UAT reads existing UAT buckets and DB.
5. Durable state for feedback, approvals and the cost ledger (S3 or DynamoDB).
6. Security headers, CORS allow-list, rate limits and the other items in the VAPT plan before the QA stage is enabled.

## Open findings that decide the UAT scope
- UAT has no `processed_data_new/` or `processed_data/` folders, which the parameter graphs read. Raw line folders for JCH, SCH, TCH and HPDC exist in other layouts. Either a small adapter reads those, or the wide files are written once (writes only under `ai-diagnostic/`).
- `ml.mlinference` in `de-iot-uat-rds-augmaint-1` has not been checked. The model pipeline for UAT is probably in the ModelOps UAT account (440744253823).
- The mtlinki stream already has six Lambda consumers on two shards. Any new reader must use enhanced fan-out.

## Steps
1. Platform team picks A or B.
2. Branch `feature/ai-diagnostics` from `QAaugmaint` (not `main`): nested stack, route JSON rows, role.
3. PR for review. No merge to `QAaugmaint` before the VAPT items and the approval step.
4. UAT month: capped Bedrock use, feedback kept as test data.
