"""Human handoff of the exact reviewed index. No credentials or publishing operations."""

from pathlib import Path
from .features import check_config, git, repo_lock, revision, text
from .operations import check_snapshot, fetch, snapshot
from .paths import stamp
from .profile import spec_gate, validate
from .runner import Block
from .scope import required


def progress_file(root, task):
    """Admit only checkboxes written and observed for this exact accepted candidate."""
    from . import progress, scope

    marks = [
        record
        for record in task.get("syncHistory", [])
        if record["outcome"] == "marked"
        and record["snapshot"] == task["proofs"][-1]["snapshot"]
    ]
    if not marks:
        return None, None
    path = scope.task_label(task)
    book = scope.index(task)
    scope.check_version(task, book)
    verified = progress.confirmed(task, book, progress.evidence(task, book))
    keys = {mark["task"] for mark in marks}
    if not keys <= verified:
        raise Block("Для отметок в индексе нужны проверенные условия этой задачи")
    current = fetch(task, path)
    if current is None or stamp(current) != marks[-1]["after"]:
        raise Block("После последней подтверждённой отметки tasks.md изменён")
    # Account for the native end-of-line checkout of an otherwise identical Git blob.
    base = (
        git(root, "show", task["feature"]["sha"] + ":" + path)
        .decode("utf-8")
        .replace("\r\n", "\n")
    )
    expected = list(base)
    hits = list(scope.matches(scope.WORK, base))
    if len(hits) != len(book["tasks"]):
        raise Block("Состав tasks.md отличается от базы")
    for key, hit in zip(book["tasks"], hits):
        if key in keys:
            if hit[1] != " ":
                raise Block("У отметки нет открытого пункта в базе")
            expected[hit.start(1)] = "x"
    if current.replace("\r\n", "\n") != "".join(expected):
        raise Block("В tasks.md есть изменения вне подтверждённых отметок")
    return path, marks[-1]["after"]


def review_index(home, task):
    f = task.get("feature")
    if (
        not f
        or task.get("released")
        or task["state"] != "done"
        or task.get("syncIntent")
        or (task.get("change") and not task.get("scopeChoice"))
        or not task["proofs"]
        or task["proofs"][-1]["snapshot"] != snapshot(task)
    ):
        raise Block("Сначала завершите приёмку актуальной версии фичи")
    root, source = Path(task["root"]), Path(f["source"])
    scope = set(task["modified"]) - {"@note"}
    if not scope or not scope.issubset(task["write"]):
        raise Block("Нет проверенных правок в разрешённой области")

    def check():
        validate(home, task, "check-index")
        check_snapshot(task)

    check()
    with repo_lock(f):
        check_config(source, source / ".git")
        if revision(source, f["base"]) != f["sha"]:
            raise Block("База обновилась. Для интеграции нужна проверка с новым SHA.")
        required(task)
        if task["change"]:
            spec_gate(task, check, require_complete=True)
        receipt_path, receipt_stamp = progress_file(root, task)
        if receipt_path:
            scope.add(receipt_path)
        tree = text(root, "write-tree")
        # Compare immutable objects. Reading a mutable index between two equal
        # write-tree results would allow an A -> B -> A race.
        rows = git(
            root,
            "diff-tree",
            "-r",
            "--no-commit-id",
            "--no-renames",
            "--raw",
            "--no-abbrev",
            "-z",
            f["sha"],
            tree,
            "--",
        ).split(b"\0")[:-1]
        if len(rows) % 2:
            raise Block("Индекс не читается")
        seen = set()
        for header, name in zip(rows[::2], rows[1::2]):
            path = name.decode("utf8")
            old, mode, _, obj, action = header[1:].split()
            if (
                path not in scope
                or action not in (b"A", b"M")
                or mode not in (b"100644", b"100755")
                or (action == b"M" and mode != old)
                or (action == b"A" and mode != b"100644")
            ):
                raise Block("Посторонняя правка или смена режима в индексе")
            value = fetch(task, path)
            expected = receipt_stamp if path == receipt_path else task["modified"][path]
            if value is None or stamp(value) != expected:
                raise Block("Файл изменился после приёмки. Повторите проверку.")
            content = value.encode("utf-8")
            blob = git(root, "cat-file", "blob", obj.decode("ascii"))
            if blob not in (content, content.replace(b"\r\n", b"\n")):
                raise Block("Содержимое индекса отличается от принятой правки")
            seen.add(path)
        if (
            scope != seen
            or git(root, "ls-files", "--others", "--exclude-standard", "-z")
            or git(root, "diff-files", "--name-only", "-z")
            or any(
                row and not row.startswith(b"H ")
                for row in git(root, "ls-files", "-v", "-z").split(b"\0")
            )
        ):
            raise Block("Индекс неполон или в дереве есть несогласованные изменения")
        check()
        if receipt_path and stamp(fetch(task, receipt_path)) != receipt_stamp:
            raise Block("Отметки OpenSpec в дереве изменились")
        if text(root, "write-tree") != tree or revision(source, f["base"]) != f["sha"]:
            raise Block("Изменились индекс или база. Повторите проверку.")
        return dict(
            project=f["project"],
            owner=f["owner"],
            stage=f["stage"],
            branch=f["branch"],
            base=f["base"],
            baseSHA=f["sha"],
            tree=tree,
            paths=sorted(scope),
            change=task["change"],
            revision=task["revision"],
            snapshot=snapshot(task),
            published=False,
        )


def checked_pair(repo, source, target, tested, reviewed, author, reviewer):
    """Call under the repository lock for a trusted, isolated integration exercise."""
    pair = (revision(repo, source), revision(repo, target))
    if (
        pair != tested
        or pair != reviewed
        or not author.strip()
        or not reviewer.strip()
        or author.strip().casefold() == reviewer.strip().casefold()
    ):
        raise Block("Требуются проверка и независимая рецензия точной пары SHA")
    result = git(repo, "merge-tree", "--write-tree", pair[1], pair[0], optional=True)
    if result is None:
        raise Block("Конфликт фич. Обе версии сохранены.")
    if pair != (revision(repo, source), revision(repo, target)):
        raise Block("Во время интеграции изменился SHA")
    return result.decode("ascii").strip()


def release_set(repo, pair, approved):
    if pair != (revision(repo, "dev"), revision(repo, "main")):
        raise Block("Версия выпуска устарела")
    incoming = set(text(repo, "rev-list", pair[0], "^" + pair[1]).splitlines())
    if not incoming or incoming != set(approved):
        raise Block("Состав dev → main не совпадает с разрешённым выпуском")
    return sorted(incoming)
