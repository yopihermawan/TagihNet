import io
import json
import os
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

from cryptography.fernet import Fernet
from django.test import SimpleTestCase

from core.backup_archive import ArchiveError, encrypt_stream, generate_key, read_key
from scripts import recovery_package, staging_backup_custody as custody, staging_backup_inventory as inventory, staging_ops as ops
from scripts import verify_monitored_restore as restore_check


class BackupInventoryTests(SimpleTestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='tagihnet-inventory-test-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.stage = self.root / 'stage'
        self.stage.mkdir()
        self.state = {'project': 'tagihnet-stage-0123456789', 'directory': str(self.stage), 'initialized': True}
        ops.write_json(self.stage / 'manifest.json', self.state)
        self.secret = self.stage / 'secrets'
        self.secret.mkdir(mode=0o700)
        self.keyfile = self.secret / 'backup-key.json'
        generate_key(self.keyfile)
        self.key = read_key(self.keyfile)
        self.mfa = self.secret / 'mfa-key'
        self.mfa.write_bytes(Fernet.generate_key())
        self.mfa.chmod(0o600)
        self.config = ops.configure(self.stage, backup_enabled=True)
        self.folder = Path(self.config['backup_directory'])
        self.latest = self.folder / 'tracked.tnbk'
        self.checked_at = datetime(2026, 11, 21, 18, 0, tzinfo=timezone.utc)
        with patch('core.backup_archive.datetime') as clock:
            clock.now.return_value = self.checked_at - timedelta(hours=5)
            encrypt_stream(io.BytesIO(b'PGDMPprivate fixture'), self.latest, self.key, 'postgresql')
        self.job_file = self.stage / 'ops/backup.json'
        self.job = {'last_archive': str(self.latest), 'last_success_at': self.checked_at.timestamp(), 'failed': False}
        ops.write_json(self.job_file, self.job)
        self.packages = self.root / 'archives'
        self.keys = self.root / 'keys'
        self.packages.mkdir(mode=0o700)
        self.keys.mkdir(mode=0o700)
        self.output = self.root / 'results' / 'inventory.json'

    def export(self, name='current', archive=None):
        with patch.object(recovery_package, 'exporter_commit', return_value='a' * 40):
            return recovery_package.export_package(archive or self.latest, self.keyfile, self.mfa,
                                                   self.packages / name, self.keys / name)

    def inspect(self, custody=False):
        roots = (self.packages, self.keys) if custody else (None, None)
        return inventory.inventory(self.stage, self.output, *roots, now=self.checked_at)

    def ensure(self, now=None):
        with patch.object(recovery_package, 'exporter_commit', return_value='a' * 40):
            return custody.ensure_pair(self.stage, self.packages, self.keys,
                                       now=self.checked_at.timestamp() if now is None else now)

    def aged_archive(self, name, age_days):
        target = self.folder / name
        with patch('core.backup_archive.datetime') as clock:
            clock.now.return_value = self.checked_at - timedelta(days=age_days)
            encrypt_stream(io.BytesIO(b'PGDMPretention fixture'), target, self.key, 'postgresql')
        return target

    def test_retention_uses_authenticated_cutoff_and_protects_monitored_and_newest_archives(self):
        tracked = self.aged_archive('tracked-old.tnbk', 20)
        aged = self.aged_archive('aged-with-copy.tnbk', 9)
        self.aged_archive('aged-without-copy.tnbk', 10)
        self.aged_archive('cutoff.tnbk', 7)
        ops.write_json(self.job_file, {**self.job, 'last_archive': str(tracked)})
        self.export('last', tracked)
        self.export('duplicate', tracked)
        self.export('received', aged)
        os.utime(aged, (self.checked_at.timestamp(), self.checked_at.timestamp()))

        contents = {path.name: path.read_bytes() for path in self.folder.iterdir()}
        report = self.inspect(custody=True)
        plan = inventory.retention_plan(report, 7, 1)
        decisions = {row['name']: (row['decision'], row['reason']) for row in plan['decisions']}
        self.assertEqual(decisions, {
            self.latest.name: ('retain', 'newest_archives'),
            tracked.name: ('retain', 'monitored_backup'),
            'cutoff.tnbk': ('retain', 'within_retention_window'),
            aged.name: ('review', 'outside_retention_window'),
            'aged-without-copy.tnbk': ('needs_verified_copy', 'no_matching_custody'),
        })
        self.assertEqual(plan['archive_counts'], {'retain': 3, 'review': 1, 'needs_verified_copy': 1, 'blocked': 0})
        self.assertEqual(plan['custody_coverage'], {
            'all': {'matched': 2, 'missing': 3, 'unknown': 0},
            'retained': {'matched': 1, 'missing': 2, 'unknown': 0},
        })
        self.assertEqual(plan['logical_bytes']['review'], aged.stat().st_size)
        self.assertEqual(sum(plan['logical_bytes'].values()), report['archive_bytes'])
        self.assertEqual(inventory.retention_plan(report, 7, 3)['archive_counts']['review'], 0)
        self.assertEqual({path.name: path.read_bytes() for path in self.folder.iterdir()}, contents)

    def test_retention_requires_verified_custody_and_blocks_unverified_inventory(self):
        aged = self.aged_archive('aged.tnbk', 10)
        plan = inventory.retention_plan(self.inspect(), 7, 1)
        self.assertEqual(plan['archive_counts']['needs_verified_copy'], 1)
        self.assertEqual(plan['custody_coverage'], {
            'all': {'matched': 0, 'missing': 0, 'unknown': 2},
            'retained': {'matched': 0, 'missing': 0, 'unknown': 1},
        })
        self.export()
        damaged = bytearray(aged.read_bytes())
        damaged[-1] ^= 1
        aged.write_bytes(damaged)
        plan = inventory.retention_plan(self.inspect(custody=True), 7, 1)
        self.assertEqual(plan['status'], 'blocked')
        self.assertEqual(plan['archive_counts'], {'retain': 0, 'review': 0, 'needs_verified_copy': 0, 'blocked': 2})
        self.assertEqual(plan['custody_coverage'], {
            'all': {'matched': 0, 'missing': 0, 'unknown': 2},
            'retained': {'matched': 0, 'missing': 0, 'unknown': 0},
        })

    def test_archive_identity_change_after_verification_blocks_retention(self):
        aged = self.aged_archive('aged.tnbk', 10)
        read_details = inventory.archive_details

        def read_with_change(path, key):
            details = read_details(path, key)
            if path == self.latest:
                os.utime(aged, (1, 1))
            return details

        with patch.object(inventory, 'archive_details', side_effect=read_with_change):
            report = self.inspect()
        self.assertEqual(report['issues'], ['inventory_changed'])
        self.assertEqual(inventory.retention_plan(report, 7, 1)['status'], 'blocked')

    def test_retention_cli_requires_both_positive_values_before_inventory(self):
        options = (('--retain-days', '7'), ('--keep-latest', '3'),
                   ('--retain-days', '0', '--keep-latest', '3'),
                   ('--retain-days', '7', '--keep-latest', '-1'))
        for arguments in options:
            with (self.subTest(arguments=arguments),
                  patch.object(inventory.sys, 'argv', ['inventory', '--output', str(self.output), *arguments]),
                  patch.object(inventory, 'inventory') as inspect, redirect_stderr(io.StringIO()),
                  self.assertRaises(SystemExit)):
                inventory.main()
            inspect.assert_not_called()
        self.assertFalse(self.output.exists())

    def test_read_only_inventory_authenticates_age_and_matches_ciphertext(self):
        self.export()
        other = self.folder / 'other.tnbk'
        encrypt_stream(io.BytesIO(b'PGDMPprivate fixture'), other, self.key, 'postgresql')
        os.utime(self.latest, (1, 1))
        files = [self.latest, other, self.job_file, self.packages / 'current' / 'archive.tnbk', self.keyfile, self.mfa]
        before = [path.read_bytes() for path in files]
        report = self.inspect(custody=True)
        self.assertEqual(report['status'], 'verified')
        self.assertEqual(report['latest_archive'], self.latest.name)
        self.assertEqual(report['latest_age_seconds'], 18000)
        self.assertEqual(report['archive_bytes'], self.latest.stat().st_size + other.stat().st_size)
        matches = {record['name']: record['custody_packages'] for record in report['archives']}
        self.assertEqual(matches, {other.name: [], self.latest.name: ['current']})
        self.assertEqual([path.read_bytes() for path in files], before)
        self.assertFalse(self.output.exists())
        public = json.dumps(report)
        self.assertNotIn(str(self.root), public)
        self.assertNotIn(self.mfa.read_text(), public)
        self.assertNotIn('PGDMPprivate fixture', public)

    def test_tampered_archive_link_non_dump_and_missing_custody_are_reported(self):
        self.export()
        (self.keys / 'incomplete').mkdir(mode=0o700)
        link = self.folder / 'alias.tnbk'
        link.symlink_to(self.latest)
        not_dump = self.folder / 'wrong-format.tnbk'
        encrypt_stream(io.BytesIO(b'not a dump'), not_dump, self.key, 'postgresql')
        data = bytearray(self.latest.read_bytes())
        data[-1] ^= 1
        self.latest.write_bytes(data)
        report = self.inspect(custody=True)
        self.assertEqual(report['status'], 'attention')
        self.assertEqual(set(report['issues']), {'archive_unverified', 'latest_archive_unverified', 'custody_unverified'})
        self.assertTrue(all(row['created_at'] is None for row in report['archives']))
        self.assertIsNone(next(row['bytes'] for row in report['archives'] if row['name'] == link.name))
        self.assertIsNone(report['latest_age_seconds'])
        self.assertEqual(self.latest.read_bytes(), bytes(data))

    def test_historical_custody_under_a_different_mfa_key_is_not_a_current_match(self):
        self.export()
        self.mfa.write_bytes(Fernet.generate_key())
        report = self.inspect(custody=True)
        self.assertEqual(report['packages'], [{'name': 'current', 'status': 'verified', 'mfa_matches_staging': False}])
        self.assertEqual(report['issues'], ['latest_custody_unverified'])

    def test_outside_directory_reference_cannot_be_used_as_latest(self):
        outside = self.root / self.latest.name
        self.latest.rename(outside)
        self.latest.write_bytes(outside.read_bytes())
        self.latest.chmod(0o600)
        ops.write_json(self.job_file, {**self.job, 'last_archive': str(outside), 'failed': True})
        report = self.inspect()
        self.assertEqual(report['archive_count'], 1)
        self.assertIsNone(report['latest_archive'])
        self.assertEqual(report['issues'], ['backup_job_failed', 'latest_archive_unverified'])

    def test_metadata_change_during_scan_is_reported(self):
        def verify(path, key):
            result = recovery_package.archive_details(path, key)
            ops.write_json(self.job_file, {**self.job, 'failed': True})
            return result

        with patch.object(inventory, 'archive_details', side_effect=verify):
            report = self.inspect()
        self.assertEqual(report['issues'], ['inventory_changed'])

    def test_cli_publishes_private_no_clobber_report_outside_input_directories(self):
        arguments = ['inventory', '--directory', str(self.stage), '--output', str(self.output)]
        with patch.object(inventory.sys, 'argv', arguments), redirect_stdout(io.StringIO()):
            self.assertEqual(inventory.main(), 0)
        saved = self.output.read_bytes()
        self.assertEqual(self.output.stat().st_mode & 0o777, 0o600)
        self.assertEqual(json.loads(saved)['status'], 'verified')
        with patch.object(inventory.sys, 'argv', arguments), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            inventory.main()
        self.assertEqual(self.output.read_bytes(), saved)
        with self.assertRaises(ValueError):
            inventory.inventory(self.stage, self.folder / 'unsafe.json')
        with self.assertRaises(ValueError):
            inventory.inventory(self.stage, self.output, self.packages)

    def test_prepare_reuses_exact_existing_pair_without_exporting(self):
        self.export()
        with patch.object(recovery_package, 'export_package') as export:
            result = self.ensure()
        export.assert_not_called()
        self.assertEqual(result['status'], 'reused')
        self.assertEqual(result['package_dir'], str(self.packages / 'current'))
        self.assertEqual(result['keys_dir'], str(self.keys / 'current'))
        self.assertEqual(ops.read_json(self.job_file), self.job)

    def test_prepare_follows_a_new_watcher_backup_then_reuses_the_new_pair(self):
        self.export('older')
        scheduled = self.checked_at.timestamp() + self.config['backup_interval']

        def dump(directory, target, key):
            with patch('core.backup_archive.datetime') as clock:
                clock.now.return_value = datetime.fromtimestamp(scheduled, timezone.utc)
                encrypt_stream(io.BytesIO(b'PGDMPnew snapshot'), target, key, 'postgresql')

        with (patch.object(ops, 'backup', side_effect=dump),
              patch.object(ops, 'check', return_value={'checked_at': scheduled, 'issues': []})):
            ops.tick(self.stage, now=scheduled)

        recorded = ops.read_json(self.job_file)
        first = self.ensure(now=scheduled)
        second = self.ensure(now=scheduled)
        self.assertEqual(first['status'], 'created')
        self.assertEqual(second, {**first, 'status': 'reused'})
        expected = recovery_package.archive_details(Path(recorded['last_archive']), self.key)
        copied = recovery_package.verify_package(first['package_dir'], first['keys_dir'])
        self.assertEqual(copied['archive_sha256'], expected['archive_sha256'])
        self.assertEqual(first['archive'], Path(recorded['last_archive']).name)
        self.assertEqual(ops.read_json(self.job_file), recorded)
        self.assertEqual(len(list(self.packages.iterdir())), 2)

    def test_prepare_refuses_unmanaged_or_inactive_sources_before_export(self):
        changed = ({'recovery_pending': True}, {'restore_state': 'failed'}, {'initialized': False})
        with patch.object(recovery_package, 'export_package') as export:
            for update in changed:
                with self.subTest(update=update), self.assertRaises(ArchiveError):
                    ops.write_json(self.stage / 'manifest.json', {**self.state, **update})
                    self.ensure()
            ops.write_json(self.stage / 'manifest.json', self.state)
            outside = self.root / 'external.tnbk'
            self.latest.rename(outside)
            ops.write_json(self.job_file, {**self.job, 'last_archive': str(outside)})
            with self.assertRaises(ArchiveError):
                self.ensure()
        export.assert_not_called()

    def test_prepare_uses_authenticated_archive_time_as_well_as_job_metadata(self):
        now = self.checked_at.timestamp() + self.config['backup_interval']
        ops.write_json(self.job_file, {**self.job, 'last_success_at': now})
        with self.assertRaisesMessage(ArchiveError, 'Tanggal arsip terautentikasi'):
            self.ensure(now=now)
        self.assertFalse(list(self.packages.iterdir()))

    def test_partial_export_is_preserved_and_next_attempt_creates_a_complete_pair(self):
        with patch.object(recovery_package, 'copy_archive', side_effect=OSError('fixture interrupted copy')):
            with self.assertRaises(OSError):
                self.ensure()
        partial = next(self.packages.iterdir())
        self.assertFalse((partial / 'manifest.json').exists())
        created = self.ensure()
        self.assertEqual(created['status'], 'created')
        self.assertNotEqual(Path(created['package_dir']), partial)
        self.assertEqual(list(partial.iterdir()), [])
        self.assertEqual(self.ensure()['status'], 'reused')

    def test_digest_match_with_tampered_ciphertext_is_not_reused(self):
        self.export()
        old_copy = self.packages / 'current' / 'archive.tnbk'
        damaged = bytearray(old_copy.read_bytes())
        damaged[-1] ^= 1
        old_copy.write_bytes(damaged)
        created = self.ensure()
        self.assertEqual(created['status'], 'created')
        self.assertEqual(old_copy.read_bytes(), bytes(damaged))

    def test_new_backup_published_during_copy_is_not_reported_as_current(self):
        export = recovery_package.export_package

        def rotate_job(*args):
            copied = export(*args)
            ops.write_json(self.job_file, {**self.job, 'last_archive': str(self.folder / 'next.tnbk')})
            return copied

        with patch.object(recovery_package, 'export_package', side_effect=rotate_job):
            with self.assertRaisesMessage(ArchiveError, 'Backup aktif berubah'):
                self.ensure()
        result = next(self.packages.iterdir())
        recovery_package.verify_package(result, self.keys / result.name)

    def test_prepare_lock_serializes_calls_for_the_same_source(self):
        with ops.ops_lock(self.stage, '.custody.lock'), patch.object(recovery_package, 'export_package') as export:
            with self.assertRaises(RuntimeError):
                self.ensure()
        export.assert_not_called()

    def test_restore_drill_refuses_nonmatching_custody_before_accessing_databases(self):
        self.export()
        self.mfa.write_bytes(Fernet.generate_key())
        with (patch.object(restore_check, 'database_container') as source,
              patch.object(restore_check, 'disposable_database') as target, self.assertRaises(ArchiveError)):
            restore_check.verify_restore(self.stage, self.packages / 'current', self.keys / 'current')
        source.assert_not_called()
        target.assert_not_called()

    def test_restore_drill_detects_source_drift_while_restoring_frozen_package(self):
        self.export()
        original = {'tables': {'example': [1, 'digest']}, 'sequences': {'id': [1, True]}, 'columns': 'same'}
        later = {**original, 'tables': {'example': [1, 'changed']}}
        lab = MagicMock()
        lab.__enter__.return_value = ('test_target', {}, {})
        connection = MagicMock()
        connection.__enter__.return_value = connection
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.rowcount = 0
        with (patch.object(restore_check, 'database_container', return_value='source'),
              patch.object(restore_check, 'source_snapshot', side_effect=[original, later]),
              patch.object(restore_check, 'disposable_database', return_value=lab),
              patch.object(restore_check, 'postgres_restore') as restore,
              patch.object(restore_check, 'connect', return_value=connection),
              patch.object(restore_check, 'database_snapshot', return_value=original)):
            result = restore_check.verify_restore(self.stage, self.packages / 'current', self.keys / 'current')
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(result['issues'], ['source_changed_during_check'])
        frozen, name, _, _ = restore.call_args.args
        self.assertEqual(name, 'test_target')
        self.assertNotEqual(frozen, self.packages / 'current/archive.tnbk')
        self.assertFalse(frozen.exists())
