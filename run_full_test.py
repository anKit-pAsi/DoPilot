import ast
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PYTHON = sys.executable
SAFE_ENV = {"HOME": os.path.expanduser("~"), "PATH": os.environ.get("PATH", "")}

results = []

def report(name, passed, detail=""):
    status = "PASS" if passed else "FAIL"
    results.append((name, status))
    print(f"[{status}] {name}" + (f" ? {detail}" if detail else ""))

def skip(name, detail):
    results.append((name, "SKIP"))
    print(f"[SKIP] {name} ? {detail}")

def run_command(name, command, cwd=None):
    try:
        result = subprocess.run(
            command,
            cwd=cwd or ROOT,
            env=SAFE_ENV,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=180,
        )
        if result.stdout:
            print(result.stdout.rstrip())
        report(name, result.returncode == 0)
    except Exception as exc:
        report(name, False, type(exc).__name__)

print("\n========== INKLUR FULL TEST ==========\n")
print("Test folder:", ROOT)

# 1. Required project files
required = [
    "backend/app.py",
    "backend/test_run.py",
    "backend/automation_engine.py",
    "backend/connect_gmail.py",
    "backend/gmail_engine.py",
    "backend/inbox_queue.py",
    "backend/website_discovery.py",
    "index.html",
    "script.js",
    "style.css",
    "requirements.txt",
]

missing = [name for name in required if not (ROOT / name).is_file()]
report("Required project files", not missing,
       "Missing: " + ", ".join(missing) if missing else "All present")

# 2. Existing automated test suite
run_command(
    "Automated test suite",
    [PYTHON, "-m", "unittest", "backend.test_run", "-q"],
)

# 3. Installed dependency consistency
run_command("Python dependency check", [PYTHON, "-m", "pip", "check"])

# 4. Backend import and HTTP smoke test
http_test = r'''
from threading import Thread
from urllib.request import urlopen
from werkzeug.serving import make_server
import app

server = make_server("127.0.0.1", 0, app.app)
thread = Thread(target=server.serve_forever, daemon=True)

try:
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"

    for path in ("/", "/api/health"):
        with urlopen(base + path, timeout=10) as response:
            print(f"{path}: HTTP {response.status}")
            if response.status != 200:
                raise RuntimeError("Unexpected HTTP status")
            response.read()

    print("Backend import and HTTP checks successful.")
finally:
    server.shutdown()
    thread.join(timeout=5)
    server.server_close()
'''
run_command(
    "Backend import and HTTP smoke test",
    [PYTHON, "-c", http_test],
    cwd=ROOT / "backend",
)

# 5. Chromium browser launch
browser_test = r'''
from playwright.sync_api import sync_playwright

with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    print("Chromium version:", browser.version)
    browser.close()

print("Chromium launch and close successful.")
'''
run_command(
    "Playwright Chromium test",
    [PYTHON, "-c", browser_test],
)

# 6. Frontend JavaScript syntax, when Node.js exists
node = shutil.which("node")
if node:
    run_command("Frontend JavaScript syntax", [node, "--check", "script.js"])
else:
    skip("Frontend JavaScript syntax", "Node.js is not installed")

# 7. Inventory checks
try:
    test_tree = ast.parse((ROOT / "backend/test_run.py").read_text(errors="replace"))
    test_count = sum(
        isinstance(n, ast.FunctionDef) and n.name.startswith("test_")
        for n in ast.walk(test_tree)
    )
    report("Test inventory", test_count > 0, f"{test_count} test methods")

    app_tree = ast.parse((ROOT / "backend/app.py").read_text(errors="replace"))
    routes = set()
    for node in ast.walk(app_tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for dec in node.decorator_list:
                if isinstance(dec, ast.Call):
                    func = dec.func
                    if isinstance(func, ast.Attribute) and func.attr in (
                        "route", "get", "post", "put", "delete"
                    ):
                        if dec.args and isinstance(dec.args[0], ast.Constant):
                            routes.add(dec.args[0].value)
    report("Flask route inventory", len(routes) > 0, f"{len(routes)} routes")
except Exception as exc:
    report("Code inventory", False, type(exc).__name__)

# 8. Configuration template and live external integrations
if (ROOT / ".env.example").is_file():
    report("Environment template presence", True)
else:
    skip("Environment template presence", ".env.example is not in staged copy")

skip(
    "Live Gemini / OpenRouter / Tavily / Gmail integration",
    "Requires separately configured credentials, network and/or OAuth consent",
)

print("\n========== FINAL SUMMARY ==========")
for name, status in results:
    print(f"{status:4} | {name}")

passed = sum(status == "PASS" for _, status in results)
failed = sum(status == "FAIL" for _, status in results)
skipped = sum(status == "SKIP" for _, status in results)

print(f"\nPASS: {passed} | FAIL: {failed} | SKIP: {skipped}")

if failed:
    print("OVERALL RESULT: FAIL")
    sys.exit(1)

print("OVERALL RESULT: AUTOMATED CHECKS PASSED")
print("Note: SKIP items are not verified.")
