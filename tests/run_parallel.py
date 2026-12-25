"""Run the tests side by side: the ones that start the tool one by one, the quick ones as a group."""
import concurrent.futures
import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)


def groups():
    for suite in unittest.defaultTestLoader.loadTestsFromName("test_handoff"):
        ids = [t.id() for t in suite]
        slow = ids and ids[0].split(".")[1] in ("Runs", "Trouble", "Adoption", "LocalFiles")
        yield from ([i] for i in ids) if slow else ([ids] if ids else [])


def run(ids):
    return ids, subprocess.run([sys.executable, "-m", "unittest", *ids], cwd=HERE, capture_output=True, text=True, encoding="utf-8", errors="replace")


work = list(groups())
failed = 0
with concurrent.futures.ThreadPoolExecutor(max(2, min(8, (os.cpu_count() or 4) // 3))) as pool:
    for ids, r in pool.map(run, work):
        if r.returncode:
            failed += 1
            print(r.stderr)
print(f"{sum(map(len, work))} tests in {len(work)} groups, {failed} group(s) failed")
sys.exit(bool(failed))
