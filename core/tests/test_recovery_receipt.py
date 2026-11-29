import hashlib
import io
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from django.test import SimpleTestCase

from core.backup_archive import ArchiveError, ArchiveKey, encrypt_stream
from scripts.recovery_package import Material
from scripts.recovery_receipt import read_receipt, verify_snapshot, write_receipt
from scripts import verify_received_restore


class RecoveryReceiptTests(SimpleTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.receipt = self.root / "receipt.json"
        self.material = Material({"package_id": "a" * 32, "archive_sha256": "b" * 64},
                                 ArchiveKey("c" * 32, b"d" * 32), b"unused-fixture")
        self.snapshot = {"tables": {"table": [1, "row-digest"]}, "columns": "column-digest",
                         "sequences": {"id": [1, True]}}
        write_receipt(self.receipt, self.material, self.snapshot, 0)

    def test_receipt_is_private_and_matches_only_the_same_logical_snapshot(self):
        receipt = read_receipt(self.receipt, self.material)
        self.assertEqual(self.receipt.stat().st_mode & 0o777, 0o600)
        self.assertEqual(verify_snapshot(receipt, self.snapshot, 0),
                         {"tables": 1, "rows": 1, "sequences": 1, "mfa_records": 0})
        for different in ({**self.snapshot, "tables": {"table": [1, "changed"]}},
                          {**self.snapshot, "columns": "changed"},
                          {**self.snapshot, "sequences": {"id": [2, True]}}):
            with self.assertRaises(ArchiveError):
                verify_snapshot(receipt, different, 0)
        with self.assertRaises(ArchiveError):
            verify_snapshot(receipt, self.snapshot, 1)
        with self.assertRaises(ArchiveError):
            write_receipt(self.receipt, self.material, self.snapshot, 0)

    def test_different_archive_or_package_refuses_receipt_even_with_same_key(self):
        for field in ("package_id", "archive_sha256"):
            metadata = {**self.material.metadata, field: "e" * len(self.material.metadata[field])}
            with self.subTest(field=field), self.assertRaises(ArchiveError):
                read_receipt(self.receipt, Material(metadata, self.material.key, self.material.mfa))

    def test_changed_receipt_is_refused_before_reading_archive_or_creating_database(self):
        value = json.loads(self.receipt.read_text())
        value["counts"]["rows"] += 1
        self.receipt.write_text(json.dumps(value))
        with (patch.object(verify_received_restore, "materials", return_value=self.material),
              patch.object(verify_received_restore, "frozen_archive") as archive,
              patch.object(verify_received_restore, "restore_snapshot") as restore,
              self.assertRaises(ArchiveError)):
            verify_received_restore.verify_received(self.root / "package", self.root / "keys", self.receipt)
        archive.assert_not_called()
        restore.assert_not_called()

    def test_historical_restore_reports_counts_and_timing_from_authenticated_archive(self):
        package, keys = self.root / "package", self.root / "keys"
        package.mkdir(mode=0o700)
        archive = package / "archive.tnbk"
        created = datetime(2026, 11, 20, 1, 0, tzinfo=timezone.utc)
        started = datetime(2026, 11, 20, 4, 0, 0, 125000, timezone.utc)
        with patch("core.backup_archive.datetime") as header_clock:
            header_clock.now.return_value = created
            encrypt_stream(io.BytesIO(b"PGDMP test fixture"), archive, self.material.key, "postgresql")
        self.material.metadata.update(archive_size=archive.stat().st_size,
                                      archive_sha256=hashlib.sha256(archive.read_bytes()).hexdigest(),
                                      created_at=started.isoformat())
        os.utime(archive, (started.timestamp(), started.timestamp()))
        with (patch.object(verify_received_restore, "materials", return_value=self.material),
              patch.object(verify_received_restore, "read_receipt") as read,
              patch.object(verify_received_restore, "datetime", wraps=datetime) as clock,
              patch.object(verify_received_restore, "monotonic", side_effect=[100, 102.5]),
              patch.object(verify_received_restore, "restore_snapshot", return_value=(self.snapshot, 1.234, 2)) as restore):
            clock.now.return_value = started
            result = verify_received_restore.verify_received(package, keys, None)
        read.assert_not_called()
        restored_archive = restore.call_args.args[0]
        self.assertNotEqual(restored_archive, archive)
        self.assertFalse(restored_archive.exists())
        restore.assert_called_once_with(restored_archive, self.material, environ=None)
        self.assertEqual(result, {
            "status": "passed", "scope": "historical_postgresql_restore", "package_id": "a" * 32,
            "counts": {"tables": 1, "rows": 1, "sequences": 1, "mfa_records": 2}, "restore_seconds": 1.234,
            "timing": {"started_at": started.isoformat(), "archive_created_at": created.isoformat(),
                       "backup_age_seconds": 10800.125, "lab_drill_seconds": 2.5},
            "disposable_database_removed": True, "production_ready": False,
        })

    def test_cli_requires_one_explicit_restore_mode(self):
        output = self.root / "report.json"
        base = ["verify_received_restore.py", "--package-dir", "package", "--keys-dir", "keys", "--output", str(output)]
        for options in ([], ["--receipt", str(self.receipt), "--drill-only"]):
            with (self.subTest(options=options), patch("sys.argv", base + options), patch("sys.stderr"),
                  patch.object(verify_received_restore, "verify_received") as verify,
                  self.assertRaises(SystemExit) as error):
                verify_received_restore.main()
            self.assertEqual(error.exception.code, 2)
            verify.assert_not_called()
            self.assertFalse(output.exists())
