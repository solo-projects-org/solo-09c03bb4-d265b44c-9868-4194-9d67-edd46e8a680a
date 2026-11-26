#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "${SCRIPT_DIR}/.."

BASE_URL="${BASE_URL:-http://127.0.0.1:8000}"
BATCH_ID="DEMO-2026-11"

# 演示用固定批编号；若服务里已存在同编号批，换成带时间戳的新批。
if curl -sS "${BASE_URL}/api/v1/transfer-batches/${BATCH_ID}" >/dev/null 2>&1; then
  BATCH_ID="DEMO-$(date +%s)"
  echo "提示：演示批已存在，本次使用新批编号 ${BATCH_ID}"
fi
PAYLOAD="$(sed "s/\"DEMO-2026-11\"/\"${BATCH_ID}\"/" examples/transfer_batch.json)"

echo "== 1. 建批（登记两期计划班与备用段，初版无接续，version=1） =="
echo "${PAYLOAD}" | curl -sS -X POST "${BASE_URL}/api/v1/transfer-batches" \
  -H 'Content-Type: application/json' --data-binary @-
echo

echo "== 2. 取当前版快照（P-BASE-1 自身晚点；备用段全部待核） =="
curl -sS "${BASE_URL}/api/v1/transfer-batches/${BATCH_ID}"
echo

echo "== 3. 退回示例：引用未知段号（HTTP 409，沿用原关系，版号不变） =="
curl -sS -i -X PUT "${BASE_URL}/api/v1/transfer-batches/${BATCH_ID}/connections" \
  -H 'Content-Type: application/json' \
  --data-binary @examples/transfer_replace_rejected.json
echo

echo "== 4. 退回示例：成环且计划班被接续（HTTP 409） =="
curl -sS -i -X PUT "${BASE_URL}/api/v1/transfer-batches/${BATCH_ID}/connections" \
  -H 'Content-Type: application/json' \
  --data-binary @examples/transfer_replace_cycle.json
echo

echo "== 5. 整表换报 v2：计划班接续到备用段（带所见版号 1，校验通过） =="
curl -sS -X PUT "${BASE_URL}/api/v1/transfer-batches/${BATCH_ID}/connections" \
  -H 'Content-Type: application/json' \
  --data-binary @examples/transfer_replace.json
echo

echo "== 6. 换报后仍可查完整旧版 v1 =="
curl -sS "${BASE_URL}/api/v1/transfer-batches/${BATCH_ID}?version=1"
echo

echo "== 7. 列出全部历史版号 =="
curl -sS "${BASE_URL}/api/v1/transfer-batches/${BATCH_ID}/versions"
echo

echo "== 8. 退回示例：过期提交，仍带版号 1 而当前已是 v2（HTTP 409） =="
curl -sS -i -X PUT "${BASE_URL}/api/v1/transfer-batches/${BATCH_ID}/connections" \
  -H 'Content-Type: application/json' \
  --data-binary @examples/transfer_replace.json
echo

echo "== 9. 最终确认：当前版仍是 v2，退回请求没有改动接续关系 =="
curl -sS "${BASE_URL}/api/v1/transfer-batches/${BATCH_ID}"
echo
