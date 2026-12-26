"""Build a single runnable Python archive for Windows and other platforms."""

from __future__ import annotations

import argparse
import shutil
import tempfile
import zipapp
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output", type=Path, default=_ROOT / "dist" / "sim-datalink.pyz",
        help="path for the standalone Python archive",
    )
    output = parser.parse_args().output.expanduser().absolute()
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as work:
        staging = Path(work)
        package = staging / "source" / "datalink"
        package.mkdir(parents=True)
        for module in sorted((_ROOT / "datalink").glob("*.py")):
            shutil.copyfile(module, package / module.name)
        archive = staging / "sim-datalink.pyz"
        zipapp.create_archive(
            package.parent, target=archive, main="datalink.__main__:main",
            interpreter="/usr/bin/env python3", compressed=True,
        )
        archive.replace(output)
    print(output)


if __name__ == "__main__":
    main()
