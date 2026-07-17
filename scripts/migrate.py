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
    parser = argparse.ArgumentParser(description="Apply Read My Data database migrations.")
    parser.add_argument(
        "--data-dir", type=Path,
        default=Path(os.getenv("READMYDATA_DATA_DIR", PROJECT_ROOT / "data")),
    )
    args = parser.parse_args()
    store = WorkspaceStore(args.data_dir, os.getenv("READMYDATA_ENCRYPTION_KEY"))
    print(f"Schema ready at version {store.schema_version()} ({store.database})")


if __name__ == "__main__":
    main()
