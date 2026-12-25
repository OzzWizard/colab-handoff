"""Thin layer over the official `colab` command. On Windows it runs inside WSL."""
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
FAKE = os.environ.get("COLAB_HANDOFF_FAKE")  # tests only: a Python script that replaces the real CLI
DISTRO = os.environ.get("COLAB_HANDOFF_WSL")  # WSL distribution, default: the WSL default
TESTED_CLI = "0.8.1"

RUN = 'export PATH="$HOME/.local/bin:$PATH"; exec colab "$@"'
# The first line of the `colab` script names the interpreter that has colab_cli installed.
ADOPT = 'export PATH="$HOME/.local/bin:$PATH"; p=$(head -1 "$(command -v colab)"); exec "${p#??}" -I "$@"'


class HandoffError(Exception):
    pass


def cli_path(path):
    """C:\\a\\b -> /mnt/c/a/b on Windows, unchanged elsewhere."""
    if FAKE or os.name != "nt":
        return path
    path = os.path.abspath(path)
    if path[1:2] != ":":
        raise HandoffError(f"Network paths are not reachable from WSL: {path}")
    return f"/mnt/{path[0].lower()}{path[2:]}".replace("\\", "/")


def command(*args):
    if FAKE:
        return [sys.executable, FAKE, *args]
    script = RUN
    if args[0] == "adopt":
        script, args = ADOPT, (cli_path(os.path.join(HERE, "adopt.py")), *args[1:])
    shell = ["bash", "-lc", script, "colab", *args]
    if os.name != "nt":
        return shell
    return ["wsl.exe", *(["-d", DISTRO] if DISTRO else []), "-e", *shell]


def colab(*args, timeout=600, check=True):
    """Run one CLI command. Returns (exit code, output). Stdin is closed so a login prompt fails instead of hanging."""
    try:
        r = subprocess.run(command(*args), stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout)
        code, raw = r.returncode, r.stdout + b"\n" + r.stderr
    except FileNotFoundError as error:
        raise HandoffError(f"{error.filename or 'wsl.exe/bash'} was not found. See the setup section in the README.")
    except subprocess.TimeoutExpired:
        code, raw = 124, f"no answer in {timeout} seconds".encode()
    text = raw.replace(b"\0", b"").decode("utf-8", "replace").strip()
    if code and check:
        raise HandoffError(f"colab {args[0]} failed: {text[-900:]}")
    return code, text


def usage():
    """(compute units, units per hour, running VMs). A value the CLI does not print is None."""
    text = colab("usage", timeout=120)[1]
    found = [re.search(label + r":\s*(-?[\d.]+)", text) for label in ("Current balance", "Usage rate", "Active assignments")]
    return tuple(float(m[1]) if m else None for m in found)


def sessions():
    """{endpoint: (name, hardware)}. The name is '?' when this CLI did not start the VM."""
    text = colab("sessions", timeout=120)[1]
    rows = re.finditer(r"^\[([^\]]+)\] (\S+) \| Hardware: (\S+)", text, re.M)
    found = {m[2]: (m[1], "CPU" if m[3] == "NONE" else m[3]) for m in rows}
    if not found:
        # The CLI can print an empty list after a failed login, so ask a second source.
        if "No active sessions" not in text:
            raise HandoffError(f"Could not read the session list: {text[-300:]}")
        if active := usage()[2]:
            raise HandoffError(f"The account has {active:.0f} running VM(s) but the session list is empty.")
    return found
