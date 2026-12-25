"""Runs on the Colab VM. The local side uploads this file and starts it.

It unpacks the project, runs the command, and publishes finished output files as
checksummed parts of limited size. Only a few parts wait on disk at a time; each
one is deleted once the local side confirms it.
"""
import codecs
import collections
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import zipfile

HEARTBEAT = "\u2060"  # invisible; keeps the connection busy, removed by the local side
SKIP_DIRS = {".handoff", ".git", ".hg", ".svn", ".venv", "venv", "node_modules", "__pycache__"}
MAX_WAITING = 8  # published parts that are not confirmed yet
MAX_SEGMENTS = 1000


def pattern(glob):
    """* and ? stay inside one folder, ** crosses folders. A plain folder name means everything in it."""
    glob = glob.replace("\\", "/").strip("/")
    while glob.startswith("./"):
        glob = glob[2:]
    out, i = "", 0
    while i < len(glob):
        if glob.startswith("**/", i):
            out, i = out + "(?:.*/)?", i + 3
        elif glob.startswith("**", i):
            out, i = out + ".*", i + 2
        else:
            out += {"*": "[^/]*", "?": "[^/]"}.get(glob[i], re.escape(glob[i]))
            i += 1
    return re.compile("(?:" + (".*" if glob in ("", ".") else out + "(?:/.*)?") + r")\Z", re.S)


def signature(path):
    s = os.stat(path)
    return s.st_size, s.st_mtime_ns


class Outputs:
    """Finds new or changed files and turns them into parts."""

    def __init__(self, root, project, globs, part_size, settle):
        self.root, self.project, self.part_size, self.settle = root, project, part_size, settle
        self.patterns = [pattern(g) for g in globs]
        self.queue, self.queued_bytes = collections.deque(), 0
        self.seen, self.stages = {}, 0
        self.final = None  # files still to send after the command has ended
        self.matched, self.skipped = set(), set()
        self.sent = dict(self.matching())  # files that came with the upload are not outputs

    def matching(self):
        for folder, dirs, names in os.walk(self.project):
            for d in dirs:
                path = os.path.relpath(os.path.join(folder, d), self.project).replace(os.sep, "/")
                if (d in SKIP_DIRS and d != "__pycache__" or os.path.islink(os.path.join(folder, d))):
                    self.skipped.add(path)
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
            for name in names:
                full = os.path.join(folder, name)
                path = os.path.relpath(full, self.project).replace(os.sep, "/")
                hits = [i for i, p in enumerate(self.patterns) if p.match(path)]
                self.matched.update(hits)
                if hits:
                    try:
                        if os.path.isfile(full):
                            yield path, signature(full)
                    except OSError:
                        pass  # deleted meanwhile

    def left_out(self):
        """Tool folders and linked folders that hold files the user asked for."""
        for top in sorted(self.skipped):
            visited = set()
            for folder, dirs, names in os.walk(os.path.join(self.project, top), followlinks=True):
                real = os.path.realpath(folder)
                if real in visited:  # links can form a loop
                    dirs[:] = []
                    continue
                visited.add(real)
                inside = os.path.relpath(folder, self.project).replace(os.sep, "/")
                if any(p.match(f"{inside}/{name}") for name in names for p in self.patterns):
                    yield top
                    break

    def scan(self, final):
        """Queue finished files. A file counts as finished when it has stopped changing, or the command has ended.

        After the command has ended there is one list, and every file on it is sent once. Otherwise a
        leftover process that keeps writing would keep the VM busy for ever.
        """
        if final:
            if self.final is None:
                self.final = collections.deque((p, s) for p, s in self.matching() if self.sent.get(p) != s)
            while self.final and self.queued_bytes < self.part_size:
                path, sig = self.final.popleft()
                self.add(os.path.join(self.project, path), dict(path=path), sig, True)
            return
        for path, sig in list(self.matching()):
            if self.sent.get(path) == sig:
                continue
            stable = self.seen.get(path) == sig and time.time() - sig[1] / 1e9 > self.settle
            self.seen[path] = sig
            if stable and self.queued_bytes < self.part_size:
                self.add(os.path.join(self.project, path), dict(path=path), sig, False)

    def add(self, full, meta, sig, final):
        self.stages += 1
        stage = os.path.join(self.root, f"stage-{self.stages}")
        try:
            shutil.copyfile(full, stage)
            if signature(full) != sig and not final:  # written to while we copied it, wait for the next scan
                return os.remove(stage)
        except OSError:
            if os.path.exists(stage):
                os.remove(stage)
            if os.path.exists(full):
                raise
            return None
        digest = hashlib.sha256()
        with open(stage, "rb") as f:
            while block := f.read(2 ** 20):
                digest.update(block)
        total = os.path.getsize(stage)
        for offset in range(0, max(total, 1), self.part_size):
            length = min(self.part_size, total - offset)
            self.queue.append((stage, dict(meta, offset=offset, length=length, total=total, sha=digest.hexdigest())))
        self.queued_bytes += total
        if "path" in meta:
            self.sent[meta["path"]] = sig
        return None

    def build(self, target):
        """Write queued segments into one part file."""
        segments, size = [], 0
        with open(target, "wb") as out:
            while self.queue and len(segments) < MAX_SEGMENTS:
                stage, segment = self.queue[0]
                if segments and size + segment["length"] > self.part_size:
                    break
                self.queue.popleft()
                with open(stage, "rb") as f:
                    f.seek(segment["offset"])
                    out.write(f.read(segment["length"]))
                segments.append(segment)
                size += segment["length"]
                self.queued_bytes -= segment["length"]
                if segment["offset"] + segment["length"] == segment["total"]:
                    os.remove(stage)
        with open(target, "rb") as f:
            return dict(sha=hashlib.sha256(f.read()).hexdigest(), segments=segments)


class Job:
    def __init__(self, root, grace):
        self.root, self.grace = os.path.abspath(root), grace
        self.out = os.path.join(self.root, "out")
        os.makedirs(self.out, exist_ok=True)
        self.log = os.path.join(self.root, "job.log")
        self.lock = threading.Lock()
        self.status = dict(phase="starting", done=False, error=None, exit_code=None, warnings=[], missing=False, beat=0, parts=[])
        self.next_part, self.last_publish, self.last_output = 0, time.time(), time.time()
        self.last_ack = time.time()
        self.report()

    def report(self, **changes):
        with self.lock:
            self.status.update(changes)
            self.status["beat"] += 1
            path = os.path.join(self.out, "status.json")
            with open(path + ".tmp", "w", encoding="utf-8") as f:
                json.dump(self.status, f)
            for attempt in range(40):  # only Windows test runs need the retry
                try:
                    os.replace(path + ".tmp", path)
                    break
                except PermissionError:
                    time.sleep(0.05)

    def unpack(self, chunks, digest):
        self.report(phase="unpacking")
        archive = os.path.join(self.root, "bundle.zip")
        actual = hashlib.sha256()
        with open(archive, "wb") as out:
            for i in range(chunks):
                part = os.path.join(self.root, f"bundle-{i:04d}.bin")
                with open(part, "rb") as f:
                    data = f.read()
                actual.update(data)
                out.write(data)
                os.remove(part)
        if actual.hexdigest() != digest:
            raise RuntimeError("The upload arrived damaged.")
        with zipfile.ZipFile(archive) as z:
            z.extractall(self.root)
        os.remove(archive)
        with open(os.path.join(self.root, "job.json"), encoding="utf-8") as f:
            self.job = json.load(f)
        self.project = os.path.join(self.root, "project")
        os.makedirs(self.project, exist_ok=True)

    def check_gpu(self):
        if not self.job["need_gpu"]:
            return
        r = subprocess.run(["nvidia-smi", "-L"], capture_output=True, text=True)
        if r.returncode or "GPU" not in r.stdout:
            raise RuntimeError("The VM cannot see its GPU (nvidia-smi failed). The command was not started.")

    def copy_output(self, pipe):
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        with open(self.log, "ab") as log:
            while data := os.read(pipe.fileno(), 65536):
                self.last_output = time.time()
                log.write(data)
                log.flush()
                sys.stdout.write(decoder.decode(data))
                sys.stdout.flush()

    def execute(self, argv, tick):
        """Run one command until it ends, goes silent for too long, or reaches the time limit."""
        env = dict(os.environ, PYTHONUNBUFFERED="1", MPLBACKEND="Agg")  # Colab's own backend only works in notebooks
        p = subprocess.Popen(argv, cwd=self.project, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, start_new_session=os.name != "nt")
        reader = threading.Thread(target=self.copy_output, args=(p.stdout,), daemon=True)
        reader.start()
        self.last_output = time.time()
        try:
            while p.poll() is None:
                try:
                    p.wait(self.job["poll"])
                except subprocess.TimeoutExpired:
                    pass
                tick()
                quiet = time.time() - max(self.last_output, self.last_publish)
                if p.poll() is None and self.job["stall"] and quiet > self.job["stall"]:
                    raise RuntimeError(f"No output and no new files for {self.job['stall']:g} seconds. The command was stopped.")
                if p.poll() is None and self.deadline and time.time() > self.deadline:
                    raise RuntimeError("The time limit was reached. The command was stopped.")
        finally:
            self.kill(p)
        reader.join(5)  # a background child may keep the pipe open, do not wait for it
        return p.returncode

    @staticmethod
    def kill(p):
        """Stop the whole process group, including children the command left behind."""
        if os.name == "nt":
            if p.poll() is None:
                p.kill()
        else:
            running = p.poll() is None
            for sig in (signal.SIGTERM, signal.SIGKILL):
                try:
                    os.killpg(p.pid, sig)
                except ProcessLookupError:
                    break
                if running and sig == signal.SIGTERM:
                    try:
                        p.wait(10)
                    except subprocess.TimeoutExpired:
                        pass
        p.wait()

    def confirmations(self):
        """Forget the parts that the local side has saved."""
        path = os.path.join(self.root, "ack.json")
        try:
            self.last_ack = max(self.last_ack, os.path.getmtime(path))
            with open(path, encoding="utf-8") as f:
                saved = json.load(f)["saved"]
        except (OSError, ValueError, KeyError):
            return
        done = [p for p in self.status["parts"] if p["number"] < saved]
        if done:
            self.report(parts=[p for p in self.status["parts"] if p["number"] >= saved])
            for p in done:
                try:
                    os.remove(os.path.join(self.out, p["name"]))
                except OSError:
                    pass

    def publish(self):
        name = f"part-{self.next_part:06d}.bin"
        part = self.outputs.build(os.path.join(self.out, name))
        part.update(name=name, number=self.next_part)
        self.next_part += 1
        self.last_publish = time.time()
        self.report(parts=[*self.status["parts"], part])

    def tick(self):
        """Called while the command runs."""
        self.confirmations()
        if len(self.status["parts"]) >= MAX_WAITING:
            return
        self.outputs.scan(final=False)
        full = self.outputs.queued_bytes >= self.job["part_size"]
        if self.outputs.queue and (full or time.time() - self.last_publish > self.job["interval"]):
            self.publish()

    def deliver(self):
        """Publish everything that is left, as fast as the local side confirms it."""
        self.report(phase="delivering")
        self.last_ack, log_added = time.time(), False
        while True:
            self.confirmations()
            if len(self.status["parts"]) < MAX_WAITING:
                if not self.outputs.queue:
                    self.outputs.scan(final=True)
                if not self.outputs.queue and not log_added:
                    log_added = True
                    if os.path.exists(self.log):
                        self.outputs.add(self.log, dict(log=True), signature(self.log), True)
                if not self.outputs.queue:
                    return
                self.publish()
            elif time.time() - self.last_ack > self.grace:
                raise RuntimeError("The local side stopped collecting outputs.")
            else:
                time.sleep(min(self.job["poll"], 2))

    def gaps(self):
        """What the user asked for but does not get."""
        if not self.outputs:
            return {}
        time.sleep(1)  # long enough to notice a process that is still writing
        changing = [p for p, sig in self.outputs.matching() if self.outputs.sent.get(p) != sig]
        missing = [g for i, g in enumerate(self.job["download"]) if i not in self.outputs.matched]
        warnings = [f"--download {g} matched no file." for g in missing]
        warnings += [f"Not brought back, tool folder or link: {p}" for p in list(self.outputs.left_out())[:20]]
        warnings += [f"Still being written after the command ended, may be incomplete: {p}" for p in changing[:20]]
        return dict(warnings=warnings, missing=bool(missing))

    def hold(self):
        """The local side normally shuts the VM down now. If it has disappeared, do it from here."""
        end = time.time() + self.grace
        while time.time() < end:
            time.sleep(min(self.grace, 2))
            self.confirmations()
            end = max(end, self.last_ack + self.grace)
        try:
            from google.colab import runtime
        except ImportError:
            return
        runtime.unassign()

    def run(self, chunks, digest):
        self.outputs = None
        error = None
        try:
            self.unpack(chunks, digest)
            self.deadline = time.time() + self.job["time_limit"] if self.job["time_limit"] else None
            self.outputs = Outputs(self.root, self.project, self.job["download"], self.job["part_size"], self.job["settle"])
            self.check_gpu()
            if self.job["setup"]:
                self.report(phase="setup")
                code = self.execute(["bash", "-c", self.job["setup"]], lambda: None)
                if code:
                    raise RuntimeError(f"The setup command failed with exit code {code}.")
            self.report(phase="running")
            self.report(exit_code=self.execute(self.job["command"], self.tick))
        except BaseException as e:
            error = str(e) or type(e).__name__
        try:
            if self.outputs:
                self.deliver()
        except BaseException as e:
            error = f"{error} " if error else ""
            error += f"Delivery failed: {e or type(e).__name__}"
        self.report(phase="finished", done=True, error=error, **self.gaps())


def main(root, chunks, digest, grace=900):
    job = Job(root, grace)
    stop = threading.Event()

    def beat():
        while not stop.wait(15):
            job.report()
            sys.stdout.write(HEARTBEAT)
            sys.stdout.flush()

    threading.Thread(target=beat, daemon=True).start()
    try:
        job.run(chunks, digest)
        job.hold()
    finally:
        stop.set()
