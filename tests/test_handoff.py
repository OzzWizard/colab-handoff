"""Runs the real tool against a fake Colab. No network, no Google account.

    python -m unittest discover tests
"""
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(os.path.dirname(HERE), "src")
sys.path.insert(0, SRC)

from colab_handoff import bundle, receive, remote, vm  # noqa: E402
from colab_handoff.bridge import HandoffError  # noqa: E402

WRITE = "import os,sys; os.makedirs('out',exist_ok=True); "


class Base(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.root = os.path.realpath(temp.name)
        self.project, self.fake = os.path.join(self.root, "project"), os.path.join(self.root, "fake")
        os.makedirs(self.project)
        os.makedirs(self.fake)

    def write(self, path, text="x"):
        full = os.path.join(self.project, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8", newline="") as f:
            f.write(text)
        return full

    def read(self, path):
        with open(os.path.join(self.project, path), encoding="utf-8", newline="") as f:
            return f.read()

    def exists(self, path):
        return os.path.exists(os.path.join(self.project, path))

    def vms(self, **vms):
        with open(os.path.join(self.fake, "state.json"), "w") as f:
            json.dump(dict(vms={k.replace("_", "-"): v for k, v in vms.items()}, new=0, stop=0, late=0, damaged=0, outage=0), f)

    def colab(self):
        with open(os.path.join(self.fake, "state.json")) as f:
            return json.load(f)

    def env(self, fault="", **extra):
        settings = dict(FAKE=os.path.join(HERE, "fake_colab.py"), FAKE_ROOT=self.fake.replace(os.sep, "/"), POLL=0.2, SILENCE=4, LATE=3, STOP=6, GRACE=3)
        settings.update(extra)
        return dict(os.environ, PYTHONPATH=SRC, FAKE_STATE=self.fake, FAKE_FAULT=fault, PYTHONUTF8="1",
                    **{"COLAB_HANDOFF_" + k: str(v) for k, v in settings.items()})

    def tool(self, *args, fault="", **extra):
        r = subprocess.run([sys.executable, "-m", "colab_handoff", *args], cwd=self.project, env=self.env(fault, **extra),
                           capture_output=True, text=True, encoding="utf-8", timeout=120)
        self.output = r.stdout + r.stderr
        self.assertNotIn("Traceback", self.output)
        return r.returncode

    def job(self, code, *options, where=("--gpu", "T4"), **kw):
        return self.tool("run", *where, "--download", "out", *options, "--", sys.executable, "-c", WRITE + code, **kw)


class Runs(Base):
    def test_outputs_come_back_and_vm_is_off(self):
        self.write("data/in.txt", "héllo")
        code = self.job("open('out/a.txt','w',encoding='utf-8').write(open('data/in.txt',encoding='utf-8').read()*2); print('ran ✓')", "--upload", "data")
        self.assertEqual(code, 0, self.output)
        self.assertEqual(self.read("out/a.txt"), "héllohéllo")
        self.assertIn("ran ✓", self.output)
        self.assertIn("ran ✓", self.read(".handoff/job.log"))
        self.assertEqual(self.colab()["vms"], {})
        self.assertFalse(self.exists(".handoff/vm.json"))

    def test_exit_code_and_outputs_of_failed_command(self):
        self.assertEqual(self.job("open('out/partial','w').write('kept'); sys.exit(7)"), 7, self.output)
        self.assertEqual(self.read("out/partial"), "kept")
        self.assertEqual(self.colab()["vms"], {})

    def test_cpu(self):
        self.assertEqual(self.job("open('out/a','w')", where=("--gpu", "none")), 0, self.output)

    def test_large_empty_and_many_files(self):
        code = self.job("open('out/big','wb').write(os.urandom(1000)*60000); open('out/empty','w').close(); [open(f'out/{i}.txt','w').write(str(i)) for i in range(1500)]")
        self.assertEqual(code, 0, self.output)
        self.assertEqual(os.path.getsize(os.path.join(self.project, "out/big")), 60_000_000)
        self.assertEqual(self.read("out/empty"), "")
        self.assertEqual(self.read("out/1499.txt"), "1499")

    def test_unchanged_uploads_are_not_outputs(self):
        self.write("out/old.txt", "old")
        self.assertEqual(self.job("open('out/new.txt','w').write('new')", "--upload", "out"), 0, self.output)
        self.assertIn("1 output file(s) in total", self.output)

    def test_setup_failure(self):
        if os.name == "nt":
            self.skipTest("--setup needs bash")
        self.assertEqual(self.job("open('out/a','w')", "--setup", "echo broken; exit 3"), 125)
        self.assertIn("setup command failed with exit code 3", self.output)
        self.assertFalse(self.exists("out/a"))

    def test_setup_results_are_outputs(self):
        if os.name == "nt":
            self.skipTest("--setup needs bash")
        self.write("out/in.txt", "old")
        self.assertEqual(self.job("pass", "--upload", "out", "--setup", "echo new > out/built.txt; echo changed > out/in.txt"), 0, self.output)
        self.assertEqual((self.read("out/built.txt"), self.read("out/in.txt")), ("new\n", "changed\n"))

    def test_missing_and_skipped_outputs_are_reported(self):
        self.assertEqual(self.job("open('out/a','w').write('a'); os.mkdir('out/venv'); open('out/venv/b','w')", "--download", "ouput"), 125, self.output)
        self.assertIn("--download ouput matched no file", self.output)
        self.assertIn("tool folder or link: out/venv", self.output)
        self.assertEqual(self.read("out/a"), "a")
        for glob in ("/content/x", "../x", "C:/x"):
            self.assertEqual(self.tool("run", "--gpu", "T4", "--download", glob, "--", "x"), 125)
            self.assertIn("relative to the current folder", self.output)

    def test_left_out_folders_are_named_only_when_relevant(self):
        for path in ("out/venv/c.png", "out/node_modules/d.js", "real/b.png"):
            self.write(path)
        expected = ["out/venv"]
        if os.name != "nt":  # creating links needs extra rights on Windows
            os.symlink("../real", os.path.join(self.project, "out", "run1"))
            os.symlink("..", os.path.join(self.project, "real", "loop"))
            expected.insert(0, "out/run1")
        outputs = remote.Outputs(self.root, self.project, ["out/**/*.png"], 1000, 0)
        self.assertEqual(list(outputs.left_out()), expected)

    def test_leftover_writer_cannot_keep_the_vm_busy(self):
        writer = "import time,os; end=time.time()+40\nwhile time.time()<end: open('out/big','wb').write(os.urandom(1000)*20000)"
        start = time.time()
        code = self.job(f"import subprocess,time; subprocess.Popen([sys.executable,'-c',{writer!r}],start_new_session=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL); time.sleep(3)")
        self.assertEqual(code, 0, self.output)
        self.assertLess(time.time() - start, 35)
        self.assertIn("Still being written", self.output)

    def test_shell_line(self):
        if os.name == "nt":
            self.skipTest("needs bash")
        self.assertEqual(self.tool("run", "--gpu", "T4", "--download", "*.txt", "--", "echo one > a.txt && sleep 60 & echo two > b.txt"), 0, self.output)
        self.assertEqual(self.read("b.txt"), "two\n")

    def test_stall_and_time_limit_keep_outputs(self):
        for option in (("--stall", "3"), ("--time-limit", "0.05")):
            with self.subTest(option):
                self.assertEqual(self.job("open('out/a','w').write('a'); import time; time.sleep(60)", *option), 125)
                self.assertIn("The command was stopped", self.output)
                self.assertEqual(self.read("out/a"), "a")
                self.assertEqual(self.colab()["vms"], {})


class Adoption(Base):
    def test_adopts_only_the_named_vm(self):
        self.vms(ep_mine=["?", "L4"], ep_other=["?", "T4"])
        self.assertEqual(self.job("open('out/a','w').write('a')", where=("--adopt", "ep-mine")), 0, self.output)
        self.assertEqual(self.colab()["vms"], {"ep-other": ["?", "T4"]})
        self.assertEqual(self.colab()["new"], 0)

    def test_without_endpoint_it_only_lists(self):
        self.vms(ep_mine=["?", "L4"])
        self.assertEqual(self.tool("run", "--adopt"), 125)
        self.assertIn("L4: --adopt ep-mine", self.output)
        self.assertEqual(self.colab()["stop"], 0)

    def test_failed_adoption_leaves_vm_alone(self):
        self.vms(ep_mine=["?", "L4"])
        self.assertEqual(self.job("pass", where=("--adopt", "ep-mine"), fault="adopt_fails"), 125)
        self.assertIn("was not touched", self.output)
        self.assertEqual((self.colab()["stop"], len(self.colab()["vms"])), (0, 1))

    def test_too_few_units_leaves_vm_alone(self):
        self.vms(ep_mine=["?", "L4"])
        self.assertEqual(self.job("pass", "--min-units", "60", where=("--adopt", "ep-mine")), 125)
        self.assertIn("was not touched", self.output)
        self.assertEqual(self.colab()["stop"], 0)


    def test_min_units_needs_a_readable_balance(self):
        self.assertEqual(self.job("pass", "--min-units", "1", fault="no_usage"), 125)
        self.assertIn("--min-units cannot be checked", self.output)

    def test_adopted_vm_that_fails_the_check_is_stopped(self):
        self.vms(ep_mine=["?", "L4"])
        self.assertEqual(self.job("pass", where=("--adopt", "ep-mine"), fault="adopt_mismatch"), 125)
        self.assertIn("The VM is off", self.output)
        self.assertNotIn("was not touched", self.output)
        self.assertEqual(self.colab()["vms"], {})


class Trouble(Base):
    def test_damaged_part_is_fetched_again(self):
        self.assertEqual(self.job("open('out/a','w').write('a')", fault="damaged_once"), 0, self.output)
        self.assertEqual(self.read("out/a"), "a")

    def test_always_damaged_part_never_lands(self):
        self.assertEqual(self.job("open('out/a','w').write('a')", fault="always_damaged"), 125)
        self.assertFalse(self.exists("out/a"))
        self.assertEqual(self.colab()["vms"], {})

    def test_dropped_connection_does_not_lose_the_job(self):
        self.assertEqual(self.job("import time; time.sleep(2); open('out/a','w').write('a')", fault="connection_drops", SILENCE=20), 0, self.output)
        self.assertEqual(self.read("out/a"), "a")

    def test_vm_is_stopped_when(self):
        for fault, message in dict(remote_dies="No sign of life", name_lost="No sign of life", wrong_gpu="Asked for T4", outage=None).items():
            with self.subTest(fault):
                self.assertEqual(self.job("open('out/a','w')", "--overwrite", fault=fault), 125 if message else 0, self.output)
                self.assertIn(message or "The VM is off", self.output)
                self.assertEqual(self.colab()["vms"], {})

    def test_no_gpu_available(self):
        self.assertEqual(self.job("pass", fault="no_gpu"), 125)
        self.assertIn("503", self.output)
        self.assertFalse(self.exists(".handoff/vm.json"))

    def test_late_vm_is_reported_not_stopped(self):
        self.assertEqual(self.job("pass", fault="late_vm"), 125)
        self.assertIn("stop --endpoint ep-late", self.output)
        self.assertEqual(self.colab()["stop"], 0)
        self.assertEqual(self.tool("stop", "--endpoint", "ep-late"), 0, self.output)
        self.assertEqual(self.colab()["vms"], {})

    def test_unconfirmed_stop_fails_and_is_remembered(self):
        self.assertEqual(self.job("open('out/a','w').write('a')", fault="never_stops"), 125)
        self.assertIn("COULD NOT CONFIRM", self.output)
        self.assertEqual(self.job("pass"), 125)
        self.assertIn("previous VM", self.output)
        self.assertEqual(self.tool("stop"), 0, self.output)
        self.assertEqual(self.colab()["vms"], {})

    def test_empty_list_is_not_trusted(self):
        self.vms(ep_x=["?", "T4"])
        self.assertEqual(self.tool("stop", fault="empty_list", LATE=1), 125)

    def test_login_missing(self):
        self.assertEqual(self.tool("check", fault="no_login"), 125)
        self.assertEqual(self.job("pass", fault="no_login"), 125)

    def test_unknown_usage_format_still_works(self):
        self.assertEqual(self.job("open('out/a','w').write('a')", fault="no_usage"), 0, self.output)

    def test_closed_output_does_not_skip_the_shutdown(self):
        p = subprocess.Popen([sys.executable, "-m", "colab_handoff", "run", "--gpu", "T4", "--", sys.executable, "-c", "import time; print('go'); time.sleep(2); print('more')"],
                             cwd=self.project, env=self.env(), stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        for line in p.stdout:
            if line.strip() == b"go":
                break
        p.stdout.close()
        self.assertEqual(p.wait(60), 0)
        self.assertEqual((self.colab()["vms"], self.colab()["stop"]), ({}, 1))

    def test_exit_code_survives_closed_stdout_and_stderr(self):
        self.write("out/a", "mine")  # the conflict warning is printed after the reader has gone
        code = WRITE + "import time; print('go'); time.sleep(2); open('out/a','w').write('b'); sys.exit(7)"
        p = subprocess.Popen([sys.executable, "-m", "colab_handoff", "run", "--gpu", "T4", "--download", "out", "--", sys.executable, "-c", code],
                             cwd=self.project, env=self.env(), stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        for line in p.stdout:
            if line.strip() == b"go":
                break
        p.stdout.close()
        self.assertEqual(p.wait(60), 7)

    def test_signal_during_a_print_does_not_cancel_the_shutdown(self):
        machine = vm.VM(self.project)

        class Interrupted:
            def write(self, text):
                signal.raise_signal(signal.SIGINT)
                raise RuntimeError("reentrant call")

            flush = write

        with machine.shielded(), unittest.mock.patch("sys.stdout", Interrupted()):
            vm.say("Shutting the VM down...")
        self.assertGreaterEqual(machine.presses, 1)

    def test_stop_after_the_tool_was_killed(self):
        p = subprocess.Popen([sys.executable, "-m", "colab_handoff", "run", "--gpu", "T4", "--", sys.executable, "-c", "import time; print('go'); time.sleep(8)"],
                             cwd=self.project, env=self.env(), stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        for line in p.stdout:
            if line.strip() == b"go":
                break
        self.assertEqual(self.tool("stop"), 125)
        self.assertIn("Another colab-handoff command is running", self.output)
        p.kill()
        p.wait()
        p.stdout.close()
        self.assertEqual(len(self.colab()["vms"]), 1)
        self.assertEqual(self.tool("stop"), 0, self.output)
        self.assertEqual(self.colab()["vms"], {})

    def test_two_signals_at_once(self):
        if os.name == "nt":
            self.skipTest("Windows has no SIGTERM delivery")
        for _ in range(4):
            p = subprocess.Popen([sys.executable, "-m", "colab_handoff", "run", "--gpu", "T4", "--", sys.executable, "-c", "import time; print('go'); time.sleep(60)"],
                                 cwd=self.project, env=self.env(), stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            for line in p.stdout:
                if line.strip() == b"go":
                    break
            p.send_signal(signal.SIGINT)
            p.send_signal(signal.SIGTERM)
            output = p.stdout.read().decode()
            p.stdout.close()
            self.assertEqual((p.wait(60), self.colab()["vms"]), (130, {}), output)

    def test_sigterm_does_not_cut_the_shutdown_short(self):
        if os.name == "nt":
            self.skipTest("Windows has no SIGTERM delivery")
        p = subprocess.Popen([sys.executable, "-m", "colab_handoff", "run", "--gpu", "T4", "--", "true"], cwd=self.project,
                             env=self.env("never_stops"), stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self.addCleanup(p.stdout.close)
        for line in p.stdout:
            if b"Not off yet" in line:
                break
        p.terminate()
        output = p.stdout.read().decode()
        self.assertEqual(p.wait(60), 125, output)
        self.assertIn("COULD NOT CONFIRM", output)

    def test_interrupt_stops_the_vm(self):
        flags = dict(creationflags=subprocess.CREATE_NEW_PROCESS_GROUP) if os.name == "nt" else dict(start_new_session=True)
        p = subprocess.Popen([sys.executable, "-m", "colab_handoff", "run", "--gpu", "T4", "--", sys.executable, "-c", "import time; print('go'); time.sleep(60)"],
                             cwd=self.project, env=self.env(), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **flags)
        self.addCleanup(p.stdout.close)
        for line in p.stdout:
            if line.strip() == b"go":
                break
        if os.name == "nt":
            p.send_signal(signal.CTRL_BREAK_EVENT)
        else:
            os.killpg(p.pid, signal.SIGINT)
        output = p.stdout.read().decode()
        self.assertEqual(p.wait(60), 130, output)
        self.assertEqual(self.colab()["vms"], {})


class LocalFiles(Base):
    def test_existing_local_file_is_not_overwritten(self):
        self.write("out/a", "mine")
        self.assertEqual(self.job("open('out/a','w').write('theirs')"), 0, self.output)
        self.assertEqual(self.read("out/a"), "mine")
        folder = os.path.join(self.project, ".handoff", "conflicts")
        run = os.path.join(folder, os.listdir(folder)[0])
        with open(os.path.join(run, os.listdir(run)[0])) as f:
            self.assertEqual(f.read(), "theirs")
        self.assertEqual(self.job("open('out/a','w').write('theirs')", "--overwrite"), 0, self.output)
        self.assertEqual(self.read("out/a"), "theirs")

    def test_own_earlier_output_is_replaced_until_edited(self):
        self.job("open('out/a','w').write('1')")
        self.job("open('out/a','w').write('22')")
        self.assertEqual(self.read("out/a"), "22")
        self.write("out/a", "edited")
        self.job("open('out/a','w').write('333')")
        self.assertEqual(self.read("out/a"), "edited")

    def test_unusable_remote_names(self):
        for path in ("../x", "/etc/x", "a//b", "a/../../x", ".git/hooks/pre-commit", ".GIT/hooks/pre-commit", ".Handoff/vm.json"):
            self.assertFalse(receive.usable(path), path)
        self.assertTrue(receive.usable("out/a b.png"))
        if os.name == "nt":
            for path in ("C:/x", "out/a:b", "out/con.txt", "out/a.", "a\\..\\b"):
                self.assertFalse(receive.usable(path), path)

    def test_other_drive_goes_to_conflicts(self):
        r = receive.Receiver(self.project, {}, False)
        digest = receive.sha256(b"a")
        with unittest.mock.patch("os.path.commonpath", side_effect=ValueError("different drives")):
            self.assertTrue(r.accept(dict(sha=digest, segments=[dict(path="out/a", offset=0, length=1, total=1, sha=digest)]), b"a"))
        self.assertIn("out/a", r.conflicts)

    def test_name_that_is_not_unicode(self):
        if os.name == "nt":  # such a name cannot be created here, so hand it over directly
            r = receive.Receiver(self.project, {}, False)
            digest = receive.sha256(b"a")
            self.assertTrue(r.accept(dict(sha=digest, segments=[dict(path="caf\udce9", offset=0, length=1, total=1, sha=digest)]), b"a"))
            self.assertEqual(len(r.conflicts), 1)
        else:
            self.assertEqual(self.job("open(b'out/caf\\xe9','w').write('a'); open('out/b','w').write('b')"), 0, self.output)
            self.assertTrue(os.path.exists(os.path.join(self.project, "out").encode() + b"/caf\xe9"))

    def test_names_that_differ_only_in_case(self):
        r = receive.Receiver(self.project, {}, False)
        for name in ("A.txt", "a.txt"):
            data = name.encode()
            digest = receive.sha256(data)
            self.assertTrue(r.accept(dict(sha=digest, segments=[dict(path=name, offset=0, length=5, total=5, sha=digest)]), data))
        self.assertEqual(self.read("A.txt"), "A.txt")
        self.assertEqual(len(r.conflicts), 1 if os.name == "nt" else 0)


class Upload(Base):
    def test_secrets_and_tool_folders_stay_home(self):
        for path in (".env", ".envrc", ".env-prod", ".ENV.x", "k/.env/key", "sub/.env.local", ".git/config", "sub/__pycache__/x.pyc", "sub/ok.py"):
            self.write(path)
        files, secrets = bundle.collect(self.project, ["."])
        self.assertEqual(sorted(files), ["sub/ok.py"])
        self.assertEqual(secrets, [".ENV.x", ".env", ".env-prod", ".envrc", "k/.env/", "sub/.env.local"])
        self.assertEqual(sorted(bundle.collect(self.project, [".env"])[0]), [".env"])

    def test_outside_or_missing_path(self):
        for path in ("..", "../fake", "missing"):
            with self.assertRaises(HandoffError):
                bundle.collect(self.project, [path])

    def test_disk_spelling_wins(self):
        self.write("Data/In.txt")
        if os.path.exists(os.path.join(self.project, "data")):
            self.assertEqual(list(bundle.collect(self.project, ["data"])[0]), ["Data/In.txt"])
            self.assertEqual(list(bundle.collect(self.project, ["data/in.TXT"])[0]), ["Data/In.txt"])

    def test_dry_run_needs_no_connection(self):
        self.write("a.py")
        self.assertEqual(self.tool("run", "--dry-run", "--upload", ".", "--", "python", "a.py", fault="no_login"), 0, self.output)
        self.assertIn("a.py", self.output)


class Globs(unittest.TestCase):
    def test_patterns(self):
        for glob, path, expected in [
            ("out", "out/a/b.png", True), ("out/", "out/a", True), ("out", "output/a", False), ("./out", "out/a", True),
            ("*.txt", "a.txt", True), ("*.txt", "b/a.txt", False), ("**/*.txt", "a.txt", True), ("**/*.txt", "b/c/a.txt", True),
            ("out/**/*.png", "out/x/y.png", True), ("out/**", "out/x/y", True), (".", "x/y", True), ("a?.b", "ab.b", True), ("a.b", "axb", False),
            ("out\\*.png", "out/a.png", True),
        ]:
            self.assertEqual(bool(remote.pattern(glob).match(path)), expected, (glob, path))


if __name__ == "__main__":
    unittest.main()
