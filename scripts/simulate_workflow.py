#!/usr/bin/env python3
"""Execute every `run:` script inside the workflow, in order, as CI would.

This does not use GitHub Actions, so it cannot prove the *runner* behaves the
same. What it does prove — the part that actually breaks — is that each shell
step is syntactically valid, references files that exist, and exits 0 against a
real PostgreSQL and a real Next.js build.

Usage:
    python3 scripts/simulate_workflow.py .github/workflows/ci.yml <job> [--dry-run]
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile

import yaml


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("workflow")
    parser.add_argument("job", nargs="?", help="job to execute; omit with --validate-only")
    parser.add_argument(
        "--validate-only", action="store_true",
        help="only check the YAML parses and looks like a workflow",
    )
    parser.add_argument("--dry-run", action="store_true", help="syntax-check every run block only")
    parser.add_argument(
        "--set", action="append", default=[], metavar="KEY=VALUE",
        help=(
            "override a job/step environment variable. A real runner provides its "
            "services at the addresses the workflow declares (e.g. postgres on "
            "localhost:5432); locally you point these at your own instance."
        ),
    )
    args = parser.parse_args()

    with open(args.workflow) as handle:
        workflow = yaml.safe_load(handle)

    if args.validate_only:
        # Structural checks that need no network: the shapes GitHub requires
        # before a workflow is even considered.
        problems = []
        if "on" not in workflow and True not in workflow:
            problems.append("no `on:` trigger")
        if not isinstance(workflow.get("jobs"), dict) or not workflow["jobs"]:
            problems.append("no `jobs:` mapping")
        for key, value in (workflow.get("jobs") or {}).items():
            if "runs-on" not in value:
                problems.append(f"job '{key}' has no runs-on")
            if not value.get("steps"):
                problems.append(f"job '{key}' has no steps")
            for step in value.get("steps") or []:
                if "uses" not in step and "run" not in step:
                    problems.append(f"job '{key}' has a step with neither uses nor run")
        for problem in problems:
            print(f"  PROBLEM: {problem}")
        print(f"{len(problems)} problem(s)")
        return 1 if problems else 0

    if not args.job:
        parser.error("a job name is required unless --validate-only is used")
    job = workflow["jobs"][args.job]
    env = {**os.environ, **{k: str(v) for k, v in (workflow.get("env") or {}).items()}}
    env.update({k: str(v) for k, v in (job.get("env") or {}).items()})
    # resolve the handful of expressions a local run can meaningfully resolve
    env = {
        k: v.replace("${{ github.workspace }}", os.getcwd()).replace("${{ github.ref }}", "local")
        for k, v in env.items()
    }
    for pair in args.set:
        key, _, value = pair.partition("=")
        env[key] = value

    overridden = {pair.partition("=")[0] for pair in args.set}

    failures = 0
    for index, step in enumerate(job["steps"], start=1):
        name = step.get("name") or step.get("uses") or f"step {index}"
        if "uses" in step:
            print(f"[{index}] (uses: {step['uses']}) — skipped, needs a real runner")
            continue
        if "run" not in step:
            print(f"[{index}] {name} — no run block, skipped")
            continue

        script = step["run"]
        print(f"\n=== [{index}] {name}")
        # `bash -n` first: a syntax error should be reported as one, not as a
        # mysterious non-zero exit halfway through a CI log.
        syntax = subprocess.run(["bash", "-n"], input=script, text=True, capture_output=True)
        if syntax.returncode != 0:
            print(f"    SYNTAX ERROR: {syntax.stderr.strip()}")
            failures += 1
            continue
        if args.dry_run:
            print("    syntax ok")
            continue

        step_env = dict(env)
        for key, value in (step.get("env") or {}).items():
            if key not in overridden:
                step_env[key] = str(value)
        # Echo the step's own output, indented, so a failure is attributable to
        # the step that caused it rather than to whatever printed nearby.
        with tempfile.TemporaryFile(mode="w+") as log:
            result = subprocess.run(
                ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", script],
                text=True, env=step_env, cwd=os.getcwd(),
                stdout=log, stderr=subprocess.STDOUT,
            )
            log.seek(0)
            output = log.read()

        if output.strip():
            tail = output.strip().splitlines()
            # Keep failed steps fully readable; truncate noisy successful ones.
            shown = tail if result.returncode != 0 else tail[-8:]
            for line in shown:
                print(f"    | {line}")
        if result.returncode != 0:
            print(f"    FAILED with exit code {result.returncode}")
            failures += 1
        else:
            print("    ok")

    # A CI job is torn down with its runner. Locally the background servers
    # outlive the script and poison the next run with EADDRINUSE, so stop the
    # listeners this job's steps started.
    for port in ("8000", "3000"):
        killed = subprocess.run(
            ["bash", "-c",
             f"for p in $(ss -lptn 'sport = :{port}' 2>/dev/null | grep -o 'pid=[0-9]*' "
             f"| cut -d= -f2 | sort -u); do kill $p 2>/dev/null; done"],
            capture_output=True, text=True,
        )
        del killed

    print(f"\n{failures} failing step(s)")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
