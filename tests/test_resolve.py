"""Tests on a small synthetic index; no network.

Run: python -m unittest discover -s tests
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dracor_resolver.index import load_index  # noqa: E402
from dracor_resolver.resolve import PROFILE_DOG, PROFILE_REPOSITORY, Resolver, path_ref  # noqa: E402

C0 = "a" * 40
C1 = "b1" + "0" * 38
C2 = "c2" + "0" * 38
SIDE = "d4" + "0" * 38
SIDE2 = "d5" + "0" * 38
AMB1 = "e5e5e5e1" + "0" * 32
AMB2 = "e5e5e5e2" + "0" * 32

FILES = {
    "commits.csv": f"""seq,commit,date,first_parent,merged_by,base_seq
0,{C0},2020-01-01T00:00:00+00:00,true,,
1,{C1},2021-01-01T00:00:00+00:00,true,,
2,{C2},2022-01-01T00:00:00+00:00,true,,
3,{AMB1},2023-01-01T00:00:00+00:00,true,,
4,{AMB2},2024-01-01T00:00:00+00:00,true,,
,{SIDE},2021-06-01T00:00:00+00:00,false,{C2},1
,{SIDE2},2021-07-01T00:00:00+00:00,false,{C2},1
""",
    "components.csv": """key,path,blob,from_seq,to_seq,kind,id_in_file,id_method
tst000001,tei/old-name.xml,1111111111111111111111111111111111111111,0,0,tei,,legacy:X
tst000001,tei/a b.xml,2222222222222222222222222222222222222222,1,,tei,tst000001,file
tst000002,tei/two.xml,3333333333333333333333333333333333333333,1,1,tei,tst000009,file
tst000002,tei/two.xml,4444444444444444444444444444444444444444,2,,tei,tst000002,file
tst000003,tei/dup1.xml,5555555555555555555555555555555555555555,2,,tei,tst000003,file
tst000003,tei/dup2.xml,6666666666666666666666666666666666666666,2,,tei,tst000003,file
README.md,README.md,7777777777777777777777777777777777777777,0,,other,,
""",
    "side_commits.csv": f"""commit,base_seq,change,path,blob,key,kind,id_in_file,id_method
{SIDE},1,M,tei/a b.xml,8888888888888888888888888888888888888888,tst000001,tei,tst000001,file
{SIDE},1,D,tei/two.xml,,,tei,,
{SIDE2},1,M,tei/a b.xml,e69de29bb2d1d6434b8b29ae775ad8c2e48c5391,tei/a b.xml,other,,
""",
}
META = {"corpus": "tst", "repository": "https://github.com/dracor-org/tstdracor#dev", "branch": "dev",
        "head": AMB2, "id_archaeology": {"prefix": "tst"}}
REGISTRY = {"corpora": [{"name": "tst", "license": {"name": "CC0", "url": "https://example.org/cc0"}},
                        {"name": "gone"}]}


class FakeApi:
    def __init__(self, data):
        self.data = data

    def corpus(self, name):
        return self.data.get(name)


LOADED = {"tst": {"name": "tst", "commit": C2,
                  "plays": {"tst000001": {"name": "a-b", "commit": C2},
                            "tst000002": {"name": "two", "commit": C2}}}}


class ResolverTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        d = root / "tst"
        d.mkdir()
        for name, text in FILES.items():
            (d / name).write_text(text)
        (d / "meta.json").write_text(json.dumps(META))
        (root / "registry.json").write_text(json.dumps(REGISTRY))
        cls.ix = load_index(root)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def r(self, ref, accept="", profile=None, loaded=LOADED):
        res = Resolver(lambda: self.ix, FakeApi(loaded)).resolve(ref, accept, profile)
        body = json.loads(res.body) if res.body else None
        return res.status, res.headers, body

    # ---- unversioned
    def test_current_play(self):
        self.assertEqual(self.r("tst000001")[1]["Location"], "https://dracor.org/tst/a-b")
        self.assertEqual(self.r("tst000001", "application/json")[1]["Location"],
                         "https://dracor.org/api/v1/corpora/tst/plays/a-b")
        self.assertEqual(self.r("tst000001", "application/rdf+xml")[1]["Location"],
                         "https://dracor.org/api/v1/corpora/tst/plays/a-b/rdf")
        self.assertEqual(self.r("tst000001", profile=f"<{PROFILE_REPOSITORY}>")[1]["Location"],
                         f"https://github.com/dracor-org/tstdracor/blob/{C2}/tei/a%20b.xml")
        self.assertEqual(self.r("tst000099"), (404, {}, None))
        self.assertEqual(self.r("xyz000001")[0], 404)

    def test_current_corpus(self):
        self.assertEqual(self.r("tst")[1]["Location"], "https://dracor.org/tst")
        self.assertEqual(self.r("tst", "application/xml")[1]["Location"],
                         f"https://raw.githubusercontent.com/dracor-org/tstdracor/{C2}/corpus.xml")
        self.assertEqual(self.r("tst", loaded={})[0], 404)

    def test_bare(self):
        self.assertEqual(self.r("")[1]["Location"], "https://dracor.org/")
        self.assertEqual(self.r("?", "application/json")[1]["Location"], "https://dracor.org/api/v1/info")

    # ---- play versions
    def test_play_version_json(self):
        st, h, body = self.r(f"tst000001@{C1[:7]}", "application/json")
        self.assertEqual(st, 200)
        self.assertEqual(body["path"], "tei/a b.xml")
        self.assertEqual(body["commit"], C1)
        self.assertFalse(body["loaded"])
        self.assertEqual(body["license"]["name"], "CC0")
        self.assertEqual(body["urls"]["raw"],
                         f"https://raw.githubusercontent.com/dracor-org/tstdracor/{C1}/tei/a%20b.xml")
        self.assertEqual(h["Vary"], "Accept, Accept-Profile")

    def test_play_version_targets(self):
        self.assertEqual(self.r(f"tst000001@{C0[:8]}")[1]["Location"],
                         f"https://github.com/dracor-org/tstdracor/blob/{C0}/tei/old-name.xml")
        self.assertEqual(self.r(f"tst000001:{C0[:8]}", "application/tei+xml")[1]["Location"],
                         f"https://raw.githubusercontent.com/dracor-org/tstdracor/{C0}/tei/old-name.xml")
        self.assertEqual(self.r(f"tst000001@{C0}", "application/rdf+xml")[2]["error"], "not-acceptable")

    def test_loaded_commit_is_current(self):
        self.assertEqual(self.r(f"tst000001@{C2[:7]}")[1]["Location"], "https://dracor.org/tst/a-b")
        st, h, body = self.r(f"tst000001@{C2[:7]}", "*/*", f"<{PROFILE_DOG}>")
        self.assertEqual((st, body["loaded"], h["Content-Profile"]), (200, True, f"<{PROFILE_DOG}>"))
        self.assertEqual(body["urls"]["page"], "https://dracor.org/tst/a-b")

    def test_id_in_file_fallback(self):
        self.assertEqual(self.r(f"tst000009@{C1}", "application/json")[2]["path"], "tei/two.xml")

    def test_side_commit(self):
        body = self.r(f"tst000001@{SIDE[:7]}", "application/json")[2]
        self.assertEqual((body["blob"][:4], body["date"][:4]), ("8888", "2021"))
        self.assertEqual(self.r(f"tst000002@{SIDE[:7]}", "application/json")[2]["error"], "not-found")
        # emptied file on a side branch: no longer TEI
        self.assertEqual(self.r(f"tst000001@{SIDE2[:7]}", "application/json")[2]["error"], "not-found")

    def test_errors(self):
        self.assertEqual(self.r("tst000001@zzz")[0], 400)
        self.assertEqual(self.r("tst000001@123")[0], 400)
        self.assertEqual(self.r(f"xyz000001@{C0}")[2]["error"], "unknown-corpus")
        st, _, body = self.r("tst000001@1234567")
        self.assertEqual((st, body["error"]), (404, "unknown-commit"))
        self.assertIn("index up to e5e5e5e", body["message"])
        self.assertEqual(self.r("tst000001@e5e5e5e")[2]["error"], "ambiguous-commit")
        self.assertEqual(self.r(f"tst000001@{C0}", "application/json", loaded={})[0], 200)
        self.assertEqual(self.r(f"tst000002@{C0}")[2]["error"], "not-found")
        st, _, body = self.r(f"tst000003@{C2}")
        self.assertEqual((st, body["error"], len(body["files"])), (300, "duplicate-id", 2))

    def test_path_ref(self):
        # per-object handle with template ${data}?${extension}
        self.assertEqual(path_ref("tst000001", "b100000"), "tst000001@b100000")
        self.assertEqual(path_ref("tst", "b100000"), "tst@b100000")
        self.assertEqual(path_ref("tst000001", ""), "tst000001")
        self.assertEqual(path_ref("tst000001", "utm_source=x"), "tst000001")
        self.assertEqual(self.r(path_ref("tst000001", C0[:8]))[1]["Location"],
                         f"https://github.com/dracor-org/tstdracor/blob/{C0}/tei/old-name.xml")
        # a version in the path and in the query: not a valid commit
        self.assertEqual(self.r(path_ref(f"tst000001@{C0[:8]}", C1[:7]))[0], 400)

    # ---- corpus versions
    def test_corpus_version(self):
        st, _, body = self.r(f"tst@{C1[:7]}", "application/json")
        self.assertEqual((st, body["commit"], body["loaded"]), (200, C1, False))
        self.assertEqual(self.r(f"tst@{C1[:7]}")[1]["Location"],
                         f"https://github.com/dracor-org/tstdracor/tree/{C1}")
        self.assertEqual(self.r(f"tst@{C1[:7]}", "application/xml")[1]["Location"],
                         f"https://raw.githubusercontent.com/dracor-org/tstdracor/{C1}/corpus.xml")
        self.assertEqual(self.r(f"tst@{C2[:7]}")[1]["Location"], "https://dracor.org/tst")
        self.assertTrue(self.r(f"tst@{C2[:7]}", "", f"<{PROFILE_DOG}>")[2]["loaded"])
        self.assertEqual(self.r(f"nope@{C1}")[2]["error"], "unknown-corpus")


if __name__ == "__main__":
    unittest.main()
