#!/usr/bin/env bash
# Runs inside the LocalStack container once it is ready: create the default S3 bucket
# used by backends.storage_backends (AWS_STORAGE_BUCKET_NAME, default "demo-bucket").
set -euo pipefail
BUCKET="${AWS_STORAGE_BUCKET_NAME:-demo-bucket}"
# The gateway may listen on a non-default port (GATEWAY_LISTEN=0.0.0.0:<port>); point awslocal at it.
GATEWAY_LISTEN="${GATEWAY_LISTEN:-0.0.0.0:4566}"
export AWS_ENDPOINT_URL="http://localhost:${GATEWAY_LISTEN##*:}"
awslocal s3api head-bucket --bucket "$BUCKET" 2>/dev/null || awslocal s3 mb "s3://$BUCKET"

# Let the local site load fonts/assets from the bucket cross-origin (read-only).
# Allow-list of origins, comma-separated; override with S3_CORS_ORIGINS in .local.env.
S3_CORS_ORIGINS="${S3_CORS_ORIGINS:-http://localhost:8081,http://127.0.0.1:8081}"
origins=$(printf '"%s",' $(echo "$S3_CORS_ORIGINS" | tr ',' ' '))
awslocal s3api put-bucket-cors --bucket "$BUCKET" --cors-configuration "{
  \"CORSRules\": [{
    \"AllowedOrigins\": [${origins%,}],
    \"AllowedMethods\": [\"GET\", \"HEAD\"],
    \"AllowedHeaders\": [\"*\"],
    \"MaxAgeSeconds\": 3600
  }]
}"
