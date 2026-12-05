"""manage.py run_scheduler — the R21 background job runner.

Deploy this as its own process (systemd unit, supervisor program, or a
Kubernetes Deployment with exactly one replica). More than one is safe — the
per-job `pg_try_advisory_lock` means only one of them executes a given job — but
one is enough.

Examples
--------
    # normal deployment: poll every 20s forever
    python manage.py run_scheduler

    # run one pass and exit (cron-friendly, and what the tests use)
    python manage.py run_scheduler --once

    # ignore cadence and run everything now (ignores is_enabled too) — for a
    # manual catch-up after an outage
    python manage.py run_scheduler --once --all

    # run specific jobs regardless of cadence
    python manage.py run_scheduler --once --jobs cleanup,payment-timeout

    # show the schedule table and the readiness heartbeat view
    python manage.py run_scheduler --status
"""
from __future__ import annotations

import json
import signal
import sys
import threading

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from edutrust_api import scheduler


class Command(BaseCommand):
    help = "Run the EduTrust background job scheduler (R21)."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true",
                            help="Execute a single scheduling pass and exit.")
        parser.add_argument("--all", action="store_true",
                            help="With --once: run every job regardless of cadence/enabled state.")
        parser.add_argument("--jobs", default="",
                            help="Comma-separated job keys to run regardless of cadence.")
        parser.add_argument("--interval", type=int, default=20,
                            help="Poll interval in seconds (default 20).")
        parser.add_argument("--max-iterations", type=int, default=None,
                            help="Stop after N passes (mainly for tests).")
        parser.add_argument("--status", action="store_true",
                            help="Print the schedule and heartbeat, then exit.")
        parser.add_argument("--json", action="store_true",
                            help="Machine-readable output for --status/--once.")

    def handle(self, *args, **options):
        if options["status"]:
            return self._status(as_json=options["json"])

        job_keys = [k.strip() for k in options["jobs"].split(",") if k.strip()]

        if options["once"]:
            results = scheduler.run_once(force_all=options["all"], job_keys=job_keys or None)
            if options["json"]:
                self.stdout.write(json.dumps(results, default=str))
            else:
                if not results:
                    self.stdout.write("Nothing due.")
                for result in results:
                    self.stdout.write(
                        f"{result['job_key']}: {result['status']} "
                        f"({result['duration_ms']}ms)"
                        + (f" — {result['error']}" if result.get("error") else "")
                    )
            failed = [r for r in results if r["status"] == "FAILED"]
            if failed:
                # non-zero exit so cron/systemd alerting sees the failure
                raise CommandError(f"{len(failed)} job(s) failed: "
                                   + ", ".join(r["job_key"] for r in failed))
            return

        if job_keys or options["all"]:
            raise CommandError("--jobs/--all require --once.")

        stop = threading.Event()

        def _handle_signal(signum, _frame):
            self.stderr.write(f"Received signal {signum}; finishing the current pass and exiting.")
            stop.set()

        signal.signal(signal.SIGTERM, _handle_signal)
        signal.signal(signal.SIGINT, _handle_signal)

        self.stdout.write(
            f"Scheduler running (poll {options['interval']}s, "
            f"pid {threading.get_native_id()}). Ctrl-C / SIGTERM to stop."
        )
        scheduler.loop(
            interval_seconds=options["interval"],
            max_iterations=options["max_iterations"],
            stop_event=stop,
        )

    def _status(self, as_json: bool) -> None:
        jobs = scheduler.list_jobs()
        heartbeat = scheduler.heartbeat_status()
        if as_json:
            self.stdout.write(json.dumps({"jobs": jobs, "heartbeat": heartbeat}, default=str))
            return

        now = timezone.now()
        self.stdout.write(f"Scheduler status at {now:%Y-%m-%d %H:%M:%S %Z}\n")
        header = f"{'job':28} {'every':>8} {'enabled':>8} {'state':>10} {'last run':>20} {'fails':>6}"
        self.stdout.write(header)
        self.stdout.write("-" * len(header))
        for job in jobs:
            state = "paused" if job["is_paused"] else ("due" if job["is_due"] else "waiting")
            last = job["last_run_at"].strftime("%Y-%m-%d %H:%M:%S") if job["last_run_at"] else "never"
            enabled = "yes" if job["is_enabled"] else "no"
            self.stdout.write(
                f"{job['job_key']:28} {job['interval_seconds']:>7}s {enabled:>8} "
                f"{state:>10} {last:>20} {job['consecutive_failures']:>6}"
            )
        self.stdout.write("")
        if heartbeat["healthy"]:
            self.stdout.write(self.style.SUCCESS("Heartbeat OK — every enabled job is on cadence."))
        else:
            if heartbeat["stale"]:
                self.stdout.write(self.style.WARNING(f"{len(heartbeat['stale'])} stale job(s):"))
                for job in heartbeat["stale"]:
                    self.stdout.write(f"  - {job['job_key']} overdue by {job['stale_for_seconds']}s")
            if heartbeat["paused"]:
                self.stdout.write(self.style.ERROR(f"{len(heartbeat['paused'])} paused job(s):"))
                for job in heartbeat["paused"]:
                    self.stdout.write(f"  - {job['job_key']}: {job['last_error']}")
