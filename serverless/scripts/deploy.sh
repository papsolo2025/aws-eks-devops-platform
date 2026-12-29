#!/usr/bin/env bash
# Safe Lambda deployment: upload -> update $LATEST -> publish an immutable version ->
# smoke-test THAT version (callers still use the old one) -> move the "live" alias -> verify.
# If verification of the alias fails, the alias is moved back automatically.
#
# Usage: scripts/deploy.sh <function-name> <zip> <smoke-event.json> <jq check on the response>
# Needs: ACCOUNT_ID, AWS_REGION, GIT_SHA (set by the Jenkinsfile)
set -euo pipefail

FN="$1"; ZIP="$2"; EVENT="$3"; CHECK="$4"
: "${ACCOUNT_ID:?}" "${AWS_REGION:?}" "${GIT_SHA:?}"
BUCKET="devops-lab-lambda-artifacts-${ACCOUNT_ID}"
KEY="${FN}/${GIT_SHA}-${BUILD_NUMBER:-local}.zip"

invoke() {  # $1 = qualifier (version number or alias)
  aws lambda invoke --function-name "$FN" --qualifier "$1" \
    --cli-binary-format raw-in-base64-out --payload "file://$EVENT" "out-$FN.json" > "meta-$FN.json"
  if jq -e '.FunctionError' "meta-$FN.json" >/dev/null; then
    echo "!! $FN:$1 returned an error:"; cat "out-$FN.json"; return 1
  fi
  if ! jq -e "$CHECK" "out-$FN.json" >/dev/null; then
    echo "!! $FN:$1 response failed check: $CHECK"; cat "out-$FN.json"; return 1
  fi
  echo "   $FN:$1 OK -> $(jq -c . "out-$FN.json" | cut -c1-200)"
}

echo "==> $FN: upload s3://$BUCKET/$KEY"
aws s3 cp --only-show-errors "$ZIP" "s3://$BUCKET/$KEY"

previous=$(aws lambda get-alias --function-name "$FN" --name live --query FunctionVersion --output text)
echo "==> $FN: live alias currently -> version $previous"

aws lambda update-function-code --function-name "$FN" --s3-bucket "$BUCKET" --s3-key "$KEY" >/dev/null
aws lambda wait function-updated-v2 --function-name "$FN"
version=$(aws lambda publish-version --function-name "$FN" \
  --description "git ${GIT_SHA} build ${BUILD_NUMBER:-local}" --query Version --output text)
aws lambda wait published-version-active --function-name "$FN" --qualifier "$version"
echo "==> $FN: published version $version"

echo "==> $FN: smoke test version $version (not live yet)"
invoke "$version"

echo "==> $FN: move live alias $previous -> $version"
aws lambda update-alias --function-name "$FN" --name live --function-version "$version" >/dev/null

echo "==> $FN: verify through the alias"
if ! invoke live; then
  echo "==> $FN: ROLLBACK live -> $previous"
  aws lambda update-alias --function-name "$FN" --name live --function-version "$previous" >/dev/null
  exit 1
fi
echo "$FN $previous $version" >> deployed.txt
echo "==> $FN: deployed (rollback: aws lambda update-alias --function-name $FN --name live --function-version $previous)"
