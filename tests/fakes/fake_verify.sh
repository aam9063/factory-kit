#!/bin/sh
# Pretend to be a verifier that uses the app. Fails when the feature file mentions "bug".
name=$(basename "$PWD")
touch stray-from-verifier.tmp
echo "Started the app, clicked around."
if grep -q bug "$name.txt" 2>/dev/null; then echo "Found a bug on the page."; echo "VERIFY: FAIL"; else echo "VERIFY: PASS"; fi
