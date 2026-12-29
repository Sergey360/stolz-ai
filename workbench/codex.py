"""Codex App Server v2, one local stdio process per active conversation."""

import re
from pathlib import Path
from urllib.parse import urlsplit

from . import VERSION
from .agent_protocol import (
    CHANGED, CHOICE, EFFORT, INCOMPATIBLE, MODEL, PROTOCOL, TOOL, Client, choice,
    encode, identifier, session_id,
)
from .runner import Block, Login

DISABLED = (
    "shell_tool", "shell_snapshot", "unified_exec", "view_image", "hooks",
    "multi_agent", "apps", "plugins", "remote_plugin", "memories",
    "skill_mcp_dependency_install", "skill_search", "browser_use", "computer_use",
    "image_generation", "code_mode", "goals", "in_app_browser",
)
INSTRUCTIONS = (
    "You are a text-only participant in Stolz AI. Use only the supplied text. "
    "Never call tools, open files, browse, delegate, or run commands. "
    "Return exactly one JSON object in the requested format. Do not send commentary."
)
SAFE_ITEMS = {"userMessage", "agentMessage", "reasoning", "contextCompaction"}
STARTUP = {
    "thread/started", "thread/status/changed", "thread/name/updated",
    "thread/updated", "thread/metadata/updated", "thread/settings/updated",
    "account/rateLimits/updated", "account/updated", "model/list/updated",
    "mcpServer/startupStatus/updated", "warning", "deprecationNotice",
    "configWarning", "remoteControl/status/changed", "serverRequest/resolved", "skills/changed", "thread/compacted",
}


class Codex(Client):
    dialect = "app-server"

    def launch(self):
        return [
            *self.argv, "app-server", "--stdio",
            *(part for name in DISABLED for part in ("--disable", name)),
        ]

    def initialize(self):
        data = self.rpc("initialize", {
            "clientInfo": {"name": "stolz_ai", "title": "Stolz AI", "version": VERSION},
        })
        version = re.search(r"/(\d+\.\d+\.\d+)(?:\s|$)", data.get("userAgent", ""))
        if not version:
            raise Block(INCOMPATIBLE)
        self.version = version.group(1)
        self.preface = encode(dict(method="initialized"))
        self.configure()

    def configure(self):
        status = self.rpc("account/read", {"refreshToken": False})
        account = status.get("account")
        if not account:
            raise Login("Войдите в Codex CLI и возобновите очередь")
        kind = account.get("type")
        if kind not in ("chatgpt", "apiKey") or (kind == "chatgpt" and not account.get("email")):
            raise Block(CHANGED)
        cfg = self.rpc("config/read", {"includeLayers": False, "cwd": str(self.cwd)})["config"]
        flags = cfg.get("features") or {}
        if any(flags.get(name) is not False for name in DISABLED):
            raise Block(INCOMPATIBLE)
        if cfg.get("model_provider") not in (None, "openai") or "openai" in (cfg.get("model_providers") or {}):
            raise Block(CHANGED)
        base = cfg.get("chatgpt_base_url") or "https://chatgpt.com/backend-api"
        address = urlsplit(base)
        if (address.scheme != "https" or address.netloc not in ("chatgpt.com", "api.openai.com")
                or address.query or address.fragment or cfg.get("openai_base_url")):
            raise Block(CHANGED)
        self.binding = self.profile("codex", "OpenAI", kind, account.get("email"), base)
        # Keep names only; never export the config, tokens, account or extension metadata.
        self.overrides = {
            "features": {key: False for key in DISABLED},
            "mcp_servers": {k: {"enabled": False} for k in (cfg.get("mcp_servers") or {})},
            "plugins": {k: {"enabled": False} for k in ["_default", *(cfg.get("plugins") or {})]},
            "web_search": "disabled", "project_doc_max_bytes": 0,
            "skills": {"bundled": {"enabled": False}},
        }

    def catalog(self):
        cursor, seen, by_id = None, set(), {}
        for _ in range(20):
            page = self.rpc("model/list", {"limit": 100, **({"cursor": cursor} if cursor else {})})
            for row in page["data"]:
                name = row.get("model")
                if row.get("hidden") or not isinstance(name, str) or not MODEL.fullmatch(name):
                    continue
                efforts = [
                    identifier(v.get("reasoningEffort"), EFFORT)
                    for v in row.get("supportedReasoningEfforts", [])
                ]
                if name in by_id and efforts != by_id[name]["efforts"]:
                    raise Block(CHOICE)
                by_id[name] = dict(id=identifier(name), efforts=efforts)
            cursor = page.get("nextCursor")
            if not cursor:
                return list(by_id.values())
            if not isinstance(cursor, str) or cursor in seen:
                break
            seen.add(cursor)
        raise Block("Каталог Codex неполон. Проверьте подключение.")

    def open(self, selected, previous, *, auxiliary=False):
        if selected:
            choice(self.catalog(), selected)
        config = dict(self.overrides)
        if "effort" in selected:
            config["model_reasoning_effort"] = selected["effort"]
        params = dict(
            cwd=str(self.cwd), modelProvider="openai", approvalPolicy="never",
            sandbox="read-only", config=config, baseInstructions=INSTRUCTIONS,
        )
        if selected:
            params["model"] = selected["id"]
        if previous is not None:
            params.update(threadId=session_id(previous), excludeTurns=True)
            data = self.rpc("thread/resume", params)
        else:
            data = self.rpc("thread/start", dict(params, ephemeral=auxiliary))
        thread = data["thread"]
        self.sid = session_id(thread["id"])
        sandbox = data.get("sandbox") or {}
        if (
            previous is not None and self.sid != previous
            or data["approvalPolicy"] != "never" or sandbox.get("type") != "readOnly"
            or sandbox.get("networkAccess") is not False
            or data["modelProvider"] != "openai" or thread["modelProvider"] != "openai"
            or thread.get("cliVersion") != self.version
            or any(Path(x["cwd"]).resolve() != self.cwd for x in (thread, data))
        ):
            raise Block(INCOMPATIBLE)
        self.model = dict(id=identifier(data["model"]))
        if data.get("reasoningEffort"):
            self.model["effort"] = identifier(data["reasoningEffort"], EFFORT)
        if any(self.model.get(k) != v for k, v in selected.items()):
            raise Block(CHOICE)
        self.verify()

    def verify(self):
        if getattr(self, "had_turn", False):
            self.configure()
        # Drain startup notifications, check the exact loaded thread before each prompt.
        state = self.rpc("thread/read", {"threadId": self.sid, "includeTurns": False})["thread"]
        if (state["id"] != self.sid or state["modelProvider"] != "openai"
                or Path(state["cwd"]).resolve() != self.cwd
                or state["status"]["type"] not in ("idle", "notLoaded")):
            raise Block(PROTOCOL)
        if state.get("model") and state["model"] != self.model["id"]:
            raise Block(CHOICE)
        if state.get("reasoningEffort") and state["reasoningEffort"] != self.model.get("effort"):
            raise Block(CHOICE)
        self.ready = True

    def notification(self, method, params):
        super().notification(method, params)
        if method == "mcpServer/startupStatus/updated" and params.get("status") not in (
            "failed", "cancelled", "disabled",
        ):
            raise Block(INCOMPATIBLE)
        if method == "remoteControl/status/changed" and params.get("status") != "disabled":
            raise Block(INCOMPATIBLE)
        if method == "account/updated" and hasattr(self, "binding"):
            raise Block(CHANGED)
        if method in ("item/started", "item/completed"):
            if params.get("item", {}).get("type") not in SAFE_ITEMS:
                raise Block(TOOL)
        elif method not in STARTUP and method not in (
            "turn/started", "turn/completed", "thread/tokenUsage/updated",
            "item/agentMessage/delta", "item/reasoning/summaryTextDelta",
            "item/reasoning/summaryPartAdded", "item/reasoning/textDelta",
        ):
            raise Block(PROTOCOL)
        # Resuming a thread may replay the last usage before the next turn exists.
        if not self.active and method == "thread/tokenUsage/updated":
            return
        if not self.active and method not in STARTUP:
            raise Block(PROTOCOL)

    def reply(self, prompt, before):
        self.sample = None
        self.ready = False
        self.had_turn = True
        response = self.rpc("turn/start", {
            "threadId": self.sid, "input": [{"type": "text", "text": prompt}],
        }, before)
        turn = response["turn"]
        self.active = session_id(turn["id"])
        if turn["status"] != "inProgress":
            raise Block(PROTOCOL)
        message, began = None, False
        while True:
            frame = self.read()
            method, params = frame.get("method"), frame.get("params")
            if "id" in frame or "error" in frame or "result" in frame:
                raise Block(PROTOCOL)
            self.notification(method, params)
            if method in STARTUP:
                continue
            if params.get("threadId") != self.sid:
                raise Block(PROTOCOL)
            if method in ("turn/started", "turn/completed"):
                current = params["turn"]
                if current["id"] != self.active:
                    raise Block(PROTOCOL)
                if method == "turn/started":
                    if began or current["status"] != "inProgress":
                        raise Block(PROTOCOL)
                    began = True
                    continue
                if (not began or current["status"] != "completed" or current.get("error")
                        or not message or not message.strip()):
                    raise Block(PROTOCOL)
                self.active = None
                return message
            if params.get("turnId") != self.active or not began:
                raise Block(PROTOCOL)
            if method == "thread/tokenUsage/updated":
                usage = params.get("tokenUsage") or {}
                self.sample = ((usage.get("last") or {}).get("totalTokens"), usage.get("modelContextWindow"))
            if method == "item/completed" and params["item"]["type"] == "agentMessage":
                item = params["item"]
                phase, value = item.get("phase"), item["text"]
                if not isinstance(value, str) or message is not None:
                    raise Block(PROTOCOL)
                if phase in (None, "final_answer"):
                    message = value
                elif phase not in ("commentary", "partial_answer"):
                    raise Block(PROTOCOL)

    def interrupt(self):
        return dict(id=self.number + 1, method="turn/interrupt", params={
            "threadId": self.sid, "turnId": self.active,
        })
