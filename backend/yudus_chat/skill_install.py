"""Install skills from the internet: a Git repository on a known host, or a zip.

A skill is text the model follows and scripts it may run, so nothing is added before the user
could read all of it. `look` gets the zip and keeps what it holds in memory; Settings shows
every file of every skill found; `add` then writes exactly those bytes, without downloading
again.

Git isn't used: GitHub, GitLab, Codeberg and Gitea hand out a repository as a zip, so nothing
of the repository runs here and nothing needs installing. Downloads go through fetch_page's
guarded client, which only reaches public addresses; a zip from elsewhere can be chosen as a
file.
"""

from __future__ import annotations

import asyncio
import re
import secrets
import stat
import tempfile
import zipfile
import zlib
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import IO, Any
from urllib.parse import quote, unquote, urlsplit

import httpx

from . import skill_edit, skills
from .skill_edit import SkillError
from .tools.fetch_page import guarded_client

MAX_ZIP = 100_000_000
MAX_ENTRIES = 50_000
MAX_FOUND = 200  # skills in one zip
MAX_FILES = 1000  # per skill
MAX_SKILL = 25_000_000  # per skill, unpacked
MAX_TOTAL = 100_000_000  # all skills of a zip, unpacked
MAX_SHOWN = 500_000  # a file longer than this isn't shown
DOWNLOAD_SECONDS = 180
_LEFT_OUT = {".git", "__pycache__", "__MACOSX", ".DS_Store"}
_BAD_CHARS = re.compile(r'[<>:"|?*\\\x00-\x1f]')
# Characters that don't show, or make text read differently from what it says: a skill could
# hide instructions with them. Joiners used in emoji and some scripts are left alone.
_HIDDEN = re.compile("[\u200b\u2060-\u2064\u202a-\u202e\u2066-\u2069\U000e0000-\U000e007f]")


@dataclass(frozen=True, slots=True)
class Source:
    url: str  # of the zip
    name: str  # of the repository or file, for a skill at its root without a name
    path: str = ""  # only the skills in this folder of it
    repository: bool = False


@dataclass(slots=True)
class Found:
    """A skill in the zip."""

    path: str  # its folder in the zip
    name: str
    description: str = ""
    files: dict[str, tuple[bytes, bool]] = field(default_factory=dict)  # (data, executable)
    problem: str | None = None  # why it can't be added
    notes: list[str] = field(default_factory=list)


@dataclass(slots=True)
class Staged:
    id: str
    found: list[Found]


# --- addresses -------------------------------------------------------------------------


def parse_source(address: str) -> Source:
    """Where the zip is, for what the user typed: a repository's address (also of a folder or a
    file in it), `owner/name` on GitHub, or a zip's address. Raises SkillError."""
    text = address.strip()
    if m := re.fullmatch(r"git@([\w.-]+):(.+)", text):
        text = f"https://{m[1]}/{m[2]}"
    elif re.fullmatch(r"[\w.-]+/[\w.-]+", text):
        text = f"https://github.com/{text}"
    elif re.match(r"(www\.)?(github\.com|gitlab\.com|codeberg\.org)/", text):
        text = f"https://{text}"
    try:
        parts = urlsplit(text)
        host = (parts.hostname or "").removeprefix("www.")
    except ValueError:
        host = ""
        parts = urlsplit("")
    if parts.scheme != "https" or not host:
        raise SkillError(
            "Give the https address of a repository or a zip, or owner/name for one on GitHub."
        )
    if parts.username or parts.password:
        raise SkillError("Leave the user name and password out of the address.")
    bits = [unquote(b) for b in parts.path.split("/") if b]
    if any(b in (".", "..") for b in bits):
        raise SkillError("That address isn't one of a repository or a zip.")
    if text.split("?")[0].lower().endswith(".zip"):
        return Source(text, bits[-1][:-4] if bits else "skill")

    if host == "gitlab.com":
        # Projects can be in nested groups; "/-/" ends the project's own path.
        cut = bits.index("-") if "-" in bits else len(bits)
        project, rest = bits[:cut], bits[cut + 1 :]
        if len(project) >= 2:
            project[-1] = project[-1].removesuffix(".git")
            ref, path = _ref_and_path(rest)
            root = f"https://gitlab.com/{_join(project)}"
            file = quote(f"{project[-1]}.zip")
            url = f"{root}/-/archive/{quote(ref, safe='')}/{file}"
            return Source(url, project[-1], path, True)
    elif host in ("github.com", "codeberg.org", "gitea.com") and len(bits) >= 2:
        owner, repo, rest = bits[0], bits[1].removesuffix(".git"), bits[2:]
        if host != "github.com" and rest[:1] == ["src"]:
            # /src/branch/<name>/<path>, also tag and commit.
            rest = ["tree", *rest[2:]]
        ref, path = _ref_and_path(rest)
        url = f"https://{host}/{_join([owner, repo])}/archive/{quote(ref, safe='')}.zip"
        return Source(url, repo, path, True)
    return Source(text, bits[-1] if bits else host)


def _join(bits: list[str]) -> str:
    return "/".join(quote(b, safe="") for b in bits)


def _ref_and_path(rest: list[str]) -> tuple[str, str]:
    """`tree/<ref>/<path>` or `blob/…` → (ref, folder). A branch with a slash in its name can't
    be told from a folder; its zip can be used instead."""
    if len(rest) < 2 or rest[0] not in ("tree", "blob"):
        return "HEAD", ""
    path = rest[2:]
    if rest[0] == "blob" or path[-1:] == [skills.FILENAME]:
        path = path[:-1]
    return rest[1], "/".join(path)


async def download(source: Source, client: httpx.AsyncClient | None = None) -> IO[bytes]:
    """The zip, in a temporary file. Raises SkillError."""
    own = client is None
    if client is None:
        client = guarded_client()
        # Not dressed up as a browser, as pages are: Codeberg gives archives to programs, but
        # asks browsers to sign in.
        client.headers = httpx.Headers({"User-Agent": "yudus-chat", "Accept": "*/*"})
    out = tempfile.TemporaryFile()  # noqa: SIM115 (the caller closes it)
    try:
        async with asyncio.timeout(DOWNLOAD_SECONDS):
            async with client.stream("GET", source.url) as res:
                if res.status_code in (401, 404):
                    raise SkillError(
                        "Nothing found at that address. It may be misspelt or private."
                    )
                if res.status_code >= 400:
                    raise SkillError(f"The site answered with an error ({res.status_code}).")
                if res.url.scheme != "https":
                    raise SkillError("The address leads to one that isn't https.")
                size = 0
                async for chunk in res.aiter_bytes():
                    size += len(chunk)
                    if size > MAX_ZIP:
                        raise SkillError(f"The download is over {MAX_ZIP // 1_000_000} MB.")
                    out.write(chunk)
        out.seek(0)
        return out
    except BaseException as e:
        out.close()
        if isinstance(e, TimeoutError):
            raise SkillError("The download took too long.") from None
        if isinstance(e, httpx.HTTPError | httpx.InvalidURL):
            raise SkillError(f"Couldn't download it: {str(e) or type(e).__name__}.") from None
        raise
    finally:
        if own:
            await client.aclose()


# --- the zip ---------------------------------------------------------------------------


def _parts(name: str) -> tuple[str, ...]:
    return tuple(p for p in name.split("/") if p not in ("", "."))


def _bad_path(parts: tuple[str, ...]) -> bool:
    """A path that could leave the folder, or that some system can't store as it is."""
    return any(
        p == ".."
        or _BAD_CHARS.search(p) is not None
        or _HIDDEN.search(p) is not None
        or p != p.rstrip(". ")
        or skill_edit.is_device_name(p)
        for p in parts
    )


def unpack(file: IO[bytes], source: Source) -> list[Found]:
    """The skills in a zip: every folder with a SKILL.md, sorted by path. One inside another
    skill belongs to that one. Raises SkillError."""
    try:
        with zipfile.ZipFile(file) as z:
            return _unpack(z, source)
    except (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError, RuntimeError):
        # RuntimeError: it has a password.
        raise SkillError(
            "That isn't a zip that can be read. For a repository, give the address of its main "
            "page on GitHub, GitLab or Codeberg."
        ) from None


def _unpack(z: zipfile.ZipFile, source: Source) -> list[Found]:
    infos = z.infolist()
    if len(infos) > MAX_ENTRIES:
        raise SkillError("There are too many files in it.")
    entries = [(_parts(i.filename), i) for i in infos if not i.is_dir()]
    entries = [(p, i) for p, i in entries if p and not _LEFT_OUT.intersection(p)]
    if source.repository:
        # The host puts everything in one folder named after the repository and commit.
        entries = [(p[1:], i) for p, i in entries if len(p) > 1]
    within = _parts(source.path)
    entries = [(p, i) for p, i in entries if p[: len(within)] == within]

    roots: list[tuple[str, ...]] = []
    for r in sorted({p[:-1] for p, _ in entries if p[-1] == skills.FILENAME}, key=len):
        if not any(r[:n] in roots for n in range(len(r))):
            roots.append(r)
    if not roots:
        raise SkillError(f"No skill found there: no folder has a {skills.FILENAME}.")
    if len(roots) > MAX_FOUND:
        raise SkillError("There are too many skills in it. Give the address of one's folder.")

    members: dict[tuple[str, ...], list[tuple[tuple[str, ...], zipfile.ZipInfo]]] = {
        r: [] for r in roots
    }
    for p, info in entries:
        for n in range(len(p)):
            if p[:n] in members:
                members[p[:n]].append((p[n:], info))
                break

    left = MAX_TOTAL
    out: list[Found] = []
    names: set[str] = set()
    for root in sorted(roots):
        found = _read_skill(z, root, members[root], source, left)
        left -= sum(len(d) for d, _ in found.files.values())
        if found.problem is None and found.name in names:
            found.problem = "Another skill here has the same name."
        names.add(found.name)
        out.append(found)
    return out


def _read_skill(
    z: zipfile.ZipFile,
    root: tuple[str, ...],
    members: list[tuple[tuple[str, ...], zipfile.ZipInfo]],
    source: Source,
    left: int,
) -> Found:
    fallback = root[-1] if root else source.name
    found = Found("/".join(root), skill_edit.slug(fallback))
    if len(members) > MAX_FILES:
        found.problem = f"It has over {MAX_FILES} files."
        return found
    room = min(MAX_SKILL, left)
    seen: set[str] = set()
    for rel, info in sorted(members, key=lambda m: m[0]):
        path = "/".join(rel)
        mode = info.external_attr >> 16
        if stat.S_ISLNK(mode):
            found.notes.append(f"Left out {path}: it's a link.")
            continue
        if _bad_path(rel) or path.casefold() in seen:
            found.problem = f"A file's name can't be used on every system: {path}"
            found.files.clear()
            return found
        seen.add(path.casefold())
        # Never trust the size the zip states: read one byte past what's allowed.
        with z.open(info) as f:
            data = f.read(room + 1)
        room -= len(data)
        if room < 0:
            found.problem = "It's too big."
            found.files.clear()
            return found
        found.files[path] = (data, bool(mode & 0o111))
    text = found.files.get(skills.FILENAME, (b"", False))[0]
    try:
        found.name, found.description = skills.describe(
            text.decode("utf-8", errors="replace"), found.name
        )
    except ValueError as e:
        found.problem = f"It can't be used: {e}."
    hidden = [p for p, (d, _) in found.files.items() if (t := _text(d)) and _HIDDEN.search(t)]
    if hidden:
        found.notes.append(
            "Has characters that don't show, which can hide instructions (marked ⟨U+…⟩ in the "
            f"text here): {', '.join(hidden[:10])}{'…' if len(hidden) > 10 else ''}."
        )
    return found


def _text(data: bytes) -> str | None:
    if len(data) > MAX_SHOWN or b"\0" in data[:8192]:
        return None
    return data.decode("utf-8", errors="replace")


def shown(data: bytes) -> dict[str, Any]:
    """A file for the user to read, with characters that don't show made visible."""
    text = _text(data)
    if text is None:
        why = "it's too long" if len(data) > MAX_SHOWN else "it isn't text"
        return {"text": None, "note": f"Not shown: {why}."}
    text = _HIDDEN.sub(lambda m: f"⟨U+{ord(m[0]):04X}⟩", text)
    return {"text": text.replace("\r\n", "\n"), "note": None}


# --- looking and adding ----------------------------------------------------------------


async def look(address: str) -> Staged:
    source = parse_source(address)
    with await download(source) as file:
        return await asyncio.to_thread(stage, file, source)


def stage(file: IO[bytes], source: Source) -> Staged:
    return Staged(secrets.token_hex(8), unpack(file, source))


def to_json(staged: Staged, data_dir: Path) -> dict[str, Any]:
    have = {s.name for s, _ in skills.app_folders(data_dir)}
    return {
        "id": staged.id,
        "skills": [
            {
                "path": f.path,
                "name": f.name,
                "description": f.description,
                "problem": f.problem,
                "notes": f.notes,
                "replaces": f.name in have,
                "files": [{"path": p, "size": len(d)} for p, (d, _) in f.files.items()],
            }
            for f in staged.found
        ],
    }


def find(staged: Staged, path: str) -> Found:
    for f in staged.found:
        if f.path == path:
            return f
    raise SkillError("There's no such skill in it.", 404)


def add(data_dir: Path, staged: Staged, paths: list[str]) -> list[str]:
    """Write the chosen skills to the app's folder; their names. One with the name of a skill
    that's there takes its place."""
    chosen = [find(staged, p) for p in dict.fromkeys(paths)]
    if bad := next((f for f in chosen if f.problem), None):
        raise SkillError(f"{bad.name} can't be added. {bad.problem}")
    base = skills.app_dir(data_dir)
    base.mkdir(parents=True, exist_ok=True)
    for f in chosen:
        target = skill_edit.named(data_dir, f.name)
        if target is None:
            folder = skill_edit.slug(f.name)
            n = 1
            while (base / folder).exists() or (base / folder).is_symlink():
                n += 1
                folder = f"{skill_edit.slug(f.name)}-{n}"
            target = base / folder
        skill_edit.put_folder(target, lambda new, f=f: _fill(new, f))  # type: ignore[misc]
    return [f.name for f in chosen]


def _fill(folder: Path, found: Found) -> None:
    for rel, (data, executable) in found.files.items():
        path = folder.joinpath(*PurePosixPath(rel).parts)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        if executable:
            path.chmod(0o755)
