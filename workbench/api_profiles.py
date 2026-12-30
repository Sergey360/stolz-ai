"""Named outbound connections. Credentials are never settings or task data."""

import json
import os
import re
import uuid
from pathlib import Path

from . import api_transport as transport, provider_budget, studio_actions as ops
from .materials import FEATURES
from .paths import Block, clean, digest, identity
from .preferences import describe, project_key
from .profile import policy, project

STORE_KEY = "apiModels"
MAX_PROFILES = 32


def enabled(limits):
    return not {"apiModels", "api"}.intersection(limits["disabled"]) and (
        not limits["strict"] or bool(limits.get("apiAllowed"))
    )


def allowed(limits, base, root=None):
    if not enabled(limits):
        raise Block("Политика профиля запрещает модели по API.")
    rules = limits.get("apiAllowed")
    if rules is not None:
        entries = [rules.get(root, [])] if root is not None else rules.values()
        if not any(base in row for row in entries):
            raise Block("Адрес API запрещён политикой проекта.")


def grant(home, t, recipient):
    feature = t.get("feature") or {}
    path = feature.get("source", t["root"])
    root = project(home, path)
    key = project_key(root, identity(root))
    if (key != project_key(path, feature.get("sourceId", t["root_id"]))
            or recipient["projects"].get(key) != str(root)):
        raise Block("Для этого проекта передача в выбранный API запрещена.")
    from .directories import project_paths

    limits = policy(home)[0]
    allowed(limits, recipient["base"], str(root))
    for other, path in project_paths(t).items():
        if recipient["projects"].get(other) != path:
            raise Block("Проверьте разрешения API для дополнительных папок проекта.")
        allowed(limits, recipient["base"], path)
        for child in limits.get("apiAllowed", {}):
            if Path(child).resolve().is_relative_to(path):
                allowed(limits, recipient["base"], child)
    return key


def valid_key(value):
    return isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9._~+/\-=]{1,2048}", value)


def take_variables():
    """The CLI reserves these variables before starting a browser, tool or worker."""
    return {k: os.environ.pop(k) for k in list(os.environ) if k.upper().startswith("STOLZ_API_KEY_")}


class Profiles:
    """Only invoked by local owner actions under the store mutex."""

    def __init__(self, store, variables=None):
        self.store = store
        self.variables = os.environ if variables is None else variables
        self.keys = {}
        provider_budget.initialize(store.db)
        ops.initialize(store.db)

    def read(self):
        return self.store.setting(STORE_KEY, default={})

    def contains_key(self, data, extra=None):
        """Guard against pasting one connection's key into another connection or step."""
        values = list(self.keys.values()) + [extra]
        for row in self.read().values():
            if row["auth"] == "env":
                values.append(self.variables.get(row["variable"]))
        if isinstance(data, bytes):
            return any(isinstance(v, str) and v and v.encode() in data for v in values)
        text = json.dumps(data, ensure_ascii=False)
        return any(isinstance(v, str) and v and v in text for v in values)

    def credential(self, row):
        if row["auth"] == "none":
            return None
        if row["auth"] == "env" and re.fullmatch(r"STOLZ_API_KEY_[A-Z0-9_]{1,64}", row["variable"]):
            value = self.variables.get(row["variable"])
        else:
            value = self.keys.get(row["id"])
        if not valid_key(value):
            raise Block("Укажите ключ выбранного подключения API.")
        return value

    def generation(self, row):
        # Only the local store uses this binding. No key or fingerprint is exported to a template.
        return digest(json.dumps([row["id"], row["revision"], row["base"], row["protocol"],
                                  row["model"], self.credential(row)], ensure_ascii=True))

    def evidence(self, row, action):
        return ops.proof(self.store.db, row, action, self.generation(row))

    def public(self, row):
        try:
            self.credential(row)
            ready = True
        except Block:
            ready = False
        result = dict(row, ready=ready)
        if row.get("actions"):
            result["verified"] = {a: proof for a in row["actions"] if ready and (proof := self.evidence(row, a))}
        if row.get("billing"):
            result["balance"] = provider_budget.view(self.store.db, row["billing"])
        return result

    def get(self, key, revision):
        row = self.read().get(key)
        if not row or type(revision) is not int or row["revision"] != revision:
            raise Block("Подключение API изменилось. Откройте актуальные настройки.")
        return row

    def remove(self, data):
        row = self.get(data["profile"], data["revision"])
        profiles = self.read()
        del profiles[row["id"]]
        self.store.setting(STORE_KEY, profiles)
        self.keys.pop(row["id"], None)
        return row["id"]

    def save(self, data):
        limits, _ = policy(self.store.home)
        profiles = self.read()
        old = self.get(data["profile"], data["revision"]) if data.get("profile") else None
        if not old and len(profiles) >= MAX_PROFILES:
            raise Block("Достигнут лимит подключений API.")
        name = clean(data["name"], 80).strip()
        if not name.isprintable() or any(
            row["name"].casefold() == name.casefold() and row != old for row in profiles.values()
        ):
            raise Block("Укажите уникальное имя подключения.")
        base = transport.address(data["base"])
        allowed(limits, base)
        auth = data["auth"]
        protocol = data["protocol"]
        if auth not in ("memory", "env", "none") or protocol not in ("chat", "responses", "messages", "effects"):
            raise Block("Выберите формат API и способ входа.")
        inputs = data.get("roots", [])
        if not isinstance(inputs, list) or len(inputs) > 200:
            raise Block("Проверьте список проектов.")
        roots = {}
        for path in inputs:
            folder = describe(self.store.home, clean(path, 1024))
            allowed(limits, base, folder["root"])
            roots[folder["key"]] = folder["root"]
        model = transport.identifier(data["model"]) if data.get("model", "") != "" else ""
        actions = ops.validate_profile(protocol, data.get("actions", []), model)
        billing = provider_budget.config(data.get("billing"), [v for v in profiles.values() if v != old])
        features = data.get("features", [])
        if protocol in ("messages", "effects") and features:
            raise Block(ops.INVALID)
        if protocol == "effects" and (not actions or data.get("efforts")):
            raise Block(ops.INVALID)
        if (not isinstance(features, list) or len(features) > len(FEATURES)
                or any(k not in FEATURES for k in features) or features and not model):
            raise Block("Укажите модель и проверьте форматы подключения.")
        efforts = data.get("efforts", [])
        if not isinstance(efforts, list) or len(efforts) > 24 or (efforts and not model):
            raise Block("Проверьте список уровней рассуждения.")
        efforts = list(dict.fromkeys(transport.identifier(v, 32) for v in efforts))
        effort = data.get("effort", "")
        if effort != "" and effort not in efforts:
            raise Block("Выберите поддерживаемый уровень рассуждения.")
        variable = data.get("variable", "") if auth == "env" else ""
        if auth == "env":
            if not isinstance(variable, str) or not re.fullmatch(r"STOLZ_API_KEY_[A-Z0-9_]{1,64}", variable):
                raise Block("Укажите имя переменной вида STOLZ_API_KEY_DEMO.")
            if any(row["variable"] == variable and row["base"] != base for row in profiles.values()):
                raise Block("Для другого адреса API нужна отдельная переменная.")
        key = old["id"] if old else uuid.uuid4().hex
        supplied = data.get("credential")
        if supplied and (auth != "memory" or not valid_key(supplied)):
            raise Block("Проверьте ключ и способ входа.")
        if (not supplied and auth == "memory" and old and old["base"] == base
                and (old["protocol"] == protocol or {old["protocol"], protocol} == {"chat", "responses"})
                and old["auth"] == auth and data.get("forget") is not True):
            supplied = self.keys.get(key)
        row = dict(id=key, revision=old["revision"] + 1 if old else 1, name=name, base=base,
                   auth=auth, variable=variable, protocol=protocol, model=model, efforts=efforts,
                   effort=effort, projects=roots, standalone=data.get("standalone") is True)
        if actions:
            row["actions"] = actions
        if data.get("videoCancel") is True and set(actions).intersection(ops.LONG):
            row["videoCancel"] = True
        if billing:
            row["billing"] = billing
        if features:
            row["features"] = sorted(set(features))
        value = supplied if auth == "memory" else self.variables.get(variable) if auth == "env" else None
        if self.contains_key(row, value):
            raise Block("Уберите ключ из полей подключения.")
        profiles[key] = row
        self.store.setting(STORE_KEY, profiles)
        self.keys.pop(key, None)
        if supplied:
            self.keys[key] = supplied
        return self.public(row)
