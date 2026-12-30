"""NEW03, NEW04, NEW06, NEW09 and NEW10. Real local Git, no external writes."""

import contextlib
import io
import json
import socket
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.test_bootstrap_archive import compressed
from workbench import bootstrap_git as git, bootstrap_net as net
from workbench.bootstrap_paths import Problem
from workbench.engine import Engine


def local_git(root, *args):
    return subprocess.check_output(["git", "-c", "user.name=Test", "-c",
        "user.email=fixture@example.invalid", *args], env=git.git_env(), cwd=root,
        stderr=subprocess.STDOUT).decode("utf-8").strip()


def repository(path):
    path.mkdir()
    local_git(path, "init", "-q", "--template=", "-b", "main")
    for v in ("one", "two"):
        (path / "readme.md").write_text(v)
        local_git(path, "add", "readme.md")
        local_git(path, "commit", "-q", "-m", v)
    return path


class Response(io.BytesIO):
    def __init__(self, value, status=200, redirect=None):
        super().__init__(value)
        self.status = status
        self.redirect = redirect

    def getheader(self, name, default=None):
        return self.redirect if name == "Location" else default


class Sources(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.home = self.base / "state"
        self.app = Engine(self.home, api_variables={"STOLZ_API_KEY_GIT": "fixture-local"})
        self.addCleanup(self.app.close)
        self.root = self.base / "проект с пробелами"
        self.calls = []
        real = git.run

        def observe(argv, *args, **kw):
            self.calls.append(argv)
            self.assertNotIn("push", argv)
            self.assertNotIn("--dry-run", argv)
            return real(argv, *args, **kw)
        self.enterContext(patch.object(git, "run", side_effect=observe))

    def test_local_clone_history_and_origin(self):
        src = repository(self.base / "source repo")
        item = dict(source=net.parse(self.home, str(src), local_git=True)[0],
                    gitProgram=git.program(self.app, "git").fingerprint)
        result = git.clone(self.app, item, self.root, lambda: None)
        self.assertEqual(result["read"], "yes")
        self.assertEqual(result["branch"], "unknown")
        self.assertEqual(local_git(self.root, "rev-list", "--count", "HEAD"), "2")
        self.assertEqual(local_git(self.root, "remote", "get-url", "origin"), str(src))
        self.assertEqual((self.root / "readme.md").read_text(), "two")
        self.assertEqual(local_git(self.root, "status", "--porcelain"), "")
        self.assertEqual(sum("clone" in a for a in self.calls), 1)
        self.assertFalse(any("init" in a for a in self.calls))

    def test_local_git_with_separate_existing_source(self):
        src = repository(self.base / "source")
        self.root.mkdir()
        item = dict(origin=net.parse(self.home, str(src), origin=True)[0],
                    gitProgram=git.program(self.app, "git").fingerprint)
        self.assertTrue(git.inspect_remote(self.app, item, lambda: None)["history"])
        item["gitId"] = git.init(self.app, item, self.root, lambda: None)
        self.assertEqual(local_git(self.root, "remote"), "")
        git.attach(self.app, item, self.root, lambda: None)
        self.assertEqual(local_git(self.root, "remote", "get-url", "origin"), str(src))
        self.assertEqual(local_git(self.root, "branch"), "")
        with self.assertRaises(Problem):
            git.attach(self.app, item, self.root, lambda: None)

    def test_source_links_and_restricted_network(self):
        for service, url in (("github", "https://github.com/acme/demo"),
                             ("gitlab", "https://gitlab.com/group/name/demo.git"),
                             ("bitbucket", "git@bitbucket.org:owner/demo.git")):
            item, _ = net.parse(self.home, url)
            self.assertEqual((item["service"], item["name"]), (service, "demo"))
            self.assertTrue(item["url"].endswith("demo.git"))
            self.assertEqual(net.suggest(self.home, "Создай проект по ссылке " + url)["name"], "demo")
        for value in ("https://github.com/owner/demo/blob/main/file", "file:///tmp/no",
                      "https://gitlab.com/g/repo?secret=hidden", "https://user@github.com/g/repo",
                      "https://foo.invalid/page", "http://host.invalid/org/test.git"):
            with self.subTest(value), self.assertRaises(Problem):
                net.parse(self.home, value)
        with patch.object(socket, "getaddrinfo", return_value=[(0, 0, 0, "", ("127.0.0.1", 443))]):
            with self.assertRaisesRegex(Problem, "networkPolicy"):
                net.resolve(self.home, net.address(self.home, "https://download.invalid/archive.zip"))
        self.assertFalse(self.calls)

    def test_addresses_and_responses(self):
        for value, code in ((b"Authentication failed", "signin"), (b"403 Forbidden", "denied"),
                            (b"404 not found", "notVisible"), (b"host key verification", "certificate"),
                            (b"Could not resolve", "network"), (b"429", "quota")):
            self.assertEqual(net.git_error(value), code)
        self.assertEqual(net.git_error(b"fatal: unable to access https://example.invalid/team/a403.git: "
                                       b"Could not resolve host"), "network")
        self.assertEqual(net.git_error(b"The requested URL returned error: 403"), "denied")
        self.assertEqual(net.refusal(404), "notVisible")
        self.assertEqual(net.refusal(401), "signin")
        self.assertEqual(net.refusal(403), "denied")

    def test_signed_url_archive_and_redirect(self):
        url = "https://download.invalid/file.zip?signature=never-in-store"
        info, private = net.parse(self.home, url)
        self.assertNotIn("signature", json.dumps(info))
        self.assertEqual(private, url)
        blob = compressed([("main/readme", b"sample")]).getvalue()
        with patch.object(net, "exchange", return_value=Response(b"", 302, "https://other.invalid/file.zip")):
            with self.assertRaisesRegex(Problem, "redirect"):
                net.download(self.home, url, self.root, lambda: None)
        with patch.object(net, "exchange", side_effect=[Response(b"", 302, "/new.zip"), Response(blob)]):
            summary = net.download(self.home, url, self.root, lambda: None)
        self.assertEqual(summary["files"], 1)
        self.assertFalse(summary["flattened"])
        self.assertEqual((self.root / "main/readme").read_bytes(), b"sample")

    def test_private_service_requires_exact_owner_namespace_and_visibility(self):
        (self.home / "project-setup.json").write_text(json.dumps(dict(services={
            "lab": dict(account="demo", host="gitlab.com", variable="STOLZ_API_KEY_GIT")
        })))
        setup = git.service_plan(self.home, dict(service="lab", space="group/sub", slug="apps"))
        self.assertEqual(setup["visibility"], "private")
        posted = []

        @contextlib.contextmanager
        def peer(home, url, guard, *, method, headers, body):
            if url.endswith("/user"):
                result = dict(username="demo", id=11)
            elif "/namespaces/" in url:
                result = dict(id=14, full_path="group/sub")
            else:
                posted.append(json.loads(body))
                result = dict(path_with_namespace="group/sub/apps", id=1,
                              visibility="public", http_url_to_repo=setup["url"])
            yield Response(json.dumps(result).encode(), 201 if method == "POST" else 200)

        with patch.object(net, "exchange", peer):
            item = dict(service=setup, authority=git.verify_service(self.app, setup, lambda: None))
            self.assertFalse(posted)
            with self.assertRaisesRegex(Problem, "unconfirmed"):
                git.create_remote(self.app, item, lambda: None, lambda: None)
        self.assertEqual(posted, [dict(name="apps", path="apps", namespace_id=14,
                                      visibility="private", initialize_with_readme=False)])
