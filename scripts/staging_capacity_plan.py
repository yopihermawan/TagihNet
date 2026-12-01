"""Compare read-only Docker estimates for a held recovery clone and a full staging load test."""
import argparse
import json
import os
import re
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


def read_footprint(path):
    footprint = staging_ops.read_json(path, {})
    if (set(footprint) != {'version', 'commit', 'image_id', 'layer_count', 'uncompressed_layer_tar_bytes'}
            or type(footprint['version']) is not int or footprint['version'] != 1
            or not isinstance(footprint['commit'], str) or not re.fullmatch('[a-f0-9]{40}', footprint['commit'])
            or not isinstance(footprint['image_id'], str) or not re.fullmatch('sha256:[a-f0-9]{64}', footprint['image_id'])
            or any(type(footprint[key]) is not int or footprint[key] <= 0
                   for key in ('layer_count', 'uncompressed_layer_tar_bytes'))):
        raise ValueError('Laporan ukuran layer kandidat tidak valid.')
    return footprint


def project_budget(estimate, size_key, installed_bytes, app_copies, candidate_bytes, reserve):
    projection = dict(estimate)
    baseline = estimate.get(size_key)
    if estimate['driver'] == 'vfs' and baseline is not None:
        projection[size_key] = baseline + app_copies * (candidate_bytes - installed_bytes)
        projection['issue'] = None
    else:
        projection[size_key] = None
    return budget(projection, size_key, reserve)


def compare(directory, footprint=None):
    directory = Path(directory).resolve()
    checked_at = datetime.now(timezone.utc).isoformat()
    state = manifest(directory)
    storage = staging_ops.storage(directory, recovery_plan=True)
    load = capacity_report(None, state.get('image_id'))
    if manifest(directory) != state:
        raise RuntimeError('Manifest staging berubah saat kapasitas diukur.')
    reserve = storage['minimum_free_bytes']
    recovery = storage['recovery_plan']
    plans = {'held_recovery': budget(recovery, 'estimated_bytes', reserve),
             'compose_load': budget(load, 'vfs_image_estimate_bytes', reserve)}
    report = {'checked_at': checked_at, 'watcher_reserve_bytes': reserve, 'plans': plans}
    estimates = list(plans.values())
    if footprint is not None:
        tar_bytes = footprint['uncompressed_layer_tar_bytes']
        candidate_plans = {
            'held_recovery': project_budget(recovery, 'estimated_bytes', recovery.get('application_image_bytes'),
                                            2, tar_bytes, reserve),
            'compose_load': project_budget(load, 'vfs_image_estimate_bytes',
                                           load.get('image_sizes_bytes', {}).get('application'),
                                           load.get('vfs_app_copies'), tar_bytes, reserve),
        }
        report['candidate'] = {'footprint': footprint, 'plans': candidate_plans}
        estimates.extend(candidate_plans.values())
    report['status'] = 'estimated' if all(plan['status'] == 'estimated' for plan in estimates) else 'unknown'
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--directory', type=Path, default=ROOT / 'data/staging')
    parser.add_argument('--candidate-report', type=Path, help='JSON dari artefak pengukuran image staging di GitHub.')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if os.path.lexists(args.output):
        parser.error('Gunakan jalur laporan yang belum tersedia.')
    try:
        footprint = read_footprint(args.candidate_report) if args.candidate_report is not None else None
        report = compare(args.directory, footprint)
        with atomic_output(args.output) as stream:
            stream.write((json.dumps(report, sort_keys=True, indent=2) + '\n').encode())
        print(json.dumps(report, sort_keys=True))
        return int(report['status'] != 'estimated')
    except Exception as error:
        parser.exit(1, f'Perbandingan kapasitas gagal ({type(error).__name__}).\n')


if __name__ == '__main__':
    raise SystemExit(main())
