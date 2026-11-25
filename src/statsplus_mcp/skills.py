"""Skills over MCP (`io.modelcontextprotocol/skills`, SEP-2640, crf04/statsplus#523).

Each folder under `skills/` is one Agent Skill: a `SKILL.md` and its supporting files. Every file is a
`text/markdown` resource at `skill://<folder>/<path>`. `skills/list` and `skills/get` read one registry built
here at construction: per skill, its `SKILL.md` frontmatter and a manifest of every file's URI, SHA-256 digest
and byte size, `SKILL.md` first. The extension declares no optional features, so no `directoryRead`.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from types import MappingProxyType
from typing import Any

from mcp.server.extension import Extension, MethodBinding, ResourceBinding
from mcp.server.mcpserver.resources import TextResource
from mcp.shared.exceptions import MCPError
from mcp_types import INVALID_PARAMS, RequestParams

ROOT = Path(__file__).parent / "skills"
TTL_MS = 300_000  # the files change only with a deploy


class ListSkillsParams(RequestParams):
    cursor: str | None = None


class GetSkillParams(RequestParams):
    uri: str


def frontmatter(text: str) -> dict[str, str]:
    """The `key: value` lines between a `SKILL.md`'s opening `---` lines; the served skills use nothing richer."""
    lines = text.split("\n")
    if lines[0] != "---" or "---" not in lines[1:]:
        raise ValueError("SKILL.md must open with frontmatter between --- lines")
    fields = {}
    for line in lines[1 : lines.index("---", 1)]:
        key, sep, value = line.partition(":")
        if not sep or line.startswith(" "):
            raise ValueError(f"unsupported frontmatter line: {line!r}")
        fields[key.strip()] = value.strip()
    return fields


def _skill(folder: Path) -> tuple[dict[str, Any], list[ResourceBinding]]:
    meta = frontmatter((folder / "SKILL.md").read_text())
    if meta.get("name") != folder.name:
        raise ValueError(f"{folder.name}/SKILL.md names {meta.get('name')!r}, not its folder")
    skill_uri = f"skill://{folder.name}/SKILL.md"
    files = sorted(
        (p for p in folder.rglob("*") if p.is_file() and not p.name.startswith(".")),
        key=lambda p: (p != folder / "SKILL.md", p),
    )
    manifest, resources = [], []
    for path in files:
        raw = path.read_bytes()
        uri = f"skill://{folder.name}/{path.relative_to(folder).as_posix()}"
        manifest.append({"uri": uri, "digest": f"sha256:{hashlib.sha256(raw).hexdigest()}", "size": len(raw)})
        is_skill_md = uri == skill_uri
        resource = TextResource(
            uri=uri,
            name=meta["name"] if is_skill_md else uri.removeprefix("skill://"),
            description=meta.get("description") if is_skill_md else None,
            mime_type="text/markdown",
            text=raw.decode(),
        )
        resources.append(ResourceBinding(resource))
    return {"uri": skill_uri, "frontmatter": meta, "resources": manifest}, resources


class Skills(Extension):
    identifier = "io.modelcontextprotocol/skills"

    def __init__(self, root: Path = ROOT) -> None:
        entries, self._resources = {}, []
        for folder in sorted(p for p in root.iterdir() if p.is_dir()):
            entry, resources = _skill(folder)
            entries[entry["uri"]] = entry
            self._resources += resources
        self._entries = MappingProxyType(entries)

    def resources(self) -> list[ResourceBinding]:
        return self._resources

    def methods(self) -> list[MethodBinding]:
        return [
            MethodBinding("skills/list", ListSkillsParams, self._list),
            MethodBinding("skills/get", GetSkillParams, self._get),
        ]

    async def _list(self, ctx: Any, params: ListSkillsParams) -> dict[str, Any]:
        return {
            "resultType": "complete",
            "skills": list(self._entries.values()),
            "ttlMs": TTL_MS,
            "cacheScope": "public",
        }

    async def _get(self, ctx: Any, params: GetSkillParams) -> dict[str, Any]:
        entry = self._entries.get(params.uri)
        if entry is None:
            raise MCPError(INVALID_PARAMS, f"Unknown skill: {params.uri}")
        return {"resultType": "complete", "skill": entry, "ttlMs": TTL_MS, "cacheScope": "public"}
