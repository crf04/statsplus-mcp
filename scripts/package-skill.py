"""Package the CourtAI injury brief skill for download, for clients without the Skills extension.

  python3 scripts/package-skill.py --out DIR

Writes DIR/courtai-injury-brief.zip: the folder `courtai-injury-brief/` with every file in
src/statsplus_mcp/skills/courtai-injury-brief/, the shape Claude's skill upload expects. Entries are sorted and
stamped with a fixed time, so the same files always give the same bytes.
"""

from __future__ import annotations

import argparse
import zipfile
from pathlib import Path

NAME = "courtai-injury-brief"
SOURCE = Path(__file__).resolve().parents[1] / "src" / "statsplus_mcp" / "skills" / NAME
STAMP = (2026, 1, 1, 0, 0, 0)


def package(source: Path, out: Path) -> Path:
    files = sorted(p for p in source.iterdir() if p.is_file() and not p.name.startswith("."))
    if not any(p.name == "SKILL.md" for p in files):
        raise SystemExit(f"{source} has no SKILL.md")
    out.mkdir(parents=True, exist_ok=True)
    target = out / f"{NAME}.zip"
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as z:
        for p in files:
            info = zipfile.ZipInfo(f"{NAME}/{p.name}", STAMP)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            z.writestr(info, p.read_bytes())
    return target


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--source", type=Path, default=SOURCE)
    a = p.parse_args()
    print(package(a.source, a.out))


if __name__ == "__main__":
    main()
