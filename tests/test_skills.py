"""The skills a host is offered over the Skills extension (crf04/statsplus#523), seen the way a host sees them."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

import mcp_types as t
import pytest
from mcp import Client
from mcp.client import advertise
from mcp.shared.exceptions import MCPError
from pydantic import TypeAdapter

from statsplus_mcp.server import build_server
from statsplus_mcp.skills import Skills

pytestmark = pytest.mark.anyio

SKILLS = "io.modelcontextprotocol/skills"
SKILLS_DIR = Path(__file__).parent.parent / "src" / "statsplus_mcp" / "skills"
INJURY_BRIEF = "skill://courtai-injury-brief/SKILL.md"
INJURY_BRIEF_FILES = [
    "skill://courtai-injury-brief/SKILL.md",
    "skill://courtai-injury-brief/ANALYSIS.md",
    "skill://courtai-injury-brief/EXAMPLES.md",
    "skill://courtai-injury-brief/SEASON-START.md",
]


class RawRequest(t.Request):
    params: dict | None = None  # the generic Request drops params it has no field for


async def request(client: Client, method: str, params: dict) -> dict:
    return await client.session.send_request(RawRequest(method=method, params=params), TypeAdapter(dict))


def host() -> Client:
    return Client(build_server(), extensions=[advertise(SKILLS)])


async def test_the_server_declares_the_skills_extension_with_no_optional_features() -> None:
    async with host() as client:
        assert client.server_capabilities.extensions[SKILLS] == {}
        assert client.server_capabilities.resources is not None


async def test_skills_list_offers_the_injury_brief_with_its_frontmatter_and_four_files() -> None:
    async with host() as client:
        listing = await request(client, "skills/list", {})
        skill_md = (await client.read_resource(INJURY_BRIEF)).contents[0].text

    assert [skill["uri"] for skill in listing["skills"]] == [INJURY_BRIEF]
    assert (listing["resultType"], listing["ttlMs"], listing["cacheScope"]) == ("complete", 300000, "public")
    entry = listing["skills"][0]
    description = re.search(r"^description: (.*)$", skill_md, re.MULTILINE).group(1)
    assert entry["frontmatter"] == {"name": "courtai-injury-brief", "description": description}
    assert [file["uri"] for file in entry["resources"]] == INJURY_BRIEF_FILES


async def test_every_listed_file_reads_back_as_markdown_with_its_size_and_digest() -> None:
    async with host() as client:
        entry = (await request(client, "skills/list", {}))["skills"][0]
        for file in entry["resources"]:
            content = (await client.read_resource(file["uri"])).contents[0]
            raw = content.text.encode()
            assert content.mime_type == "text/markdown"
            assert (len(raw), f"sha256:{hashlib.sha256(raw).hexdigest()}") == (file["size"], file["digest"])


async def test_skills_get_returns_the_listed_entry_and_refuses_an_unknown_skill() -> None:
    async with host() as client:
        entry = (await request(client, "skills/list", {}))["skills"][0]
        got = await request(client, "skills/get", {"uri": INJURY_BRIEF})
        codes = []
        for uri in ("skill://nope/SKILL.md", "skill://courtai-injury-brief/ANALYSIS.md"):
            with pytest.raises(MCPError) as refused:
                await request(client, "skills/get", {"uri": uri})
            codes.append(refused.value.code)

    assert (got["resultType"], got["skill"], got["ttlMs"], got["cacheScope"]) == (
        "complete",
        entry,
        300000,
        "public",
    )
    assert codes == [-32602, -32602]  # an unknown skill, and a supporting file that is not a SKILL.md


async def test_a_client_without_the_extension_sees_the_skill_files_as_plain_resources() -> None:
    async with Client(build_server()) as client:
        resources = {str(r.uri): r for r in (await client.list_resources()).resources}

    skill_md = (SKILLS_DIR / "courtai-injury-brief" / "SKILL.md").read_text()
    description = re.search(r"^description: (.*)$", skill_md, re.MULTILINE).group(1)
    skill_resources = {
        uri: (r.name, r.mime_type, r.description)
        for uri, r in resources.items()
        if uri.startswith("skill://")
    }
    assert skill_resources == {
        INJURY_BRIEF: ("courtai-injury-brief", "text/markdown", description),
        "skill://courtai-injury-brief/ANALYSIS.md": (
            "courtai-injury-brief/ANALYSIS.md",
            "text/markdown",
            None,
        ),
        "skill://courtai-injury-brief/EXAMPLES.md": (
            "courtai-injury-brief/EXAMPLES.md",
            "text/markdown",
            None,
        ),
        "skill://courtai-injury-brief/SEASON-START.md": (
            "courtai-injury-brief/SEASON-START.md",
            "text/markdown",
            None,
        ),
    }


@pytest.mark.parametrize(
    "skill_md",
    [
        "---\nname: other-skill\ndescription: d\n---\nbody\n",
        "# No frontmatter\n",
        "description: d\nname: my-skill\n---\nbody\n",
    ],
    ids=["names another folder", "no frontmatter", "no opening ---"],
)
def test_a_skill_md_without_frontmatter_or_naming_another_folder_refuses_to_build(tmp_path, skill_md) -> None:
    (tmp_path / "my-skill").mkdir()
    (tmp_path / "my-skill" / "SKILL.md").write_text(skill_md)

    with pytest.raises(ValueError):
        Skills(root=tmp_path)


def test_dotfiles_in_a_skill_folder_are_not_served(tmp_path) -> None:
    (tmp_path / "my-skill").mkdir()
    (tmp_path / "my-skill" / "SKILL.md").write_text("---\nname: my-skill\ndescription: d\n---\nbody\n")
    (tmp_path / "my-skill" / ".DS_Store").write_bytes(b"\x00\x01\xff")

    assert [str(binding.resource.uri) for binding in Skills(root=tmp_path).resources()] == [
        "skill://my-skill/SKILL.md"
    ]


def test_served_skills_say_courtai_never_statsplus() -> None:
    files = sorted(p for p in SKILLS_DIR.rglob("*") if p.is_file())

    assert files
    assert [p.name for p in files if "statsplus" in p.read_text().lower()] == []
    skill_mds = [p for p in files if p.name == "SKILL.md"]
    assert all("CourtAI" in p.read_text() for p in skill_mds)
