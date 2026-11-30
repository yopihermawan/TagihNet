"""Read the verified uncompressed layer tar sizes from a Docker image export."""
import argparse
import gzip
import hashlib
import json
import re
import tarfile
from contextlib import nullcontext
from pathlib import Path


def member_file(archive, name):
    member = archive.getmember(name)
    if not member.isfile():
        raise ValueError('Docker archive entry must be a regular file.')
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
        raise ValueError('Layer does not match its uncompressed digest.')
    return size


def measure(image_archive, image_id):
    if not re.fullmatch(r'sha256:[0-9a-f]{64}', image_id):
        raise ValueError('Use the full image ID.')
    with tarfile.open(image_archive, 'r:') as archive:
        with member_file(archive, 'manifest.json') as stream:
            entries = json.load(stream)
        matches = []
        for entry in entries:
            with member_file(archive, entry['Config']) as stream:
                config = stream.read()
            if 'sha256:' + hashlib.sha256(config).hexdigest() == image_id:
                matches.append((entry['Layers'], json.loads(config)['rootfs']['diff_ids']))
        if len(matches) != 1:
            raise ValueError('Expected one manifest entry for the requested image ID.')
        layers, diff_ids = matches[0]
        if not layers or len(layers) != len(diff_ids):
            raise ValueError('Layer list does not match the image configuration.')
        total = sum(layer_bytes(archive, name, digest) for name, digest in zip(layers, diff_ids, strict=True))
    return {'image_id': image_id, 'layer_count': len(layers), 'uncompressed_layer_tar_bytes': total}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path, help='Tar hasil docker image save.')
    parser.add_argument('--image-id', required=True)
    args = parser.parse_args()
    try:
        report = measure(args.archive, args.image_id)
    except (OSError, ValueError, TypeError, KeyError, EOFError, tarfile.TarError) as error:
        parser.exit(1, f'Pengukuran layer gagal ({type(error).__name__}).\n')
    print(json.dumps(report, sort_keys=True))


if __name__ == '__main__':
    main()
