#!/usr/bin/env bash
set -euo pipefail

PROFILE="${AWS_PROFILE:-receipt-dev}"
REGION="${AWS_REGION:-us-east-1}"
STACK_NAME="${STACK_NAME:-receipt-agent-dev}"
ALLOWED_ORIGINS="${ALLOWED_ORIGINS:-http://localhost:5173}"

echo "Validating SAM template..."
sam validate --lint

echo "Building SAM application..."
sam build

echo "Deploying stack '${STACK_NAME}' to region '${REGION}' using profile '${PROFILE}'..."
sam deploy \
  --stack-name "${STACK_NAME}" \
  --region "${REGION}" \
  --profile "${PROFILE}" \
  --capabilities CAPABILITY_NAMED_IAM \
  --resolve-s3 \
  --parameter-overrides "Environment=dev" "AllowedOrigins=${ALLOWED_ORIGINS}"

echo ""
echo "Stack outputs:"
aws cloudformation describe-stacks \
  --stack-name "${STACK_NAME}" \
  --region "${REGION}" \
  --profile "${PROFILE}" \
  --query "Stacks[0].Outputs" \
  --output table
