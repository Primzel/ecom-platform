#!/usr/bin/env bash
# Runs inside the LocalStack container once it is ready: create the default S3 bucket
# used by backends.storage_backends (AWS_STORAGE_BUCKET_NAME, default "demo-bucket").
set -euo pipefail
BUCKET="${AWS_STORAGE_BUCKET_NAME:-demo-bucket}"
# The gateway may listen on a non-default port (GATEWAY_LISTEN=0.0.0.0:<port>); point awslocal at it.
export AWS_ENDPOINT_URL="http://localhost:${GATEWAY_LISTEN##*:}"
awslocal s3api head-bucket --bucket "$BUCKET" 2>/dev/null || awslocal s3 mb "s3://$BUCKET"
