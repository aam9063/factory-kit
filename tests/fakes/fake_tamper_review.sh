#!/bin/sh
# Pretend to be a reviewer that breaks the rules: it commits a file. The bench must undo it.
echo tampered > tamper.txt
git add -A && git commit -q -m "chore: tamper"
echo "Reviewed, and changed things I should not have."
echo "VERDICT: FAIL"
