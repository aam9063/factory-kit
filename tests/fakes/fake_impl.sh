#!/bin/sh
# Pretend to be an implementing agent. $1 is the prompt file.
name=$(basename "$PWD")
if grep -q "Feedback from the previous attempt" "$1"; then
  echo good > "$name.txt"
else
  echo "${FAKE_FIRST_CONTENT:-good}" > "$name.txt"
fi
date +%s%N > "$name-$$.note"
git add -A
git commit -q -m "feat: add $name"
echo "implemented $name"
echo "RESULT: DONE"
