"""Import an optional, local owner policy during setup of a source checkout."""

import os
import sqlite3
import stat
from contextlib import closing
from pathlib import Path

from gigacode2api.lock import Lock
from workbench import memo
from workbench.features import git
from workbench.paths import ABSENT, Block, clean, commit, folder, link, read
from workbench.research import PREFERENCES
from workbench.runner import Retry
from workbench.store import schema_level

INCOMING = "DECISION_POLICY.personal.md"


def regular(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if link(info) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise Block("Нужен обычный локальный файл без ссылок.")
    return True


def unfinished(home):
    # Only the state column is needed. Never open a writable task store here.
    db = home / "workbench.sqlite"
    sidecars = [
        regular(home / (db.name + suffix)) for suffix in ("-wal", "-shm", "-journal")
    ]
    if not regular(db):
        if any(sidecars):
            raise Block("Неполная база профиля. Уточните её состояние.")
        return False
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=1)) as con:
        con.execute("PRAGMA query_only=ON")
        level = schema_level(con)
        tables = {r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('jobs','tasks_v2')"
        )}
        if level and tables == {"tasks_v2"}:
            query = "SELECT 1 FROM tasks_v2 WHERE state IS NULL OR state NOT IN ('done','cancelled') LIMIT 1"
        elif not level and tables == {"jobs"}:
            query = "SELECT 1 FROM jobs WHERE state IS NULL OR state NOT IN ('done','cancelled') LIMIT 1"
        else:
            raise Block("Не удалось определить состояние задач профиля.")
        return con.execute(query).fetchone() is not None


def install(root, home=None):
    """Use only the opt-in drop file, never a project rule or the sample."""
    root = folder(str(root))
    incoming = root / INCOMING
    if not regular(incoming):
        return "absent"
    if home is None:
        from .__main__ import location

        home = location()
    if (
        not home.is_absolute()
        or ".." in home.parts
        or str(home).startswith(("//", "\\\\"))
        or home.parent == home
        or home.is_relative_to(root)
        or root.is_relative_to(home)
    ):
        raise Block("Выберите отдельный локальный профиль вне исходников.")
    # A Git checkout must keep this file out of the index. A source ZIP needs no Git.
    if any(os.path.lexists(p / ".git") for p in (root, *root.parents)):
        if git(root, "check-ignore", "--quiet", "--", INCOMING, optional=True) is None:
            raise Block(
                "Личный файл должен быть исключён из Git и отсутствовать в индексе."
            )
    nearest = home
    while not os.path.lexists(nearest) and nearest != nearest.parent:
        nearest = nearest.parent
    if nearest == nearest.parent:
        if not nearest.is_dir():
            raise Block("Каталог профиля недоступен.")
    else:
        folder(str(nearest))
    target = home / PREFERENCES
    if regular(target):
        return "kept"
    text = clean(read(incoming), 12000)
    if memo.SENSITIVE.search(text):
        raise Block("В личных правилах обнаружены признаки секрета.")
    home.mkdir(parents=True, mode=0o700, exist_ok=True)
    home = folder(str(home))
    if regular(home / "service.json"):
        return "deferred"
    lock_path = home / "service.lock"
    regular(lock_path)
    try:
        lease = Lock(lock_path)
    except Block:
        return "deferred"
    with closing(lease):
        if regular(home / "service.json") or unfinished(home):
            return "deferred"
        commit(home / PREFERENCES, ABSENT, text)
    return "installed"


def distribution_root():
    """A portable Python archive lives beside START.md, outside the package."""
    archive = getattr(__loader__, "archive", None)
    if archive:
        return Path(archive).resolve(strict=True).parent
    return Path(__file__).resolve().parents[1]


def setup(home):
    try:
        status = install(distribution_root(), home)
    except (Block, Retry) as exc:
        raise SystemExit(f"blocked: {exc}") from None
    except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
        raise SystemExit(
            f"blocked: {type(exc).__name__}. Проверьте доступ к личному файлу и профилю."
        ) from None
    print(status)
    if status == "deferred":
        raise SystemExit(2)
