#!/bin/bash
# Run every test module in tools/ (the project has no pytest; each module prints its own PASS/FAIL lines and exits
# non-zero on failure). Exit code is non-zero if any module fails. Hermes's verify-on-stop gate recognises this file.
cd "$(dirname "$0")/.." || exit 2
PY=./.venv/bin/python
fails=0
for t in tools/test_*.py; do
  m="tools.$(basename "$t" .py)"
  out=$($PY -W ignore -m "$m" 2>&1); rc=$?
  echo "$out" | grep -E "FAIL|passed|PASS$" | grep -v "^  PASS" | tail -2 | sed "s|^|$m: |"
  [ $rc -ne 0 ] && { echo "$m: exit $rc"; fails=$((fails+1)); }
done
echo "test modules failed: $fails"
exit $fails
