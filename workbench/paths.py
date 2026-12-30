"""Only the controller touches original files. Every model path is a relative label."""

import io
import os
import re
import stat
import uuid
from pathlib import Path, PureWindowsPath

from gigacode2api.files import ABSENT, MAX_FILE, digest, link, load, pinned, stamp
from gigacode2api.files import read as read

from .runner import Block

SKIP = {
    ".git",
    ".svn",
    ".hg",
    ".idea",
    ".vscode",
    ".ssh",
    ".aws",
    ".gnupg",
    ".kube",
    ".venv",
    "venv",
    "node_modules",
    ".next",
    "target",
    "dist",
    "build",
    "__pycache__",
    ".workbench",
    ".codex",
    ".gigacode",
    ".qwen",
    ".agents",
    ".claude",
    ".devcontainer",
    "secrets",
    "credentials",
    "id_rsa",
    "id_ed25519",
    ".netrc",
    ".npmrc",
    ".pypirc",
    ".docker",
    ".github",
    ".gitlab-ci.yml",
    ".gitmodules",
    ".gitattributes",
}
TEXT = set(
    (
        "py js jsx ts tsx vue svelte go rs c h cc hpp cpp cs java kt php rb swift scala "
        "sh ps1 bat cmd sql css html htm scss less xml toml yaml yml json jsonc properties "
        "gradle md mdx txt rst csv tsv tex feature spec ini cfg mod sum graphql proto lua r dart "
        "pl ex exs erl fs f90 ipynb"
    ).split()
)
DENY = re.compile(
    r"(^\.env|^\.secret|^\.git|(?:password|credential|secret|token)(?:s)?(?:\.|$)|"
    r"\.(?:pem|pfx|p12|key|kdbx|keystore|jks)$|^aw-tmp-|^decision_policy\.personal)",
    re.I,
)
PRIVATE = re.compile(
    r"-----BEGIN [^\n]*PRIVATE KEY|(?:glpat-|ghp_|github_pat_|sk-(?:proj-)?)[\w-]{12,}"
    r"|AKIA[A-Z0-9]{16}|https?://[^\s/:]+:[^\s/]+@"
    r"|(?:password|passwd|secret|api[_-]?key|access[_-]?token|authorization|пароль)"
    r"""["']?\s*[:=]\s*["']?[^\s"',;]{4,}|Bearer [A-Za-z0-9._-]{8,}""",
    re.I,
)


def clean(value, limit=12000):
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > limit
        or "\0" in value
    ):
        raise Block("Проверьте длину и формат текста")
    if PRIVATE.search(value):
        raise Block("Обнаружены признаки секрета. Удалите чувствительное значение.")
    return value


def component(name):
    if (
        not name
        or name in (".", "..")
        or len(name) > 240
        or name[-1] in ". "
        or name.casefold() in SKIP
        or DENY.search(name)
        or PureWindowsPath(name).is_reserved()
        or re.search(r'[\\/:*?"<>|\x00-\x1f]', name)
    ):
        raise Block("Путь исключён правилами проекта")


def relative(name):
    if not isinstance(name, str) or len(name) > 640:
        raise Block("Требуется относительный путь")
    parts = name.split("/")
    for p in parts:
        component(p)
    if not (
        parts[-1].rsplit(".", 1)[-1].lower() in TEXT
        or parts[-1] in ("Dockerfile", "Makefile", "README", "LICENSE", "Gemfile")
    ):
        raise Block("Формат файла вне списка текстовых форматов")
    return parts


def folder(path):
    if not isinstance(path, str) or not path or path.startswith(("\\\\", "//")):
        raise Block("Укажите локальную папку")
    p = Path(path)
    if not p.is_absolute() or p.parent == p or ".." in p.parts:
        raise Block("Укажите абсолютный путь к папке проекта")
    try:
        for directory in [*reversed(p.parents), p]:
            info = directory.lstat()
            if link(info) or not stat.S_ISDIR(info.st_mode):
                raise Block("Ссылки, junction и перенаправления каталогов запрещены")
        return p.resolve(strict=True)
    except OSError as e:
        raise Block("Папка не найдена или недоступна") from e


def identity(root):
    st = root.stat()
    return [st.st_dev, st.st_ino]


def place(source, target, fd):
    """Publish without replacing another writer's file."""
    if fd is None:  # Windows rename fails on an occupied destination.
        os.rename(source, target)
    else:
        os.link(source, target, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
        os.unlink(source, dir_fd=fd)


def reconcile_backup(path, op):
    if not op.get("nonce"):
        return
    with pinned(path.parent) as fd:
        backup = path.with_name("aw-tmp-" + op["nonce"] + "-original")
        previous = load(backup, fd)
        if previous is None:
            return
        current = load(path, fd)
        original = backup if fd is None else backup.name
        if current is None:
            if stamp(previous) != op["before"]:
                raise Block(
                    "Сохранённая копия изменилась. Сначала сверьте обе версии файла."
                )
            place(original, path if fd is None else path.name, fd)
        elif stamp(current) == op["after"] and stamp(previous) == op["before"]:
            os.unlink(original, dir_fd=fd)
        else:
            raise Block("Сохранены две версии. Нужна ручная сверка с " + backup.name)


def commit(path, before, text, nonce=None):
    """Claim the actual previous file, verify it, then use no-clobber publication."""
    if len(text.encode()) > MAX_FILE or "\0" in text or PRIVATE.search(text):
        raise Block("Содержимое не прошло проверку размера или защиты данных")
    with pinned(path.parent) as fd:
        if stamp(load(path, fd)) != before:
            raise Block("Файл изменился извне. Перечитайте версию перед правкой.")
        scratch = path.with_name("aw-tmp-" + (nonce or uuid.uuid4().hex))
        backup = scratch.with_name(scratch.name + "-original")
        old = backup if fd is None else backup.name
        tmp = scratch if fd is None else scratch.name
        dest = path if fd is None else path.name
        handle = os.open(
            tmp,
            os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0),
            0o600,
            dir_fd=fd,
        )
        try:
            with io.FileIO(handle, "wb") as stream:
                if fd is not None and before != ABSENT:
                    os.fchmod(
                        handle,
                        os.stat(dest, dir_fd=fd, follow_symlinks=False).st_mode & 0o777,
                    )
                stream.write(text.encode())
                os.fsync(handle)
            if stamp(load(path, fd)) != before:
                raise Block("Конфликт версий перед сохранением")
            if before != ABSENT:
                if load(backup, fd) is not None:
                    raise Block("Ожидается сверка предыдущей записи")
                os.rename(dest, old, src_dir_fd=fd, dst_dir_fd=fd)
            try:
                if before != ABSENT and stamp(load(backup, fd)) != before:
                    raise Block("Изменения другого процесса сохранены. Сверьте файл.")
                place(tmp, dest, fd)
            except BaseException:
                if before != ABSENT:
                    try:
                        place(old, dest, fd)
                    except FileExistsError as e:
                        raise Block(
                            "Сохранены две версии. Требуется сверка с " + backup.name
                        ) from e
                raise
            if before != ABSENT:
                if stamp(load(backup, fd)) != before:
                    raise Block(
                        "Обнаружена поздняя правка. Исходная версия в " + backup.name
                    )
                os.unlink(old, dir_fd=fd)
            if fd is not None:
                os.fsync(fd)
        finally:
            try:
                os.unlink(tmp, dir_fd=fd)
            except FileNotFoundError:
                pass
        if stamp(load(path, fd)) != digest(text):
            raise Block("Не удалось подтвердить записанную версию")


def inventory(root, prefix="", limit=500, *, exclude=None):
    start = root
    if prefix:
        for name in prefix.split("/"):
            component(name)
            start = start / name
        start = folder(str(start))
    if exclude and start.is_relative_to(exclude):
        raise Block("Для основного проекта используйте путь без имени дополнительной папки.")
    result = []
    for base, dirs, files in os.walk(start, followlinks=False):
        for d in list(dirs):
            try:
                component(d)
                if link((Path(base) / d).lstat()) or (exclude and (Path(base) / d).resolve() == exclude):
                    dirs.remove(d)
            except (Block, OSError):
                dirs.remove(d)
        dirs.sort()
        for f in sorted(files):
            full = Path(base) / f
            label = full.relative_to(root).as_posix()
            try:
                relative(label)
                st = full.lstat()
                if (
                    not link(st)
                    and stat.S_ISREG(st.st_mode)
                    and st.st_size <= MAX_FILE
                    and st.st_nlink == 1
                ):
                    result.append(label)
            except (Block, OSError):
                continue
            if len(result) >= limit:
                return result
    return result


RESERVED = {"openspec", "agents.md", "gigacode.md", "decision_policy.md", "skill.md"}


def split_directory(label, rows):
    if not isinstance(label, str):
        raise Block("Требуется относительный путь")
    alias, _, tail = label.partition("/")
    if rows and re.fullmatch(r"@dir\d+", alias, re.I):
        for row in rows:
            if row["alias"] == alias:
                return row, tail
        raise Block("Эта папка не подключена к задаче.")
    return None, label


def directory_root(row):
    from . import volumes

    if not volumes.local_tree(Path(row["path"])):
        raise Block("Выберите локальную папку без подключённых сетевых дисков.")
    base = folder(row["path"])
    if str(base) != row["path"] or identity(base) != row["identity"]:
        raise Block("Дополнительная папка была заменена.")
    return base


def listing(t, prefix, limit):
    row, tail = split_directory(prefix, t.get("directories"))
    root = Path(t["root"])
    if not row:
        return inventory(root, tail, limit)
    base = directory_root(row)
    return [row["alias"] + "/" + s for s in inventory(base, tail, limit, exclude=root)]


def extra_target(root, row, tail, write=False):
    base = directory_root(row)
    parts = relative(tail)
    if write and (row["mode"] != "write" or any(p.casefold() in RESERVED for p in parts)):
        raise Block("Запись в эту папку или в файл правил запрещена.")
    parent = folder(str(base.joinpath(*parts[:-1])))
    if not parent.is_relative_to(base) or parent.is_relative_to(root):
        raise Block("Для основного проекта используйте обычный относительный путь.")
    # Resolve surviving filesystem aliases (including short Windows names).
    path = parent / parts[-1]
    if path.resolve(strict=False) != base.joinpath(*parts):
        raise Block("Переадресация на другой путь запрещена.")
    return path


def target(t, label, write=False):
    row, tail = split_directory(label, t.get("directories"))
    if row:
        if write and (label not in t["write"] or t["mode"] == "analysis"):
            raise Block("Запись за пределами выбранных файлов запрещена")
        path = extra_target(Path(t["root"]), row, tail, write)
        if t["note"] and path == Path(t["note"]):
            raise Block("Для выбранной заметки используйте @note")
        return path
    if label == "@note" and t["note"]:
        path = Path(t["note"])
        for entry in t.get("directories", []):
            base = Path(entry["path"])
            if path.is_relative_to(base) and not path.is_relative_to(t["root"]):
                extra_target(Path(t["root"]), entry, path.relative_to(base).as_posix(), write)
        if (
            write
            and path.is_relative_to(t["root"])
            and path.relative_to(t["root"]).parts[0].casefold() == "openspec"
        ):
            raise Block("Документы OpenSpec защищены от записи исполнителя")
        base = folder(str(path.parent))
        key = "note_id"
    else:
        base = folder(t["root"])
        key = "root_id"
        path = base.joinpath(*relative(label))
        if path != Path(os.path.abspath(path)):
            raise Block("Путь не соответствует рабочей области")
        if t["note"] and path == Path(t["note"]):
            raise Block("Для выбранной заметки используйте @note")
    if identity(base) != t[key]:
        raise Block("Рабочая папка была заменена")
    if write and (label not in t["write"] or t["mode"] == "analysis"):
        raise Block("Запись за пределами выбранных файлов запрещена")
    if (
        write
        and label != "@note"
        and label.split("/")[0].lower()
        in ("openspec", "agents.md", "gigacode.md", "decision_policy.md")
    ):
        raise Block("Правила и требования защищены от записи исполнителя")
    return path
