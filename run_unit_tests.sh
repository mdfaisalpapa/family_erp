#!/usr/bin/env bash
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BENCH_DIR="$(cd "$APP_DIR/../.." && pwd)"
PYTHON_BIN="$BENCH_DIR/env/bin/python"

if [[ ! -x "$PYTHON_BIN" ]]; then
  PYTHON_BIN="$(command -v python3)"
fi

echo "==> Running py_compile on family_erp Python files..."
find "$APP_DIR/family_erp" -name "*.py" -not -path "*/__pycache__/*" -print0 | xargs -0 "$PYTHON_BIN" -m py_compile

echo "==> Running node --check on family_erp/public/js/*.js..."
for f in "$APP_DIR"/family_erp/public/js/*.js; do
  node --check "$f"
done

echo "==> Running DB-independent unit tests..."
PYTHONPATH="$BENCH_DIR/apps/frappe:$BENCH_DIR/apps/erpnext:$APP_DIR:${PYTHONPATH:-}" \
  "$PYTHON_BIN" -m unittest \
  family_erp.api.test_automation_rules \
  family_erp.api.test_portal_and_recurring \
  family_erp.tasks.test_email_statements \
  family_erp.tests.test_batches \
  family_erp.tests.test_sbi_loan_summary \
  family_erp.tests.test_wealth_alerts \
  family_erp.tests.test_new_features \
  family_erp.tests.test_improvements \
  family_erp.tests.test_tenant_isolation \
  family_erp.tests.test_parser_engine \
  -v

echo "==> All checks and unit tests passed."
