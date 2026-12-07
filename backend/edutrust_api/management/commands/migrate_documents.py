"""manage.py migrate_documents — re-encrypt stored files to AES-256-GCM.

The document store used a bespoke HMAC-SHA256-keystream envelope (`EDD1`). It has
been replaced by AES-256-GCM (`EDG1`). Reads accept both formats, so nothing
breaks the moment the code is deployed — but the whole point of the swap is to
stop depending on the retired construction, which means the files already on disk
have to be rewritten.

This command does that. It is safe to run repeatedly and safe to interrupt: each
file is either still in the old envelope or fully rewritten, never half-written.

Examples
--------
    # what would change, without touching anything
    python manage.py migrate_documents --dry-run

    # migrate everything
    python manage.py migrate_documents

    # work through a large store in bounded batches
    python manage.py migrate_documents --limit 500

Exit codes
----------
    0  every file is on AES-256-GCM (or there was nothing to do)
    1  at least one file could not be migrated — see the report; nothing was
       rewritten for those files, so they are still readable and can be retried
       once the cause is understood
    2  configuration problem (e.g. DOCUMENT_STORAGE_KEY missing where required)
"""
from __future__ import annotations

import json

from django.core.management.base import BaseCommand, CommandError

from edutrust_api import document_storage
from edutrust_api.errors import ApiError


class Command(BaseCommand):
    help = "Re-encrypt stored verification documents from the retired EDD1 envelope to AES-256-GCM."

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run", action="store_true",
            help="report what would be migrated without writing anything",
        )
        parser.add_argument(
            "--limit", type=int, default=None,
            help="migrate at most N documents (useful for large stores)",
        )
        parser.add_argument(
            "--json", action="store_true", help="machine-readable summary",
        )

    def handle(self, *args, **options):
        try:
            summary = document_storage.migrate_storage_envelopes(
                dry_run=options["dry_run"], limit=options["limit"],
            )
        except ApiError as exc:
            # typically DOCUMENT_STORAGE_KEY unset in a deployed environment
            raise CommandError(f"{exc.code}: {exc.message}")

        if options["json"]:
            self.stdout.write(json.dumps(summary, indent=2))
            return self._finish(summary)

        verb = "would migrate" if summary["dry_run"] else "migrated"
        self.stdout.write(f"Documents examined: {summary['total']}")
        self.stdout.write(f"  {verb:14}: {summary['migrated']}")
        self.stdout.write(f"  already AES-256-GCM: {summary['already_migrated']}")
        for key in ("missing", "undecryptable", "hash_mismatch", "unknown_envelope"):
            if summary[key]:
                self.stdout.write(f"  {key:14}: {summary[key]}")

        if summary["failures"]:
            self.stdout.write("")
            self.stdout.write(self.style.WARNING(
                "These files were NOT modified and remain readable in their current envelope:"))
            for failure in summary["failures"]:
                self.stdout.write(f"  [{failure['status']}] {failure['storage_key']}")
            self.stdout.write("")
            self.stdout.write(
                "A file reported undecryptable usually means DOCUMENT_STORAGE_KEY does not "
                "match the key it was written with. Do not delete these rows: the files are "
                "the evidence behind approved teacher identities."
            )
        else:
            self.stdout.write("")
            self.stdout.write(self.style.SUCCESS("All stored documents use AES-256-GCM."))

        return self._finish(summary)

    def _finish(self, summary: dict) -> None:
        if summary["failures"]:
            # Non-zero so a deployment script or CI job notices.
            raise SystemExit(1)
        return None
