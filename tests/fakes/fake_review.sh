#!/bin/sh
# Pretend to be a reviewer. FAKE_REVIEW_PLAN is a comma list of verdicts, one per call (last one repeats).
dir=${FAKE_STATE:-/tmp}
n=$(cat "$dir/review_n" 2>/dev/null || echo 0); n=$((n+1)); echo $n > "$dir/review_n"
plan=${FAKE_REVIEW_PLAN:-PASS}
v=$(echo "$plan" | cut -d, -f$n)
[ -z "$v" ] && v=$(echo "$plan" | awk -F, '{print $NF}')
echo "Reviewed the diff. Nothing else to add."
echo "VERDICT: $v"
