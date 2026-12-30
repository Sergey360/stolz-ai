"""Limited line protocol for the window. Only the local service owns task state."""

import argparse
import copy
import json
import os
import re
import secrets
import subprocess
import sys
import time
import webbrowser
from functools import lru_cache
from importlib.resources import files
from pathlib import Path

from workbench.__main__ import location
from workbench.desktop_link import Local, Offline, Refused, principal
from workbench.giga import wire
from workbench.paths import Block, digest

WORDS = """new projects projectList inbox attention caughtUp more send continue answerHint
analysis queued running done cancelled planning review paused blocked manual ready
waiting unavailable actions answer result question copy copied draft draftConflict
draftFailed draftCopy draftStored savedDraft reconnect clearDraft nextTask
previousTask sendQuestion close back settings workspace draftLocal language scale
compose error_stale error_input error_policy error_operation error_unknown pending
by viewTask oldResult readOlder moreHistory session open choose desktopOther
desktopOffline desktopReconnect desktopReopen desktopConflict desktopUnknown
desktopDiscard desktopUnsaved desktopDirect desktopEmpty desktopExplain
desktopNewHint desktopAccepted desktopLeave desktopLocal desktopReadOnly desktopAuto
desktopAttention desktopBreak desktopEarlier desktopLoading desktopSending
trayNewWindow empty windowFind windowNumber openWindow newWindow openHere windowSelect
windowProject windowTargetGone windowCompare windowMyDraft windowOtherDraft
windowAnswerChanged windowProtect error_windowTarget windowFailed windowKeep windowOffer
trayOpen trayInbox trayQuestions trayAction trayResult trayQuestion trayBatch
trayQuit trayShortcut trayConflict trayEnable trayNotify trayOffline
trayNoIcon trayGap trayBackground trayClose trayOptions trayConfirmExit trayOs
trayNoAccess trayConfirm desktopPipelines dirBrowser routeMembers error_browser
removeTask removeStage removeTaskTitle removeStageTitle removeTaskHelp
removeFiles removeStageHelp removeKeep removeErase removeStageHistory
removeEraseHelp removeObligations removeLast removeBusy removePending
removeReceipt removeReview removeUnknown removeTree removeOther removeReadOnly
removeConsumers removeDependents removeAborted removeDone removeStageDone
removeWarning removeLost removeDraft removeDetached removeAction removePlan
removePrevious removeAlert removeChoice removeTaskName removeStageName
removeBack removeEmpty removeSpec
desktopStop stopScope stopPreview stopBusy stopIdle stopWarn
stopFormat stopKeep stopAnyway stopRunning stopWaiting stopScenarios
stopInitiatives stopTransfers stopMessages stopOperations stopDraft stopStale
stopRefresh stopOffline stopPending stopDelayed stopLost stopCheck
desktopCheckRecipient desktopRecipientChanged desktopSave desktopView desktopList desktopCurrent desktopAbandon clearDraftHelp yes no cli acp auto"""


@lru_cache(maxsize=2)
def strings(language):
    """Reuse the static, single-line entries from the common catalog, without running JS."""
    static = files("workbench").joinpath("static")
    local = static.joinpath("locale.js").read_text(encoding="utf-8")
    keys = set(WORDS.split())
    ru = {
        name: json.loads(value)
        for name, value in re.findall(
            r'^  (\w+): ("(?:\\.|[^"\\])*"),?$', local, re.MULTILINE
        )
        if name in keys
    }
    if language == "en":
        english = json.loads(
            static.joinpath("locale-en.json").read_text(encoding="utf-8")
        )
        return {key: english.get(key, value) for key, value in ru.items()}
    return ru


def subset(obj, *fields):
    return {key: obj[key] for key in fields if key in obj}


def card(obj):
    return subset(
        obj,
        "id",
        "projectName",
        "branch",
        "focus",
        "seen",
        "projectKey",
        "goal",
        "state",
        "attention",
        "questionId",
        "delegated",
        "updated",
        "unread",
    )


def destination(record):
    form = record.get("question") or {}
    return "task:{}:{}:{}".format(
        record["id"], record.get("focus") or "", form.get("id", "chat")
    )


def current(record):
    if not record:
        return None
    item = subset(
        record,
        "id",
        "revision",
        "generation",
        "rootGoal",
        "projectKey",
        "mode",
        "route",
        "connectionId",
        "goal",
        "state",
        "result",
        "reason",
        "focus",
        "change",
        "uncertain",
        "released",
        "exerciseKind",
    )
    item["connectionId"] = (record.get("connection") or {}).get(
        "id", "manual" if record.get("route") == "manual" else "gigacode"
    )
    item["address"] = destination(record)
    item["recipientStamp"] = (record.get("routing") or {}).get("recipientStamp", "")
    item["authorModel"] = ((record.get("models") or {}).get("primary") or {}).get("id", "")
    plan = record.get("plan") or {}
    item["stages"] = [
        subset(row, "id", "title", "state") for row in plan.get("items", [])
    ]
    item["previous"] = [subset(row, "id", "title") for row in plan.get("retired", [])]
    item["queued"] = [q.get("text", "") for q in record.get("queue", [])]
    item["decisions"] = record.get("decisions", [])[-4:]
    if record.get("question"):
        item["question"] = subset(
            record["question"], "id", "items", "auto", "background"
        )
    return item


class StopControl:
    """A fresh authenticated pipe per dialog. No queue access, no implicit start."""

    def __init__(self, client):
        self.client = client
        self.offer = None
        self.receipt = None

    def act(self, data):
        from workbench.service_owner import completed

        op = data["op"]
        if op == "preview-stop" and self.offer is None and not self.receipt:
            profile = data["profile"]
            value = self.client.call("desktop-power", profile=profile)
            self.offer = profile, value["ticket"], value["busy"]
            return subset(value, "busy", "counts")
        if op == "confirm-stop" and self.offer:
            profile, ticket, busy = self.offer
            self.offer = None
            if data != dict(op=op, interrupt=busy) or data["interrupt"] is not busy:
                raise Refused("stale")
            self.receipt = digest(ticket)
            try:
                self.client.call("desktop-power", profile=profile, ticket=ticket,
                                 confirmed=True, interrupt=busy)
            except Refused:
                self.receipt = None
                raise
            except Exception:
                # The service might have accepted the decision before the socket
                # was lost. Keep the receipt and observe it without resending.
                pass
        elif op != "check-stop" or not self.receipt:
            raise Refused("input")
        until = time.monotonic() + 1.5
        while True:
            if completed(self.client.home, self.receipt):
                return {"stopped": True}
            if time.monotonic() >= until:
                return {"stopped": False}
            time.sleep(0.10)


class Indicator:
    """No interface for sending prompts, reading messages or executing a task."""

    def __init__(self, client):
        self.call = client.call
        self.cursor = None
        self.profile = None
        self.options = {}
        self.language = None

    def act(self, data):
        op = data["op"]
        if op == "set":
            self.call(
                "desktop-options",
                profile=self.profile,
                **subset(data, "revision", "key", "value"),
            )
        elif op != "pulse":
            raise Refused("input")
        request = {
            "cursor": self.cursor,
            "force": op == "set",
            "revision": self.options.get("revision"),
            "allow": op == "pulse" and data.get("allow") is True,
        }
        if self.profile or data.get("expectedProfile"):
            request["profile"] = self.profile or data["expectedProfile"]
        result = self.call("desktop-feed", **request)
        if result.get("idle"):
            return {"idle": True}
        if self.profile and self.profile != result["profile"]:
            raise Offline()
        self.profile = result["profile"]
        self.cursor = result["cursor"]
        self.options = result["options"]
        if self.language != result["language"]:
            self.language = result["language"]
            result["words"] = {
                k: v for k, v in strings(self.language).items() if k.startswith("tray")
            }
        return subset(result, "profile", "words", "options", "counts", "gap", "notice")


class WindowPool:
    """One local client, a shared profile frame and independent editor sessions.

    The Rust coordinator serializes requests, tags them and polls all visible
    windows with the same cycle. Only the bounded profile list is shared.
    A lagging window receives a full frame, never another window's selection.
    """

    def __init__(self, client):
        self.client = client
        self.windows = {}
        self.last = {}
        self.frame = {}
        self.delta = {}
        self.prior = None
        self.cycle = None
        self.request_cycle = None

    def poll(self):
        if self.cycle is not None and self.request_cycle == self.cycle:
            return
        cursor = self.frame.get("cursor")
        batch = self.client.call("workspace", cursor=cursor)
        self.cycle = self.request_cycle
        if batch.get("reset"):
            self.frame = batch
            self.delta = {}
            self.prior = None
        elif batch["cursor"] != cursor:
            self.prior = cursor
            self.delta = batch
            rows = {r["id"]: r for r in self.frame["tasks"]}
            rows.update({r["id"]: r for r in batch.get("tasks", ())})
            for key in batch.get("removed", ()):
                rows.pop(key, None)
            ordered = sorted(
                rows.values(), key=lambda r: (r["updated"], r["id"]), reverse=True
            )
            self.frame.update(batch)
            self.frame.pop("removed", None)
            self.frame.update(
                tasks=ordered[:120], more=self.frame["more"] or len(rows) > 120
            )

    def call(self, endpoint, **data):
        if endpoint != "workspace":
            if endpoint in {
                "remove",
                "settings",
                "new",
                "message",
                "control",
                "navigate",
                "seen",
            }:
                self.cycle = None
            return self.client.call(endpoint, **data)
        self.poll()
        if self.frame.get("windowProtocol") != 1:
            if data.get("id"):
                return self.client.call("workspace", **data)
            return self.frame.copy()
        cursor = data.get("cursor")
        if cursor == self.frame["cursor"]:
            result = {"cursor": cursor}
        elif cursor and cursor == self.prior:
            result = self.delta.copy()
        else:
            result = self.frame.copy()
        key = data.get("id")
        if key and (
            result.get("reset")
            or data.get("open")
            or "settings" in result
            or key in result.get("removed", ())
            or any(t["id"] == key for t in result.get("tasks", ()))
        ):
            result.update(
                self.client.call(
                    "desktop-content",
                    id=key,
                    windowView=data.get("windowView"),
                    after=None if result.get("reset") else data.get("after"),
                )
            )
        return result

    def act(self, data):
        route = data["channel"]
        if (
            not isinstance(route, list)
            or len(route) != 3
            or not all(type(n) is int and 0 < n < 2**64 for n in route)
        ):
            raise Refused("input")
        key, generation, serial = route
        lane = (key, generation)
        if serial != self.last.get(lane, 0) + 1:
            raise Refused("stale")
        if data.get("op") == "close-window":
            self.windows.pop(lane, None)
            self.last.pop(lane, None)
            return {}
        if lane not in self.windows:
            if data.get("op") != "sync" or serial != 1:
                raise Refused("stale")
            self.windows[lane] = Session(self)
        self.last[lane] = serial
        cycle = data.get("cycle")
        self.request_cycle = cycle if type(cycle) is int and cycle > 0 else object()
        try:
            return self.windows[lane].act(data)
        finally:
            self.request_cycle = None


class Session:
    def __init__(self, client):
        self.call = client.call
        self.cursor = None
        self.profile = None
        self.nav = {}
        self.settings = {}
        self.id = ""
        self.task = None
        self.seq = None
        self.allowed = False
        self.cards = {}
        self.more = False
        self.attention = {}
        self.projects = {}
        self.new_task = None
        self.blocked_draft = None
        self.attention_cursor = None
        self.removal = None
        self.page_ids = set()
        self.managed = isinstance(client, WindowPool)
        self.window = None
        self.supported = False
        self.target = None

    def route(self, kind, **location):
        return dict(
            subset(self.window, "v", "instance", "profile"), kind=kind, **location
        )

    def task_view(self, row):
        fields = {"project": row["projectKey"], "id": row["id"]}
        if row.get("focus"):
            return self.route("stage", node=row["focus"], **fields)
        return self.route("task", **fields)

    def start_window(self, data):
        # Resolve explicit destinations before considering a startup hint.
        first = self.snapshot(True, "")
        if not self.supported:
            if "target" in data or not self.nav.get("last"):
                return first
            return self.snapshot(True, self.nav["last"])
        self.window = self.call("view-register")
        if self.window["profile"] != self.profile or self.window["v"] != 1:
            raise Offline()
        if "target" in data:
            return self.open_view(data["target"])
        if data.get("blank"):
            return self.open_view(self.route("picker"))
        if self.nav.get("last"):
            key = self.nav["last"]
            card = self.cards.get(key)
            if card:
                return self.open_view(self.task_view(card))
            try:
                return self.snapshot(True, key)
            except Refused:
                return self.unavailable()
        return dict(first, window=self.window)

    def unavailable(self):
        self.target = self.route("picker")
        self.page_ids.clear()
        return dict(self.snapshot(True, ""), unavailable=True)

    def open_view(self, target):
        if not self.window:
            raise Refused("input")
        try:
            checked = self.call("view-resolve", target=target)
            self.target = checked["target"]
            self.page_ids.clear()
            return self.snapshot(True, self.target.get("id", ""), verified=checked)
        except Refused as exc:
            if exc.code != "windowTarget":
                raise
            return self.unavailable()

    def remember_selection(self, frame):
        # A deliberate task switch may update the next launch hint. Opening
        # a second window, following a notification and polling never do.
        if (
            self.task
            and self.id
            and not frame.get("unavailable")
            and self.nav.get("last") != self.id
        ):
            try:
                self.nav = self.call(
                    "navigate", revision=self.nav["revision"], action="open", id=self.id
                )
            except (Offline, Refused):
                # Another client may have updated project preferences meanwhile.
                # This hint must never override that edit or redirect this view.
                pass
        return frame

    def project_list(self, offset):
        if not self.target or self.target["kind"] != "project":
            raise Refused("stale")
        page = self.call("view-resolve", target=self.target, offset=offset)
        self.page_ids.update(t["id"] for t in page["items"])
        return {"items": [card(c) for c in page["items"]], "more": page["more"]}

    def shown(self, data):
        if (
            not self.task
            or self.task.get("preview")
            or data.get("id") != self.id
            or not data.get("event")
            or data.get("event") != self.task.get("event")
            or data.get("address") != self.task["address"]
        ):
            raise Refused("stale")
        return self.call("seen", id=self.id, event=data["event"])

    def snapshot(self, forced=False, select=None, *, verified=None):
        """Forward deltas; leave the last acknowledged page alone on idle ticks."""
        prior_nodes = {row["id"] for row in (self.task or {}).get("stages", [])}
        switch = select is not None
        target = self.id if select is None else select
        payload = {"cursor": self.cursor, "open": forced or switch}
        if target:
            payload["id"] = target
            if self.seq is not None and not switch and not forced:
                payload["after"] = self.seq
        if self.target and target:
            payload["windowView"] = self.target
        data = self.call("workspace", **payload)
        if "windowProtocol" in data:
            self.supported = data["windowProtocol"] == 1
        if self.profile and data.get("profile", self.profile) != self.profile:
            raise Offline()
        reset = bool(data.get("reset"))
        if "settings" in data:
            self.profile = data["profile"]
            self.settings = subset(
                data["settings"],
                "language",
                "scale",
                "revision",
                "connectionId",
                "route",
            )
            self.nav = data["navigation"]
            self.allowed = "drafts" not in data["disabled"]
            self.projects = {
                k: v for k, v in self.nav["projects"].items() if not v.get("hidden")
            }
        self.attention = data.get("attention", self.attention)
        if reset:
            self.page_ids.clear()
            self.cards = {}
            self.more = data["more"]
        for row in data.get("tasks", []):
            self.cards[row["id"]] = card(row)
        for key in data.get("removed", []):
            self.cards.pop(key, None)
        if "current" in data or (switch and not target):
            self.new_task = None
            self.task = current(data.get("current"))
            if self.task and self.window:
                chosen = data.get("selected") or {}
                if not self.target:
                    self.target = self.task_view(self.task)
                if data.get("preview"):
                    item = data["preview"]
                    self.task = dict(
                        subset(self.task, "id", "projectKey", "rootGoal", "revision"),
                        address="",
                        preview=True,
                        focus=item["id"],
                        **subset(item, "goal", "state", "result"),
                    )
                elif data.get("coordinator"):
                    self.task["coordinator"] = True
                elif (
                    chosen.get("attention")
                    and not chosen.get("seen")
                    and not chosen.get("delegated")
                ):
                    self.task["event"] = chosen["attention"]
            self.id = self.task["id"] if self.task else ""
            if data.get("selected"):
                self.cards[self.id] = card(data["selected"])
        initial = self.cursor is None
        self.cursor = data["cursor"]
        if initial and not self.managed and not target and self.nav.get("last"):
            opened = self.snapshot(True, self.nav["last"])
            opened["reset"] = True
            return opened
        if (
            not forced
            and not switch
            and not reset
            and not any(
                key in data
                for key in ("tasks", "current", "settings", "removed", "attention")
            )
        ):
            return {"idle": True}
        events = data.get("events", {})
        replace_events = bool(reset or forced or switch)
        dropped = prior_nodes.difference(
            row["id"] for row in (self.task or {}).get("stages", [])
        )
        if (
            "after" in payload
            and not reset
            and self.id
            and (events.get("more") or dropped)
        ):
            # This cursor already acknowledges the batch. Keep the latest page,
            # including the final event even when the stream has now stopped.
            events = self.call("history", id=target)
            replace_events = True
        if replace_events:
            self.seq = None
        if events.get("items"):
            self.seq = events["items"][-1]["n"]
        rows = sorted(
            self.cards.values(), key=lambda c: (c["updated"], c["id"]), reverse=True
        )
        if len(rows) > 120:
            self.cards = {v["id"]: v for v in rows[:120]}
            self.more = True
        projects = [{"key": k, "name": p["name"]} for k, p in self.projects.items()]
        result = {
            "reset": replace_events,
            "profile": self.profile,
            "settings": self.settings,
            "counts": self.attention,
            "current": self.task,
            "canDraft": self.allowed,
            "more": self.more,
            "projects": projects,
            "events": events,
        }
        if self.window:
            result.update(window=self.window, target=self.target)
            if self.target and self.target["kind"] == "project" and not self.new_task:
                page = verified or self.call("view-resolve", target=self.target)
                self.page_ids.update(t["id"] for t in page["items"])
                result.update(
                    projectItems=[card(t) for t in page["items"]],
                    projectMore=page["more"],
                )
            if self.task and self.task.get("preview"):
                result["events"] = {}
        if replace_events or "settings" in data:
            result["words"] = strings(self.settings["language"])
        if replace_events or "tasks" in data or "removed" in data:
            result["tasks"] = rows[:120]
        return result

    def check_target(self, data):
        if (
            not self.task
            or self.task.get("preview")
            or self.task["address"] != data.get("address")
            or (self.task["revision"] != data.get("revision"))
        ):
            raise Refused("stale")
        if self.window and self.target:
            self.call("view-resolve", target=self.target)
        return self.task

    def read_draft(self, address):
        if not self.allowed:
            return {"address": address, "revision": 0, "body": "", "local": True}
        receipt = self.call("draft", address=address)
        if re.fullmatch(
            "pending-send-(?:edited-)?[0-9a-f]{32}", receipt.get("request") or ""
        ):
            receipt["unknown"] = True
            self.blocked_draft = (address, receipt["revision"])
        else:
            self.blocked_draft = None
        return subset(receipt, "address", "revision", "body", "unknown")

    def resolve(self, data):
        """Clear one explicitly reviewed receipt, never retry the message."""
        task = self.check_target(data)
        address = task["address"]
        if not self.allowed or self.blocked_draft != (address, data["draftRevision"]):
            raise Refused("stale")
        result = self.call(
            "draft",
            address=address,
            revision=data["draftRevision"],
            body="",
            request=secrets.token_hex(16),
        )
        self.blocked_draft = None
        return result

    def save(self, data, *, receipt=None):
        task = self.check_target(data)
        if not self.allowed:
            raise Refused("policy")
        if self.blocked_draft and self.blocked_draft[0] == task["address"]:
            raise Refused("stale")
        return self.call(
            "draft",
            address=task["address"],
            revision=data["draftRevision"],
            body=data["body"],
            request=receipt or secrets.token_hex(16),
        )

    def submit(self, data):
        task = self.check_target(data)
        if (
            task.get("released")
            or task.get("recipientStamp", "") != (data.get("recipientStamp") or "")
            or task.get("exerciseKind")
            or task.get("uncertain")
            or task["state"] in ("cancelled", "planning")
        ):
            raise Refused("stale")
        form = task.get("question")
        body = data["body"]
        if not isinstance(body, str) or not body.strip():
            raise Refused("input")
        if form:
            if form["auto"]:
                raise Refused("stale")
            answers = json.loads(body)
        token = secrets.token_hex(16)
        created = None
        pending = (
            self.save(data, receipt="pending-send-" + token) if self.allowed else None
        )
        try:
            if task["state"] == "new":
                if self.new_task is None:
                    raise Refused("stale")
                created = self.call("new", **self.new_task, goal=body, request=token)[
                    "id"
                ]
            elif form:
                self.call(
                    "control",
                    op="answer",
                    id=self.id,
                    expected=form["id"],
                    revision=task["revision"],
                    generation=task["generation"],
                    answerToken=token,
                    node=task.get("focus", ""),
                    text=answers,
                )
            else:
                self.call(
                    "message",
                    id=self.id,
                    node=task.get("focus", ""),
                    revision=task["revision"],
                    recipientStamp=task.get("recipientStamp", ""),
                    text=body,
                    token=token,
                )
        except (Offline, OSError):
            # A missing response is not a negative acknowledgement. Never resend.
            if (
                not form
                or not self.call(
                    "answer-status",
                    id=self.id,
                    node=task.get("focus", ""),
                    expected=form["id"],
                    token=token,
                )["accepted"]
            ):
                raise
        except Refused as exc:
            if pending:
                exc.draft = self.save(dict(data, draftRevision=pending["revision"]))
            raise
        # The operation has been accepted. A subsequent draft conflict cannot undo it.
        if pending:
            try:
                self.save(dict(data, draftRevision=pending["revision"], body=""))
            except Exception:  # noqa: BLE001 - any cleanup failure follows an accepted send.
                return {"accepted": True, "conflict": True, "created": created}
        return {"accepted": True, "created": created}

    def compose(self, key):
        project = self.projects.get(key)
        if (
            not project
            or self.settings["route"] not in ("cli", "acp")
            or self.settings["connectionId"] != "gigacode"
        ):
            raise Refused("web")
        detail = self.call("inspect", root=project["root"])
        if detail["key"] != key or detail["requireSpec"]:
            raise Refused("web")
        self.new_task = {
            "root": project["root"],
            "projectKey": key,
            "policyVersion": detail["policy"],
            "directoryRevision": detail.get("directoryRevision", 0),
            "settingsRevision": self.settings["revision"],
            "mode": "analysis",
            "connectionId": self.settings["connectionId"],
        }
        self.id = ""
        self.seq = None
        self.target = self.route("project", project=key) if self.window else None
        self.task = dict(
            projectKey=key,
            id="",
            revision=self.settings["revision"],
            address="new:" + key,
            state="new",
            mode="analysis",
            goal=project["name"],
            **subset(self.settings, "connectionId", "route"),
        )
        return self.snapshot(True)

    def local_records(self, data):
        key = data.get("id")
        node = data.get("node", "")
        if (
            not key
            or not isinstance(key, str)
            or not isinstance(node, str)
            or key != self.id
            and key not in self.cards
            and key not in self.page_ids
        ):
            raise Refused("stale")
        if data["op"] == "earlier-stage":
            if key != self.id or not any(
                r["id"] == node for r in (self.task or {}).get("previous", [])
            ):
                raise Refused("stale")
            return subset(
                self.call("stage", id=key, node=node), "goal", "result", "state"
            )
        if node and (
            key != self.id
            or not any(row["id"] == node for row in (self.task or {}).get("stages", []))
        ):
            raise Refused("stale")
        pending, self.removal = self.removal, None
        if data["op"] == "remove-preview":
            view = self.call("remove-preview", id=key, node=node)
            if view.get("token"):
                self.removal = (key, node, view["token"])
            return view
        if not pending or pending != (key, node, data.get("token")):
            raise Refused("stale")
        removed = self.call(
            "remove", id=key, node=node, token=pending[2], history=data.get("history")
        )
        self.page_ids.discard(key)
        self.attention_cursor = None
        return subset(removed, "id", "node", "removed", "cleanupWarning")

    def follow(self, data):
        key = data.get("id")
        event = data.get("event")
        if (
            data.get("profile") == self.profile
            and self.call("desktop-target", profile=self.profile, id=key, event=event)[
                "current"
            ]
        ):
            if (
                data.get("keep")
                and self.id == key
                and self.task
                and not (self.task.get("preview") or self.task.get("coordinator"))
            ):
                return {"focused": True}
            # Keep the original cursor and selection until the second read
            # confirms that the address still names the very same event.
            probe = copy.copy(self)
            probe.cards = self.cards.copy()
            probe.page_ids = self.page_ids.copy()
            probe.target = None
            view = probe.snapshot(True, key)
            if probe.cards.get(key, {}).get("attention") == event and probe.id == key:
                self.__dict__.update(probe.__dict__)
                return view
        # A stale toast always leads to the current inbox.
        return {"inbox": self.act({"op": "attention"})}

    def act(self, data):
        op = data["op"]
        if op in ("remove-preview", "remove", "earlier-stage"):
            return self.local_records(data)
        if op == "notification":
            return self.follow(data)
        if op == "sync":
            expected = data.get("expectedProfile")
            if expected:
                if self.profile and self.profile != expected:
                    raise Offline()
                self.profile = expected
            if self.managed and self.cursor is None:
                return self.start_window(data)
            try:
                return self.snapshot(data.get("force") is True)
            except Refused as exc:
                if exc.code != "windowTarget" or not self.window:
                    raise
                return self.unavailable()
        if op in ("studio", "projects-browser", "task-browser"):
            page = "projects" if op == "projects-browser" else "studio"
            if op == "task-browser" and (not self.id or data.get("id") != self.id):
                raise Refused("stale")
            grant = self.call("desktop-studio", **({"handoff": self.id} if op == "task-browser" else {}))
            port, ticket = grant.get("port"), grant.get("ticket")
            if (
                type(port) is not int or not 1 <= port <= 65535
                or not isinstance(ticket, str)
                or not re.fullmatch(r"[a-zA-Z0-9_-]{43}", ticket)
            ):
                raise Refused("browser")
            try:
                if webbrowser.open_new_tab(f"http://127.0.0.1:{port}/_stolz/{page}#{ticket}"):
                    return {"opened": True}
            except (webbrowser.Error, OSError, ValueError):
                pass
            raise Refused("browser")
        if op == "window-go":
            return self.remember_selection(self.open_view(data["target"]))
        if op == "project-items":
            return self.project_list(data["offset"])
        if op == "shown":
            return self.shown(data)
        if op == "select":
            key = data["id"]
            if not isinstance(key, str) or not key:
                raise Refused("input")
            if self.window:
                row = self.cards.get(key)
                if row:
                    return self.remember_selection(self.open_view(self.task_view(row)))
                if key not in self.page_ids and not data.get("created"):
                    raise Refused("stale")
                self.target = None
                return self.remember_selection(self.snapshot(True, key))
            self.nav = self.call(
                "navigate", revision=self.nav["revision"], action="open", id=key
            )
            return self.snapshot(True, key)
        if op == "compose":
            return self.compose(data["key"])
        if op in ("draft", "compare"):
            task = self.check_target(data)
            return self.read_draft(task["address"])
        if op == "resolve":
            return self.resolve(data)
        if op == "save":
            return self.save(data)
        if op == "send":
            return self.submit(data)
        if op == "settings":
            updated = self.call(
                "settings",
                values=subset(data, "language", "scale"),
                revision=data["revision"],
            )
            if self.new_task and self.new_task["settingsRevision"] == data["revision"]:
                self.new_task["settingsRevision"] = updated["revision"]
                self.task["revision"] = updated["revision"]
            return self.snapshot(True)
        if op == "events":
            self.check_target(data)
            if not self.id:
                raise Refused("input")
            return self.call("history", id=self.id, before=data["before"])
        if op == "attention":
            page = self.call(
                "attention", cursor=self.attention_cursor, offset=data.get("offset", 0)
            )
            if page.get("reset"):
                raise Refused("stale")
            self.attention_cursor = page["cursor"]
            self.page_ids.update(item["id"] for item in page["items"])
            return {"items": [card(c) for c in page["items"]], "more": page["more"]}
        if op == "tasks":
            page = self.call(
                "tasks",
                cursor=self.cursor,
                offset=data["offset"],
                search=data.get("search", ""),
            )
            if page.get("reset"):
                raise Refused("stale")
            self.page_ids.update(item["id"] for item in page["items"])
            return {"items": [card(c) for c in page["items"]], "more": page["more"]}
        raise Refused("input")


def connect(home, *, start):
    """Only initial launch and an explicit reconnect may start the controller."""
    from workbench.service_owner import prepare_directory, stamp

    home = Path(home)
    if not start:
        return Local(home)
    home = prepare_directory(home)
    marker = home / "service.json"
    previous = stamp(marker)
    if previous:
        client = Local(home)
        try:
            client.call("ping")
            return client
        except ConnectionRefusedError:
            if stamp(marker) != previous:
                return Local(home)
    executable = Path(sys.executable)
    program = Path(sys.argv[0]).resolve(strict=True)
    if program.suffix != ".pyz":
        raise Offline()
    extra = (
        {"creationflags": subprocess.CREATE_NO_WINDOW}
        if os.name == "nt"
        else {"start_new_session": True}
    )
    process = subprocess.Popen(
        [
            str(executable), "-I", "-B", "-X", "utf8", str(program),
            "--home", str(home), "--no-browser", "--window-owner",
            *(["--window-recovery", previous] if previous else []),
            "start",
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        cwd=program.parent,
        **extra,
    )
    # A launcher losing the profile lock can exit successfully before the winner
    # publishes its address. Never probe the old port repeatedly or replay work.
    until = time.monotonic() + 12
    while time.monotonic() < until:
        try:
            current = stamp(marker)
            if current and current != previous:
                client = Local(home)
                client.call("ping")
                return client
        except (FileNotFoundError, ConnectionRefusedError):
            pass
        if process.poll() not in (0, None):
            break
        time.sleep(0.075)
    raise Offline()


def execute(service, request):
    try:
        return {"ok": True, "value": service.act(request)}
    except Refused as exc:
        return {"ok": False, "error": exc.code, "draft": getattr(exc, "draft", None)}
    except (ValueError, KeyError, TypeError, Block):
        return {"ok": False, "error": "input"}


def main():
    parser = argparse.ArgumentParser(prog="Stolz AI")
    parser.add_argument("--home", type=Path)
    parser.add_argument("--existing", action="store_true")
    parser.add_argument("--profile-id", help=argparse.SUPPRESS)
    parser.add_argument("--fixture", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--indicator", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if os.name != "nt":
        os.umask(0o077)
    try:
        # Keep the profile choice and API keys out of the rendering process.
        if args.fixture and not (args.home and args.existing):
            raise Offline()
        service = None
        home = args.home or location()
        handle = digest(wire([principal(), os.path.normcase(str(home.resolve()))]))
        if args.profile_id and args.profile_id != handle:
            raise Offline()
        while True:
            line = sys.stdin.buffer.readline(512_001)
            if not line:
                return
            if len(line) > 512_000 or not line.endswith(b"\n"):
                raise Offline()
            request = json.loads(line)
            if service is None:
                if args.indicator and request == {"op": "identity"}:
                    sys.stdout.buffer.write(
                        wire({"ok": True, "value": handle}).encode("ascii") + b"\n"
                    )
                    sys.stdout.buffer.flush()
                    continue
                if not isinstance(request, dict):
                    raise Offline()
                power = (request.get("op") == "preview-stop" and args.existing
                         and args.profile_id and not args.indicator)
                initial = "preview-stop" if power else "pulse" if args.indicator else "sync"
                if request.get("op") != initial:
                    raise Offline()
                client = connect(home, start=not args.existing)
                # Only a disposable lab service can accept scripted input.
                if args.fixture and client.call("native-trial") != {"isolated": True}:
                    raise Offline()
                if power:
                    service = StopControl(client)
                elif args.indicator:
                    service = Indicator(client)
                elif "channel" in request:
                    service = WindowPool(client)
                else:
                    service = Session(client)
            reply = execute(service, request)
            if isinstance(service, WindowPool):
                reply["channel"] = request.get("channel")
            encoded = wire(reply).encode("utf-8")
            if len(encoded) > 8 * 1024 * 1024:
                raise Offline()
            sys.stdout.buffer.write(encoded + b"\n")
            sys.stdout.buffer.flush()
    except Exception:  # noqa: BLE001 - never disclose a traceback on the IPC channel.
        # An I/O error is not proof that a send failed. Never log or retry it.
        raise SystemExit(2) from None
