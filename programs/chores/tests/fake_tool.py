#!/usr/bin/env python3
"""Stand-ins for the programs chores runs, used by tests/run_tests.py. The sandbox
links each name below to this file, and the name it is run by says which it is.

    systemctl    keeps what systemd would know in FAKE_SYSTEMD (JSON), and on `start`
                 runs the chore's command from its unit file, the way systemd reads it
    journalctl   prints what those runs printed, as `journalctl -o json` does
    crontab      `crontab -l` prints the file FAKE_CRONTAB, when there is one
    loginctl     says Linger is FAKE_LINGER (yes when it is not set)
    ssh          `command -v chores` finds it when FAKE_SSH_HAS_CHORES is set; `cat >`
                 saves what it is sent to FAKE_SSH_COPY; anything else is echoed
    claude       says what it was asked
    sudo, notify-send   only recorded

Every call is added to FAKE_CALLS as a JSON list: [name, arguments...].
"""

import json
import os
import subprocess
import sys
import time
import uuid

NAME = os.path.basename(sys.argv[0])
ARGS = sys.argv[1:]
with open(os.environ["FAKE_CALLS"], "a", encoding="utf-8") as log:
    log.write(json.dumps([NAME, *ARGS]) + "\n")

UNITS = os.path.join(os.environ["HOME"], ".config", "systemd", "user")
STATE = os.environ.get("FAKE_SYSTEMD", "")


def load():
    try:
        with open(STATE, encoding="utf-8") as file:
            return json.load(file)
    except FileNotFoundError:
        return {"enabled": [], "active": [], "runs": {}, "others": []}


def save(state):
    with open(STATE + ".tmp", "w", encoding="utf-8") as file:
        json.dump(state, file)
    os.replace(STATE + ".tmp", STATE)


def systemd_words(line):
    """A command line from a unit file split into words, the way systemd does it: %%
    is %, quotes group, backslash escapes, and $$ is $."""
    line = line.replace("%%", "%")
    words, word, quote, started, at = [], "", None, False, 0
    while at < len(line):
        char = line[at]
        if char == "\\" and at + 1 < len(line):
            word += {"n": "\n", "t": "\t", "s": " "}.get(line[at + 1], line[at + 1])
            at, started = at + 2, True
            continue
        if quote:
            if char == quote:
                quote = None
            else:
                word += char
        elif char in "\"'":
            quote, started = char, True
        elif char.isspace():
            if started:
                words.append(word)
            word, started = "", False
        else:
            word, started = word + char, True
        at += 1
    if started:
        words.append(word)
    return [word.replace("$$", "$") for word in words]


def unit_settings(unit):
    found = {}
    with open(os.path.join(UNITS, unit), encoding="utf-8") as file:
        for line in file:
            if "=" in line and not line.startswith(("#", "[")):
                key, value = line.rstrip("\n").split("=", 1)
                found.setdefault(key, []).append(value)
    return found


def start(state, unit):
    settings = unit_settings(unit)
    path = systemd_words(settings["Environment"][0])[0].split("=", 1)[1]
    environment = {"PATH": path, "HOME": os.environ["HOME"], "LANG": "C.UTF-8",
                   "FAKE_CALLS": os.environ["FAKE_CALLS"]}
    begun = int(time.time())
    done = subprocess.run(systemd_words(settings["ExecStart"][0]), cwd=settings["WorkingDirectory"][0],
                          env=environment, capture_output=True, text=True)
    result = "success" if done.returncode == 0 else "exit-code"
    for line in settings.get("ExecStopPost", []):
        subprocess.run(systemd_words(line), env={**environment, "SERVICE_RESULT": result})
    state["runs"].setdefault(unit, []).append({
        "invocation": uuid.uuid4().hex, "result": result, "status": done.returncode,
        "start": begun, "exit": int(time.time()),
        "output": (done.stdout + done.stderr).splitlines(),
    })
    if result != "success":
        print(f"Job for {unit} failed because the control process exited with error code.",
              file=sys.stderr)
        return 1
    return 0


def show(state, words):
    units, properties = [], []
    for at, word in enumerate(words):
        if word == "-p":
            continue
        if at and words[at - 1] == "-p":
            properties += word.split(",")
        elif not word.startswith("-"):
            units.append(word)
    if properties == ["Version"]:
        if os.environ.get("FAKE_NO_SYSTEMD"):
            print("Failed to connect to bus: No medium found", file=sys.stderr)
            return 1
        print("Version=255")
        return 0
    others = {entry["unit"]: entry for entry in state["others"]}
    blocks = []
    for unit in units:
        exists = os.path.exists(os.path.join(UNITS, unit))
        values = {"Id": unit}
        if unit.endswith(".timer"):
            values["ActiveState"] = "active" if unit in state["active"] else "inactive"
            values["UnitFileState"] = "enabled" if unit in state["enabled"] else ("disabled" if exists else "")
            values["FragmentPath"] = os.path.join(UNITS, unit) if exists else others.get(unit, {}).get("fragment", "")
        else:
            runs = state["runs"].get(unit) or [None]
            last = runs[-1]
            values.update({
                "ActiveState": "inactive" if not last or last["result"] == "success" else "failed",
                "UnitFileState": "static",
                "Result": last["result"] if last else "success",
                "ExecMainStatus": str(last["status"]) if last else "0",
                "ExecMainStartTimestamp": f"@{last['start']}" if last else "",
                "ExecMainExitTimestamp": f"@{last['exit']}" if last else "",
                "InvocationID": last["invocation"] if last else "",
                "FragmentPath": os.path.join(UNITS, unit) if exists else "",
            })
        blocks.append("\n".join(f"{key}={value}" for key, value in values.items()))
    print("\n\n".join(blocks))
    return 0


def list_timers(state):
    now = time.time()
    listed = []
    for unit in state["active"]:
        service = unit[:-len(".timer")] + ".service"
        runs = state["runs"].get(service)
        listed.append({"unit": unit, "activates": service, "next": int((now + 1805) * 1e6),
                       "last": int(runs[-1]["start"] * 1e6) if runs else None})
    for entry in state["others"]:
        listed.append({"unit": entry["unit"], "activates": entry["unit"][:-6] + ".service",
                       "next": int((now + entry["next_in"]) * 1e6),
                       "last": int((now - entry["last_ago"]) * 1e6)})
    print(json.dumps(listed))
    return 0


def systemctl():
    assert ARGS[0] == "--user", ARGS
    words = ARGS[1:]
    state = load()
    verb = words[0]
    status = 0
    if verb == "show":
        status = show(state, words[1:])
    elif verb == "list-timers":
        status = list_timers(state)
    elif verb == "enable":
        unit = words[-1]
        state["enabled"] = sorted(set(state["enabled"]) | {unit})
        state["active"] = sorted(set(state["active"]) | {unit})
    elif verb == "disable":
        unit = words[-1]
        state["enabled"] = [u for u in state["enabled"] if u != unit]
        state["active"] = [u for u in state["active"] if u != unit]
    elif verb == "restart":
        state["active"] = sorted(set(state["active"]) | {words[-1]})
    elif verb == "start":
        status = start(state, words[-1])
    elif verb not in ("daemon-reload", "reset-failed"):
        print(f"fake systemctl: no {verb}", file=sys.stderr)
        return 1
    save(state)
    return status


def journalctl():
    unit = next(word.split("=", 1)[1] for word in ARGS if word.startswith("_SYSTEMD_USER_UNIT="))
    for run in load()["runs"].get(unit, []):
        for line in run["output"]:
            print(json.dumps({"MESSAGE": line, "_SYSTEMD_INVOCATION_ID": run["invocation"],
                              "__REALTIME_TIMESTAMP": str(run["start"] * 1000000)}))
    return 0


def crontab():
    try:
        with open(os.environ.get("FAKE_CRONTAB", ""), encoding="utf-8") as file:
            sys.stdout.write(file.read())
        return 0
    except OSError:
        print("no crontab for tester", file=sys.stderr)
        return 1


def ssh():
    command = ARGS[-1]
    if "command -v chores" in command:
        return 0 if os.environ.get("FAKE_SSH_HAS_CHORES") else 1
    if "cat >" in command:
        with open(os.environ["FAKE_SSH_COPY"], "wb") as file:
            file.write(sys.stdin.buffer.read())
        return 0
    print(f"on the machine: {command}")
    return 0


def main():
    if NAME == "systemctl":
        return systemctl()
    if NAME == "journalctl":
        return journalctl()
    if NAME == "crontab":
        return crontab()
    if NAME == "loginctl":
        print(os.environ.get("FAKE_LINGER", "yes"))
        return 0
    if NAME == "ssh":
        return ssh()
    if NAME == "claude":
        print(f"claude was asked: {ARGS[-1]}")
        return 0
    return 0  # sudo, notify-send


if __name__ == "__main__":
    sys.exit(main())
