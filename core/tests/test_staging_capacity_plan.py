import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.test import SimpleTestCase

from scripts import staging_capacity_plan as plan


def estimate(size_key, size, *, available=1100):
    return {'docker_filesystem': {'available_bytes': available}, 'driver': 'vfs', 'issue': None, size_key: size}


FOOTPRINT = {'version': 1, 'commit': 'b' * 40, 'image_id': 'sha256:' + 'c' * 64,
             'layer_count': 8, 'uncompressed_layer_tar_bytes': 80}


class StagingCapacityPlanTests(SimpleTestCase):
    def test_capacity_and_watcher_reserve_are_separate_budgets(self):
        directory = Path('/tmp/test-staging-capacity')
        image = 'sha256:' + 'a' * 64
        recovery = estimate('estimated_bytes', 900)
        full = estimate('vfs_image_estimate_bytes', 1700)
        with (patch.object(plan, 'manifest', return_value={'image_id': image}),
              patch.object(plan.staging_ops, 'storage', return_value={'recovery_plan': recovery, 'minimum_free_bytes': 1500}) as storage,
              patch.object(plan, 'capacity_report', return_value=full) as load):
            result = plan.compare(directory)
        storage.assert_called_once_with(directory, recovery_plan=True)
        load.assert_called_once_with(None, image)
        self.assertEqual(result['status'], 'estimated')
        self.assertEqual(result['watcher_reserve_bytes'], 1500)
        held, compose = (result['plans'][name] for name in ('held_recovery', 'compose_load'))
        self.assertEqual((held['remaining_after_estimate_bytes'], held['extra_bytes_for_estimate'],
                          held['extra_bytes_to_keep_reserve']), (200, 0, 1300))
        self.assertEqual((compose['remaining_after_estimate_bytes'], compose['extra_bytes_for_estimate'],
                          compose['extra_bytes_to_keep_reserve']), (-600, 600, 2100))

    def test_candidate_uses_local_capacity_and_keeps_installed_estimates(self):
        directory = Path('/tmp/test-staging-capacity')
        recovery = estimate('estimated_bytes', 900) | {'application_image_bytes': 100}
        full = estimate('vfs_image_estimate_bytes', 1700) | {
            'image_sizes_bytes': {'application': 100}, 'vfs_app_copies': 6,
            'issue': 'load_image_estimate_no_headroom',
        }
        with (patch.object(plan, 'manifest', return_value={'image_id': 'installed'}),
              patch.object(plan.staging_ops, 'storage', return_value={'recovery_plan': recovery, 'minimum_free_bytes': 1500}),
              patch.object(plan, 'capacity_report', return_value=full) as load):
            result = plan.compare(directory, FOOTPRINT)
        load.assert_called_once_with(None, 'installed')
        self.assertEqual(result['status'], 'estimated')
        self.assertEqual(result['plans']['compose_load']['estimated_bytes'], 1700)
        self.assertEqual(result['candidate']['footprint'], FOOTPRINT)
        held, compose = (result['candidate']['plans'][name] for name in ('held_recovery', 'compose_load'))
        self.assertEqual((held['estimated_bytes'], held['extra_bytes_to_keep_reserve']), (860, 1260))
        self.assertEqual((compose['estimated_bytes'], compose['extra_bytes_to_keep_reserve']), (1580, 1980))
        self.assertIsNone(compose['estimate_issue'])

    def test_candidate_projection_stays_unknown_when_host_estimate_is_unavailable(self):
        existing = estimate('estimated_bytes', None) | {'driver': 'overlayfs', 'issue': 'recovery_estimate_unsupported_driver'}
        project = plan.project_budget(existing, 'estimated_bytes', None, 2, 80, 1500)
        self.assertEqual(project['status'], 'unknown')
        self.assertEqual(project['estimate_issue'], 'recovery_estimate_unsupported_driver')

    def test_footprint_requires_version_and_full_image_and_commit_ids(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'tagihnet-staging-footprint.json'
            path.write_text(json.dumps(FOOTPRINT))
            self.assertEqual(plan.read_footprint(path), FOOTPRINT)
            for changes in ({'version': True}, {'commit': 'main'}, {'image_id': 'tagihnet-staging:local'},
                            {'layer_count': 0}, {'uncompressed_layer_tar_bytes': '80'}):
                path.write_text(json.dumps(FOOTPRINT | changes))
                with self.subTest(changes=changes), self.assertRaises(ValueError):
                    plan.read_footprint(path)

    def test_unavailable_estimate_and_absent_watcher_reserve_are_explicit(self):
        missing = {'docker_filesystem': None, 'driver': None, 'issue': 'recovery_plan_unavailable'}
        with (patch.object(plan, 'manifest', return_value={}),
              patch.object(plan.staging_ops, 'storage', return_value={'recovery_plan': missing, 'minimum_free_bytes': None}),
              patch.object(plan, 'capacity_report', return_value=estimate('vfs_image_estimate_bytes', 900))):
            result = plan.compare(Path('/tmp/test-staging-capacity'))
        self.assertEqual(result['status'], 'unknown')
        self.assertEqual(result['plans']['held_recovery']['estimate_issue'], 'recovery_plan_unavailable')
        self.assertNotIn('extra_bytes_for_estimate', result['plans']['held_recovery'])
        self.assertIsNone(result['plans']['compose_load']['extra_bytes_to_keep_reserve'])

    def test_stage_selection_change_refuses_the_comparison(self):
        before, after = {'image_id': 'first'}, {'image_id': 'second'}
        with (patch.object(plan, 'manifest', side_effect=[before, after]), patch.object(plan.staging_ops, 'storage'),
              patch.object(plan, 'capacity_report'), self.assertRaisesMessage(RuntimeError, 'Manifest staging berubah')):
            plan.compare(Path('/tmp/test-staging-capacity'))
