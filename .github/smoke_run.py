"""CI check of `run` in a built executable, where the worker is started differently (the
frozen program runs itself again): start it, wait for its worker to come up, stop it the way
a service manager would, and check that both stopped cleanly.

  python .github/smoke_run.py dist/melbet-football
"""
import json
import os
import signal
import subprocess
import sys
import tempfile
import time

exe = os.path.abspath(sys.argv[1])
db = os.path.join(tempfile.mkdtemp(), "smoke.db")
windows = os.name == "nt"
# A league filter that matches nothing: one request to Melbet, or none if the runner can't
# reach it; the worker comes up either way.
cmd = [exe, "run", "--db", db, "--league", "^no such league$"]
child = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace",
                         creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if windows else 0)


def status():
    out = subprocess.run([exe, "status", "--db", db, "--json"], capture_output=True, text=True).stdout
    try:
        return json.loads(out)
    except ValueError:
        return {}


worker, deadline = None, time.monotonic() + 120
while time.monotonic() < deadline and child.poll() is None:
    pid = status().get("worker", {}).get("pid")
    if pid and pid != child.pid:
        worker = pid
        break
    time.sleep(2)
print(f"supervisor {child.pid}, worker {worker}")
child.send_signal(signal.CTRL_BREAK_EVENT if windows else signal.SIGTERM)
try:
    out, _ = child.communicate(timeout=90)
except subprocess.TimeoutExpired:
    child.kill()
    out, _ = child.communicate()
    sys.exit(f"`run` did not stop within 90 s of being asked to:\n{out}")
print(out)
if not worker:
    sys.exit("the worker never came up")
if child.returncode != 0:
    sys.exit(f"`run` exited with {child.returncode}, not 0")
if "] stopped" not in out:
    sys.exit("the worker did not report stopping cleanly")
print("ok: the worker came up, and both stopped cleanly")
