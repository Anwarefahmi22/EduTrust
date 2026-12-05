"""Platform-admin bootstrap (post-merge verification finding D2).

Public registration is PARENT/TEACHER only by contract, so a fresh deployment
has no ADMIN/OPS account and `/admin` cannot be signed into. This command is the
supported seed path: it creates (or repairs) one account with the requested
roles and requires a strong password. It refuses to run in a deployed
environment unless explicitly acknowledged.

    python backend/manage.py create_platform_admin \
        --email ops@example.com --name "Ops Lead" --roles OPS,ADMIN \
        [--password '...'] [--force] [--i-know-this-is-production]

Password resolution order: --password, PLATFORM_ADMIN_PASSWORD env var,
interactive prompt. Existing accounts are left untouched unless --force.
"""
from __future__ import annotations

import getpass
import os
import re

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

MIN_PASSWORD_LENGTH = 12
ALLOWED_ROLES = ("ADMIN", "OPS", "SUPPORT", "TEACHER", "PARENT")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class Command(BaseCommand):
    help = "Create or repair a platform admin/ops account (seed path for /admin)."

    def add_arguments(self, parser):
        parser.add_argument("--email", required=True, help="Login email (also the identifier).")
        parser.add_argument("--name", default="Platform Admin", help="Full name.")
        parser.add_argument("--roles", default="ADMIN", help="Comma-separated roles: " + ", ".join(ALLOWED_ROLES))
        parser.add_argument("--password", default=None, help="Password (defaults to $PLATFORM_ADMIN_PASSWORD or a prompt).")
        parser.add_argument("--phone", default=None, help="Optional E.164 phone number.")
        parser.add_argument("--force", action="store_true", help="Reset the password/roles of an existing account.")
        parser.add_argument(
            "--i-know-this-is-production",
            action="store_true",
            dest="allow_deployed",
            help="Required when APP_ENV is not a development environment.",
        )

    def handle(self, *args, **options):
        # Deferred imports: the management command must load even if DB settings change.
        from edutrust_api.db import execute, fetchone, tx
        from edutrust_api.security import hash_password

        email = (options["email"] or "").strip().lower()
        if not EMAIL_RE.match(email):
            raise CommandError("A valid --email is required.")

        roles = [r.strip().upper() for r in (options["roles"] or "").split(",") if r.strip()]
        if not roles:
            raise CommandError("At least one role is required.")
        unknown = sorted(set(roles) - set(ALLOWED_ROLES))
        if unknown:
            raise CommandError(f"Unknown role(s): {', '.join(unknown)}. Allowed: {', '.join(ALLOWED_ROLES)}")
        if not ({"ADMIN", "OPS", "SUPPORT"} & set(roles)):
            raise CommandError("Refusing to create a platform account without ADMIN, OPS or SUPPORT.")

        if getattr(settings, "IS_DEPLOYED", False) and not options["allow_deployed"]:
            raise CommandError(
                f"APP_ENV={settings.APP_ENV} is a deployed environment. Re-run with "
                "--i-know-this-is-production once you are sure this is the intended database."
            )

        password = options["password"] or os.getenv("PLATFORM_ADMIN_PASSWORD") or ""
        if not password:
            password = getpass.getpass("Password for the platform account: ")
            confirm = getpass.getpass("Repeat the password: ")
            if password != confirm:
                raise CommandError("Passwords do not match.")
        if len(password) < MIN_PASSWORD_LENGTH:
            raise CommandError(f"Password must be at least {MIN_PASSWORD_LENGTH} characters.")

        with tx():
            existing = fetchone(
                "SELECT id::text, status::text FROM edutrust.users WHERE lower(email::text) = lower(%s) FOR UPDATE",
                [email],
            )
            if existing and not options["force"]:
                raise CommandError(
                    f"An account already exists for {email} (status {existing['status']}). "
                    "Use --force to reset its password and roles."
                )
            if existing:
                execute(
                    "UPDATE edutrust.users SET password_hash=%s, status='ACTIVE', full_name=%s WHERE id=%s",
                    [hash_password(password), options["name"], existing["id"]],
                )
                user_id = existing["id"]
                action = "updated"
            else:
                row = fetchone(
                    """
                    INSERT INTO edutrust.users (full_name, email, phone_e164, password_hash, status)
                    VALUES (%s, %s, %s, %s, 'ACTIVE')
                    RETURNING id::text
                    """,
                    [options["name"], email, options["phone"], hash_password(password)],
                )
                user_id = row["id"]
                action = "created"
            for role in roles:
                execute(
                    "INSERT INTO edutrust.user_roles (user_id, role) VALUES (%s, %s) "
                    "ON CONFLICT (user_id, role) DO NOTHING",
                    [user_id, role],
                )
            execute(
                "INSERT INTO edutrust.security_events (event_type, severity, user_id, metadata) "
                "VALUES ('ADMIN_ACCESS', 2, %s, %s::jsonb)",
                [user_id, '{"action": "PLATFORM_ADMIN_SEEDED", "source": "create_platform_admin"}'],
            )

        self.stdout.write(self.style.SUCCESS(f"Platform account {action}: {email} ({', '.join(roles)})"))
        self.stdout.write("Sign in at /admin with this email and password.")
