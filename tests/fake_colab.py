"""Stands in for the `colab` command. A VM is a folder, and `exec` really runs the code.

FAKE_STATE is the folder that holds everything, FAKE_FAULT names one fault to simulate.
"""
import json
import os
import shutil
import subprocess
import sys
import time

ROOT, FAULT, args = os.environ["FAKE_STATE"], os.environ.get("FAKE_FAULT", ""), sys.argv[1:]
STATE = os.path.join(ROOT, "state.json")


def load():
    try:
        with open(STATE) as f:
            return json.load(f)
    except FileNotFoundError:
        return dict(vms={}, new=0, stop=0, late=0, damaged=0, outage=0)


def save():
    with open(STATE, "w") as f:
        json.dump(d, f)


d = load()
if d["late"] and time.time() > d["late"]:
    d["vms"]["ep-late"], d["late"] = ["?", "T4"], 0
    save()
if time.time() < d["outage"]:
    sys.exit("Connection error")
if FAULT == "no_login":
    sys.exit("EOFError: Enter the authorization code")
action = args[0]
name = args[args.index("-s") + 1] if "-s" in args else None
endpoint = next((e for e, v in d["vms"].items() if name in (v[0], e)), None)
if action == "usage":
    print("Usage is not available" if FAULT == "no_usage" else f"Current balance: 50.00 compute units\nUsage rate: 0.00/hr\nActive assignments: {len(d['vms'])}")
elif action == "version":
    print("Version: 0.8.1")
elif action == "sessions":
    if FAULT == "empty_list":
        print("[colab] No active sessions found on server.")
    else:
        print("\n".join(f"[{n}] {e} | Hardware: {h} | Shape: STANDARD | Variant: GPU" for e, (n, h) in d["vms"].items()) or "[colab] No active sessions found on server.")
elif action == "new":
    d["new"] += 1
    if FAULT == "no_gpu":
        save()
        sys.exit("[colab] Backend returned HTTP 503")
    if FAULT == "late_vm":
        d["late"] = time.time() + 1
        save()
        sys.exit("[colab] Allocation request timed out")
    d["vms"]["ep-new"] = [name, "A100" if FAULT == "wrong_gpu" else args[args.index("--gpu") + 1] if "--gpu" in args else "NONE"]
    save()
elif action == "adopt":
    if FAULT == "adopt_fails" or d["vms"].get(args[2], [""])[0] != "?":
        sys.exit("not among the running VMs")
    d["vms"][args[2]][0] = args[1]
    if FAULT == "adopt_mismatch":
        d["vms"][args[2]][1] = "T4"
    save()
elif action == "stop":
    d["stop"] += 1
    if FAULT == "outage" and d["stop"] == 1:
        d["outage"] = time.time() + 2
        save()
        sys.exit("Connection error")
    if FAULT != "never_stops":
        d["vms"].pop(endpoint, None)
    save()
elif endpoint is None:
    sys.exit("no such session")
elif action == "upload":
    target = os.path.join(ROOT, *args[-1].split("/"))
    os.makedirs(os.path.dirname(target), exist_ok=True)
    shutil.copyfile(args[-2], target)
elif action == "download":
    source = os.path.join(ROOT, *args[-2].split("/"))
    if not os.path.exists(source):
        sys.exit("not found")
    with open(source, "rb") as f:
        data = f.read()
    if "part-" in source and (FAULT == "always_damaged" or FAULT == "damaged_once" and not d["damaged"]):
        d["damaged"], data = 1, data[:-1] + b"?"
        save()
    with open(args[-1], "wb") as f:
        f.write(data)
elif action == "exec":
    code = sys.stdin.read()
    if "r.main" in code:
        if FAULT == "remote_dies":
            sys.exit(1)
        if FAULT == "name_lost":
            d["vms"][endpoint][0] = "?"
            save()
            sys.exit(1)
        if FAULT == "connection_drops":  # the kernel goes on without us
            subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            sys.exit(1)
    sys.exit(subprocess.run([sys.executable, "-c", code]).returncode)
