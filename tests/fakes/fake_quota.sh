#!/bin/sh
# Pretend to be a CLI whose subscription is out of quota: no work, only the warning (exit code from FAKE_QUOTA_RC).
echo "You've hit your 5-hour limit · resets 2:50pm"
exit "${FAKE_QUOTA_RC:-1}"
