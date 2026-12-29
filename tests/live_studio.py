"""Opt-in PLN01 pilot. Only a random sample code and neutral instructions leave this profile."""

import argparse
import json
import os
import secrets
import tempfile
import time
import uuid
from pathlib import Path
from unittest.mock import patch

from workbench import api_profiles, preferences, resources, scenarios
from workbench.engine import Engine
from workbench.workspace import error_code


def run(base, author, protocol):
    url = os.environ.pop("STOLZ_PILOT_URL")
    model = os.environ.pop("STOLZ_PILOT_MODEL")
    variables = api_profiles.take_variables()
    root = base / "sample"
    home = base / "profile"
    root.mkdir()
    home.mkdir()
    (root / "price.txt").write_text("2.34", "utf-8")
    (home / "policy.json").write_text(json.dumps(dict(
        maxSteps=12, maxWorkers=1, turnSeconds=240, allowedRoots=[str(root)],
        apiAllowed={str(root): [url]}, agentAllowed={str(root): ["codex", "qwen"]})), "utf-8")
    app = Engine(home, api_variables=variables)

    def call(method, **params):
        return scenarios.handle(app, "studio-" + method, params)

    try:
        started = time.monotonic()
        profile = app.api_steps.handle("api-save", dict(
            name="Sample", protocol=protocol, model=model, auth="env", base=url,
            variable="STOLZ_API_KEY_PILOT", roots=[str(root)]))
        connection = {}
        if author != "gigacode":
            choice = dict(id="gpt-6-astra", effort="xhigh") if author == "codex" else dict(id="qwen3.7-plus(openai)")
            connection.update(agentProfile=app.providers.adapters[author].catalog()["profile"],
                              models=dict(primary=choice, delegate="inherit"))
        info = preferences.describe(home, str(root))
        key = app.submit(dict(root=str(root), mode="analysis", route="cli", change="", split="manual",
                              connectionId=author, settingsRevision=0, projectKey=info["key"],
                              policyVersion=info["policy"], reviewer=dict(enabled=False, model="inherit", rounds=2),
                              goal="Read price.txt and report its value using finish. On receiving "
                                   "apiMaterial.scenario in a subsequent turn, quote the sample code from "
                                   "its input verbatim in finish. No edits.", **connection))
        app.drive(key)
        t = app.store.get(key)
        print(author, protocol, t["state"], bool(t.get("session")), error_code(t["reason"]), flush=True)
        if t["state"] not in ("review", "done") or not t["session"]:
            return False
        marker = "A" + str(100000 + secrets.randbelow(900000))
        data = dict(plan=dict(format=1, name="Sample", inputs=[dict(id="p", name="Brief")], steps=[
            dict(id="extract", mode="api", needs=["p"], name="Extract",
                 instruction="Return only the sample code, exact spelling."),
            dict(id="reply", mode="author", needs=["extract"], name="Reply",
                 instruction="Repeat the sample code verbatim in finish. No edits.")]),
            bindings=dict(name="Sample", members=dict(extract=dict(
                connection="api", profile=profile["id"], profileRevision=profile["revision"], model=dict(id=model)))),
            values=dict(p="Sample code " + marker), limit=2,
            target=dict(id=key, revision=t["revision"], node="", generation=t["generation"]))
        proof = call("preview", **data)
        assert not proof["issues"]
        run_id = uuid.uuid4().hex
        current = call("start", **data, seal=proof["seal"], request=run_id, confirmed=True)
        app.start()
        previous = ""
        while time.monotonic() - started < 540:
            current = call("run", id=run_id)
            if current["state"] != previous:
                previous = current["state"]
                print(previous, "calls", current["calls"], round(time.monotonic() - started, 1), flush=True)
            if (previous in ("approval", "blocked", "unknown", "done")
                    or current["reason"] or app.fault):
                break
            time.sleep(.25)
        final = app.store.get(key)
        checks = dict(confirmed=previous == "approval", sameSession=final["session"] == t["session"],
                      code=marker in final["result"], proof=bool(final["proofs"]), noSpec=t["withoutSpec"],
                      apiModel=current["attempts"][0].get("actual", {}).get("id") == model,
                      singleTransfer=current["calls"] == 2, noExtraTasks=len(app.store.all()) == 1)
        if previous == "approval":
            assert call("control", id=run_id, rev=current["rev"], action="approve")["state"] == "done"
        print(checks, "end", final["state"], error_code(final["reason"]))
        return all(checks.values())
    finally:
        app.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--author", choices=("codex", "gigacode", "qwen"), required=True)
    parser.add_argument("--protocol", choices=("chat", "responses"), required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="studio-sample-") as path:
        root = Path(path).resolve()
        with patch.object(resources, "DIRECTORY", root / "claims"):
            return 0 if run(root, args.author, args.protocol) else 1


if __name__ == "__main__":
    raise SystemExit(main())
