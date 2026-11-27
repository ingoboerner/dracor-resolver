"""The DraCor version index in memory.

Reads the `index/` folder of dracor-version-index (one folder per corpus with `commits.csv`,
`components.csv`, `side_commits.csv`, `meta.json`, plus `registry.json`) and answers:
which commit does an abbreviation mean, and which file carries a DraCor ID at a commit.

Only TEI rows are kept (kinds `tei` and `tei-unresolved`); other files of the repositories are
not needed to resolve IDs.
"""
from __future__ import annotations

import bisect
import csv
import json
import logging
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)

TEI_KINDS = {"tei", "tei-unresolved"}

# ID prefixes a corpus used earlier (as in dracor-version-index/archaeology.py).
FORMER_PREFIXES: dict[str, tuple[str, ...]] = {"eng": ("ep",)}


@dataclass(slots=True, frozen=True)
class File:
    """A TEI file in the index: one content (blob) at one path, valid over a range of commits."""

    key: str          # the play's DraCor ID (its current one)
    path: str
    blob: str
    id_in_file: str   # the ID the file itself carried, "" if none
    id_method: str
    from_seq: int = -1
    to_seq: int = -1  # inclusive; for intervals still valid: the last seq


@dataclass(slots=True, frozen=True)
class Commit:
    sha: str
    seq: int | None       # position on the first-parent line; None for side-branch commits
    date: str
    base_seq: int | None  # side-branch commits: the newest first-parent ancestor


@dataclass(slots=True)
class CorpusIndex:
    name: str
    repository: str            # GitHub URL without branch fragment
    branch: str
    prefix: str | None
    former_prefixes: tuple[str, ...]
    license: dict | None
    commits: dict[str, Commit] = field(default_factory=dict)
    sorted_shas: list[str] = field(default_factory=list)
    head: Commit | None = None  # newest first-parent commit
    files: list[File] = field(default_factory=list)
    by_key: dict[str, list[File]] = field(default_factory=dict)
    side: dict[str, list[tuple[str, File | None]]] = field(default_factory=dict)  # sha -> [(path, file or None = deleted)]

    @property
    def owner_repo(self) -> str:
        return self.repository.split("github.com/", 1)[-1]

    # ---- commits
    def find_commit(self, ref: str) -> tuple[str, Commit | None]:
        """Full or abbreviated (>= 7) hash -> ("ok", commit), ("unknown", None) or ("ambiguous", None)."""
        ref = ref.lower()
        if ref in self.commits:
            return "ok", self.commits[ref]
        i = bisect.bisect_left(self.sorted_shas, ref)
        hits = []
        while i < len(self.sorted_shas) and self.sorted_shas[i].startswith(ref) and len(hits) < 2:
            hits.append(self.sorted_shas[i])
            i += 1
        if not hits:
            return "unknown", None
        if len(hits) > 1:
            return "ambiguous", None
        return "ok", self.commits[hits[0]]

    # ---- files
    def valid_at(self, seq: int) -> list[File]:
        return [f for f in self.files if f.from_seq <= seq <= f.to_seq]

    def tree_at(self, commit: Commit) -> list[File]:
        """All TEI files at a commit: first-parent commits from the intervals, side-branch commits
        as the tree of their base commit plus their stored differences."""
        if commit.seq is not None:
            return self.valid_at(commit.seq)
        tree = {f.path: f for f in (self.valid_at(commit.base_seq) if commit.base_seq is not None else [])}
        for path, f in self.side.get(commit.sha, ()):
            if f is None:
                tree.pop(path, None)
            else:
                tree[path] = f
        return list(tree.values())

    def play_at(self, dracor_id: str, commit: Commit) -> list[File]:
        """The files carrying `dracor_id` at `commit`: by key (the play's current ID, which also
        finds versions from before the file had it), else by the ID in the file (an older ID).
        More than one = duplicate ID."""
        if commit.seq is not None:
            hits = [f for f in self.by_key.get(dracor_id, ()) if f.from_seq <= commit.seq <= f.to_seq]
            if hits:
                return hits
            tree = self.valid_at(commit.seq)
        else:
            tree = self.tree_at(commit)
            hits = [f for f in tree if f.key == dracor_id]
            if hits:
                return hits
        return [f for f in tree if f.id_in_file == dracor_id]


@dataclass(slots=True)
class Index:
    corpora: dict[str, CorpusIndex]
    by_prefix: dict[str, str]  # ID prefix -> corpus name
    registry: dict
    revision: str | None       # commit of dracor-version-index the data comes from, if known
    loaded_at: float

    def corpus_for_id(self, dracor_id: str) -> CorpusIndex | None:
        name = self.by_prefix.get(re.sub(r"\d+$", "", dracor_id))
        return self.corpora.get(name) if name else None


def _read_csv(path: Path):
    with open(path, newline="", encoding="utf-8") as f:
        yield from csv.DictReader(f)


def _intern(cache: dict, s: str) -> str:
    return cache.setdefault(s, s)


def load_corpus(d: Path, registry_entry: dict | None) -> CorpusIndex:
    meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
    entry = registry_entry or {}
    ci = CorpusIndex(
        name=d.name,
        repository=meta["repository"].split("#")[0].rstrip("/").removesuffix(".git"),
        branch=meta.get("branch") or "",
        prefix=entry.get("idPrefix") or (meta.get("id_archaeology") or {}).get("prefix"),
        former_prefixes=tuple(entry.get("formerIdPrefixes") or FORMER_PREFIXES.get(d.name, ())),
        license=entry.get("license"),
    )
    main: list[Commit] = []
    for r in _read_csv(d / "commits.csv"):
        fp = r["first_parent"] == "true"
        c = Commit(sha=r["commit"], seq=int(r["seq"]) if fp else None, date=r["date"],
                   base_seq=int(r["base_seq"]) if (not fp and r.get("base_seq")) else None)
        ci.commits[c.sha] = c
        if fp:
            main.append(c)
    ci.sorted_shas = sorted(ci.commits)
    ci.head = max(main, key=lambda c: c.seq) if main else None
    last = ci.head.seq if ci.head else -1

    strings: dict[str, str] = {}
    for r in _read_csv(d / "components.csv"):
        if r["kind"] not in TEI_KINDS:
            continue
        f = File(key=_intern(strings, r["key"]), path=_intern(strings, r["path"]), blob=r["blob"],
                 id_in_file=_intern(strings, r.get("id_in_file") or ""),
                 id_method=_intern(strings, r.get("id_method") or ""),
                 from_seq=int(r["from_seq"]), to_seq=int(r["to_seq"]) if r["to_seq"] else last)
        ci.files.append(f)
        ci.by_key.setdefault(f.key, []).append(f)

    side_f = d / "side_commits.csv"
    if side_f.exists():
        for r in _read_csv(side_f):
            # A path that is deleted or now holds something other than TEI (e.g. an emptied
            # file) leaves the TEI tree of that commit: both are stored as None.
            path = _intern(strings, r["path"])
            f = None if r["change"] == "D" or r["kind"] not in TEI_KINDS else File(
                key=_intern(strings, r["key"]), path=path, blob=r["blob"],
                id_in_file=_intern(strings, r.get("id_in_file") or ""),
                id_method=_intern(strings, r.get("id_method") or ""))
            ci.side.setdefault(r["commit"], []).append((path, f))
    return ci


def load_index(root: Path, revision: str | None = None) -> Index:
    """Load every corpus folder under `root` that has a meta.json. A corpus that fails to load is
    logged and left out; the others still load."""
    start = time.monotonic()
    reg_f = root / "registry.json"
    registry = json.loads(reg_f.read_text(encoding="utf-8")) if reg_f.exists() else {"corpora": []}
    reg_by_name = {c["name"]: c for c in registry.get("corpora", [])}
    corpora: dict[str, CorpusIndex] = {}
    for d in sorted(p for p in root.iterdir() if p.is_dir()) if root.exists() else ():
        if not (d / "meta.json").exists():
            continue
        try:
            corpora[d.name] = load_corpus(d, reg_by_name.get(d.name))
        except Exception:
            log.exception("version index: could not load corpus %s", d.name)
    by_prefix: dict[str, str] = {}
    for ci in corpora.values():
        for p in ((ci.prefix,) if ci.prefix else ()) + ci.former_prefixes:
            if p in by_prefix and by_prefix[p] != ci.name:
                log.warning("version index: prefix %s claimed by %s and %s", p, by_prefix[p], ci.name)
            by_prefix.setdefault(p, ci.name)
    missing = sorted(set(reg_by_name) - set(corpora))
    log.info("version index: loaded %d corpora from %s in %.1f s%s", len(corpora), root,
             time.monotonic() - start, f"; not in the index: {', '.join(missing)}" if missing else "")
    return Index(corpora=corpora, by_prefix=by_prefix, registry=registry, revision=revision,
                 loaded_at=time.time())
