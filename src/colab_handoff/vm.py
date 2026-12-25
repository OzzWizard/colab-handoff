"""The Colab VM: get one, and make sure it is gone afterwards."""
import contextlib
import os
import signal
import sys
import time

from colab_handoff import bridge
from colab_handoff.bridge import HandoffError
from colab_handoff.bundle import STATE_DIR
from colab_handoff.files import read_json, sha256, write_json

GPUS = ["T4", "L4", "G4", "A100", "H100"]
ALLOCATE = float(os.environ.get("COLAB_HANDOFF_ALLOCATE") or 900)  # the CLI retries inside one request
LATE = float(os.environ.get("COLAB_HANDOFF_LATE") or 150)  # a failed request can still produce a VM
STOP = float(os.environ.get("COLAB_HANDOFF_STOP") or 600)  # keep trying to stop through a network outage
POLL = float(os.environ.get("COLAB_HANDOFF_POLL") or 15)
MANAGE = "https://colab.research.google.com > Runtime > Manage sessions"


def say(text):
    with contextlib.suppress(OSError, ValueError, RuntimeError):  # a closed terminal or pipe must not keep the VM from being stopped
        print(f"[handoff] {text}", flush=True)


def warn(text):
    with contextlib.suppress(OSError, ValueError, RuntimeError):
        print(f"[handoff] !!! {text}", file=sys.stderr, flush=True)


class VM:
    """Tracked by its server-side endpoint, because the CLI can lose the local name.

    The record in .handoff/vm.json outlives this process, so `stop` finds the VM later.
    """

    def __init__(self, project):
        self.name = "handoff-" + sha256(os.path.normcase(os.path.realpath(project)).encode())[:10]
        self.file = os.path.join(project, STATE_DIR, "vm.json")
        self.record = read_json(self.file)
        self.presses = 0
        self.adopted = False

    def own_endpoint(self, found):
        return next((e for e, (name, _) in found.items() if name == self.name), None)

    def remember(self, **record):
        self.record = record
        write_json(self.file, record)

    def allocate(self, hardware):
        self.remember(endpoint=None, before=list(bridge.sessions()))
        bridge.colab("new", "-s", self.name, *([] if hardware == "CPU" else ["--gpu", hardware]), timeout=ALLOCATE)
        found = bridge.sessions()
        endpoint = self.own_endpoint(found)
        self.remember(endpoint=endpoint, before=self.record["before"])
        if not endpoint:
            raise HandoffError("Colab reported a new VM, but it is not in the session list.")
        if found[endpoint][1] != hardware:
            raise HandoffError(f"Asked for {hardware}, Colab gave {found[endpoint][1]}. The command was not started.")

    def adopt(self, endpoint, hardware):
        """The record is written only after adoption worked. Until then the VM is the user's and stays untouched."""
        bridge.colab("adopt", self.name, endpoint, timeout=120)
        self.adopted = True
        self.remember(endpoint=endpoint, before=None)
        found = bridge.sessions().get(endpoint)
        if found != (self.name, hardware):
            raise HandoffError(f"The adopted VM does not look as expected: {found}")

    def upload(self, local, remote):
        bridge.colab("upload", "-s", self.name, bridge.cli_path(local), remote)

    def download(self, remote, local):
        return bridge.colab("download", "-s", self.name, remote, bridge.cli_path(local), check=False)[0] == 0

    @contextlib.contextmanager
    def shielded(self):
        """Ctrl+C and SIGTERM do not interrupt the shutdown until the third time."""
        self.presses = 0

        def pressed(*_):
            self.presses += 1  # only count: printing here fails when the signal interrupts another print

        old = {s: signal.signal(s, pressed) for s in {signal.SIGINT, signal.SIGTERM, getattr(signal, "SIGBREAK", signal.SIGINT)}}
        try:
            yield
        finally:
            for s, handler in old.items():
                signal.signal(s, handler)

    def stop(self):
        """Keep trying until the server confirms. Call it inside shielded()."""
        record = self.record or dict(endpoint=None, before=None)
        start, answer, suspects, first, told = time.time(), "", [], True, 0
        while True:
            if self.presses > told:
                told = self.presses
                say("Shutting the VM down, please wait. Press Ctrl+C 3 times in total to give up; the VM may stay on.")
            try:
                found = bridge.sessions()
                target = record["endpoint"] if record["endpoint"] in found else self.own_endpoint(found)
                if target:
                    record["endpoint"] = target
                    name = self.name if found[target][0] == self.name else target
                    answer = bridge.colab("stop", "-s", name, timeout=180, check=False)[1]
                    if target not in bridge.sessions():
                        return self.forget("The VM is off.")
                elif record["endpoint"]:
                    return self.forget("The VM is off.")
                elif self.record is None:
                    others = f" {len(found)} other VM(s) on the account were left alone." if found else ""
                    say("This project has no running VM." + others)
                    return True
                else:
                    # The request failed halfway, so a VM may appear late. An unnamed one could also be
                    # the user's own notebook: report it, never stop it.
                    suspects = [e for e, (name, _) in found.items() if name == "?" and e not in record["before"]]
                    if not suspects and time.time() > start + LATE:
                        return self.forget("No VM was started.")
            except HandoffError as error:
                answer = str(error)
            limit = STOP if record["endpoint"] else LATE
            if suspects or self.presses >= 3 or time.time() > start + limit:
                break
            if first:
                first = False
                say(f"Not off yet, trying for up to {limit:.0f} seconds..." if record["endpoint"]
                    else f"A VM may still appear, watching for {limit:.0f} seconds...")
            time.sleep(min(POLL, 5))
        warn("COULD NOT CONFIRM THAT THE VM IS OFF. It may be using compute units.")
        for endpoint in suspects:
            warn(f"This VM may belong to this project: {endpoint}")
            warn(f"  If so:                      colab-handoff stop --endpoint {endpoint}")
            warn("  If it is your own notebook: colab-handoff stop --forget")
        warn(f"You can also check {MANAGE}")
        warn(f"Last answer: {answer[-300:]}")
        return False

    def forget(self, message):
        if os.path.exists(self.file):
            os.remove(self.file)
        self.record = None
        say(message)
        return True
