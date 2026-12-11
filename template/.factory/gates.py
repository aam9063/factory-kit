#!/usr/bin/env python3
"""Run the project's factory gates. Used by CI and usable by hand. Managed by the factory kit.

Reads factory.project.conf from the current directory. Runs `setup` first (skip with --no-setup),
then every command listed in `gates` (default: typecheck,lint,test,arch_check). Exits non-zero if
any gate fails or if no test gate is configured.
"""
import subprocess
import sys
from pathlib import Path

conf = {}
for raw in Path("factory.project.conf").read_text(encoding="utf-8").splitlines():
    line = raw.strip()
    if line and not line.startswith("#") and "=" in line:
        key, value = line.split("=", 1)
        conf[key.strip()] = value.strip()

setup = conf.get("setup", "")
if setup and "--no-setup" not in sys.argv:
    print(f"== setup: {setup}", flush=True)
    if subprocess.run(setup, shell=True).returncode != 0:
        print("setup failed")
        sys.exit(1)

names = [g.strip() for g in (conf.get("gates") or "typecheck,lint,test,arch_check").split(",") if g.strip()]
ran, failed = [], []
for name in names:
    command = conf.get(name, "")
    if not command:
        continue
    print(f"== {name}: {command}", flush=True)
    code = subprocess.run(command, shell=True).returncode
    ran.append(name)
    if code != 0:
        failed.append(name)

if "test" not in ran:
    print("No test gate configured: refusing to pass without tests.")
    sys.exit(1)
if failed:
    print("Failed gates: " + ", ".join(failed))
    sys.exit(1)
print("All gates passed: " + ", ".join(ran))
