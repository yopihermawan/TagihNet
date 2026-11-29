"""Rehearse the PostgreSQL 0017–0018 upgrade using only disposable lab databases."""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
from contextlib import ExitStack, contextmanager
from datetime import date
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.backup_archive import atomic_output, generate_key, read_key, verify_archive
from core.backup_database import pg_config, postgres_backup, postgres_restore
from scripts.document_issuer_pg import check_metadata, compare_snapshots, snapshot_connection
from scripts.recovery_package import export_package, materials
from scripts.recovery_receipt import write_receipt
from scripts.verify_monitored_restore import RestoreCleanupError, connect, database_snapshot, frozen_archive
from scripts.verify_received_restore import verify_received

LEGACY = "0017_isolation_scheduler"
MIGRATION = "0018_network_recovery"
MODELS = {"networkjobretry"}
LAB_DATABASES = {"tagihnet_lab", "tagihnet_ci"}


def seed_legacy():
    import pyotp
    from django.db import connection, transaction
    from django.db.migrations.executor import MigrationExecutor
    from core.security import encrypt_secret

    executor = MigrationExecutor(connection)
    assert ("core", LEGACY) in executor.loader.applied_migrations
    assert ("core", MIGRATION) not in executor.loader.applied_migrations
    history = executor.loader.project_state([("core", LEGACY), ("auth", "0012_alter_user_first_name_max_length")]).apps
    users = history.get_model("auth", "User").objects
    models = {name: history.get_model("core", name).objects for name in (
        "Tenant", "Plan", "Customer", "Membership", "MFADevice", "Invoice", "InvoiceLine",
        "Payment", "PaymentReversal", "NetworkJob", "IsolationSchedule", "ScheduledIsolation",
    )}
    period = date(2026, 11, 1)
    due = date(2026, 11, 20)
    with transaction.atomic():
        for number in (1, 2):
            tenant = models["Tenant"].create(name=f"ISP Migrasi Fiktif {number}")
            user = users.create_user(username=f"migration-owner-{number}")
            models["Membership"].create(user=user, tenant=tenant, role="owner")
            plan = models["Plan"].create(tenant=tenant, name="Paket Fiktif", speed_mbps=30, price=150000)
            customer = models["Customer"].create(tenant=tenant, plan=plan, name="Pelanggan Fiktif",
                code=f"MIG-{number}", username=f"migration-customer-{number}", phone=f"08120023000{number}",
                address="Alamat fixture", area="Lab")
            invoice = models["Invoice"].create(tenant=tenant, customer=customer, period=period,
                due_date=due, customer_name=customer.name, customer_address=customer.address,
                subtotal=150000, total=150000)
            models["InvoiceLine"].create(invoice=invoice, description="Layanan fiktif", quantity=1, unit_price=150000)
            payment = models["Payment"].create(tenant=tenant, invoice=invoice, recorded_by=user,
                                                amount=25000, event_key=uuid.uuid4())
            models["PaymentReversal"].create(payment=payment, recorded_by=user, reason="Koreksi fiktif")
            models["MFADevice"].create(user=user, encrypted_secret=encrypt_secret(pyotp.random_base32()))
            schedule = models["IsolationSchedule"].create(tenant=tenant)
            pending = models["NetworkJob"].create(tenant=tenant, customer=customer)
            models["ScheduledIsolation"].create(schedule=schedule, schedule_version=schedule.version,
                                                job=pending, invoice=invoice, eligible_on=due)
            models["NetworkJob"].create(tenant=tenant, customer=customer, status="failed", attempts=3,
                                        result="Gangguan perangkat simulasi")
            # Set a sequence high-water mark above the largest ID left in the table.
            deleted = models["NetworkJob"].create(tenant=tenant, customer=customer)
            deleted.delete()


def exercise_retry():
    import time
    from django.contrib.auth import get_user_model
    from core.models import Invoice, NetworkJob, NetworkJobRetry
    from core.network_recovery import confirm_retry, review_retry

    owner = get_user_model().objects.get(username="migration-owner-1")
    failed = NetworkJob.objects.get(tenant=owner.membership.tenant, status="failed")
    original = NetworkJob.objects.values().get(pk=failed.pk)
    assert not NetworkJobRetry.objects.exists()
    token = review_retry(owner, failed.pk, "Perangkat simulasi diperiksa pada latihan migrasi.")
    replacement, created = confirm_retry(owner, failed.pk, token, time.time(), owner.membership.session_version)
    replay, added = confirm_retry(owner, failed.pk, token, time.time(), owner.membership.session_version)
    assert created and not added and replacement.pk == replay.pk
    assert NetworkJobRetry.objects.get(job=replacement).failed_job_id == failed.pk
    assert NetworkJob.objects.values().get(pk=failed.pk) == original
    assert Invoice.objects.get(tenant=owner.membership.tenant).balance == 150000


def exercise_post_backup_payments(first_key, second_key):
    from django.conf import settings
    from django.contrib.auth import get_user_model
    from django.db import connection
    from core.billing import record_payment, reverse_payment
    from core.models import Invoice

    if (not settings.SIMULATION or connection.vendor != "postgresql"
            or not re.fullmatch(r"tagihnet_upgrade_[0-9a-f]{32}", connection.settings_dict["NAME"])):
        raise ValueError("Post-backup payments require a disposable simulation database")
    owner = get_user_model().objects.get(username="migration-owner-1")
    tenant = owner.membership.tenant
    invoice = Invoice.objects.get(tenant=tenant)
    starting_balance = invoice.balance
    first, first_created = record_payment(tenant, invoice.pk, 40000, uuid.UUID(first_key), owner, "Latihan pascabackup")
    second, second_created = record_payment(tenant, invoice.pk, 15000, uuid.UUID(second_key), owner, "Latihan reversal")
    reversal = reverse_payment(tenant, second.pk, "Koreksi pembayaran fiktif", owner)
    assert str(first.event_key) == first_key and str(second.event_key) == second_key
    assert reversal.payment_id == second.pk
    print("POST_BACKUP:" + json.dumps({"starting_balance": starting_balance,
                                      "ending_balance": Invoice.objects.get(pk=invoice.pk).balance,
                                      "payments_created": int(first_created) + int(second_created)}))


@contextmanager
def fresh_database(control, report):
    from psycopg import sql

    name = "tagihnet_upgrade_" + uuid.uuid4().hex
    control.execute(sql.SQL("CREATE DATABASE {} WITH TEMPLATE template0").format(sql.Identifier(name)))
    if report["cleanup"] == "not_needed":
        report["cleanup"] = "passed"
    try:
        yield name
    finally:
        try:
            control.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))
        except Exception:
            report["cleanup"] = "failed"
            report["failures"].append("database_cleanup")
            raise


def manage(environ, database, *arguments, capture=False):
    result = subprocess.run([sys.executable, str(ROOT / "manage.py"), *arguments],
        cwd=ROOT, env={**environ, "TAGIHNET_DB_NAME": database},
        stdout=subprocess.PIPE if capture else subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        text=True, check=True, timeout=60)
    return result.stdout


def apply_billing_fixture(environ, database, event_keys):
    first_key, second_key = map(str, event_keys)
    output = manage(environ, database, "shell", "-c",
                    "from scripts.verify_network_recovery_migration import exercise_post_backup_payments; "
                    f"exercise_post_backup_payments({first_key!r}, {second_key!r})", capture=True)
    return json.loads(next(line.removeprefix("POST_BACKUP:") for line in output.splitlines()
                           if line.startswith("POST_BACKUP:")))


def billing_additions(before, after):
    counts = {}
    for kind, table in (("payments", "core_payment"), ("reversals", "core_paymentreversal"),
                        ("audit_events", "core_auditevent"), ("network_jobs", "core_networkjob")):
        original = before["tables"][table]["rows"]
        committed = after["tables"][table]["rows"]
        assert all(committed.get(pk) == digest for pk, digest in original.items())
        counts[kind] = len(committed.keys() - original.keys())
    return counts


def snapshot(config, name):
    with connect(config, name) as connection:
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        connection.execute("SET LOCAL TIME ZONE 'UTC'")
        return snapshot_connection(connection)


def verify(environ):
    report = {"scope": "disposable_postgresql_forward_migration", "from": LEGACY, "to": MIGRATION,
              "status": "failed", "cleanup": "not_needed", "failures": [], "production_ready": False}
    phase = "lab_config"
    try:
        config = pg_config(environ)
        if (environ.get("TAGIHNET_DEBUG") != "1" or environ.get("TAGIHNET_SIMULATION") != "1"
                or config["HOST"] != "127.0.0.1" or config["NAME"] not in LAB_DATABASES):
            raise ValueError("Use the local PostgreSQL lab or the isolated CI service")
        with tempfile.TemporaryDirectory(prefix="tagihnet-migration-") as folder:
            root = Path(folder)
            env = {name: value for name, value in environ.items()
                   if name not in {"TAGIHNET_SECRET_KEY", "TAGIHNET_SECRET_KEY_FILE",
                                   "TAGIHNET_MFA_KEY", "TAGIHNET_MFA_KEY_FILE"}}
            env.update(DJANGO_SETTINGS_MODULE="config.settings", TAGIHNET_DATA_DIR=str(root / "app"))
            with (connect(config, config["NAME"], autocommit=True) as control,
                  ExitStack() as databases, ExitStack() as source_database):
                role = control.execute("SELECT rolsuper,rolcreatedb FROM pg_roles WHERE rolname=current_user").fetchone()
                if role != (False, True):
                    raise ValueError("Use a non-superuser lab role with CREATEDB")
                phase = "legacy_fixture"
                source = source_database.enter_context(fresh_database(control, report))
                for targets in (("auth",), ("sessions",), ("core", LEGACY)):
                    manage(env, source, "migrate", *targets, "--noinput", "--verbosity=0")
                manage(env, source, "shell", "-c",
                       "from scripts.verify_network_recovery_migration import seed_legacy; seed_legacy()")
                before = snapshot(config, source)
                assert "core_networkjobretry" not in before["tables"]

                phase = "encrypted_backup"
                key_file, archive = root / "key.json", root / "legacy.tnbk"
                generate_key(key_file)
                key = read_key(key_file)
                source_env = {**env, "TAGIHNET_DB_NAME": source}
                postgres_backup(archive, key, source_env)
                archive_header = verify_archive(archive, key)

                phase = "forward_migration"
                upgraded = databases.enter_context(fresh_database(control, report))
                postgres_restore(archive, upgraded, key, source_env)
                assert snapshot(config, upgraded) == before
                manage(env, upgraded, "migrate", "core", MIGRATION, "--noinput", "--verbosity=0")
                current = snapshot(config, upgraded)
                additions = compare_snapshots(before, current, MODELS)
                with connect(config, upgraded) as connection:
                    connection.execute("SET TRANSACTION READ ONLY")
                    check_metadata(connection, additions, MODELS, MIGRATION)
                manage(env, upgraded, "migrate", "core", MIGRATION, "--noinput", "--verbosity=0")
                assert snapshot(config, upgraded) == current

                phase = "retry_after_migration"
                manage(env, upgraded, "shell", "-c",
                       "from scripts.verify_network_recovery_migration import exercise_retry; exercise_retry()")

                phase = "restore_legacy"
                assert snapshot(config, source) == before
                package, keys, receipt = root / "package", root / "keys", root / "receipt.json"
                export_package(archive, key_file, root / "app/.mfa_key", package, keys)
                with connect(config, source) as connection:
                    logical_state = database_snapshot(connection)
                mfa_count = len(before["tables"]["core_mfadevice"]["rows"])
                write_receipt(receipt, materials(package, keys), logical_state, mfa_count)
                receiver = root / "receiver"
                receiver.mkdir(mode=0o700)
                shutil.copytree(package, receiver / "package")
                shutil.copytree(keys, receiver / "keys")
                shutil.copy2(receipt, receiver / "receipt.json")

                phase = "post_backup_billing"
                event_keys = (uuid.uuid4(), uuid.uuid4())
                source_billing = apply_billing_fixture(env, source, event_keys)
                assert source_billing == {"starting_balance": 150000, "ending_balance": 110000, "payments_created": 2}
                expected_billing = billing_additions(before, snapshot(config, source))
                assert expected_billing == {"payments": 2, "reversals": 1, "audit_events": 3, "network_jobs": 3}
                billing_gap = {"restored_balance_rupiah": source_billing["starting_balance"],
                               "source_balance_rupiah": source_billing["ending_balance"],
                               "balance_gap_rupiah": source_billing["starting_balance"] - source_billing["ending_balance"],
                               "payments_missing": expected_billing["payments"],
                               "reversals_missing": expected_billing["reversals"]}

                phase = "received_restore_after_source_loss"
                source_database.close()
                assert control.execute("SELECT 1 FROM pg_database WHERE datname=%s", [source]).fetchone() is None
                received = verify_received(receiver / "package", receiver / "keys", receiver / "receipt.json",
                                           environ=env)
                assert received["status"] == "passed" and received["disposable_database_removed"]
                assert received["timing"]["archive_created_at"] == archive_header["created_at"]
                assert received["timing"]["lab_drill_seconds"] >= received["restore_seconds"] >= 0

                phase = "post_backup_billing_replay"
                replay_target = databases.enter_context(fresh_database(control, report))
                material = materials(receiver / "package", receiver / "keys")
                with frozen_archive(receiver / "package" / "archive.tnbk", material) as (frozen, _):
                    postgres_restore(frozen, replay_target, material.key, env)
                assert snapshot(config, replay_target) == before
                applied = apply_billing_fixture(env, replay_target, event_keys)
                assert applied == source_billing
                after_replay = snapshot(config, replay_target)
                assert billing_additions(before, after_replay) == expected_billing
                duplicate = apply_billing_fixture(env, replay_target, event_keys)
                assert duplicate == {"starting_balance": 110000, "ending_balance": 110000, "payments_created": 0}
                assert snapshot(config, replay_target) == after_replay

                phase = "historical_restore"
                historical = verify_received(receiver / "package", receiver / "keys", None, environ=env)
                assert historical["scope"] == "historical_postgresql_restore"
                assert historical["counts"] == received["counts"] and historical["counts"]["mfa_records"] == 2
                assert historical["disposable_database_removed"]
                wrong_mfa = root / "wrong-mfa.key"
                with atomic_output(wrong_mfa) as stream:
                    stream.write(Fernet.generate_key())
                wrong_package, wrong_keys = root / "wrong-package", root / "wrong-keys"
                export_package(archive, key_file, wrong_mfa, wrong_package, wrong_keys)
                try:
                    verify_received(wrong_package, wrong_keys, None, environ=env)
                except InvalidToken:
                    pass
                else:
                    raise AssertionError("Historical restore accepted an incompatible MFA key")

                report.update(tables_preserved=len(before["tables"]),
                    rows_preserved=sum(len(table["rows"]) for table in before["tables"].values()),
                    sequences_verified=len(before["sequences"]), new_tables=1,
                    migration_metadata={table: len(ids) for table, ids in additions.items()},
                    repeat_migration_unchanged=True, retry_replay_passed=True, legacy_archive_restored=True,
                    received_package_verified_after_source_removal=True, received_restore_timing_verified=True,
                    post_backup_billing=billing_gap,
                    post_backup_replay={"balance_rupiah": applied["ending_balance"], "additions": expected_billing,
                                        "repeat_unchanged": True},
                    historical_restore_mfa_records=historical["counts"]["mfa_records"],
                    historical_restore_wrong_mfa_refused=True)
                phase = "cleanup"
        report["status"] = "passed"
    except Exception as error:
        if isinstance(error, RestoreCleanupError):
            report["cleanup"] = "failed"
        report["failures"].append("migration_" + type(error).__name__)
        report["failed_phase"] = phase
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if os.path.lexists(args.output):
        parser.error("Gunakan nama laporan baru.")
    result = verify(os.environ)
    with atomic_output(args.output) as stream:
        stream.write((json.dumps(result, sort_keys=True, indent=2) + "\n").encode())
    print(json.dumps(result, sort_keys=True))
    return int(result["status"] != "passed")


if __name__ == "__main__":
    raise SystemExit(main())
