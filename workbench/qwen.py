"""Qwen Code ACP. Only the installed, tested text-only launch contract is supported."""

import re
from urllib.parse import urlsplit

from . import VERSION
from .agent_protocol import (
    CHANGED, CHOICE, EFFORT, INCOMPATIBLE, PROTOCOL, QWEN_MODEL, TOOL, Client,
    identifier, session_id,
)
from .api_transport import address
from .runner import Block, Login, run

# Safe mode deliberately ignores --core-tools. Deny every tool in the supported
# distribution, including plan, delegation, scheduling and media tools.
SUPPORTED = {"0.27.0"}
EXCLUDED = """
exec edit write_file read_file zoom_image grep_search glob run_shell_command todo_write
save_memory manage_memory search_memory agent skill exit_plan_mode enter_plan_mode web_fetch
web_search image_gen list_directory lsp ask_user_question cron_create cron_list cron_delete
autofix_pr loop_wakeup create_sub_session list_agents task_stop task_create task_update
task_list team_create team_delete team_plan_approval request_shutdown send_message
structured_output monitor notebook_edit tool_call tool_search read_mcp_resource advisor
enter_worktree exit_worktree workflow artifact record_artifact record_source report_findings
get_goal update_goal omni_downsample_image omni_downscale_video omni_downsample_audio
omni_extract_keyframes omni_extract_audio omni_clip_video omni_convert_image
omni_transcribe_audio omni_clip_image omni_clip_audio omni_caption_image omni_caption_audio
omni_ocr_image omni_understand_video_segments omni_recall_media_memory propose_goal
display_image
""".split()
FLAGS = (
    "--acp", "--safe-mode", "--approval-mode", "plan", "--max-tool-calls", "0",
    "--advisor", "off", "--no-openai-logging", "--no-telemetry",
    "--no-telemetry-log-prompts", "--chat-recording", "--exclude-tools",
)
INSTRUCTIONS = (
    "This is a text-only Stolz AI request. Use only its content. Never call native tools, "
    "delegate, execute commands or change modes. Return one JSON object exactly as requested.\n"
)
LOGIN = "Войдите в Qwen Code CLI и возобновите очередь"
VERSION_ERROR = "Установите Qwen Code CLI 0.27.0 и проверьте подключение ещё раз."
ENDPOINT = "Проверьте адрес модели в Qwen. Укажите базовый адрес HTTPS или локальный HTTP без параметров и данных входа."
MAX_MODELS = 64


def origin(row):
    """Match the whole route and credential source, expose only the host and port."""
    meta = row.get("_meta") or {}
    kind, key = meta.get("authType"), meta.get("envKey")
    if kind not in (
        "openai", "openai-responses", "anthropic", "qwen-oauth", "qwen-subscription",
        "gemini", "vertex-ai",
    ) or key is not None and not re.fullmatch(r"[a-zA-Z_][a-zA-Z_0-9]{0,255}", key):
        raise Block(ENDPOINT)
    try:
        base = address(meta.get("baseUrl"))
    except Block:
        raise Block(ENDPOINT) from None
    return base, kind, key


def options(items):
    values = {}
    for item in items:
        key = item["id"]
        if key in values or item.get("type") != "select":
            raise Block(PROTOCOL)
        labels = []
        for option in item["options"]:
            labels.extend([option["value"]] if "value" in option else [
                sub["value"] for sub in option["options"]
            ])
        value = item["currentValue"]
        if not isinstance(value, str) or value not in labels or len(set(labels)) != len(labels):
            raise Block(PROTOCOL)
        values[key] = value, labels
    if values["mode"][0] != "plan" or values.get("workflow_mode", ("off",))[0] != "off":
        raise Block(INCOMPATIBLE)
    return values


class Qwen(Client):
    dialect = "acp"
    selecting = None

    def environment(self):
        # In 0.27.0 unattended mode suppresses cross-model fallback. The parent
        # still enforces the turn deadline and kills its process tree on cancel.
        return dict(
            super().environment(), QWEN_CODE_UNATTENDED_RETRY="1", QWEN_CODE_DISABLE_CRON="1",
            QWEN_CODE_DISABLE_ARTIFACT="1",
        )

    def launch(self):
        status, content = run(
            [*self.argv, "--help"], self.cwd, self.check, env=self.environment(),
            timeout=min(20, self.timeout),
        )
        advertised = set(re.findall(r"--[a-z][a-z0-9-]*", content.decode()))
        if status or any(
            flag.replace("--no-", "--") not in advertised for flag in FLAGS if flag.startswith("--")
        ):
            raise Block(INCOMPATIBLE)
        return [*self.argv, *FLAGS, *EXCLUDED]

    def error(self, detail):
        if not self.active and detail.get("code") == -32000 and "authMethods" in (detail.get("data") or {}):
            raise Login(LOGIN)
        raise Block(PROTOCOL)

    def initialize(self):
        response = self.rpc("initialize", dict(
            protocolVersion=1, clientInfo=dict(name="stolz-ai", version=VERSION),
            clientCapabilities=dict(fs=dict(readTextFile=False, writeTextFile=False), terminal=False),
        ))
        info = response["agentInfo"]
        self.version = info["version"]
        if self.version not in SUPPORTED:
            raise Block(VERSION_ERROR)
        if (info["name"] != "qwen-code" or type(response["protocolVersion"]) is not int
                or response["protocolVersion"] != 1
                or response["agentCapabilities"].get("loadSession") is not True):
            raise Block(INCOMPATIBLE)
        self.loading = False
        self.params = dict(cwd=str(self.cwd), mcpServers=[])
        data = self.rpc("session/new", self.params)
        self.sid = self.initial = session_id(data["sessionId"])
        self.configure(data)
        self.binding = self.profile("qwen", urlsplit(self.route[0]).netloc, self.route, self.current)

    def configure(self, data):
        if data.get("sessionId", self.sid) != self.sid:
            raise Block(PROTOCOL)
        if data["modes"]["currentModeId"] != "plan":
            raise Block(INCOMPATIBLE)
        self.config = options(data["configOptions"])
        models = data["models"]
        current = identifier(models["currentModelId"], QWEN_MODEL)
        entries = models["availableModels"]
        if not 1 <= len(entries) <= 2000 or current != self.current:
            raise Block(CHOICE)
        rows = {r["modelId"]: r for r in entries}
        if len(rows) != len(entries) or current not in rows:
            raise Block(CHOICE)
        route = origin(rows[current])
        if self.loading and self.route != route:
            raise Block(CHANGED)
        self.route = route
        self.allowed = []
        for key, row in rows.items():
            if key not in self.config["model"][1]:
                continue
            try:
                if origin(row) == route:
                    self.allowed.append(identifier(key, QWEN_MODEL))
            except Block:
                if key == current:
                    raise
        if current not in self.allowed or len(self.allowed) > MAX_MODELS:
            raise Block(CHOICE)

    @property
    def current(self):
        return self.config["model"][0]

    def select(self, key, value):
        if key not in self.config or value not in self.config[key][1]:
            raise Block(CHOICE)
        if value == self.config[key][0]:
            return
        model = value if key == "model" else self.current
        # This ACP method scopes the selection to the session. Do not call
        # session/set_model, which can change the user's global default.
        self.selecting = model
        reply = self.rpc("session/set_config_option", dict(
            sessionId=self.sid, configId=key, value=value,
        ))
        self.selecting = None
        if reply.get("sessionId", self.sid) != self.sid:
            raise Block(PROTOCOL)
        self.config = options(reply["configOptions"])
        if self.current != model or self.config.get(key, (None,))[0] != value:
            raise Block(CHOICE)

    def catalog(self):
        rows = []
        for key in self.allowed:
            self.select("model", key)
            levels = self.config.get("reasoning_effort", (None, []))[1]
            rows.append(dict(id=key, efforts=[identifier(x, EFFORT) for x in levels]))
        return rows

    def open(self, selected, previous, *, auxiliary=False):
        if previous is not None:
            self.sid = session_id(previous)
            if self.sid == self.initial:
                raise Block(PROTOCOL)
            self.loading = True
            data = self.rpc("session/load", dict(self.params, sessionId=self.sid))
            self.configure(data)
            self.loading = False
        if selected:
            if selected["id"] not in self.allowed:
                raise Block(CHOICE)
            self.select("model", selected["id"])
            if "effort" in selected:
                self.select("reasoning_effort", selected["effort"])
        self.model = dict(id=self.current)
        if "reasoning_effort" in self.config:
            self.model["effort"] = identifier(self.config["reasoning_effort"][0], EFFORT)
        self.verify()

    def verify(self):
        if self.current != self.model["id"] or self.current not in self.allowed:
            raise Block(CHOICE)
        if self.config.get("reasoning_effort", (None,))[0] != self.model.get("effort"):
            raise Block(CHOICE)
        if self.config["mode"][0] != "plan" or self.active or self.loading:
            raise Block(PROTOCOL)

    def notification(self, method, params):
        super().notification(method, params)
        if method == "qwen/notify/session/title-update":
            if (not self.sid or params.get("sessionId") != self.sid
                    or params.get("v") != 1 or not isinstance(params.get("title"), str)):
                raise Block(PROTOCOL)
            return
        if method == "qwen/notify/session/model-update" and self.sid and not self.loading:
            if (params.get("sessionId") != self.sid
                    or params.get("currentModelId") != (self.selecting or self.current)):
                raise Block(CHOICE)
            return
        if method != "session/update":
            raise Block(PROTOCOL)
        update = params["update"]
        kind = update["sessionUpdate"]
        if kind in ("tool_call", "tool_call_update", "plan"):
            raise Block(TOOL)
        if kind == "available_commands_update" and params.get("sessionId") in (self.sid, self.initial):
            return
        if params["sessionId"] != self.sid:
            raise Block(PROTOCOL)
        if kind == "session_info_update" and self.sid:
            # Title/time notifications carry no answer, authority or routing change.
            return
        if self.loading and kind in (
            "user_message_chunk", "agent_message_chunk", "agent_thought_chunk", "usage_update"
        ):
            return
        if kind == "config_option_update":
            if options(update["configOptions"]) != self.config:
                raise Block(CHOICE)
            return
        if kind == "current_mode_update" and update.get("currentModeId") == "plan":
            return
        if not self.active or (update.get("_meta") or {}).get("qwenTranscript") is not None:
            raise Block(PROTOCOL)
        if kind == "usage_update":
            used, size = update.get("used"), update.get("size")
            if type(used) is int and type(size) is int and 0 <= used <= size and size > 0:
                self.sample = (used, size)
            return
        if kind == "agent_thought_chunk":
            return
        if kind != "agent_message_chunk" or update["content"].get("type") != "text":
            raise Block(PROTOCOL)
        text = update["content"]["text"]
        if not isinstance(text, str):
            raise Block(PROTOCOL)
        self.chunks.append(text)

    def reply(self, prompt, before):
        self.sample, self.chunks = None, []
        self.active = self.sid
        result = self.rpc("session/prompt", dict(
            sessionId=self.sid, prompt=[dict(type="text", text=INSTRUCTIONS + prompt)],
        ), before)
        value = "".join(self.chunks)
        if (result.get("stopReason") != "end_turn" or result.get("sessionId", self.sid) != self.sid
                or result.get("error") or not value.strip()):
            raise Block(PROTOCOL)
        self.active = None
        return value

    def interrupt(self):
        return dict(method="session/cancel", params=dict(sessionId=self.sid))
