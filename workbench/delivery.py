"""Opt-in local delivery lab. Real disposable Git repository. Simulated MR/CI/deploy."""

import json
import os
import sqlite3
import tempfile
from dataclasses import dataclass, replace
from hashlib import sha256
from pathlib import Path

from .runner import Block, executable, run
from .features import repo_lock, revision
from .integration import checked_pair, release_set
from .paths import identity


@dataclass(frozen=True)
class Evidence:
    project: str
    task: str
    operation: str
    sha: str
    tested_sha: str
    reviewed_sha: str
    author: str
    reviewer: str
    paths: tuple
    scope: tuple
    artifact: str
    protected: bool = True
    green: bool = True
    endpoint: str = "dev"
    owner: str = "workbench"
    branch: str = "work"


def authorize(e):
    if (
        e.endpoint not in ("dev", "release")
        or e.operation not in ("push", "mr", "deploy")
        or e.owner != "workbench"
        or not e.branch
        or (e.operation != "deploy" and e.endpoint != "dev")
        or not e.protected
        or not e.green
        or not e.sha
        or e.sha != e.tested_sha
        or e.sha != e.reviewed_sha
        or not e.author.strip()
        or not e.reviewer.strip()
        or e.author.strip().casefold() == e.reviewer.strip().casefold()
        or not e.paths
        or not set(e.paths).issubset(e.scope)
    ):
        raise Block("Не подтверждены права, ревизия, область или независимая проверка")
    if e.operation == "deploy" and (e.endpoint != "release" or not e.artifact):
        raise Block("Выпуск не входит в поручение")
    # A new reviewer, an expanded scope, or refreshed pipeline evidence does
    # not create a new operation. Its identity must survive re-approval.
    address = (
        e.project,
        e.task,
        e.operation,
        e.sha,
        e.branch,
        e.endpoint,
    )
    return sha256(json.dumps(address).encode()).hexdigest()


class Ledger:
    """Persist send intent. A missing reply stays unknown until read back by exact key."""

    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS actions(id TEXT PRIMARY KEY, phase TEXT)"
        )

    def execute(self, evidence, transport):
        key = authorize(evidence)
        with self.db:
            send = self.db.execute(
                "INSERT OR IGNORE INTO actions VALUES (?,?)", (key, "pending")
            ).rowcount
        if send:
            try:
                transport.send(key, evidence)
            except (TimeoutError, ConnectionError):
                return "unknown"
        try:
            observed = transport.get(key)
        except (TimeoutError, ConnectionError):
            return "unknown"
        if not observed:
            return "unknown"
        if (
            observed["key"] != key
            or observed["project"] != evidence.project
            or observed["sha"] != evidence.sha
            or observed["operation"] != evidence.operation
            or observed.get("branch") != evidence.branch
            or observed.get("endpoint") != evidence.endpoint
        ):
            raise Block("Не удалось подтвердить принадлежность операции")
        if evidence.operation == "deploy" and (
            observed["artifact"] != evidence.artifact
            or observed["environment"] != "exercise"
            or not observed["smoke"]
        ):
            raise Block("Выбранная версия не подтверждена в учебной среде")
        with self.db:
            self.db.execute("UPDATE actions SET phase='confirmed' WHERE id=?", (key,))
        return "confirmed"


class Simulator:
    def __init__(self):
        self.calls = 0
        self.effects = {}
        self.offline = False
        self.lose_reply = False
        self.hide_once = False

    def send(self, key, e):
        self.calls += 1
        self.effects[key] = dict(
            key=key,
            sha=e.sha,
            operation=e.operation,
            project=e.project,
            branch=e.branch,
            endpoint=e.endpoint,
            artifact=e.artifact,
            environment="exercise",
            smoke=True,
        )
        if self.lose_reply:
            raise TimeoutError()

    def get(self, key):
        if self.offline:
            raise ConnectionError()
        if self.hide_once:
            self.hide_once = False
            return None
        return self.effects.get(key)


def lab():
    with tempfile.TemporaryDirectory(prefix="aw-delivery-") as temp:
        base = Path(temp).resolve()
        root = base / "checkout"
        root.mkdir()
        empty = base / "no-hooks"
        empty.mkdir()
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(
            GIT_CONFIG_NOSYSTEM="1",
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_TERMINAL_PROMPT="0",
        )

        def git(*args):
            rc, out = run(
                [
                    executable("git"),
                    "-c",
                    "core.hooksPath=" + str(empty),
                    "-c",
                    "user.name=Lab",
                    "-c",
                    "user.email=lab@example.invalid",
                    *args,
                ],
                root,
                env=env,
            )
            if rc:
                raise Block("Локальная проверка Git не прошла")
            return out.decode("utf8", "replace").strip()

        git("init", "-b", "dev")
        git("commit", "--allow-empty", "-m", "base")
        git("branch", "main")
        initial = git("rev-parse", "HEAD")
        for name, file in (("conflict", "price.txt"), ("another", "tax.txt")):
            git("switch", "-c", name, "main")
            (root / file).write_text("17\n")
            git("add", "--", file)
            git("commit", "-m", name)
        git("switch", "dev")
        git("switch", "-c", "work")
        (root / "price.txt").write_text("42\n")
        (root / "unrelated.txt").write_text("unchanged")
        git("add", "--", "price.txt")
        git("commit", "-m", "proposed change")
        sha = git("rev-parse", "HEAD")
        paths = tuple(git("diff", "--name-only", "dev", "HEAD").splitlines())
        e = Evidence(
            "temporary",
            "exercise",
            "mr",
            sha,
            sha,
            sha,
            "author",
            "reviewer",
            paths,
            ("price.txt",),
            sha256((root / "price.txt").read_bytes()).hexdigest(),
        )

        def require(value):
            if not value:
                raise Block("Не пройдена проверка учебной поставки")

        def rejected(callback):
            try:
                callback()
            except Block:
                return
            raise Block("Контрпример ошибочно разрешён")

        for bad in (
            dict(tested_sha="old"),
            dict(reviewed_sha="old"),
            dict(protected=False),
            dict(reviewer="author"),
            dict(owner="n8n"),
            dict(paths=paths + ("unrelated.txt",)),
            dict(operation="deploy"),
            dict(green=False),
        ):
            rejected(lambda: authorize(replace(e, **bad)))
        require(paths == ("price.txt",))
        journal = base / "operations.sqlite"

        def execute(e, remote):
            obj = Ledger(journal)
            try:
                return obj.execute(e, remote)
            finally:
                obj.db.close()

        info = dict(source=str(root), commonId=identity(root / ".git"))
        for event in (
            replace(e, operation="push"),
            e,
            replace(e, operation="deploy", endpoint="release", branch="main"),
        ):
            remote = Simulator()
            remote.lose_reply = remote.hide_once = True
            require(execute(event, remote) == "unknown")
            refreshed = replace(
                event, reviewer="second-reviewer", scope=event.scope + ("another.txt",)
            )
            require(execute(refreshed, remote) == "unknown" and remote.calls == 1)
            remote.offline = True
            require(execute(event, remote) == "unknown")
            remote.offline = False
            require(execute(refreshed, remote) == "confirmed" and remote.calls == 1)
            require(execute(event, remote) == "confirmed" and remote.calls == 1)
            if event.operation == "mr":
                with repo_lock(info):
                    pair = (sha, initial)
                    checked_pair(root, "work", "dev", pair, pair, "author", "reviewer")
                    git("switch", "dev")
                    git("merge", "--ff-only", "work")
                    require(git("rev-parse", "HEAD") == sha)
                    require(release_set(root, pair, [sha]) == [sha])
                    git("switch", "main")
                    git("merge", "--ff-only", "dev")
                    require(git("rev-parse", "HEAD") == sha)
            elif event.operation == "deploy":
                effect = remote.effects[authorize(event)]
                for bad in (
                    dict(smoke=False),
                    dict(environment="wrong"),
                    dict(artifact="wrong"),
                    dict(sha="old"),
                ):
                    saved = effect.copy()
                    effect.update(bad)
                    rejected(lambda: execute(event, remote))
                    effect.update(saved)
                require(remote.calls == 1)
        with repo_lock(info):
            conflict = (revision(root, "conflict"), sha)
            rejected(
                lambda: checked_pair(
                    root, "conflict", "dev", conflict, conflict, "a", "b"
                )
            )
            second = revision(root, "another")
            old = (second, initial)
            current = (second, sha)
            rejected(
                lambda: checked_pair(root, "another", "dev", old, current, "a", "b")
            )
            rejected(
                lambda: checked_pair(root, "another", "dev", current, old, "a", "b")
            )
            rejected(
                lambda: checked_pair(root, "another", "dev", current, current, "a", "A")
            )
            tree = checked_pair(root, "another", "dev", current, current, "a", "b")
            merged = git(
                "commit-tree", tree, "-p", sha, "-p", second, "-m", "integration"
            )
            git("update-ref", "refs/heads/dev", merged, sha)
            require(
                git("show", "dev:price.txt") == "42"
                and git("show", "dev:tax.txt") == "17"
            )
            rejected(
                lambda: checked_pair(root, "another", "dev", current, current, "a", "b")
            )
            rejected(lambda: release_set(root, (merged, sha), [merged]))
            rejected(lambda: release_set(root, (sha, initial), [sha]))
            require(len(release_set(root, (merged, sha), [merged, second])) == 2)
        return dict(
            T13="passed",
            T14="passed",
            T15="passed",
            git=sha,
            service="simulated",
            conflicts="blocked",
            staleReview="blocked",
            unapprovedRelease="blocked",
        )
