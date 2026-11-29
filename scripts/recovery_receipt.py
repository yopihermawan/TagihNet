"""Authenticated logical restore evidence bound to one verified recovery package."""
import hashlib
import hmac
import re

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from core.backup_archive import ArchiveError, _decode_json, atomic_output
from scripts.recovery_package import json_bytes, private_file

FIELDS = {"version", "package_id", "archive_sha256", "snapshot_sha256", "counts", "mac"}
COUNT_FIELDS = {"tables", "rows", "sequences", "mfa_records"}
MAX_RECEIPT = 4096


def receipt_mac(receipt, material):
    signing = HKDF(algorithm=hashes.SHA256(), length=32, salt=bytes.fromhex(material.metadata["package_id"]),
                   info=b"TagihNet/recovery-handoff/receipt/v1").derive(material.key.material)
    return hmac.new(signing, json_bytes({k: v for k, v in receipt.items() if k != "mac"}), hashlib.sha256).hexdigest()


def snapshot_fields(snapshot, mfa_records):
    return {"snapshot_sha256": hashlib.sha256(json_bytes(snapshot)).hexdigest(),
            "counts": {"tables": len(snapshot["tables"]), "rows": sum(row[0] for row in snapshot["tables"].values()),
                       "sequences": len(snapshot["sequences"]), "mfa_records": mfa_records}}


def write_receipt(path, material, snapshot, mfa_records):
    receipt = {"version": 1, "package_id": material.metadata["package_id"],
               "archive_sha256": material.metadata["archive_sha256"], **snapshot_fields(snapshot, mfa_records)}
    receipt["mac"] = receipt_mac(receipt, material)
    with atomic_output(path) as stream:
        stream.write(json_bytes(receipt))


def read_receipt(path, material):
    with private_file(path, MAX_RECEIPT) as stream:
        raw = stream.read(MAX_RECEIPT + 1)
    if len(raw) > MAX_RECEIPT:
        raise ArchiveError("Bukti pemulihan terlalu besar.")
    receipt = _decode_json(raw)
    if (not isinstance(receipt, dict) or receipt.keys() != FIELDS
            or type(receipt["version"]) is not int or receipt["version"] != 1
            or not isinstance(receipt["counts"], dict) or receipt["counts"].keys() != COUNT_FIELDS
            or any(type(value) is not int or value < 0 for value in receipt["counts"].values())
            or any(not isinstance(receipt[field], str) or not re.fullmatch("[a-f0-9]{64}", receipt[field])
                   for field in ("snapshot_sha256", "archive_sha256", "mac"))):
        raise ArchiveError("Format bukti pemulihan tidak valid.")
    if (receipt["package_id"] != material.metadata["package_id"]
            or receipt["archive_sha256"] != material.metadata["archive_sha256"]
            or not hmac.compare_digest(receipt["mac"], receipt_mac(receipt, material))):
        raise ArchiveError("Bukti pemulihan tidak cocok dengan paket.")
    return receipt


def verify_snapshot(receipt, snapshot, mfa_records):
    actual = snapshot_fields(snapshot, mfa_records)
    if (receipt["counts"] != actual["counts"]
            or not hmac.compare_digest(receipt["snapshot_sha256"], actual["snapshot_sha256"])):
        raise ArchiveError("Hasil restore tidak cocok dengan bukti.")
    return actual["counts"]
