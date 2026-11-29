"""Restore a received recovery package in a disposable lab and verify its authenticated comparison."""
import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.backup_archive import atomic_output
from scripts.recovery_package import materials
from scripts.recovery_receipt import read_receipt, verify_snapshot
from scripts.verify_monitored_restore import frozen_archive, restore_snapshot


def verify_received(package, keys, receipt, *, environ=None):
    material = materials(package, keys)
    receipt_data = read_receipt(receipt, material)
    with frozen_archive(Path(package) / "archive.tnbk", material) as frozen:
        snapshot, duration, mfa_count = restore_snapshot(frozen, material, environ=environ)
    counts = verify_snapshot(receipt_data, snapshot, mfa_count)
    return {"status": "passed", "scope": "received_postgresql_restore", "package_id": receipt_data["package_id"],
            "counts": counts, "restore_seconds": round(duration, 3), "disposable_database_removed": True,
            "production_ready": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package-dir", type=Path, required=True)
    parser.add_argument("--keys-dir", type=Path, required=True)
    parser.add_argument("--receipt", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        if os.path.lexists(args.output) or any(args.output.resolve().is_relative_to(path.resolve())
                                              for path in (args.package_dir, args.keys_dir)):
            raise ValueError("Gunakan laporan baru di luar paket dan kustodi.")
        result = verify_received(args.package_dir, args.keys_dir, args.receipt)
        with atomic_output(args.output) as stream:
            stream.write((json.dumps(result, sort_keys=True, indent=2) + "\n").encode())
        print(json.dumps(result, sort_keys=True))
        return 0
    except Exception as error:
        parser.exit(1, f"Verifikasi paket penerima gagal ({type(error).__name__}). Periksa bukti, paket, dan lab.\n")


if __name__ == "__main__":
    raise SystemExit(main())
