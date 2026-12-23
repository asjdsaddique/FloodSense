"""One-off: encrypt existing plaintext rows. Safe to run twice. Back up the database first.

    python scripts/encrypt_existing.py --dry-run     # only count
    python scripts/encrypt_existing.py               # encrypt
    python scripts/encrypt_existing.py --decrypt     # undo (needs the same FIELD_ENC_KEY)
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app.db import database as db          # noqa: E402  (importing app also loads backend/.env)
import crypto_fields                        # noqa: E402

FIELDS = {"users": ("name", "phone", "area_note"), "shelter_requests": ("name", "phone", "needs", "note"),
          "shelter_reports": ("note",), "patrol_checkins": ("note",), "evac_plans": ("household",)}


def main(dry: bool = False, undo: bool = False) -> int:
    total = 0
    for table, cols in FIELDS.items():
        for col in cols:
            n = 0
            for r in db.q(f"select id, {col} as raw from {table}"):      # "raw" is not auto-decrypted
                v = r["raw"]
                if not v or v.startswith(crypto_fields.PREFIX) != undo:
                    continue
                if not dry:
                    new = crypto_fields.decrypt(v) if undo else crypto_fields.encrypt(v)
                    db.run(f"update {table} set {col}=? where id=?", (new, r["id"]))
                n += 1
            total += n
            print(f"{table}.{col}: {n} {'to change' if dry else 'changed'}")
    return total


if __name__ == "__main__":
    main("--dry-run" in sys.argv, "--decrypt" in sys.argv)
