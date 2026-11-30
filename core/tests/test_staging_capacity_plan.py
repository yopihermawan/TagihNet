from pathlib import Path
from unittest.mock import patch

from django.test import SimpleTestCase

from scripts import staging_capacity_plan as plan


def estimate(size_key, size, *, available=1100):
    return {'docker_filesystem': {'available_bytes': available}, 'driver': 'vfs', 'issue': None, size_key: size}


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
