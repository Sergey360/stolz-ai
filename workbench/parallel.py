"""Disposable two-feature acceptance exercise, with an explicit live option."""

import json
import secrets
import sys
import tempfile
import time
from pathlib import Path

from .engine import Engine
from .features import check_config, git, project_info
from .profile import policy, pinned_command
from .runner import Block, executable

# A separate CLI peer. Both processes must enter before either can finish.
_PEER = r"""
import json,sys,time,uuid
from pathlib import Path
request=json.loads(sys.stdin.buffer.read().decode().rsplit("\n",1)[-1])
sid=sys.argv[sys.argv.index("--resume")+1] if "--resume" in sys.argv else str(uuid.uuid4())
if request["changed"]:
    here=Path.cwd()
    (here/"ready").touch()
    for _ in range(600):
        if len(list(here.parent.glob("*/ready")))==2: break
        time.sleep(.05)
    else: raise SystemExit(2)
    result={"op":"finish","text":"verified"}
else: result={"op":"write","path":"price.py","text":request["requirements"][0]+"\n"}
print(json.dumps([{"type":"result","session_id":sid,"result":json.dumps(result),"is_error":False}]))
"""


def example_repo(source):
    source.mkdir()
    git(source, "init", "--initial-branch=dev", "--template=")
    check_config(source, source / ".git")
    (source / "price.py").write_text("price = 0\n", encoding="utf-8")
    git(source, "add", "--", "price.py")
    git(
        source,
        "-c",
        "user.name=Stolz AI",
        "-c",
        "user.email=check@example.invalid",
        "-c",
        "commit.gpgSign=false",
        "commit",
        "-m",
        "fixture",
    )
    (source / "local.txt").write_text("keep", encoding="utf-8")


def failure(tasks, login=False, expired=False, fault=False):
    def category(t):
        reason = t["reason"].lower()
        if login:
            return "sign-in"
        if expired or "время" in reason or "тайм" in reason:
            return "timeout"
        if fault:
            return "dispatcher"
        if t["state"] != "blocked":
            return t["state"]
        if "id" in reason or "диалог" in reason:
            return "session"
        if "ответ" in reason or "json" in reason:
            return "protocol"
        if "вход" in reason:
            return "check-cli"
        return "blocked"

    return Block(
        "Проверка двух фич остановлена. "
        + json.dumps(
            [
                dict(
                    branch=t["feature"]["branch"],
                    step=t["steps"],
                    restarts=t["restarts"],
                    reason=category(t),
                )
                for t in tasks
            ],
            separators=(",", ":"),
        )
    )


def exercise(home, live=False, agent=None):
    def authorize():
        if live:
            current, actual = policy(home)
            if actual != version or current != rules:
                raise Block("Во время испытания изменился исходный профиль")
            if current.get("strict"):
                pinned_command(current.get("isolatedAgent"))

    if live:
        home.mkdir(mode=0o700, parents=True, exist_ok=True)
        rules, version = policy(home)
        if (
            rules.get("disabled")
            or rules.get("allowedRoots") is not None
            or any(
                rules.get(k)
                for k in ("requiredSkills", "requireSpec", "requiredCheck", "projects")
            )
            or rules.get("maxWorkers", 2) < 2
        ):
            raise Block(
                "Для демонстрации нужны два разрешённых исполнителя и две временные папки. Проверьте профиль."
            )
        command = (
            pinned_command(rules.get("isolatedAgent"))
            if rules.get("strict")
            else agent or [executable("gigacode")]
        )
    else:
        command = [sys.executable, "-IB", "-c", _PEER]
    with tempfile.TemporaryDirectory(prefix="aw-parallel-") as tmp:
        base = Path(tmp).resolve()
        source = base / "Тест фич"
        example_repo(source)
        app = Engine(base / "state", command, authorize=authorize)
        before = time.monotonic()
        try:
            if live and rules:
                (app.home / "policy.json").write_text(
                    json.dumps(rules), encoding="utf-8"
                )
            app.configure(2)
            sha = project_info(app.home, source)["sha"]
            keys = []
            expected = []
            for n, name in enumerate(("alpha", "beta")):
                line = "price = " + str(1000 + n * 4000 + secrets.randbelow(4000))
                expected.append(line)
                keys.append(
                    app._submit(
                        dict(
                            root=str(source),
                            route="cli",
                            mode="code",
                            feature=dict(name=name, sha=sha),
                            write=["price.py"],
                            required=[line],
                            goal="В price.py запиши одну строку "
                            + line
                            + ". Действуй только ответом Stolz AI write. После записи верни finish.",
                        ),
                        exercise="parallel",
                    )
                )
            app.start()
            peak = 0
            while True:
                authorize()
                with app.store.mutex:
                    tasks = [app.store.get(k) for k in keys]
                    peak = max(peak, len(app.active))
                    if (
                        app.fault
                        or app.login
                        or any(t["state"] in ("blocked", "cancelled") for t in tasks)
                    ):
                        raise failure(tasks, login=app.login, fault=bool(app.fault))
                    if all(t["state"] == "review" for t in tasks) and not app.active:
                        break
                if time.monotonic() - before > (660 if live else 90):
                    raise failure(tasks, expired=True)
                time.sleep(0.05)
            if (
                peak != 2
                or len({t["session"] for t in tasks}) != 2
                or not all(t["session"] for t in tasks)
                or len({t["root"] for t in tasks}) != 2
                or any(
                    not t["proofs"]
                    or (Path(t["root"]) / "price.py").read_text("utf-8").strip() != line
                    for t, line in zip(tasks, expected)
                )
                or (source / "price.py").read_text("utf-8") != "price = 0\n"
                or (source / "local.txt").read_text("utf-8") != "keep"
                or git(source, "diff", "--cached", "--name-only")
            ):
                raise Block("Не подтверждена независимость рабочих деревьев и сеансов")
            return dict(
                live=live,
                workers=peak,
                branches=[t["feature"]["branch"] for t in tasks],
                separateSessions=True,
                originalIntact=True,
                checkedFiles=2,
                states=[t["state"] for t in tasks],
                steps=[t["steps"] for t in tasks],
                restarts=[t["restarts"] for t in tasks],
                seconds=round(time.monotonic() - before, 1),
            )
        finally:
            app.close()
