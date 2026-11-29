"""Restore a recovery package in a disposable lab, optionally comparing an authenticated receipt."""
import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from time import monotonic

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.backup_archive import atomic_output
from scripts.recovery_package import materials
from scripts.recovery_receipt import read_receipt, snapshot_fields, verify_snapshot
from scripts.verify_monitored_restore import frozen_archive, restore_snapshot


def verify_received(package, keys, receipt, *, environ=None):
    began = monotonic()
    started_at = datetime.now(timezone.utc)
    material = materials(package, keys)
    receipt_data = read_receipt(receipt, material) if receipt is not None else None
    with frozen_archive(Path(package) / "archive.tnbk", material) as (frozen, archive_created_at):
        snapshot, duration, mfa_count = restore_snapshot(frozen, material, environ=environ)
    if receipt_data is None:
        scope = "historical_postgresql_restore"
        counts = snapshot_fields(snapshot, mfa_count)["counts"]
    else:
        scope = "received_postgresql_restore"
        counts = verify_snapshot(receipt_data, snapshot, mfa_count)
    age = (started_at - datetime.fromisoformat(archive_created_at)).total_seconds()
    timing = {"started_at": started_at.isoformat(), "archive_created_at": archive_created_at,
              "backup_age_seconds": round(age, 3), "lab_drill_seconds": round(monotonic() - began, 3)}
    return {"status": "passed", "scope": scope, "package_id": material.metadata["package_id"],
            "counts": counts, "restore_seconds": round(duration, 3), "timing": timing, "disposable_database_removed": True,
            "production_ready": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package-dir", type=Path, required=True)
    parser.add_argument("--keys-dir", type=Path, required=True)
    evidence = parser.add_mutually_exclusive_group(required=True)
    evidence.add_argument("--receipt", type=Path, help="Bandingkan dengan bukti sumber yang terautentikasi.")
    evidence.add_argument("--drill-only", action="store_true", help="Uji restore arsip historis tanpa bukti sumber.")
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
