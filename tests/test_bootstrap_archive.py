"""NEW01 and NEW07. No shell, upstream account, or real project required."""

import io
import os
import stat
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from workbench import bootstrap_archive as archive
from workbench import bootstrap_paths as paths
from workbench.profile import DEFAULT


def compressed(items, *, tar=False, linked=False):
    data = io.BytesIO()
    if tar:
        with tarfile.open(fileobj=data, mode="w:gz") as obj:
            for name, body in items:
                entry = tarfile.TarInfo(name)
                entry.size = len(body)
                if linked:
                    entry.type = tarfile.SYMTYPE
                    entry.linkname = "outside"
                obj.addfile(entry, io.BytesIO(body))
    else:
        with zipfile.ZipFile(data, "w") as obj:
            for name, body in items:
                entry = zipfile.ZipInfo(name)
                entry.filename = name  # preserve a raw backslash even on the Windows fixture writer
                if linked:
                    entry.external_attr = (stat.S_IFLNK | 0o777) << 16
                obj.writestr(entry, body)
    data.seek(0)
    return data


class Archives(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.home = self.base / "state"
        self.root = self.base / "new folder"
        self.item = paths.inspect(self.home, str(self.base), self.root.name, DEFAULT)
        self.stage = self.base / ".stolz-import-stage"
        self.stage.mkdir()
        self.target = self.stage / "tree"

    def extract(self, data, **kw):
        return archive.unpack(compressed(data, **kw), self.target, lambda: None)

    def test_flatten_one_root_and_publish(self):
        info = self.extract([("sample-main/.gitignore", b"private"),
                             ("sample-main/doc/license", b"original")])
        self.assertTrue(info["flattened"])
        self.item.update(stage=str(self.stage), stageId=paths.identity(self.stage),
                         treeId=paths.identity(self.target))
        paths.publish(self.item)
        self.assertEqual((self.root / "doc/license").read_bytes(), b"original")
        self.assertTrue((self.root / ".gitignore").exists())

    def test_document_folder_with_readme_is_not_an_export_wrapper(self):
        info = self.extract([("docs/README.md", b"welcome"), ("docs/guide.md", b"guide")], tar=True)
        self.assertFalse(info["flattened"])
        self.assertTrue((self.target / "docs/guide.md").is_file())

    def test_project_folder_name_is_not_duplicated(self):
        info = archive.unpack(compressed([("notes/readme.md", b"welcome")]),
                              self.target, lambda: None, "notes")
        self.assertTrue(info["flattened"])
        self.assertTrue((self.target / "readme.md").is_file())

    def test_single_source_directory_is_not_an_export_wrapper(self):
        info = self.extract([("src/main.py", b"pass")])
        self.assertFalse(info["flattened"])
        self.assertTrue((self.target / "src/main.py").is_file())

    def test_tar_multiple_roots(self):
        info = self.extract([("a/readme", b"first"), ("b/photo.png", b"second")], tar=True)
        self.assertFalse(info["flattened"])
        self.assertEqual((self.target / "a/readme").read_bytes(), b"first")
        self.assertEqual((self.target / "b/photo.png").read_bytes(), b"second")

    def test_reject_all_members_before_writing(self):
        bad = ["../outside", "/absolute", "a\\b", "c:/abc", ".GiT/config", "git~1/HEAD",
               "somedir/.gitmodules", "a/..", "name:stream", "p/CON.txt", "a./data",
               "a/" * 41 + "file", "x/" + "a" * 250]
        for tar in (True, False):
            for name in bad:
                with self.subTest(name=name, tar=tar), self.assertRaises(paths.Problem):
                    self.extract([("safe", b"ok"), (name, b"blocked")], tar=tar)
                self.assertFalse(self.target.exists())
            with self.assertRaises(paths.Problem):
                self.extract([("link", b"")], tar=tar, linked=True)
            for pair in [("A/file", "a/other"), ("e\u0301", "é"), ("data", "data/file")]:
                with self.assertRaises(paths.Problem):
                    self.extract([(s, b"same") for s in pair], tar=tar)
        self.assertFalse(self.target.exists())
        self.assertFalse((self.stage / "outside").exists())

    def test_archive_budget(self):
        for option, value in (("COUNT", 0), ("SINGLE", 5), ("PACKED", 10), ("TOTAL", 12), ("DEADLINE", 0)):
            with self.subTest(option=option), patch.object(archive, option, value), self.assertRaises(paths.Problem):
                self.extract([("a", b"big content"), ("b", b"more")])

    def test_no_replace(self):
        self.extract([("a", b"a")])
        self.item.update(stage=str(self.stage), stageId=paths.identity(self.stage),
                         treeId=paths.identity(self.target))
        self.root.mkdir()
        with self.assertRaises(paths.Problem):
            paths.publish(self.item)
        self.assertTrue(self.target.exists())

    def test_prohibited_directory_or_link(self):
        self.root.mkdir()
        with self.assertRaisesRegex(paths.Problem, "existing"):
            paths.inspect(self.home, str(self.base), self.root.name, DEFAULT)
        (self.root / ".git").mkdir()
        with self.assertRaisesRegex(paths.Problem, "nested"):
            paths.inspect(self.home, str(self.root / "sub"), "new", DEFAULT)
        if os.name != "nt":
            alias = self.base / "alias"
            alias.symlink_to(self.root, target_is_directory=True)
            with self.assertRaisesRegex(paths.Problem, "redirected"):
                paths.inspect(self.home, str(alias), "new", DEFAULT)
