"""Saves the parts that arrive from Colab without ever overwriting work that exists only on this computer."""
import hashlib
import os
import re
import shutil
import time

from colab_handoff.bridge import HandoffError
from colab_handoff.bundle import SKIP_DIRS, STATE_DIR
from colab_handoff.files import read_json, replace, sha256, sha256_file, signature, write_json

RESERVED = re.compile(r"(con|prn|aux|nul|com[0-9]|lpt[0-9])(\..*)?\Z", re.I)


def usable(path):
    """Can this remote path be used as is, inside the project, on this system?"""
    parts = path.split("/")
    if any(p in ("", ".", "..") or p.lower() in SKIP_DIRS for p in parts):
        return False
    if os.name != "nt":
        return True
    return not any(re.search(r'[<>:"|?*\\\x00-\x1f]', p) or re.search("[\ud800-\udfff]", p) or p[-1] in " ." or RESERVED.match(p) for p in parts)


class Receiver:
    def __init__(self, project, uploaded, overwrite):
        self.project, self.uploaded, self.overwrite = os.path.realpath(project), uploaded, overwrite
        self.state = os.path.join(self.project, STATE_DIR)
        self.incoming = os.path.join(self.state, "incoming")
        self.conflict_dir = os.path.join(self.state, "conflicts", time.strftime("%Y%m%d-%H%M%S"))
        self.record = os.path.join(self.state, "received.json")
        self.received = read_json(self.record, {})  # files this tool wrote earlier may be replaced
        self.spelling = {}
        self.saved, self.conflicts = [], {}
        shutil.rmtree(self.incoming, ignore_errors=True)
        os.makedirs(self.incoming, exist_ok=True)

    def accept(self, part, data):
        """Store one part. Returns False, without touching any file, when it arrived damaged."""
        if sha256(data) != part["sha"]:
            return False
        position = 0
        for s in part["segments"]:
            block = data[position:position + s["length"]]
            position += s["length"]
            key = "log" if s.get("log") else hashlib.sha256(s["path"].encode("utf-8", "surrogatepass")).hexdigest()[:24]
            partial = os.path.join(self.incoming, f"{key}-{s['sha'][:16]}")
            with open(partial, "wb" if s["offset"] == 0 else "r+b") as f:
                f.seek(s["offset"])
                f.write(block)
            if s["offset"] + s["length"] == s["total"]:
                if sha256_file(partial) != s["sha"]:
                    raise HandoffError(f"{s.get('path', 'job.log')} does not match its checksum.")
                if s.get("log"):
                    replace(partial, os.path.join(self.state, "job.log"))
                else:
                    self.place(s["path"], partial, s["sha"])
        write_json(self.record, self.received)
        return True

    def place(self, path, partial, digest):
        target = os.path.join(self.project, *path.split("/"))
        try:
            if self.allowed(path, target, digest):
                os.makedirs(os.path.dirname(target), exist_ok=True)
                replace(partial, target)
                self.received[path] = signature(target)
                self.conflicts.pop(path, None)
                self.note(path)
                return
        except (OSError, ValueError):
            pass  # locked, too long, on another drive or otherwise refused by the file system: keep the file, just elsewhere
        name = re.sub(r"[^\w.-]", "_", path.split("/")[-1])[-80:].rstrip(".") or "file"
        spare = os.path.join(self.conflict_dir, hashlib.sha256(path.encode("utf-8", "surrogatepass")).hexdigest()[:8] + "-" + name)
        os.makedirs(self.conflict_dir, exist_ok=True)
        replace(partial, spare)
        self.conflicts[path] = spare
        self.note(path)

    def note(self, path):
        if path not in self.saved:
            self.saved.append(path)

    def allowed(self, path, target, digest):
        if not usable(path) or self.spelling.setdefault(os.path.normcase(path), path) != path:
            return False
        real = os.path.realpath(target)
        if os.path.commonpath([real, self.project]) != self.project:  # a link that leads out of the project
            return False
        if any(p.lower() in SKIP_DIRS for p in os.path.relpath(real, self.project).split(os.sep)):  # a link or short name into .git
            return False
        current = signature(target)
        if current is None or self.overwrite:
            return not os.path.isdir(target)
        if current in (self.received.get(path), self.uploaded.get(path)):
            return True
        return os.path.isfile(target) and sha256_file(target) == digest

    def close(self):
        shutil.rmtree(self.incoming, ignore_errors=True)
