"""Read bounded archives in memory. No archive member is extracted on the host."""

import asyncio
import gzip
import io
import json
import ntpath
import re
import stat
import tarfile
import zipfile
from dataclasses import dataclass
from urllib.parse import quote, urlencode

import httpx2

from arcreel_market_core.market.fetch import MarketPayloadTooLargeError, MarketTransportError, fetch_bytes
from lib.agent.profile_frontmatter import parse_skill_text
from lib.agent.skill_files import MAX_BYTES, MAX_FILES, Files, Skill, SkillLockEntry, ignored, valid_name


@dataclass(frozen=True)
class GitHubSource:
    repo: str
    ref: str = "HEAD"
    subpath: str = ""

    @classmethod
    def parse(cls, text: str) -> GitHubSource:
        spec, _, ref = text.strip().removeprefix("https://github.com/").rstrip("/").partition("@")
        parts = spec.split("/")
        if len(parts) < 2 or not re.fullmatch(r"[\w-]+/[\w.-]+", "/".join(parts[:2]), flags=re.ASCII):
            raise ValueError("Invalid GitHub repository")
        repo = "/".join(parts[:2]).removesuffix(".git")
        rest = parts[2:]
        if rest and rest[0] in {"tree", "blob", "commit"}:
            if len(rest) < 2 or ref:
                raise ValueError("Invalid GitHub ref")
            ref, rest = rest[1], rest[2:]
        if rest and rest[-1] == "SKILL.md":
            rest.pop()
        if (
            ".." in repo
            or repo.endswith(("/", "/."))
            or any(
                not re.fullmatch(r"[\w.-]+", part) or part in {".", ".."}
                for part in [*rest, *(ref.split("/") if ref else [])]
            )
        ):
            raise ValueError("Invalid GitHub path")
        return cls(repo, ref or "HEAD", "/".join(rest))

    async def download(self, client: httpx2.AsyncClient, proxy: str = "") -> bytes:
        url = f"https://codeload.github.com/{self.repo}/tar.gz/{quote(self.ref, safe='')}"
        if proxy:
            url = f"{proxy.rstrip('/')}/{url}"
        return (await fetch_bytes(client, url, max_bytes=MAX_BYTES, deadline_seconds=30)).content


def _path(name: str) -> str:
    parts = name.removesuffix("/").split("/")
    if len(parts) > 32 or any(
        not part or part in {".", ".."} or ":" in part or ntpath.isreserved(part) or "\\" in part for part in parts
    ):
        raise ValueError("Invalid archive path")
    return "/".join(parts)


def unpack(data: bytes, github: GitHubSource | None = None) -> list[Skill]:
    if len(data) > MAX_BYTES:
        raise ValueError("Archive too large")
    files: Files = {}
    seen: set[str] = set()
    links: set[str] = set()
    total = 0

    def check(name: str, size: int) -> str:
        nonlocal total
        rel = _path(name)
        total += size
        if size < 0 or total > MAX_BYTES or len(seen) >= MAX_FILES or rel.casefold() in seen:
            raise ValueError("Oversized or duplicate archive member")
        seen.add(rel.casefold())
        return rel

    if github:
        with gzip.GzipFile(fileobj=io.BytesIO(data)) as stream:
            raw = stream.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ValueError("Archive too large")
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as tar:
            for member in tar:
                rel = check(member.name, member.size)
                if member.isdir():
                    continue
                rel = rel.partition("/")[2]
                if member.issym() or member.islnk():
                    links.add(rel)
                    continue
                if not member.isfile():
                    raise ValueError("Unsupported tar member")
                handle = tar.extractfile(member)
                if handle is None:
                    raise ValueError("Missing tar member")
                if rel in files or not rel:
                    raise ValueError("Invalid GitHub archive")
                files[rel] = handle.read()
    else:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            for item in archive.infolist():
                rel = check(item.orig_filename, item.file_size)
                kind = stat.S_IFMT(item.external_attr >> 16)
                if kind not in {0, stat.S_IFREG, stat.S_IFDIR} or item.flag_bits & 1:
                    raise ValueError("Unsupported zip member")
                if not item.is_dir():
                    files[rel] = archive.read(item)

    file_names = {name.casefold() for name in files}
    for name in file_names:
        parts = name.split("/")
        if any("/".join(parts[:i]) in file_names for i in range(1, len(parts))):
            raise ValueError("File and directory overlap")

    files = {path: content for path, content in files.items() if not any(map(ignored, path.split("/")))}
    roots = {p.removesuffix("SKILL.md") for p in files if p.split("/")[-1] == "SKILL.md"}
    for link in links:
        if link.split("/")[-1] == "SKILL.md" or any(link.startswith(root) for root in roots):
            raise ValueError("Unsupported tar member")
    grouped: dict[str, Files] = {}
    for path, content in files.items():
        prefix = path
        while prefix:
            prefix = prefix.rstrip("/").rpartition("/")[0]
            if prefix:
                prefix += "/"
            if prefix in roots:
                grouped.setdefault(prefix, {})[path[len(prefix) :]] = content
                break
    found: dict[str, Skill] = {}
    for prefix, folder in sorted(grouped.items()):
        if github and github.subpath and not prefix.startswith(github.subpath + "/"):
            continue
        if len(folder["SKILL.md"]) > 512 * 1024:
            raise ValueError("SKILL.md too large")
        name = parse_skill_text(folder["SKILL.md"].decode("utf-8-sig")).name
        if not valid_name(name) or name in found:
            raise ValueError("Invalid or duplicate skill name")
        entry: SkillLockEntry = {
            "source": github.repo if github else name,
            "sourceType": "github" if github else "zip",
            "subpath": prefix.rstrip("/"),
            "skillPath": prefix + "SKILL.md",
        }
        if github:
            entry["ref"] = github.ref
        found[name] = Skill(name, folder, "global", entry)
    if not found:
        raise ValueError("No skills found")
    return list(found.values())


def export_zip(skill: Skill) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for rel, content in skill.files.items():
            archive.writestr(f"{skill.name}/{rel}", content)
    return buffer.getvalue()


async def _online(client: httpx2.AsyncClient, path: str) -> dict:
    try:
        response = await fetch_bytes(client, "https://skills.sh/api/" + path, max_bytes=1024 * 1024, deadline_seconds=3)
        payload = json.loads(response.content)
        return payload if isinstance(payload, dict) else {}
    except MarketTransportError, MarketPayloadTooLargeError, ValueError, RecursionError:
        return {}


async def search(client: httpx2.AsyncClient, query: str) -> list[dict[str, str]]:
    result = await _online(client, "search?" + urlencode({"q": query}))
    matches = result.get("skills")
    if not isinstance(matches, list):
        return []
    return [
        {"name": item["name"], "source": item["source"]}
        for item in matches[:30]
        if isinstance(item, dict) and isinstance(item.get("name"), str) and isinstance(item.get("source"), str)
    ]


async def audit(client: httpx2.AsyncClient, repo: str, name: str) -> str:
    data = await _online(client, f"v1/skills/audit/{quote(repo, safe='')}/{quote(name, safe='')}")
    levels = ["unknown", "low", "medium", "high", "critical"]
    risk = 0
    if isinstance(data.get("audits"), list):
        for item in data["audits"]:
            if not isinstance(item, dict):
                continue
            level = str(item.get("riskLevel") or item.get("risk")).lower()
            if level in levels:
                risk = max(risk, levels.index(level))
            if item.get("status") in ("warn", "fail"):
                risk = max(risk, 2 if item["status"] == "warn" else 3)
    return levels[risk]


async def preview(client: httpx2.AsyncClient | None, packages: list[Skill], github: GitHubSource | None) -> list[dict]:
    items = await asyncio.to_thread(lambda: [package.describe(detail=True) for package in packages])
    if github and client:

        async def annotate(item: dict) -> None:
            item["audit"] = await audit(client, github.repo, item["name"])

        async with asyncio.TaskGroup() as group:
            for item in items[:24]:
                group.create_task(annotate(item))
    return items
