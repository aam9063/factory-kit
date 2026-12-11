#!/bin/sh
# Pretend to be a scorer. FAKE_EFF and FAKE_TQ choose the labels.
if grep -q "## Rubric (efficiency)" "$1"; then label=${FAKE_EFF:-highly_efficient}; else label=${FAKE_TQ:-well_tested}; fi
echo "Assessment: looked at the events and the diff."
echo "FACTORY_USAGE: cost=0.002 tokens=300"
echo "LABEL: $label"
echo "REASON: fake reason for $label in the implement stage"
