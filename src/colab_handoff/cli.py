"""colab-handoff: run a local command on a Colab VM, collect its outputs, shut the VM down."""
import argparse
import codecs
import contextlib
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid

from colab_handoff import __version__, bridge, bundle, vm as vms
from colab_handoff.bridge import HandoffError
from colab_handoff.files import read_json, sha256, write_json
from colab_handoff.receive import Receiver
from colab_handoff.remote import HEARTBEAT
from colab_handoff.vm import GPUS, POLL, VM, say, warn

HERE = os.path.dirname(os.path.abspath(__file__))
PART = 24 * 2 ** 20  # the CLI moves files as base64 JSON, large single files are fragile
SILENCE = float(os.environ.get("COLAB_HANDOFF_SILENCE") or 180)  # wait for signs of life after the connection drops
TOOL_FAILED = 125  # same meaning as in `docker run`: the tool failed, not the command


class Lock:
    """One run per project folder."""

    def __init__(self, project):
        folder = os.path.join(project, bundle.STATE_DIR)
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, ".gitignore"), "w") as f:
            f.write("*\n")
        self.file = open(os.path.join(folder, "lock"), "a+")
        self.file.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.file.close()
            raise HandoffError("Another colab-handoff command is running in this folder.")

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.file.close()


def choose_adopted(endpoint):
    """Hardware of the VM the user pointed at. Never picks one itself, even if there is only one."""
    free = {e: hardware for e, (name, hardware) in bridge.sessions().items() if name == "?"}
    if endpoint in free:
        return free[endpoint]
    lines = [f"{endpoint} is not a VM that can be adopted." if endpoint else "Say which VM to adopt."]
    if free:
        lines += ["Started in the web UI:", *(f"  {hardware}: --adopt {e}" for e, hardware in free.items())]
    else:
        lines.append("No VM from the web UI is running. Open a notebook in Colab, pick the hardware and press Connect.")
    raise HandoffError("\n".join(lines))


def show_output(pipe):
    decoder = codecs.getincrementaldecoder("utf-8")("replace")
    while data := os.read(pipe.fileno(), 65536):
        with contextlib.suppress(OSError, ValueError):  # keep reading even if nobody listens, or the job would block
            sys.stdout.write(decoder.decode(data).replace(HEARTBEAT, ""))
            sys.stdout.flush()


def watch(vm, process, receiver, remote, folder):
    """Save finished parts while the command runs. Returns the final remote status."""
    status_file, part_file, ack_file = (os.path.join(folder, n) for n in ("status.json", "part.bin", "ack.json"))
    saved, failures, beat, phase, alive = 0, 0, None, None, time.time()
    while True:
        status = read_json(status_file) if vm.download(f"{remote}/out/status.json", status_file) else None
        if status:
            if status["beat"] != beat:
                beat, alive = status["beat"], time.time()
            if status["phase"] != phase:
                phase = status["phase"]
                say(f"Colab: {phase}")
            for part in status["parts"]:
                if part["number"] != saved:
                    continue  # already saved, the VM has not seen the confirmation yet
                ok = vm.download(f"{remote}/out/{part['name']}", part_file)
                if ok:
                    with open(part_file, "rb") as f:
                        ok = receiver.accept(part, f.read())
                if not ok:
                    failures += 1
                    if failures >= 4:
                        raise HandoffError(f"{part['name']} could not be downloaded intact in four attempts.")
                    break
                saved, failures, alive = saved + 1, 0, time.time()
                say(f"{len(receiver.saved)} output file(s) saved")
                write_json(ack_file, dict(saved=saved))
                try:
                    vm.upload(ack_file, f"{remote}/ack.json")
                except HandoffError:
                    pass  # the next confirmation covers this one
            if status["done"] and all(p["number"] < saved for p in status["parts"]):
                return status
            if status["parts"] and all(p["number"] < saved for p in status["parts"]):
                write_json(ack_file, dict(saved=saved))  # the VM is waiting for a confirmation that got lost
                try:
                    vm.upload(ack_file, f"{remote}/ack.json")
                except HandoffError:
                    pass
        silent = time.time() - alive
        if silent > (SILENCE if process.poll() is not None else 4 * SILENCE):
            raise HandoffError(f"No sign of life from Colab for {silent:.0f} seconds.")
        time.sleep(POLL if not (status and status["done"]) else min(POLL, 2))


def start(vm, data, remote, folder):
    """Upload everything and launch remote.py in the notebook kernel."""
    r = subprocess.run(bridge.command("exec", "-s", vm.name, "--timeout", "120"), capture_output=True, timeout=300,
                       input=f"import os; os.makedirs({remote_root(remote)!r})".encode())
    if r.returncode:
        raise HandoffError(f"The VM does not run code: {(r.stdout + r.stderr).decode('utf-8', 'replace')[-900:]}")
    vm.upload(os.path.join(HERE, "remote.py"), f"{remote}/colab_handoff_remote.py")
    chunks = [data[i:i + PART] for i in range(0, len(data), PART)]
    for i, chunk in enumerate(chunks):
        path = os.path.join(folder, "chunk.bin")
        with open(path, "wb") as f:
            f.write(chunk)
        vm.upload(path, f"{remote}/bundle-{i:04d}.bin")
        say(f"Uploaded {i + 1}/{len(chunks)}")
    root = remote_root(remote)
    code = (f"import sys; sys.path.insert(0, {root!r}); import colab_handoff_remote as r\n"
            f"r.main({root!r}, {len(chunks)}, {sha256(data)!r}, {float(os.environ.get('COLAB_HANDOFF_GRACE') or 900)})\n")
    process = subprocess.Popen(bridge.command("exec", "-s", vm.name, "--timeout", "0"),
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    process.stdin.write(code.encode())
    process.stdin.close()
    threading.Thread(target=show_output, args=(process.stdout,), daemon=True).start()
    return process


def remote_root(remote):
    return (os.environ["COLAB_HANDOFF_FAKE_ROOT"] + "/" if bridge.FAKE else "/") + remote


def run(a, project):
    if a.adopt is not None and a.gpu:
        raise HandoffError("Use either --adopt or --gpu. An adopted VM keeps the hardware you picked in Colab.")
    if a.adopt is None and not a.gpu and not a.dry_run:
        raise HandoffError("Say where to run: --adopt ENDPOINT for a VM you opened in Colab, or --gpu NAME for a new one.")
    for glob in a.download:
        path = glob.replace("\\", "/")
        if path.startswith("/") or path[1:2] == ":" or ".." in path.split("/"):
            raise HandoffError(f"--download {glob}: write the path relative to the current folder.")
    files, secrets = bundle.collect(project, a.upload)
    # A single argument is a shell line, like `ssh host "a && b"`. Several arguments are passed on untouched.
    command = ["bash", "-c", a.command[0]] if len(a.command) == 1 else a.command
    job = dict(command=command, setup=a.setup, download=a.download, stall=a.stall, time_limit=a.time_limit * 60,
               need_gpu=False, part_size=PART, poll=5, settle=10, interval=60)
    size = sum(os.path.getsize(p) for p in files.values())
    say(f"{len(files)} file(s) to upload, {size / 2 ** 20:.1f} MB before compression")
    if secrets:
        say(f"Left out, may contain secrets: {', '.join(secrets)}")
    if not a.download:
        warn("No --download given. Only the log comes back, everything else on the VM is lost.")
    if a.dry_run:
        print("\n".join(sorted(files)))
        return 0

    with Lock(project):
        vm = VM(project)
        if vm.record:
            raise HandoffError("The previous VM of this folder may still be on. Run `colab-handoff stop` first.")
        hardware = {"none": "CPU"}.get(a.gpu, a.gpu)
        if a.adopt is not None:
            hardware = choose_adopted(a.adopt)
        elif vm.own_endpoint(bridge.sessions()):
            raise HandoffError("The previous VM of this folder is still on. Run `colab-handoff stop` first.")
        job["need_gpu"] = hardware in GPUS and not bridge.FAKE
        status, receiver, process, off = None, None, None, False
        started = time.time()
        try:
            units, _, active = bridge.usage()
            if units is not None:
                say(f"{units:.2f} compute units, {active or 0:.0f} VM(s) running")
                if units < a.min_units:
                    raise HandoffError(f"Fewer than {a.min_units:g} compute units left (--min-units).")
            elif a.min_units:
                raise HandoffError("Could not read the compute units, so --min-units cannot be checked.")
            data, uploaded = bundle.pack(files, job)
            receiver = Receiver(project, uploaded, a.overwrite)
            with tempfile.TemporaryDirectory(prefix="colab-handoff-", ignore_cleanup_errors=True) as folder:
                try:
                    if a.adopt is not None:
                        say(f"Adopting the {hardware} VM. It will be shut down at the end.")
                        vm.adopt(a.adopt, hardware)
                    else:
                        say(f"Starting a {hardware} VM...")
                        vm.allocate(hardware)
                    remote = f"content/handoff-{uuid.uuid4().hex[:8]}"
                    process = start(vm, data, remote, folder)
                    status = watch(vm, process, receiver, remote, folder)
                finally:
                    with vm.shielded():
                        if vm.record:
                            say("Shutting the VM down...")
                            off = vm.stop()
                        if process and process.poll() is None:
                            process.kill()
                            process.wait()
        finally:
            if receiver:
                receiver.close()
                report(receiver, project)
            if a.adopt is not None and not vm.adopted:
                warn(f"The VM {a.adopt} was not touched and is still on. If you do not need it: {vms.MANAGE}")
        say(f"Took {(time.time() - started) / 60:.1f} minutes")
        for text in status["warnings"]:
            warn(text)
        if status["error"]:
            raise HandoffError(f"Colab: {status['error']}")
        if not off:
            return TOOL_FAILED
        if status["exit_code"]:
            say(f"The command ended with exit code {status['exit_code']}")
        code = status["exit_code"]
        if not code and status["missing"]:
            raise HandoffError("The command succeeded, but some requested outputs do not exist.")
        return code if 0 <= code < 256 else 128 - code  # killed by signal n: 128 + n, as in a shell


def report(receiver, project):
    if receiver.saved:
        say(f"{len(receiver.saved)} output file(s) in total")
    if receiver.conflicts:
        warn(f"{len(receiver.conflicts)} file(s) were not put in place, because a different local file exists or the name does not work here:")
        for path, spare in receiver.conflicts.items():
            warn(f"  {path} -> {os.path.relpath(spare, receiver.project)}")
        warn("Use --overwrite to replace local files next time.")


def stop(a, project):
    with Lock(project):
        vm = VM(project)
        if a.forget:
            vm.forget("Record removed. No VM was touched.")
            return 0
        if a.endpoint:
            if vm.record and vm.record["endpoint"] not in (None, a.endpoint):
                raise HandoffError(f"This folder left another VM on: {vm.record['endpoint']}. Run `colab-handoff stop` for it first.")
            found = bridge.sessions()
            if a.endpoint not in found:
                raise HandoffError(f"{a.endpoint} is not running, nothing was changed. Running: {', '.join(found) or 'none'}")
            vm.record = dict(endpoint=a.endpoint, before=None)
        with vm.shielded():
            return 0 if vm.stop() else TOOL_FAILED


def check(a, project):
    version = bridge.colab("version", timeout=120)[1]
    units, rate, active = bridge.usage()
    say("The Colab CLI works and you are logged in.")
    if bridge.TESTED_CLI not in version:
        say(f"This tool was tested with google-colab-cli {bridge.TESTED_CLI}, you have: {version[-60:]}. --adopt may need care.")
    if units is not None:
        say(f"{units:.2f} compute units, {rate or 0:.2f} per hour, {active or 0:.0f} VM(s) running")
    for endpoint, (name, hardware) in bridge.sessions().items():
        say(f"{hardware} {endpoint}" + (" (web UI, can be adopted)" if name == "?" else f" ({name})"))
    return 0


def parser():
    p = argparse.ArgumentParser(prog="colab-handoff", description=__doc__)
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="action", required=True)
    c = sub.add_parser("check", help="test the connection and list running VMs")
    c.set_defaults(call=check)
    r = sub.add_parser("run", help="run a command on Colab", usage="colab-handoff run (--adopt ENDPOINT | --gpu NAME) [options] -- command ...")
    r.add_argument("--adopt", nargs="?", const="", metavar="ENDPOINT", help="use a VM you opened in the Colab web UI; without a value, list them")
    r.add_argument("--gpu", choices=[*GPUS, "none"], help="start a new VM with this GPU")
    r.add_argument("--upload", action="append", default=[], metavar="PATH", help="file or folder to send, repeatable")
    r.add_argument("--download", action="append", default=[], metavar="GLOB", help="outputs to bring back, repeatable, e.g. \"out/**/*.png\"")
    r.add_argument("--setup", metavar="COMMAND", help="shell command to run first, e.g. \"pip install -r requirements.txt\"")
    r.add_argument("--stall", type=float, default=3600, metavar="SECONDS", help="stop after this long without output or new files, 0 = never (default 3600)")
    r.add_argument("--time-limit", type=float, default=0, metavar="MINUTES", help="stop the command after this long")
    r.add_argument("--min-units", type=float, default=0, metavar="N", help="do not start with fewer compute units")
    r.add_argument("--overwrite", action="store_true", help="let outputs replace local files that differ")
    r.add_argument("--dry-run", action="store_true", help="only list what would be uploaded")
    r.set_defaults(call=run)
    s = sub.add_parser("stop", help="shut down the VM this folder left on")
    s.add_argument("--endpoint", help="shut down this VM instead")
    s.add_argument("--forget", action="store_true", help="only delete the local record")
    s.set_defaults(call=stop)
    return p


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    interrupted = False

    def interrupt(*_):
        # Only the first signal interrupts. A second one could otherwise hit between the
        # interruption and the shutdown, and skip the shutdown.
        nonlocal interrupted
        if not interrupted:
            interrupted = True
            raise KeyboardInterrupt

    for name in ("SIGINT", "SIGBREAK", "SIGTERM"):  # without this, SIGBREAK and SIGTERM end Python at once
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), interrupt)
    argv, command = (argv[:argv.index("--")], argv[argv.index("--") + 1:]) if "--" in argv else (argv, [])
    p = parser()
    a = p.parse_args(argv)
    a.command = command
    if a.action == "run" and not command and a.adopt != "":
        p.error("write the command after --, for example: colab-handoff run --gpu T4 -- python train.py")
    try:
        code = a.call(a, os.getcwd())
    except HandoffError as error:
        warn(str(error))
        code = TOOL_FAILED
    except KeyboardInterrupt:
        warn("Stopped. Files that were already saved are kept.")
        code = 130
    except Exception as error:  # never let a crash look like a result of the user's command
        warn(f"Unexpected error, {type(error).__name__}: {error}")
        code = TOOL_FAILED
    if code in (TOOL_FAILED, 130) and a.action == "run" and os.path.exists(os.path.join(os.getcwd(), bundle.STATE_DIR, "vm.json")):
        warn("A VM of this folder may still be on. Run: colab-handoff stop")
    for name in ("stdout", "stderr"):
        try:
            getattr(sys, name).flush()
        except (OSError, ValueError):
            setattr(sys, name, None)  # nobody is listening any more; keep the exit code
    sys.exit(code)


if __name__ == "__main__":
    main()
