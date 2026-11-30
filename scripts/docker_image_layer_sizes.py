"""Read the verified uncompressed layer tar sizes from a Docker image export."""
import argparse
import gzip
import hashlib
import json
import re
import tarfile
from contextlib import nullcontext
from pathlib import Path


class MeasurementError(ValueError):
    pass


def member_file(archive, name):
    member = archive.getmember(name)
    if not member.isfile():
        raise MeasurementError('Docker archive entry must be a regular file.')
    return archive.extractfile(member)


def layer_bytes(archive, name, diff_id):
    digest = hashlib.sha256()
    size = 0
    with member_file(archive, name) as raw:
        compressed = raw.read(2) == b'\x1f\x8b'
        raw.seek(0)
        decoder = gzip.GzipFile(fileobj=raw) if compressed else nullcontext(raw)
        with decoder as layer:
            while block := layer.read(1024 * 1024):
                digest.update(block)
                size += len(block)
    if 'sha256:' + digest.hexdigest() != diff_id:
        raise MeasurementError('Layer does not match its uncompressed digest.')
    return size


def measure(image_archive, expected_diff_ids):
    if not isinstance(expected_diff_ids, list) or not expected_diff_ids or any(
        not isinstance(digest, str) or not re.fullmatch(r'sha256:[0-9a-f]{64}', digest)
        for digest in expected_diff_ids
    ):
        raise MeasurementError('Expected an ordered list of uncompressed layer digests from Docker inspect.')
    with tarfile.open(image_archive, 'r:') as archive:
        with member_file(archive, 'manifest.json') as stream:
            entries = json.load(stream)
        matches = []
        for entry in entries:
            with member_file(archive, entry['Config']) as stream:
                diff_ids = json.load(stream)['rootfs']['diff_ids']
            if diff_ids == expected_diff_ids:
                matches.append(entry['Layers'])
        if len(matches) != 1:
            raise MeasurementError('Expected one manifest entry matching the inspected layer digests.')
        layers, = matches
        if len(layers) != len(expected_diff_ids):
            raise MeasurementError('Layer list does not match the image configuration.')
        total = sum(layer_bytes(archive, name, digest) for name, digest in zip(layers, expected_diff_ids, strict=True))
    return {'layer_count': len(layers), 'uncompressed_layer_tar_bytes': total}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path, help='Tar hasil docker image save.')
    parser.add_argument('--diff-ids', required=True, help='JSON .RootFS.Layers dari docker image inspect.')
    args = parser.parse_args()
    try:
        report = measure(args.archive, json.loads(args.diff_ids))
    except MeasurementError as error:
        parser.exit(1, f'Pengukuran layer gagal. {error}\n')
    except (OSError, ValueError, TypeError, KeyError, EOFError, tarfile.TarError) as error:
        parser.exit(1, f'Pengukuran layer gagal ({type(error).__name__}).\n')
    print(json.dumps(report, sort_keys=True))


if __name__ == '__main__':
    main()
