#!/usr/bin/env python3
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from app.storage import WorkspaceStore


def main() -> None:
    parser = argparse.ArgumentParser(description="Create a consistent Read My Data backup archive.")
    parser.add_argument(
        "--data-dir", type=Path,
        default=Path(os.getenv("READMYDATA_DATA_DIR", PROJECT_ROOT / "data")),
    )
    parser.add_argument("--output-dir", type=Path, default=PROJECT_ROOT / "backups")
    args = parser.parse_args()
    store = WorkspaceStore(args.data_dir, os.getenv("READMYDATA_ENCRYPTION_KEY"))
    print(store.create_backup(args.output_dir))


if __name__ == "__main__":
    main()
