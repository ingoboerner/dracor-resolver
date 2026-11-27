# dracor-resolver

A standalone resolver for DraCor IDs with versions, such as `https://dracor.org/id/ger000088@15a6661`.
**Proof of concept.**

It resolves a play or corpus at any commit of its corpus repository: to the TEI file on GitHub,
to a JSON version record, or to the current DraCor pages and API when the requested commit is
the one DraCor has loaded. The data comes from the
[DraCor version index](https://github.com/dracor-org/dracor-version-index). The behaviour is
specified in that repository's
[RESOLVER.md](https://github.com/dracor-org/dracor-version-index/blob/main/RESOLVER.md).

It runs next to the DraCor API, not inside it. The API and its database are not changed. The
resolver reads the index into memory (about 1 s and 100 MB for all corpora) and asks the
public DraCor API which commits are loaded. It needs no database and no credentials.

## Requests

| request | example | resolves to |
|---|---|---|
| `/id/{id}` | `/id/ger000088` | the play DraCor has loaded: page, API (`application/json`) or RDF (`application/rdf+xml`) |
| `/id/{corpusname}` | `/id/ger` | the corpus DraCor has loaded |
| `/id/{id}@{commit}` | `/id/ger000088@15a6661` | a play version |
| `/id/{corpusname}@{commit}` | `/id/ger@15a6661` | a corpus version |
| `/id/{id}?{commit}` | `/id/ger000088?15a6661` | the same; the form a per-object handle produces |
| `/id?id={…}` | `/id?id=?ger000088:15a6661` | the same; the form a handle template produces |
| `/id` | | the DraCor front page, or `/api/v1/info` for JSON |

- `{commit}` is a full or abbreviated (7 or more characters) commit hash, from the main line or a
  side branch. `:` works as a separator as well as `@`.
- A version other than the loaded one gives, depending on `Accept`:
  - `application/json`: `200` and the version record;
  - `application/tei+xml` or `application/xml`: `303` to the raw file on GitHub (for a corpus:
    `corpus.xml`);
  - `application/rdf+xml`: `406`;
  - anything else (browsers): `303` to the file on GitHub (for a corpus: the repository tree).
- Profiles, in the `Accept-Profile` header:
  - `<https://dracor.org/profiles/dog>`: always the JSON record (for the CLARIN Digital Object
    Gateway);
  - `<https://dracor.org/profiles/repository>`: the page view goes to GitHub instead of
    dracor.org.
- Errors of versioned requests are JSON: `{"status", "error", "message"}`. The `error` codes are
  `bad-request`, `unknown-corpus`, `unknown-commit`, `ambiguous-commit`, `not-found`,
  `duplicate-id` (`300`, with the files) and `not-acceptable`.
- `HEAD` gives the same status and headers as `GET`. No response has a `Link` header.

The service also answers `/health` (`200` once the index is loaded) and `/status` (JSON with
the index revision, the corpora and their newest indexed commit).

```sh
curl -H 'Accept: application/json' http://localhost:8080/id/ger000088@15a6661
curl -H 'Accept-Profile: <https://dracor.org/profiles/dog>' 'http://localhost:8080/id?id=?ger000088:15a6661'
```

## Data and refresh

- **Index:** the service clones `dracor-version-index` (shallow) at startup and checks it for a
  new commit every hour. A new index is loaded in the background and replaces the old one as a
  whole; if loading fails, the old one stays. Corpora in the index's `registry.json` that have
  no index folder (private repositories) are skipped and named in the log.
- **Loaded commits:** from `{DRACOR_API}/corpora/{name}` (corpus commit and the commit of each
  play), cached for 5 minutes. If the API can't be reached, the last answer is used.

## Configuration

| variable | default | |
|---|---|---|
| `PORT` | `8080` | |
| `INDEX_REPO` | in the image: `https://github.com/dracor-org/dracor-version-index.git` | empty: read `INDEX_DIR` as it is, no refresh |
| `INDEX_BRANCH` | `main` | |
| `DATA_DIR` | `./data` (image: `/data`) | where `INDEX_REPO` is cloned |
| `INDEX_DIR` | `$DATA_DIR/index` | |
| `REFRESH_SECONDS` | `3600` | |
| `DRACOR_SITE` | `https://dracor.org` | targets of page redirects |
| `DRACOR_API` | `$DRACOR_SITE/api/v1` | loaded state, API redirects |
| `API_CACHE_SECONDS` | `300` | |
| `LOG_LEVEL` | `INFO` | |

## Running

Python 3.10 or newer, standard library only; `git` for `INDEX_REPO`.

```sh
# with a local checkout of dracor-version-index
INDEX_DIR=../dracor-version-index/index python -m dracor_resolver

# with the published index
INDEX_REPO=https://github.com/dracor-org/dracor-version-index.git python -m dracor_resolver

# tests (synthetic index, no network)
python -m unittest discover -s tests
```

Docker (the image runs with any UID in group 0, as on OpenShift/OKD):

```sh
docker build -t dracor-resolver .
docker run -p 8080:8080 dracor-resolver
```

## On dracor.org

The web server passes `/id` to this service instead of to the API:

```nginx
location = /id  { proxy_pass http://dracor-resolver:8080; }
location /id/   { proxy_pass http://dracor-resolver:8080; }
```

Unversioned IDs resolve as before. The service can also take only versioned requests, with the
API keeping `/id/{id}`. Responses for a full hash never change, so nginx can cache them.

The draft DOG configuration in RESOLVER.md needs `api.base` changed to
`https://dracor.org/id/$record_id` (from `/api/v1/id/…`).

## Differences from RESOLVER.md

RESOLVER.md describes the demonstrator in the DraCor API (dracor-api, branch
`feature_resolve_versions`). This service differs in the following points:

- **`/id/{corpusname}` with XML:** `303` to `corpus.xml` at the loaded commit on GitHub,
  instead of `200` with the `corpus.xml` from the database.
- **Unversioned plays** are found by their ID prefix (via the index) and the play list of the
  API, not by `TEI/@xml:id` in the database. A play whose prefix the index doesn't know gives
  `404`.
- **`/id/{id}?{commit}`:** a bare query string (without `=`) is read as the version, for
  per-object handles with the template `${data}?${extension}`.
- **Percent-encoded separators** (`%40`, `%3A`) work in the path.
- **File paths** in GitHub URLs are percent-encoded.
- **No load or refresh endpoint:** the service updates itself from the index repository.

## License

MIT, see [LICENSE](LICENSE).
