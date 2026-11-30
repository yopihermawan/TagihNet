"""Compare read-only Docker estimates for a held recovery clone and a full staging load test."""
import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.backup_archive import atomic_output
from scripts import staging_ops
from scripts.staging_lab import manifest
from scripts.staging_load import capacity_report


def budget(estimate, size_key, reserve):
    filesystem = estimate['docker_filesystem'] or {}
    available = filesystem.get('available_bytes')
    size = estimate.get(size_key)
    result = {'status': 'unknown', 'driver': estimate['driver'], 'estimate_issue': estimate['issue'],
              'available_bytes': available, 'estimated_bytes': size}
    if available is None or size is None:
        result['estimate_issue'] = result['estimate_issue'] or 'estimate_unavailable'
        return result
    remaining = available - size
    result.update(status='estimated', remaining_after_estimate_bytes=remaining,
                  extra_bytes_for_estimate=max(0, -remaining),
                  extra_bytes_to_keep_reserve=max(0, reserve - remaining) if reserve is not None else None)
    return result


def compare(directory):
    directory = Path(directory).resolve()
    checked_at = datetime.now(timezone.utc).isoformat()
    state = manifest(directory)
    storage = staging_ops.storage(directory, recovery_plan=True)
    load = capacity_report(None, state.get('image_id'))
    if manifest(directory) != state:
        raise RuntimeError('Manifest staging berubah saat kapasitas diukur.')
    reserve = storage['minimum_free_bytes']
    plans = {'held_recovery': budget(storage['recovery_plan'], 'estimated_bytes', reserve),
             'compose_load': budget(load, 'vfs_image_estimate_bytes', reserve)}
    status = 'estimated' if all(plan['status'] == 'estimated' for plan in plans.values()) else 'unknown'
    return {'status': status, 'checked_at': checked_at, 'watcher_reserve_bytes': reserve, 'plans': plans}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--directory', type=Path, default=ROOT / 'data/staging')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if os.path.lexists(args.output):
        parser.error('Gunakan jalur laporan yang belum tersedia.')
    try:
        report = compare(args.directory)
        with atomic_output(args.output) as stream:
            stream.write((json.dumps(report, sort_keys=True, indent=2) + '\n').encode())
        print(json.dumps(report, sort_keys=True))
        return int(report['status'] != 'estimated')
    except Exception as error:
        parser.exit(1, f'Perbandingan kapasitas gagal ({type(error).__name__}).\n')


if __name__ == '__main__':
    raise SystemExit(main())
