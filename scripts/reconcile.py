"""List pending operations, or attest to a completed manual review while offline."""
import argparse
import getpass
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main():
    os.umask(0o077)
    load_dotenv(Path.cwd() / ".env")
    import database as db
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reviewed", metavar="OP_ID")
    parser.add_argument("--ticket", help="Reference to the reconciliation record")
    args = parser.parse_args()
    if not Path(db.DB_PATH).is_file():
        parser.error("Database does not exist")
    if args.reviewed:
        if not args.ticket or not args.ticket.strip():
            parser.error("--ticket is required")
        db.acknowledge_review(args.reviewed, getpass.getuser(), args.ticket)
        print("Reconciled", args.reviewed)
    else:
        for row in db.pending_operations():
            print(dict(row))


if __name__ == "__main__":
    main()
