import gzip
import hashlib
import io
import json
import tarfile
import tempfile
from pathlib import Path

from django.test import SimpleTestCase

from scripts.docker_image_layer_sizes import measure


def add_file(archive, name, data):
    entry = tarfile.TarInfo(name)
    entry.size = len(data)
    archive.addfile(entry, io.BytesIO(data))


def digest(data):
    return 'sha256:' + hashlib.sha256(data).hexdigest()


def layer(data):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode='w') as archive:
        add_file(archive, 'file.txt', data)
    return buffer.getvalue()


class DockerImageLayerSizeTests(SimpleTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.archive = Path(folder.name) / 'export.tar'

    def export(self, layers, diff_ids):
        names = [f'blobs/sha256/{i:064x}' for i in range(1, len(layers) + 1)]
        config = json.dumps({'rootfs': {'diff_ids': diff_ids}}).encode()
        metadata = json.dumps([{'Config': 'config.json', 'Layers': names}]).encode()
        with tarfile.open(self.archive, 'w') as archive:
            for name, data in zip(names, layers, strict=True):
                add_file(archive, name, data)
            add_file(archive, 'config.json', config)
            add_file(archive, 'manifest.json', metadata)

    def test_counts_plain_and_gzip_layers_using_verified_uncompressed_bytes(self):
        plain = layer(b'plain layer data')
        raw = layer(b'compressed layer data' * 100)
        diff_ids = [digest(plain), digest(raw)]
        self.export([plain, gzip.compress(raw)], diff_ids)
        self.assertEqual(measure(self.archive, diff_ids), {
            'layer_count': 2,
            'uncompressed_layer_tar_bytes': len(plain) + len(raw),
        })

    def test_rejects_digest_mismatch_and_another_layer_list(self):
        diff_ids = [digest(layer(b'expected'))]
        self.export([gzip.compress(layer(b'actual'))], diff_ids)
        with self.assertRaisesMessage(ValueError, 'Layer does not match its uncompressed digest'):
            measure(self.archive, diff_ids)
        with self.assertRaisesMessage(ValueError, 'Expected one manifest entry'):
            measure(self.archive, [digest(layer(b'another image'))])
