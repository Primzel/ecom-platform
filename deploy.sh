#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CFN_DIR="$SCRIPT_DIR/cloudformation"

usage() {
  echo "Usage: $0 <env> [options]"
  echo ""
  echo "  env         dev | stage | production"
  echo ""
  echo "Options:"
  echo "  --tag <tag>           Image tag to deploy (default: last built tag or <version>-<git-sha>)"
  echo "  --stack <target>      infra | app | all  (default: all)"
  echo "  --run-migrations      Run 'manage.py migrate_schemas' as a one-off ECS task"
  echo "                        (unapplied-migration and database system checks always run as a one-off task"
  echo "                        before services update)"
  echo "  --collectstatic       Run 'manage.py collectstatic_schemas' for every store schema, one process per schema,"
  echo "                        as a one-off ECS task on the new image after the release checks and before services"
  echo "                        update; any failing schema stops the deploy (also: COLLECTSTATIC=1)"
  echo "  --create-db           Create the primzel_store database on RDS (run once after infra deploy)"
  echo "  --force-rds           Provision an RDS instance even for dev/stage (overrides CreateRDS=false)"
  echo "  --dry-run             Print commands without executing"
  echo ""
  echo "Examples:"
  echo "  $0 dev --stack all --create-db --run-migrations   # First-time full deploy"
  echo "  $0 production --stack app --tag abc1234 --run-migrations"
  exit 1
}

[[ $# -lt 1 ]] && usage

ENV="$1"; shift
IMAGE_TAG=""
STACK_TARGET="all"
RUN_MIGRATIONS=false
COLLECTSTATIC="$([[ "${COLLECTSTATIC:-}" == "1" ]] && echo true || echo false)"
CREATE_DB=false
FORCE_RDS=false
DRY_RUN=false

while [[ $# -gt 0 ]]; do
  case $1 in
    --tag)              IMAGE_TAG="$2"; shift 2 ;;
    --stack)            STACK_TARGET="$2"; shift 2 ;;
    --run-migrations)   RUN_MIGRATIONS=true; shift ;;
    --collectstatic)    COLLECTSTATIC=true; shift ;;
    --create-db)        CREATE_DB=true; shift ;;
    --force-rds)        FORCE_RDS=true; shift ;;
    --dry-run)          DRY_RUN=true; shift ;;
    -h|--help)          usage ;;
    *)                  echo "ERROR: Unknown option: $1"; usage ;;
  esac
done

case "$ENV" in
  dev|stage|production) ;;
  *) echo "ERROR: env must be dev, stage, or production"; usage ;;
esac

case "$STACK_TARGET" in
  infra|app|all) ;;
  *) echo "ERROR: --stack must be infra, app, or all"; exit 1 ;;
esac

# --- resolve version and image tag
VERSION="$(tr -d '[:space:]' < "$SCRIPT_DIR/VERSION")"
GIT_SHA="$(git rev-parse --short HEAD)"

if [[ -z "$IMAGE_TAG" ]]; then
  if [[ -f "$SCRIPT_DIR/.last-build-tag" ]]; then
    IMAGE_TAG="$(cat "$SCRIPT_DIR/.last-build-tag")"
    echo "==> Using last build tag: $IMAGE_TAG"
  else
    IMAGE_TAG="${VERSION}-${GIT_SHA}"
    echo "WARN: No --tag provided and no .last-build-tag found, falling back to '${IMAGE_TAG}'"
  fi
fi

# --- config
AWS_REGION="us-east-2"
AWS_ACCOUNT_ID="262004543713"
ECR_URI="${AWS_ACCOUNT_ID}.dkr.ecr.${AWS_REGION}.amazonaws.com/primzel-ecom-${ENV}"

INFRA_STACK="primzel-ecom-infra-${ENV}"
TASKDEFS_STACK="primzel-ecom-taskdefs-${ENV}"
APP_STACK="primzel-ecom-app-${ENV}"

echo ""
echo "==> Deploy configuration"
echo "    Environment  : $ENV"
echo "    Version      : $VERSION"
echo "    Region       : $AWS_REGION"
echo "    Account      : $AWS_ACCOUNT_ID"
echo "    Image        : ${ECR_URI}:${IMAGE_TAG}"
echo "    Stack target : $STACK_TARGET"
[[ "$DRY_RUN" == "true" ]] && echo "    Mode         : DRY RUN (no changes will be applied)"
echo ""

# --- helpers

run() {
  if [[ "$DRY_RUN" == "true" ]]; then
    echo "[DRY RUN] $*"
  else
    "$@"
  fi
}

# Build --parameter-overrides array from a JSON file (flat key-value object)
# JSON format: { "Key": "value", ... }
build_overrides() {
  local params_file="$1"
  shift
  # Additional key=value pairs passed as arguments are appended
  local overrides=()
  while IFS="=" read -r key value; do
    overrides+=("${key}=${value}")
  done < <(jq -r 'to_entries | .[] | "\(.key)=\(.value)"' "$params_file")
  for extra in "$@"; do
    overrides+=("$extra")
  done
  printf '%s\n' "${overrides[@]}"
}

deploy_stack() {
  local stack_name="$1"
  local template="$2"
  local params_file="$3"
  shift 3
  # Any remaining args are extra Key=Value overrides
  local extra_overrides=("$@")

  echo "==> Deploying stack: $stack_name"
  echo "    Template : $template"
  echo "    Params   : $params_file"

  if [[ ! -f "$params_file" ]]; then
    echo "ERROR: Parameters file not found: $params_file"
    exit 1
  fi

  local overrides=()
  while IFS= read -r line; do
    overrides+=("$line")
  done < <(build_overrides "$params_file" "${extra_overrides[@]+"${extra_overrides[@]}"}")

  run aws cloudformation deploy \
    --stack-name "$stack_name" \
    --template-file "$template" \
    --parameter-overrides "${overrides[@]}" \
    --capabilities CAPABILITY_IAM CAPABILITY_NAMED_IAM \
    --region "$AWS_REGION" \
    --no-fail-on-empty-changeset

  echo "    Done: $stack_name"
}

stack_output() {
  local stack_name="$1"
  local output_key="$2"
  aws cloudformation describe-stacks \
    --stack-name "$stack_name" \
    --query "Stacks[0].Outputs[?OutputKey=='${output_key}'].OutputValue" \
    --output text \
    --region "$AWS_REGION"
}

# --- deploy functions

deploy_infra() {
  local extra_params=""
  [[ "$FORCE_RDS" == "true" ]] && extra_params="CreateRDS=true"

  deploy_stack \
    "$INFRA_STACK" \
    "$CFN_DIR/infrastructure.yml" \
    "$CFN_DIR/parameters/${ENV}/infra.json" \
    ${extra_params}
}

deploy_task_defs() {
  local db_endpoint db_secret_arn creates_rds=false

  # Determine whether this deploy provisioned (or reuses) an RDS instance
  if [[ "$FORCE_RDS" == "true" ]]; then
    creates_rds=true
  else
    local _create_rds_param
    _create_rds_param="$(jq -r '.CreateRDS // "false"' "$CFN_DIR/parameters/${ENV}/infra.json")"
    [[ "$_create_rds_param" == "true" ]] && creates_rds=true
  fi

  if [[ "$creates_rds" == "true" ]]; then
    db_endpoint="$(stack_output "$INFRA_STACK" DBEndpoint)"
    db_secret_arn="$(stack_output "$INFRA_STACK" DBSecretArn)"
  else
    db_endpoint="$(jq -r '.ExistingDBEndpoint // ""' "$CFN_DIR/parameters/${ENV}/infra.json")"
    db_secret_arn="$(jq -r '.ExistingDBSecretArn // ""' "$CFN_DIR/parameters/${ENV}/infra.json")"
  fi

  if [[ -z "$db_endpoint" ]]; then
    echo "ERROR: DB endpoint not resolved."
    echo "       Set ExistingDBEndpoint in parameters/${ENV}/infra.json, or use --force-rds."
    exit 1
  fi

  # PAYMENT_SECRET_KEYS: the Secrets Manager secret primzel/<env>/payment-secret-keys
  # must be created first (it must sit under primzel/<env>/ so the task role can read it).
  # Its ARN goes in parameters/<env>/task-definitions.json as PaymentSecretKeysArn.
  local payment_keys_arn
  payment_keys_arn="$(jq -r '.PaymentSecretKeysArn // ""' "$CFN_DIR/parameters/${ENV}/task-definitions.json")"
  if [[ -z "$payment_keys_arn" ]]; then
    echo "ERROR: PaymentSecretKeysArn is empty."
    echo "       Create the secret primzel/${ENV}/payment-secret-keys in Secrets Manager, then set its ARN"
    echo "       as PaymentSecretKeysArn in parameters/${ENV}/task-definitions.json."
    exit 1
  fi

  # DJANGO_SECRET_KEY: the Secrets Manager secret primzel/<env>/django-secret-key (50+ random characters, a different
  # value in every environment), created first like the payment keys. Its ARN goes in
  # parameters/<env>/task-definitions.json as DjangoSecretKeyArn.
  local secret_key_arn
  secret_key_arn="$(jq -r '.DjangoSecretKeyArn // ""' "$CFN_DIR/parameters/${ENV}/task-definitions.json")"
  if [[ -z "$secret_key_arn" ]]; then
    echo "ERROR: DjangoSecretKeyArn is empty."
    echo "       Create the secret primzel/${ENV}/django-secret-key in Secrets Manager, then set its ARN"
    echo "       as DjangoSecretKeyArn in parameters/${ENV}/task-definitions.json."
    exit 1
  fi

  # Store-uploaded themes (docs/themes.md, "Deploying store themes"). Bucket URLs, secret ARNs, the key id and the
  # clamd image digest come from the environment so none of them is committed. Unset ones keep the stack's previous
  # value (aws cloudformation deploy reuses it); the first deploy fails on the template's AllowedPattern until all are set.
  local theme_overrides=()
  local pair
  for pair in \
      "ThemeStoreUrl=${THEME_STORE_URL:-}" \
      "ThemeQuarantineUrl=${THEME_QUARANTINE_URL:-}" \
      "ThemeTrustedKeysArn=${THEME_TRUSTED_KEYS_ARN:-}" \
      "ThemeStoreSigningKeyId=${THEME_STORE_SIGNING_KEY_ID:-}" \
      "ThemeStoreSigningKeyArn=${THEME_STORE_SIGNING_KEY_ARN:-}" \
      "ClamdImageUri=${CLAMD_IMAGE_URI:-}" \
      "ThemeAssetTarget=${THEME_ASSET_TARGET:-}" \
      "ThemeAssetUrl=${THEME_ASSET_URL:-}"; do
    if [[ -n "${pair#*=}" ]]; then
      theme_overrides+=("$pair")
    else
      echo "    Note: ${pair%%=*} not set in the environment; keeping the stack's previous value."
    fi
  done

  deploy_stack \
    "$TASKDEFS_STACK" \
    "$CFN_DIR/task-definitions.yml" \
    "$CFN_DIR/parameters/${ENV}/task-definitions.json" \
    "ImageUri=${ECR_URI}:${IMAGE_TAG}" \
    "InfraStackName=${INFRA_STACK}" \
    "DBEndpoint=${db_endpoint}" \
    "DBSecretArn=${db_secret_arn}" \
    "PaymentSecretKeysArn=${payment_keys_arn}" \
    "DjangoSecretKeyArn=${secret_key_arn}" \
    "${theme_overrides[@]+"${theme_overrides[@]}"}"
}

deploy_services() {
  deploy_stack \
    "$APP_STACK" \
    "$CFN_DIR/service.yml" \
    "$CFN_DIR/parameters/${ENV}/service.json" \
    "InfraStackName=${INFRA_STACK}" \
    "TaskDefsStackName=${TASKDEFS_STACK}"
}

create_db() {
  echo ""
  echo "==> Creating database 'primzel_store' on RDS..."

  local cluster subnet sg task_def task_arn exit_code

  cluster="$(stack_output "$INFRA_STACK" ECSClusterName)"
  subnet="$(stack_output "$INFRA_STACK" PrivateSubnet1)"
  sg="$(stack_output "$INFRA_STACK" ECSSecurityGroup)"
  task_def="primzel-${ENV}-web"

  if [[ "$DRY_RUN" == "true" ]]; then
    echo "[DRY RUN] aws ecs run-task --cluster $cluster --task-definition $task_def --overrides '{...CREATE DATABASE primzel_store...}'"
    return
  fi

  task_arn="$(aws ecs run-task \
    --cluster "$cluster" \
    --task-definition "$task_def" \
    --launch-type FARGATE \
    --network-configuration "awsvpcConfiguration={subnets=[$subnet],securityGroups=[$sg],assignPublicIp=DISABLED}" \
    --overrides '{
      "containerOverrides": [{
        "name": "web",
        "command": [
          "bash", "-c",
          "PGPASSWORD=$POSTGRES_PASSWORD psql -h $POSTGRES_HOST -U $POSTGRES_USER -d postgres -c \"SELECT 1 FROM pg_database WHERE datname='\''primzel_store'\''\" | grep -q 1 && echo \"Database already exists\" || PGPASSWORD=$POSTGRES_PASSWORD psql -h $POSTGRES_HOST -U $POSTGRES_USER -d postgres -c \"CREATE DATABASE primzel_store\""
        ]
      }]
    }' \
    --region "$AWS_REGION" \
    --query 'tasks[0].taskArn' \
    --output text)"

  echo "    Task ARN : $task_arn"
  echo "    Waiting for create-db task to complete..."

  aws ecs wait tasks-stopped \
    --cluster "$cluster" \
    --tasks "$task_arn" \
    --region "$AWS_REGION"

  exit_code="$(aws ecs describe-tasks \
    --cluster "$cluster" \
    --tasks "$task_arn" \
    --region "$AWS_REGION" \
    --query 'tasks[0].containers[0].exitCode' \
    --output text)"

  if [[ "$exit_code" != "0" ]]; then
    echo "ERROR: create-db task failed with exit code $exit_code"
    echo "       Check CloudWatch logs at /primzel/${ENV}/web"
    exit 1
  fi

  echo "    Database 'primzel_store' is ready."
}

run_migrations() {
  echo ""
  echo "==> Running migrations (migrate_schemas) as one-off ECS task..."

  local cluster subnet sg task_def task_arn exit_code

  cluster="$(stack_output "$INFRA_STACK" ECSClusterName)"
  subnet="$(stack_output "$INFRA_STACK" PrivateSubnet1)"
  sg="$(stack_output "$INFRA_STACK" ECSSecurityGroup)"
  task_def="primzel-${ENV}-web"

  if [[ "$DRY_RUN" == "true" ]]; then
    echo "[DRY RUN] aws ecs run-task --cluster $cluster --task-definition $task_def --overrides '{...migrate_schemas...}'"
    return
  fi

  task_arn="$(aws ecs run-task \
    --cluster "$cluster" \
    --task-definition "$task_def" \
    --launch-type FARGATE \
    --network-configuration "awsvpcConfiguration={subnets=[$subnet],securityGroups=[$sg],assignPublicIp=DISABLED}" \
    --overrides '{
      "containerOverrides": [{
        "name": "web",
        "command": ["python", "manage.py", "migrate_schemas", "--noinput"]
      }]
    }' \
    --region "$AWS_REGION" \
    --query 'tasks[0].taskArn' \
    --output text)"

  echo "    Task ARN : $task_arn"
  echo "    Waiting for migration task to complete..."

  aws ecs wait tasks-stopped \
    --cluster "$cluster" \
    --tasks "$task_arn" \
    --region "$AWS_REGION"

  exit_code="$(aws ecs describe-tasks \
    --cluster "$cluster" \
    --tasks "$task_arn" \
    --region "$AWS_REGION" \
    --query 'tasks[0].containers[0].exitCode' \
    --output text)"

  if [[ "$exit_code" != "0" ]]; then
    echo "ERROR: Migration task failed with exit code $exit_code"
    echo "       Check CloudWatch logs at /primzel/${ENV}/web"
    exit 1
  fi

  echo "    Migrations completed successfully."
}

# Deploy gate, as a one-off task before services move to the new image:
#  1. `migrate_schemas --check` fails if any schema has unapplied migrations;
#  2. database-tagged system checks (themes.W003 reserved store theme names; themes.E003 if the registry can't be
#     read) run only with a database, so plain `check` at image build skips them. Any warning fails the deploy.
run_release_checks() {
  echo ""
  echo "==> Running release checks (migrate_schemas --check; check --database default --tag database --fail-level WARNING)..."

  local cluster subnet sg task_def task_arn exit_code

  cluster="$(stack_output "$INFRA_STACK" ECSClusterName)"
  subnet="$(stack_output "$INFRA_STACK" PrivateSubnet1)"
  sg="$(stack_output "$INFRA_STACK" ECSSecurityGroup)"
  task_def="primzel-${ENV}-web"

  if [[ "$DRY_RUN" == "true" ]]; then
    echo "[DRY RUN] aws ecs run-task --cluster $cluster --task-definition $task_def --overrides '{...check --database default...}'"
    return
  fi

  task_arn="$(aws ecs run-task \
    --cluster "$cluster" \
    --task-definition "$task_def" \
    --launch-type FARGATE \
    --network-configuration "awsvpcConfiguration={subnets=[$subnet],securityGroups=[$sg],assignPublicIp=DISABLED}" \
    --overrides '{
      "containerOverrides": [{
        "name": "web",
        "command": ["bash", "-c", "python manage.py migrate_schemas --check && python manage.py check --database default --tag database --fail-level WARNING"]
      }]
    }' \
    --region "$AWS_REGION" \
    --query 'tasks[0].taskArn' \
    --output text)"

  echo "    Task ARN : $task_arn"
  echo "    Waiting for release checks to complete..."

  aws ecs wait tasks-stopped \
    --cluster "$cluster" \
    --tasks "$task_arn" \
    --region "$AWS_REGION"

  exit_code="$(aws ecs describe-tasks \
    --cluster "$cluster" \
    --tasks "$task_arn" \
    --region "$AWS_REGION" \
    --query 'tasks[0].containers[0].exitCode' \
    --output text)"

  if [[ "$exit_code" != "0" ]]; then
    echo "ERROR: Release checks failed with exit code $exit_code; services were not updated."
    echo "       Check CloudWatch logs at /primzel/${ENV}/web"
    exit 1
  fi

  echo "    Release checks passed."
}

# Uploads static files for every store schema to its bucket (<store>/static/), as a one-off task on the new image,
# before services move to it. One process per schema: `collectstatic_schemas --all-schemas` reuses a single
# collectstatic instance and skips every file after the first store as "already copied" (see the Makefile).
# Every schema is attempted; the task exits non-zero if any failed, which stops the deploy.
COLLECTSTATIC_SCRIPT="$(cat <<'SCRIPT'
schemas="$(python manage.py shell -c "from django_tenants.utils import get_tenant_model; [print('SCHEMA:' + s) for s in get_tenant_model().objects.values_list('schema_name', flat=True)]" | sed -n 's/^SCHEMA://p')"
[ -n "$schemas" ] || { echo "ERROR: no tenant schemas found"; exit 1; }
failed=0
for s in $schemas; do
  echo "== collectstatic: $s"
  python manage.py collectstatic_schemas --noinput --schema="$s" || { echo "ERROR: collectstatic failed for $s"; failed=$((failed + 1)); }
done
[ "$failed" -eq 0 ] || { echo "ERROR: collectstatic failed for $failed schema(s)"; exit 1; }
echo "collectstatic done for all schemas"
SCRIPT
)"

run_collectstatic() {
  echo ""
  echo "==> Running collectstatic_schemas for every store schema as one-off ECS task..."

  local cluster subnet sg task_def task_arn exit_code overrides attempt

  cluster="$(stack_output "$INFRA_STACK" ECSClusterName)"
  subnet="$(stack_output "$INFRA_STACK" PrivateSubnet1)"
  sg="$(stack_output "$INFRA_STACK" ECSSecurityGroup)"
  task_def="primzel-${ENV}-web"

  if [[ "$DRY_RUN" == "true" ]]; then
    echo "[DRY RUN] aws ecs run-task --cluster $cluster --task-definition $task_def --overrides '{...collectstatic_schemas per schema...}'"
    return
  fi

  overrides="$(jq -cn --arg script "$COLLECTSTATIC_SCRIPT" \
    '{containerOverrides: [{name: "web", command: ["bash", "-c", $script]}]}')"

  task_arn="$(aws ecs run-task \
    --cluster "$cluster" \
    --task-definition "$task_def" \
    --launch-type FARGATE \
    --network-configuration "awsvpcConfiguration={subnets=[$subnet],securityGroups=[$sg],assignPublicIp=DISABLED}" \
    --overrides "$overrides" \
    --region "$AWS_REGION" \
    --query 'tasks[0].taskArn' \
    --output text)"

  echo "    Task ARN : $task_arn"
  echo "    Waiting for collectstatic task to complete..."

  # One store takes a while; the ECS waiter gives up after 10 minutes, so wait up to 6 times (about an hour).
  for attempt in 1 2 3 4 5 6; do
    if aws ecs wait tasks-stopped \
        --cluster "$cluster" \
        --tasks "$task_arn" \
        --region "$AWS_REGION"; then
      break
    fi
    if [[ "$attempt" == "6" ]]; then
      echo "ERROR: collectstatic task still running after the wait limit; services were not updated."
      exit 1
    fi
    echo "    Still running, waiting again ($attempt/6)..."
  done

  exit_code="$(aws ecs describe-tasks \
    --cluster "$cluster" \
    --tasks "$task_arn" \
    --region "$AWS_REGION" \
    --query 'tasks[0].containers[0].exitCode' \
    --output text)"

  if [[ "$exit_code" != "0" ]]; then
    echo "ERROR: collectstatic task failed with exit code $exit_code; services were not updated."
    echo "       Check CloudWatch logs at /primzel/${ENV}/web"
    exit 1
  fi

  echo "    collectstatic completed for every store schema."
}

wait_for_service() {
  local cluster="$1"
  local service="$2"
  echo ""
  echo "==> Waiting for service to stabilize: $service"
  aws ecs wait services-stable \
    --cluster "$cluster" \
    --services "$service" \
    --region "$AWS_REGION"
}

# --- main

case "$STACK_TARGET" in
  infra)
    deploy_infra
    ;;
  app)
    deploy_task_defs
    [[ "$CREATE_DB" == "true" ]] && create_db
    [[ "$RUN_MIGRATIONS" == "true" ]] && run_migrations
    run_release_checks
    [[ "$COLLECTSTATIC" == "true" ]] && run_collectstatic
    deploy_services
    ;;
  all)
    deploy_infra
    deploy_task_defs
    [[ "$CREATE_DB" == "true" ]] && create_db
    [[ "$RUN_MIGRATIONS" == "true" ]] && run_migrations
    run_release_checks
    [[ "$COLLECTSTATIC" == "true" ]] && run_collectstatic
    deploy_services
    ;;
esac

if [[ "$STACK_TARGET" != "infra" && "$DRY_RUN" != "true" ]]; then
  CLUSTER="$(stack_output "$INFRA_STACK" ECSClusterName)"
  WEB_SVC="$(stack_output "$APP_STACK" WebServiceName)"
  wait_for_service "$CLUSTER" "$WEB_SVC"

  ALB_DNS="$(stack_output "$INFRA_STACK" LoadBalancerDNS)"
  echo ""
  echo "==> Deployment complete!"
  echo "    URL : http://${ALB_DNS}"
fi
