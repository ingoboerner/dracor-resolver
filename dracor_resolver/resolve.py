"""From a request (reference, Accept, Accept-Profile) to a response. No I/O except through
the index and the DraCor API object passed in, so it can be tested without a server.

The behaviour follows RESOLVER.md in dracor-version-index; deviations are listed in README.md.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from urllib.parse import quote, unquote

from .index import Commit, CorpusIndex, File, Index

PROFILE_BASE = "https://dracor.org/profiles/"
PROFILE_DOG = PROFILE_BASE + "dog"
PROFILE_REPOSITORY = PROFILE_BASE + "repository"

JSON = "application/json"
TEI = "application/tei+xml"
XML = "application/xml"
RDF = "application/rdf+xml"

PLAY_ID = re.compile(r"^[a-z]+[0-9]+$")
CORPUS_NAME = re.compile(r"^[a-z]+$")
COMMIT = re.compile(r"^[0-9a-fA-F]{7,40}$")

VARY = "Accept, Accept-Profile"


@dataclass
class Response:
    status: int
    headers: dict[str, str] = field(default_factory=dict)
    body: bytes = b""


@dataclass
class Config:
    site: str = "https://dracor.org"            # pages: {site}/{corpus}/{play}
    api: str = "https://dracor.org/api/v1"       # API targets of loaded plays and corpora


def redirect(url: str, vary: bool = False) -> Response:
    h = {"Location": url}
    if vary:
        h["Vary"] = VARY
    return Response(303, h)


def json_response(status: int, data: dict, profile: str | None = None) -> Response:
    h = {"Content-Type": "application/json; charset=utf-8", "Vary": VARY}
    if profile:
        h["Content-Profile"] = f"<{profile}>"
    return Response(status, h, json.dumps(data, ensure_ascii=False, indent=2).encode())


def error(status: int, code: str, message: str, **extra) -> Response:
    return json_response(status, {"status": status, "error": code, "message": message, **extra})


def profiles(header: str | None) -> set[str]:
    if not header:
        return set()
    found = set(re.findall(r"<([^>]*)>", header))
    return found or {p.strip() for p in header.split(",") if p.strip()}


def split_ref(ref: str) -> tuple[str, str | None]:
    """`ger000088@15a6661`, `ger000088:15a6661` or `ger000088` -> (name, commit or None).
    Split at the first `@`, else at the first `:`."""
    for sep in ("@", ":"):
        if sep in ref:
            name, commit = ref.split(sep, 1)
            return name, commit
    return ref, None


def path_ref(ref: str, query: str) -> str:
    """The reference of a `/id/{ref}` request. A bare query string (no `=`) is the version, as
    produced by a per-object handle with the template `${data}?${extension}`:
    `/id/ger000088?15a6661` -> `ger000088@15a6661`. Other query strings are ignored."""
    version = unquote(query)
    if not version or "=" in query:
        return ref
    return f"{ref}@{version}"


def gh_path(path: str) -> str:
    return quote(path, safe="/")


class Resolver:
    def __init__(self, index_provider, api, config: Config | None = None):
        self._index = index_provider  # callable returning the current Index (or None)
        self.api = api                # DracorApi-like: corpus(name) -> dict | None
        self.config = config or Config()

    @property
    def index(self) -> Index | None:
        return self._index()

    # ------------------------------------------------------------------ entry point
    def resolve(self, ref: str | None, accept: str | None, accept_profile: str | None) -> Response:
        accept = (accept or "").strip()
        profs = profiles(accept_profile)
        ref = (ref or "").strip()
        if ref.startswith("?"):  # handle template: target `?{extension}`
            ref = ref[1:]
        if not ref:
            return redirect(f"{self.config.api}/info" if accept == JSON else f"{self.config.site}/")
        name, commit = split_ref(ref)
        if commit is None:
            if PLAY_ID.match(name):
                return self.current_play(name, accept, profs)
            if CORPUS_NAME.match(name):
                return self.current_corpus(name, accept, profs)
            return Response(404)
        if not COMMIT.match(commit) or not (PLAY_ID.match(name) or CORPUS_NAME.match(name)):
            return error(400, "bad-request",
                         "Expected {id}@{commit} or {corpusname}@{commit}; {id} letters and digits, "
                         "{corpusname} letters, {commit} 7 to 40 hex characters.")
        commit = commit.lower()
        if PLAY_ID.match(name):
            return self.play_version(name, commit, accept, profs)
        return self.corpus_version(name, commit, accept, profs)

    # ------------------------------------------------------------------ loaded state
    def corpus_name_for_id(self, dracor_id: str) -> str | None:
        ix = self.index
        ci = ix.corpus_for_id(dracor_id) if ix else None
        return ci.name if ci else None

    def loaded_play(self, dracor_id: str) -> tuple[str, dict] | None:
        """(corpus name, {"name", "commit"}) of the play DraCor has loaded, or None."""
        cname = self.corpus_name_for_id(dracor_id)
        loaded = self.api.corpus(cname) if cname else None
        if not loaded or dracor_id not in loaded["plays"]:
            return None
        return cname, loaded["plays"][dracor_id]

    # ------------------------------------------------------------------ /id/{id}
    def current_play(self, dracor_id: str, accept: str, profs: set[str]) -> Response:
        hit = self.loaded_play(dracor_id)
        if hit is None:
            return Response(404)
        cname, play = hit
        api = f"{self.config.api}/corpora/{cname}/plays/{play['name']}"
        if accept == JSON:
            return redirect(api)
        if accept == RDF:
            return redirect(api + "/rdf")
        if PROFILE_REPOSITORY in profs and play.get("commit"):
            ci = self.index.corpora.get(cname) if self.index else None
            if ci:
                path = f"tei/{play['name']}.xml"
                st, c = ci.find_commit(play["commit"])
                if st == "ok":
                    files = ci.play_at(dracor_id, c)
                    if len(files) == 1:
                        path = files[0].path
                return redirect(f"{ci.repository}/blob/{play['commit']}/{gh_path(path)}")
        return redirect(f"{self.config.site}/{cname}/{play['name']}")

    # ------------------------------------------------------------------ /id/{corpusname}
    def current_corpus(self, name: str, accept: str, profs: set[str]) -> Response:
        loaded = self.api.corpus(name)
        if loaded is None:
            return Response(404)
        ix = self.index
        ci = ix.corpora.get(name) if ix else None
        if accept == JSON:
            return redirect(f"{self.config.api}/corpora/{name}")
        if accept in (TEI, XML) and ci and loaded.get("commit"):
            return redirect(f"https://raw.githubusercontent.com/{ci.owner_repo}/{loaded['commit']}/corpus.xml",
                            vary=True)
        if PROFILE_REPOSITORY in profs and ci:
            return redirect(ci.repository)
        return redirect(f"{self.config.site}/{name}")

    # ------------------------------------------------------------------ /id/{id}@{commit}
    def play_version(self, dracor_id: str, ref: str, accept: str, profs: set[str]) -> Response:
        ix = self.index
        ci = ix.corpus_for_id(dracor_id) if ix else None
        if ci is None:
            return error(404, "unknown-corpus",
                         f"No corpus in the version index has the ID prefix '{re.sub(r'[0-9]+$', '', dracor_id)}'.")
        dog = PROFILE_DOG in profs
        loaded = self.api.corpus(ci.name)
        loaded_play = loaded["plays"].get(dracor_id) if loaded else None
        loaded_commit = (loaded_play or {}).get("commit") or ""
        if loaded_commit.startswith(ref) and not dog:
            return self.current_play(dracor_id, accept, profs)
        st, commit = ci.find_commit(ref)
        if st != "ok":
            return self.commit_error(ci, ref, st)
        files = ci.play_at(dracor_id, commit)
        if not files:
            return error(404, "not-found", f"No play with the ID {dracor_id} in corpus {ci.name} "
                                           f"at commit {commit.sha}.")
        if len(files) > 1:
            return error(300, "duplicate-id", f"Several files carry the ID {dracor_id} at commit {commit.sha}.",
                         files=[self.play_record(ci, commit, f, dracor_id, loaded_play) for f in files])
        rec = self.play_record(ci, commit, files[0], dracor_id, loaded_play)
        if dog:
            return json_response(200, rec, PROFILE_DOG)
        if accept == JSON:
            return json_response(200, rec)
        if accept in (TEI, XML):
            return redirect(rec["urls"]["raw"], vary=True)
        if accept == RDF:
            return error(406, "not-acceptable", "RDF is only available for the version DraCor has loaded.")
        return redirect(rec["urls"]["github"], vary=True)

    def play_record(self, ci: CorpusIndex, c: Commit, f: File, dracor_id: str, loaded_play: dict | None) -> dict:
        is_loaded = bool(loaded_play) and loaded_play.get("commit") == c.sha
        path = gh_path(f.path)
        urls = {"github": f"{ci.repository}/blob/{c.sha}/{path}",
                "raw": f"https://raw.githubusercontent.com/{ci.owner_repo}/{c.sha}/{path}"}
        if is_loaded:
            urls["api"] = f"{self.config.api}/corpora/{ci.name}/plays/{loaded_play['name']}"
            urls["page"] = f"{self.config.site}/{ci.name}/{loaded_play['name']}"
        return {"id": f.key or dracor_id, "corpus": ci.name, "commit": c.sha, "date": c.date,
                "path": f.path, "blob": f.blob, "id_in_file": f.id_in_file or None,
                "id_method": f.id_method or None, "loaded": is_loaded, "license": ci.license,
                "urls": urls}

    # ------------------------------------------------------------------ /id/{corpusname}@{commit}
    def corpus_version(self, name: str, ref: str, accept: str, profs: set[str]) -> Response:
        ix = self.index
        ci = ix.corpora.get(name) if ix else None
        dog = PROFILE_DOG in profs
        loaded = self.api.corpus(name)
        loaded_commit = (loaded or {}).get("commit") or ""
        if loaded_commit.startswith(ref) and not dog:
            return self.current_corpus(name, accept, profs)
        if ci is None:
            return error(404, "unknown-corpus", f"No corpus named '{name}' in the version index.")
        st, commit = ci.find_commit(ref)
        if st != "ok":
            return self.commit_error(ci, ref, st)
        is_loaded = loaded_commit == commit.sha
        urls = {"github": f"{ci.repository}/tree/{commit.sha}",
                "raw": f"https://raw.githubusercontent.com/{ci.owner_repo}/{commit.sha}/corpus.xml"}
        if is_loaded:
            urls["api"] = f"{self.config.api}/corpora/{name}"
            urls["page"] = f"{self.config.site}/{name}"
        rec = {"corpus": name, "commit": commit.sha, "date": commit.date, "loaded": is_loaded,
               "license": ci.license, "urls": urls}
        if dog:
            return json_response(200, rec, PROFILE_DOG)
        if accept == JSON:
            return json_response(200, rec)
        if accept in (TEI, XML):
            return redirect(urls["raw"], vary=True)
        return redirect(urls["github"], vary=True)

    # ------------------------------------------------------------------ errors
    def commit_error(self, ci: CorpusIndex, ref: str, status: str) -> Response:
        if status == "ambiguous":
            return error(404, "ambiguous-commit",
                         f"The abbreviation {ref} fits several commits of corpus {ci.name}; use more characters.")
        upto = f" (index up to {ci.head.sha[:7]}, {ci.head.date[:10]})" if ci.head else ""
        return error(404, "unknown-commit",
                     f"Commit {ref} is not in the version index of corpus {ci.name}{upto}. "
                     "It may be newer than the index.")
