"""A disposable, offline profile. No sign-in, model, checkout or real task."""

import json
import os
import subprocess
import threading
import time
from contextlib import contextmanager
from unittest.mock import patch

from workbench import preferences, questions, resources, server
from workbench.engine import Engine
from workbench.server import Server

GOAL = "Подготовить отчёт о продажах"
DRAFT = "Сравни с прошлой неделей"
QUESTION = "Какой период включить в отчёт?"
RESULT = """# Продажи за неделю

Оформлено **128 заказов**. Больше всего заказов поступило в пятницу.

| Канал | Заказы | Доля |
| --- | ---: | ---: |
| Сайт | 80 | 62,5 % |
| Приложение | 48 | 37,5 % |

## Расчёт

```python
orders = 80 + 48
print(orders)
```

[Методика](https://example.org/report) · Учебные данные
"""


def seed(app, root, *, count=1, history=3):
    from copy import deepcopy
    from uuid import uuid4

    selected = None
    store = app.store
    for i, label in enumerate(
        (
            "Аналитика",
            "База знаний",
            "Витрина",
            "Документы",
            "Поддержка",
            "Каталог",
            "Клиенты",
            "Мобильный проект",
            "Интеграции",
            "Заметки",
        )
    ):
        if i >= count:
            break
        folder = root / label
        folder.mkdir()
        preferences.navigate(
            store, {"revision": i, "action": "add", "root": str(folder)}
        )
        key = app.submit(
            {"root": str(folder), "goal": GOAL, "mode": "analysis", "route": "manual"}
        )
        template = store.get(key)
        template.update(result=RESULT, state="done")
        if i == 0:
            selected = key
        for index in range(count - 1, -1, -1):
            if index % 10 != i:
                continue
            task = deepcopy(template)
            if index >= 10:
                task["id"] = uuid4().hex
            if index:
                task["goal"] = (
                    "Проверить структуру выгрузки",
                    "Обновить памятку",
                    "Сравнить объёмы по дням",
                    "Проверить итоги",
                )[index % 4] + f" · {index}"
            store.save(task)
    chosen = store.get(selected)
    with store.mutex, store.db:
        # Seed history efficiently. The timed stream uses the normal save path.
        store.db.executemany(
            "INSERT INTO history(id,at,kind,message,rev,node) VALUES(?,?,?,?,?,?)",
            [
                (
                    selected,
                    time.time(),
                    "read",
                    f"Сводка за период {k}",
                    chosen["revision"],
                    "",
                )
                for k in range(1, history - 1)
            ],
        )
    store.save(chosen, "result", "Проверены итоги")
    preferences.navigate(
        store, {"action": "open", "revision": min(count, 10), "id": selected}
    )
    preferences.draft(
        store,
        {
            "body": DRAFT,
            "revision": 0,
            "request": "example-draft",
            "address": "task:" + selected + "::chat",
        },
    )
    (app.home / ".shortcuts-hidden").touch()
    return selected


def produce(send, pieces=600):
    start = time.monotonic()
    for index in range(pieces):
        send((index + 1, f"Строка {index + 1} · Прочитана часть отчёта"))
        time.sleep(max(0, start + (index + 1) * 0.1 - time.monotonic()))
    send(None)


def consume(app, key, receive):
    t = app.store.get(key)
    t["state"] = "running"
    while (item := receive()) is not None:
        t["steps"], text = item
        app.store.save(t, "read", text)
    questions.pending(
        t,
        questions.normalized(
            [
                {"question": QUESTION, "options": ["Неделя", "Месяц"]},
            ]
        ),
    )
    app.store.save(t, "question", QUESTION)


@contextmanager
def laboratory(directory, *, count=1, history=3, reopen=False):
    home = directory / "profile"
    home.mkdir(mode=0o700, exist_ok=reopen)
    with patch.object(resources, "DIRECTORY", directory / "claims"):
        app = Engine(home)
        try:
            if reopen:
                key = preferences.groups(app.store)["last"]
            else:
                key = seed(app, directory, count=count, history=history)
            with Server(app) as service:
                marker = home / "service.json"
                with marker.open("x", encoding="utf-8") as file:
                    os.chmod(marker, 0o600)
                    json.dump(
                        {"port": service.server_port, "token": service.token}, file
                    )
                worker = threading.Thread(
                    target=service.serve_forever, kwargs={"poll_interval": 0.05}
                )
                worker.start()
                original = server.api

                def isolated(instance, method, data):
                    if instance is service and method == "native-trial":
                        return {"isolated": True}
                    return original(instance, method, data)

                try:
                    with patch.object(server, "api", isolated):
                        yield home, key, service
                finally:
                    service.shutdown()
                    worker.join(timeout=3)
                    marker.unlink()
        finally:
            app.close()


def hidden():
    if os.name != "nt":
        return {}
    info = subprocess.STARTUPINFO()
    info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    info.wShowWindow = subprocess.SW_HIDE
    return {"startupinfo": info, "creationflags": subprocess.CREATE_NO_WINDOW}


def check(program, runtime, stage):
    root = stage / "trial"
    root.mkdir()
    with laboratory(root) as (home, key, service):
        subprocess.run(
            [str(program), "--smoke", "--home", str(home)],
            cwd=runtime.parent,
            check=True,
            timeout=25,
            stdin=subprocess.DEVNULL,
            **hidden(),
        )
        if service.app.store.get(key)["state"] != "done":
            raise ValueError("A smoke run must not change the job.")
