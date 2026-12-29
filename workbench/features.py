"""Local feature lifecycle. Git receives fixed commands and validated refs, never model text."""

import os
import re
import tempfile
import uuid
from contextlib import contextmanager
from pathlib import Path

from .paths import digest, folder, identity, link, pinned, read
from .runner import Block, executable, leases, run
from .store import Lock

SHA = re.compile(r"(?:[a-f0-9]{40}|[a-f0-9]{64})")
SLUG = re.compile(r"[a-z][a-z0-9-]{0,47}")
BASE = re.compile(r"(?:origin/)?[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}")


def git(
    path, *args, data=b"", optional=False, seconds=30, index=None, check=lambda: None
):
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env.update(
        GIT_TERMINAL_PROMPT="0",
        GIT_NO_LAZY_FETCH="1",
        GIT_NO_REPLACE_OBJECTS="1",
        GIT_OPTIONAL_LOCKS="0",
    )
    if index is not None:
        env["GIT_INDEX_FILE"] = str(index)
    rc, out = run(
        [
            executable("git"),
            "-c",
            "core.fsmonitor=false",
            "-c",
            "core.untrackedCache=false",
            "-c",
            "submodule.recurse=false",
            "-c",
            "maintenance.auto=false",
            *args,
        ],
        str(path),
        check,
        data=data,
        timeout=seconds,
        env=env,
    )
    if rc and optional and rc == 1:
        return None
    if rc:
        raise Block(
            "Git отклонил операцию. Проверьте проект, базовую ветку и права на рабочее дерево."
        )
    return out


def text(root, *args):
    return git(root, *args).decode("utf-8").rstrip("\r\n")


def check_config(source, common):
    if (common / "hooks").exists():
        hooks = folder(str(common / "hooks"))
        if any(not p.name.endswith(".sample") for p in hooks.iterdir()):
            raise Block(
                "Обнаружен хук Git. Для этой конфигурации нужна проверка изоляции."
            )
    # Do not silently skip required hooks or filters to make a checkout succeed.
    local = (
        text(source, "config", "--local", "--no-includes", "--name-only", "--list")
        .lower()
        .splitlines()
    )
    if any(
        n.startswith(
            (
                "filter.",
                "include.",
                "includeif.",
                "core.worktree",
                "extensions.worktreeconfig",
                "extensions.partialclone",
                "core.sparsecheckout",
                "core.fsmonitor",
            )
        )
        or n.endswith(".promisor")
        for n in local
    ):
        raise Block("Локальная конфигурация Git требует проверки изоляции.")
    if git(source, "config", "--get", "core.hooksPath", optional=True) is not None:
        raise Block("Задан внешний каталог хуков Git. Требуется проверка изоляции.")


def refname(base):
    if not isinstance(base, str) or not BASE.fullmatch(base):
        raise Block("Для базы укажите ветку dev или origin/dev в профиле проекта")
    return "refs/" + ("remotes/" if base.startswith("origin/") else "heads/") + base


def revision(source, base):
    value = text(source, "rev-parse", "--verify", refname(base) + "^{commit}")
    if not SHA.fullmatch(value):
        raise Block("Базовый коммит недоступен")
    return value


def project_info(home, source):
    from .profile import policy, project

    source = project(home, str(source))
    p, version = policy(home)
    if "feature" in p["disabled"]:
        raise Block("Рабочие деревья запрещены локальной политикой")
    common = folder(str(source / ".git"))
    if Path(text(source, "rev-parse", "--show-toplevel")).resolve() != source:
        raise Block("Выберите корень основного рабочего каталога Git")
    profiles = [value for path, value in p["projects"].items() if Path(path) == source]
    if len(profiles) > 1 or any(not Path(path).is_absolute() for path in p["projects"]):
        raise Block("Укажите единственный абсолютный путь для профиля проекта")
    config = profiles[0] if profiles else {}
    if not isinstance(config, dict) or set(config) - {
        "base",
        "owner",
        "stage",
        "project",
        "resources",
        "handoff",
        "requireSpec",
    }:
        raise Block("Проверьте профиль проекта Git")
    owner = config.get("owner", "workbench")
    stage = config.get("stage", "local")
    project_id = config.get("project", "local-" + digest(str(common))[:16])
    resources = config.get("resources", [])
    if (
        owner not in ("workbench", "n8n")
        or stage not in ("local", "review", "mr", "integration", "release")
        or not isinstance(project_id, str)
        or not re.fullmatch(r"[a-zA-Z0-9][\w./-]{0,159}", project_id)
        or not isinstance(resources, list)
        or not all(isinstance(s, str) and SLUG.fullmatch(s) for s in resources)
        or (stage != "local" and not {"project", "owner", "base"}.issubset(config))
    ):
        raise Block("Не подтверждены владелец, проект или допустимая стадия")
    if "handoff" in config and config["handoff"] != "confirmed":
        raise Block("Передача стадии не подтверждена обоими владельцами")
    base = config.get("base", "origin/dev")
    if (
        not config.get("base")
        and git(source, "show-ref", "--verify", "--quiet", refname(base), optional=True)
        is None
    ):
        if text(source, "remote"):
            raise Block("Не найден origin/dev. Обновите базу в исходном репозитории.")
        base = "dev"
    sha = revision(source, base)
    check_config(source, common)
    return dict(
        source=str(source),
        sourceId=identity(source),
        commonId=identity(common),
        base=base,
        sha=sha,
        owner=owner,
        stage=stage,
        project=project_id,
        resources=resources,
        policy=version,
    )


def check_checkout(src, sha):
    entries = git(src, "ls-tree", "-rz", sha).split(b"\0")
    names = []
    for row in entries:
        if not row:
            continue
        mode, name = row.split(b"\t", 1)
        if (
            not mode.startswith((b"100644 ", b"100755 "))
            or name.lower() == b".gitmodules"
        ):
            raise Block(
                "Рабочая база содержит ссылки или подмодули. Нужен изолированный профиль."
            )
        names.append(name)
    if names:
        # Git 2.39 lacks check-attr --source. Never borrow the user's index.
        with tempfile.TemporaryDirectory(prefix="aw-index-") as temp:
            index = Path(temp).resolve() / "index"
            git(src, "read-tree", sha, index=index)
            attrs = git(
                src,
                "check-attr",
                "--cached",
                "-z",
                "--stdin",
                "filter",
                data=b"\0".join(names) + b"\0",
                index=index,
            )
        triples = attrs.split(b"\0")[:-1]
        if len(triples) != len(names) * 3 or any(
            v not in (b"unspecified", b"unset") for v in triples[2::3]
        ):
            raise Block("В базе настроен фильтр Git. Требуется проверка изоляции.")


@contextmanager
def repo_lock(info):
    common = folder(str(Path(info["source"]) / ".git"))
    if identity(common) != info["commonId"]:
        raise Block("Общий каталог Git заменён")
    lock = Lock(common / "aw-worktrees.lock")
    try:
        leases([lock])
        yield
    finally:
        leases([])
        lock.close()


def pool(home):
    return home.parent / ("aw-trees-" + digest(str(home))[:12])


def registration(info):
    src = Path(info["source"])
    root = folder(info["path"])
    common = folder(str(src / ".git"))
    if identity(src) != info["sourceId"] or identity(common) != info["commonId"]:
        raise Block("Исходный репозиторий был заменён")
    admin = folder(str(common / "worktrees" / root.name))
    pointer = read(root / ".git")
    if (
        not pointer
        or not pointer.startswith("gitdir: ")
        or Path(pointer[8:].strip()) != admin
    ):
        raise Block("Рабочее дерево связано с другим репозиторием")
    if (
        (read(admin / "HEAD") or "").strip() != "ref: refs/heads/" + info["branch"]
        or (read(admin / "commondir") or "").strip() != "../.."
        or Path((read(admin / "gitdir") or "").strip()) != root / ".git"
    ):
        raise Block("Сменилась ветка или регистрация рабочего дерева")
    return identity(admin)


def bound(info, root, *, full=True):
    if (
        str(root) != info["path"]
        or identity(root) != info["treeId"]
        or registration(info) != info["adminId"]
    ):
        raise Block("Рабочая область фичи подменена")
    if full:
        if text(root, "rev-parse", "--verify", "HEAD") != info["sha"]:
            raise Block("Изменился HEAD фичи. Сверьте коммиты и рабочее дерево.")


def prepare(store, data):
    from .profile import create

    f = data["feature"]
    if (
        not isinstance(f, dict)
        or set(f) != {"name", "sha"}
        or not isinstance(f.get("name"), str)
        or not SLUG.fullmatch(f["name"])
    ):
        raise Block(
            "Имя фичи должно начинаться с латинской буквы. Допускаются строчные буквы, цифры и дефис."
        )
    info = project_info(store.home, data["root"])
    src = Path(info["source"])
    if info["sha"] != f["sha"]:
        raise Block("База изменилась. Выберите проект заново и проверьте SHA.")
    create(store.home, data, preflight=True)
    if data.get("note") and Path(data["note"].strip()).resolve().is_relative_to(src):
        raise Block("Для фичи укажите заметку вне исходного проекта")
    key = uuid.uuid4().hex
    parent = pool(store.home)
    if parent.is_relative_to(src) or src.is_relative_to(parent):
        raise Block("Для рабочих деревьев нужна отдельная папка")
    parent.mkdir(mode=0o700, exist_ok=True)
    parent = folder(str(parent))
    path = parent / key
    branch = "aw/" + f["name"]
    info.update(path=str(path), parentId=identity(parent), branch=branch, key=key)
    with repo_lock(info), pinned(parent):
        if (
            os.path.lexists(path)
            or git(
                src,
                "show-ref",
                "--verify",
                "--quiet",
                "refs/heads/" + branch,
                optional=True,
            )
            is not None
            or git(
                src,
                "show-ref",
                "--verify",
                "--quiet",
                "refs/remotes/origin/" + branch,
                optional=True,
            )
            is not None
        ):
            raise Block("Ветка или рабочая папка уже занята. Укажите другое имя.")
        check_checkout(src, info["sha"])
        if project_info(store.home, str(src)) != {
            k: v
            for k, v in info.items()
            if k not in ("key", "parentId", "branch", "path")
        }:
            raise Block("Изменились база или права проекта")
        store.feature(info, "creating")
        try:
            git(
                src,
                "worktree",
                "add",
                "--no-track",
                "-b",
                branch,
                str(path),
                info["sha"],
                seconds=120,
            )
            info.update(treeId=identity(path), adminId=registration(info))
            bound(info, path)
            t = create(store.home, dict(data, root=str(path)), feature=info)
            if info["policy"] != t["policy"]:
                raise Block("Политика изменилась во время создания дерева")
            return t
        except Exception as exc:
            store.feature(info, "inspect")
            if isinstance(exc, Block):
                raise Block(str(exc) + " Проверьте раздел «Рабочие деревья».") from exc
            raise


def release(store, info):
    from .profile import policy, project

    src = project(store.home, info["source"])
    root = Path(info["path"])
    rules, version = policy(store.home)
    if version != info["policy"] or set(rules["disabled"]) & {"feature", "releaseTree"}:
        raise Block("Не подтверждено право на освобождение дерева")
    with repo_lock(info), pinned(root.parent):
        if root.parent != pool(store.home) or identity(root.parent) != info["parentId"]:
            raise Block("Изменился родительский каталог")
        bound(info, root)
        check_config(src, src / ".git")
        if git(
            root, "status", "--porcelain=v1", "--untracked-files=all", "--ignored", "-z"
        ):
            raise Block(
                "Есть изменения, неотслеживаемые или игнорируемые файлы. Дерево и ветка сохранены."
            )
        # Git status alone omits empty directories and paths hidden by index flags.
        listed = git(root, "ls-files", "-v", "-z").split(b"\0")
        tracked = {s[2:].decode("utf-8") for s in listed if s}
        parents = {str(p.as_posix()) for f in tracked for p in Path(f).parents}
        if any(x and not x.startswith(b"H ") for x in listed):
            raise Block("Индекс скрывает часть файлов")
        for p in root.rglob("*"):
            rel = p.relative_to(root).as_posix()
            if link(p.lstat()) or (
                rel != ".git" and rel not in (parents if p.is_dir() else tracked)
            ):
                raise Block("Обнаружены посторонние данные. Дерево сохранено.")
        # A check followed by "worktree remove" can destroy a late ignored file.
        # Move the WHOLE tree to a private vault before dropping the registration.
        # Never pass the original working path or the saved copy to remove.
        vault = root.parent / ("saved-" + info["key"])
        transit, archive = vault / root.name, vault / "files"
        if os.path.lexists(vault):
            raise Block("Каталог сохранения занят. Требуется сверка.")
        intent = dict(info, archive=str(archive), transit=str(transit))
        store.feature(intent, "removing")
        vault.mkdir(mode=0o700)
        with pinned(vault):
            git(src, "worktree", "move", "--", str(root), str(transit), seconds=120)
            moved = dict(info, path=str(transit))
            bound(moved, transit)
            if os.path.lexists(archive):
                raise Block("Каталог сохранения занят")
            transit.rename(archive)
            if identity(archive) != info["treeId"] or os.path.lexists(transit):
                raise Block("Требуется сверка сохранённой копии")
            git(src, "worktree", "remove", "--", str(transit), seconds=120)
        if os.path.lexists(root) or os.path.lexists(
            src / ".git" / "worktrees" / root.name
        ):
            raise Block("Требуется сверка регистрации рабочего дерева")
        # The caller records the completed removal and the task atomically.
        return str(archive)


def reconcile(store):
    """Never infer ownership from a name, never retry a partial Git operation."""
    for phase, info in store.features():
        if phase not in ("creating", "removing"):
            continue
        try:
            with repo_lock(info):
                src = Path(info["source"])
                root = Path(info["path"])
                ref = (
                    git(
                        src,
                        "show-ref",
                        "--verify",
                        "--quiet",
                        "refs/heads/" + info["branch"],
                        optional=True,
                    )
                    is not None
                )
                registered = os.path.lexists(src / ".git" / "worktrees" / root.name)
                exists = os.path.lexists(root)
                info["observed"] = dict(
                    branch=ref, registered=registered, folder=exists
                )
                if (
                    phase == "removing"
                    and not exists
                    and not registered
                    and identity(folder(info["archive"])) == info["treeId"]
                    and not os.path.lexists(info["transit"])
                    and ref
                    and text(src, "rev-parse", "refs/heads/" + info["branch"])
                    == info["sha"]
                ):
                    t = store.get(info["key"])
                    if t.get("feature", {}).get("treeId") != info["treeId"]:
                        raise Block("Не подтверждена принадлежность задачи")
                    t["released"] = True
                    t["archive"] = info["archive"]
                    store.save(
                        t,
                        "restore",
                        "Освобождение дерева подтверждено после перезапуска. Ветка сохранена.",
                    )
                else:
                    store.feature(info, "inspect")
        except Exception:
            store.feature(info, "inspect")
