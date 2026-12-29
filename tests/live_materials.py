"""Opt-in PLN07–09. Send only a synthetic colour patch and a random CSV code to named models."""

import argparse
import io
import json
import os
import secrets
import tempfile
import time
import uuid
import zipfile
from pathlib import Path
from unittest.mock import patch

from tests.material_fixture import swatch, upload, download
from workbench import api_profiles, resources, scenarios
from workbench.engine import Engine


def run(home, args):
    url = os.environ.pop("STOLZ_PILOT_URL")
    model = os.environ.pop("STOLZ_PILOT_MODEL")
    alternate = os.environ.pop("STOLZ_PILOT_COMPARE", None)
    if args.mode != "vision":
        assert alternate and model != alternate
    variables = api_profiles.take_variables()
    app = Engine(home, api_variables=variables)

    def call(method, **params):
        return scenarios.handle(app, "studio-" + method, params)

    def assign(name, model_id, protocol, features):
        p = app.api_steps.handle("api-save", dict(
            name=name, protocol=protocol, model=model_id, auth="env", base=url, features=features,
            variable="STOLZ_API_KEY_PILOT", roots=[], standalone=True))
        return dict(connection="api", profile=p["id"], profileRevision=p["revision"],
                    model=dict(id=model_id))

    try:
        started = time.monotonic()
        members = {"vision": assign("Vision", model, args.protocol, ["vision"])}
        marker = "F" + str(1000000 + secrets.randbelow(9000000))
        color, raw = secrets.choice([("RED", b"\xee\x10\x10"), ("BLUE", b"\x10\x10\xee"),
                                     ("GREEN", b"\x10\xee\x10")])
        task = "Report the code from the CSV and the dominant image colour (RED, GREEN or BLUE). " \
               "Output exactly two words, first the code, then the colour. English, uppercase, no Markdown."
        steps = [dict(id="vision", name="Caption", mode="api", needs=["chart", "csv"], instruction=task)]
        outputs = ["vision"]
        if args.mode != "vision":
            members["other"] = assign("Second", alternate, args.second, [])
            if args.mode == "chain":
                steps.append(dict(id="other", name="To JSON", type="json", mode="api", needs=["vision"],
                                  instruction='Extract the first word as "code" and the colour as "color". '
                                              'Preserve both values exactly. Return a JSON object.'))
                outputs = ["other"]
            else:
                steps.extend([dict(id="other", name="Short caption", mode="api", needs=["csv"],
                                   instruction="Return only the code from the CSV. Preserve spelling exactly."),
                              dict(id="choice", name="Select", mode="manual", needs=["vision", "other"])])
                outputs = ["choice"]
        steps.append(dict(id="export", name="Archive", mode="tool", tool="bundle", type="file",
                          needs=outputs+["chart", "csv"]))
        inputs = [dict(id="chart", name="Swatch", type="image"), dict(id="csv", name="Rows", type="file")]
        data = dict(plan=dict(format=1, name="Sample", inputs=inputs, steps=steps),
                    bindings=dict(name="Profiles", members=members),
                    values=dict(chart=upload(call, "card.png", swatch(raw, 192, 160), "image"),
                                csv=upload(call, "rows.csv", ("code\n"+marker).encode())), limit=2)
        proof = call("preview", **data)
        assert not proof["issues"]
        rid = uuid.uuid4().hex
        current = call("start", **data, seal=proof["seal"], request=rid, confirmed=True)
        app.start()
        previous = None
        while time.monotonic() - started < 380:
            current = call("run", id=rid)
            state = current["state"]
            if previous != (state, current["step"]):
                previous = state, current["step"]
                print(args.mode, previous, current["calls"], round(time.monotonic()-started, 1), flush=True)
            if state == "waiting" and current["step"] == "choice":
                call("control", id=rid, rev=current["rev"], action="provide", chosen=current["selected"]["vision"])
                continue
            if state in ("unknown", "done", "approval", "blocked") or app.fault:
                break
            time.sleep(.15)
        selected = current["selected"]

        def text(key):
            return call("value", id=rid, ref=selected[key])["text"] if key in selected else ""

        entries = [a for a in current["attempts"] if a["mode"] == "api"]
        checks = dict(done=current["state"] == "done", vision=color in text("vision").upper(),
                      csv=marker in text("vision"), delivered=current["calls"] == len(members),
                      actual=len(entries) == len(members) and all(
                          a.get("actual", {}).get("id") == members[a["step"]]["model"]["id"] for a in entries),
                      sequential=all(a.get("finished", float("inf")) <= b["started"]
                                     for a, b in zip(entries, entries[1:])),
                      noTasks=not app.store.all())
        if "other" in selected:
            if args.mode == "chain":
                checks["fields"] = json.loads(text("other")) == dict(code=marker, color=color)
            else:
                checks["picked"] = text("choice") == text("vision") and marker in text("other")
        if "export" in selected:
            with zipfile.ZipFile(io.BytesIO(download(call, rid, selected["export"]))) as z:
                index = json.loads(z.read("materials.json"))
                checks["archive"] = (z.read(index[0]["file"]).decode() == text(outputs[0])
                                     and z.read(index[1]["file"]) == swatch(raw, 192, 160)
                                     and marker.encode() in z.read(index[2]["file"]))
        print(json.dumps(checks), flush=True)
        return all(checks.values())
    finally:
        app.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("vision", "chain", "compare"), required=True)
    parser.add_argument("--protocol", choices=("chat", "responses"), default="chat")
    parser.add_argument("--second", choices=("chat", "responses"), default="responses")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="studio-sample-") as path:
        root = Path(path).resolve()
        with patch.object(resources, "DIRECTORY", root / "claims"):
            return 0 if run(root, args) else 1


if __name__ == "__main__":
    raise SystemExit(main())
