"""The downloadable zip of the injury brief skill, for clients without the Skills extension."""

from __future__ import annotations

import importlib.util
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("package_skill", ROOT / "scripts" / "package-skill.py")
package_skill = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(package_skill)


def build(tmp_path: Path, files: dict[str, str]) -> Path:
    source = tmp_path / "source"
    source.mkdir(parents=True)
    for name, text in files.items():
        (source / name).write_text(text)
    return package_skill.package(source, tmp_path / "out")


def test_the_zip_holds_the_skill_folder_with_every_file(tmp_path) -> None:
    z = zipfile.ZipFile(build(tmp_path, {"SKILL.md": "a", "DRILL.md": "b", ".DS_Store": "x"}))

    assert z.namelist() == ["courtai-injury-brief/DRILL.md", "courtai-injury-brief/SKILL.md"]
    assert z.read("courtai-injury-brief/SKILL.md") == b"a"


def test_the_same_files_give_the_same_bytes(tmp_path) -> None:
    files = {"SKILL.md": "a", "DRILL.md": "b"}

    assert build(tmp_path / "1", files).read_bytes() == build(tmp_path / "2", files).read_bytes()


def test_a_folder_without_skill_md_is_refused(tmp_path) -> None:
    with pytest.raises(SystemExit):
        build(tmp_path, {"DRILL.md": "b"})


def test_the_zip_holds_the_served_skill_files(tmp_path) -> None:
    z = zipfile.ZipFile(package_skill.package(package_skill.SOURCE, tmp_path))

    assert z.namelist() == [
        "courtai-injury-brief/ANALYSIS.md",
        "courtai-injury-brief/EXAMPLES.md",
        "courtai-injury-brief/SEASON-START.md",
        "courtai-injury-brief/SKILL.md",
    ]
    for name in z.namelist():
        assert z.read(name) == (package_skill.SOURCE / Path(name).name).read_bytes()
