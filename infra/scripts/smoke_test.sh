#!/bin/sh
# Smoke-test a running FinePrint instance end to end.
#
#   infra/scripts/smoke_test.sh https://fineprint-xxxxx.run.app
#
# Checks the health endpoint, the page, a full analysis of a sample document
# (streamed), the stored report, and a streamed follow-up answer. POSIX sh and
# curl only, so it runs in a minimal CI image.
set -eu

BASE="${1:-${URL:-}}"
if [ -z "$BASE" ]; then
  echo "usage: $0 <base-url>" >&2
  exit 2
fi
BASE="${BASE%/}"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

step() { printf '%-46s' "$1"; }
ok() { echo "ok${1:+  ($1)}"; }
fail() {
  echo "FAILED"
  echo "  $1" >&2
  exit 1
}
# Retries cover a cold start right after a deployment.
fetch() { curl -fsS --retry 5 --retry-delay 2 --retry-all-errors --max-time 30 "$@"; }

step "GET  /health"
fetch "$BASE/health" >"$TMP/health" || fail "health endpoint unreachable"
grep -q '"status": *"ok"' "$TMP/health" || fail "unexpected body: $(cat "$TMP/health")"
ok "$(sed -n 's/.*"version": *"\([^"]*\)".*/version \1/p' "$TMP/health")"

step "GET  /"
fetch -D "$TMP/headers" "$BASE/" >"$TMP/index" || fail "page did not load"
grep -qi "<title>.*FinePrint" "$TMP/index" || fail "page is not FinePrint"
grep -qi "^content-security-policy:" "$TMP/headers" || fail "security headers missing"
ok "security headers present"

step "GET  /api/config"
fetch "$BASE/api/config" >"$TMP/config" || fail "config endpoint failed"
PROVIDER="$(sed -n 's/.*"provider": *"\([^"]*\)".*/\1/p' "$TMP/config")"
MODEL="$(sed -n 's/.*"model": *"\([^"]*\)".*/\1/p' "$TMP/config")"
[ -n "$PROVIDER" ] || fail "no provider in config"
ok "$PROVIDER / $MODEL"

step "GET  /api/samples/lease"
fetch "$BASE/api/samples/lease" >"$TMP/sample" || fail "sample document missing"
ok

step "POST /api/analyze  (streamed)"
# The sample response is already {"...","text": "..."}: post it straight back.
fetch --max-time 240 -N -H "Content-Type: application/json" \
  --data-binary "@$TMP/sample" "$BASE/api/analyze" >"$TMP/analysis" || fail "analysis request failed"
if grep -q '^event: error' "$TMP/analysis"; then
  fail "analysis returned an error: $(grep -A1 '^event: error' "$TMP/analysis" | tail -1)"
fi
grep -q '^event: report' "$TMP/analysis" || fail "stream ended without a report"
REPORT_ID="$(grep -A1 '^event: report' "$TMP/analysis" | sed -n 's/^data: {"id": *"\([A-Za-z0-9_-]*\)".*/\1/p')"
[ -n "$REPORT_ID" ] || fail "could not read the report id"
FLAGS="$(grep -A1 '^event: report' "$TMP/analysis" | grep -o '"headline":' | wc -l | tr -d ' ')"
[ "$FLAGS" -ge 1 ] || fail "report contains no red flags for a lease full of them"
ok "$FLAGS red flags"

step "GET  /api/reports/{id}"
fetch "$BASE/api/reports/$REPORT_ID" >"$TMP/report" || fail "stored report not found"
grep -q '"risk_score":' "$TMP/report" || fail "stored report is incomplete"
ok "persisted"

step "POST /api/reports/{id}/chat  (streamed)"
fetch --max-time 120 -N -H "Content-Type: application/json" \
  --data '{"question": "Can the landlord enter without notice?", "history": []}' \
  "$BASE/api/reports/$REPORT_ID/chat" >"$TMP/chat" || fail "chat request failed"
grep -q '^event: delta' "$TMP/chat" || fail "chat produced no answer"
grep -q '^event: done' "$TMP/chat" || fail "chat stream did not finish cleanly"
ok

step "GET  /api/reports/unknown -> 404"
CODE="$(curl -s -o /dev/null -w '%{http_code}' --max-time 30 "$BASE/api/reports/AAAAAAAAAAAAAAAA")"
[ "$CODE" = "404" ] || fail "expected 404, got $CODE"
ok

echo
echo "All checks passed: $BASE/r/$REPORT_ID"
