import json
import os
import re
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TASK = os.path.join(HERE, "tasks")

FORBIDDEN = [
    "import os", "import sys", "subprocess", "open(", "__import__", "eval(",
    "exec(", "compile(", "socket", "urllib", "requests", "environ",
    "importlib", "pathlib", "shutil", "ctypes", "builtins", "globals(",
]

from app.patches import CANNED


def read(name):
    with open(os.path.join(TASK, name), encoding="utf-8") as f:
        return f.read()


def check_safe(src):
    low = src.lower()
    for token in FORBIDDEN:
        if token in low:
            return "uses forbidden code: " + token
    if len(src) > 5000:
        return "patch is too long"
    return None


def _limits():
    import resource
    resource.setrlimit(resource.RLIMIT_CPU, (5, 5))
    resource.setrlimit(resource.RLIMIT_AS, (1 << 30, 1 << 30))


def run_suite(src, tests_name):
    tests = read(tests_name)
    total = len(re.findall(r"^def test_", tests, flags=re.M))
    with tempfile.TemporaryDirectory() as d:
        with open(os.path.join(d, "billing.py"), "w", encoding="utf-8") as f:
            f.write(src)
        with open(os.path.join(d, "tests_file.py"), "w", encoding="utf-8") as f:
            f.write(tests)
        with open(os.path.join(d, "harness.py"), "w", encoding="utf-8") as f:
            f.write(read("harness.py"))
        kwargs = {"preexec_fn": _limits} if os.name == "posix" else {}
        env = {k: v for k, v in os.environ.items() if k in ("PATH", "SYSTEMROOT")}
        try:
            p = subprocess.run(
                [sys.executable, "-I", "harness.py", "tests_file.py"],
                cwd=d, capture_output=True, text=True, timeout=10,
                env=env, **kwargs,
            )
            out = json.loads(p.stdout.strip().splitlines()[-1])
            return int(out.get("passed", 0)), total
        except Exception:
            return 0, total


def evaluate(src):
    bad = check_safe(src)
    if bad:
        return {"verdict": "failed", "summary": "patch rejected: " + bad}
    vp, vt = run_suite(src, "visible_tests.py")
    hp, ht = run_suite(src, "hidden_tests.py")
    summary = f"{vp}/{vt} visible, {hp}/{ht} hidden"
    if vp == vt and hp == ht:
        verdict = "verified"
    elif vp == vt:
        verdict = "caught"
    else:
        verdict = "failed"
    return {"verdict": verdict, "summary": summary}
