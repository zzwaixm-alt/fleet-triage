"""Optional browser acceptance test for the default synthetic pair. No WebDriver."""
import base64
import hashlib
from html import escape
import os
import re
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
PAGE = ROOT / "artifacts" / "workbench" / "index.html"
PROFILE = ROOT / ".local" / "tmp"
CHROME = Path(os.environ.get("FLEET_CHROME", r"C:\Program Files\Google\Chrome\Application\chrome.exe"))


def instrument(html, code):
    """Keep original CSP hashes intact. Authorize the fixed test harness in a temporary copy."""
    signature = base64.b64encode(hashlib.sha256(code.encode()).digest()).decode()
    return html.replace("script-src ", f"script-src 'sha256-{signature}' ", 1).replace(
        "</body>", f"<script>{code}</script></body>")


def chrome(page, profile, width, mode):
    flags = ["--headless", "--no-first-run", "--no-default-browser-check", "--disable-default-apps",
             "--disable-background-networking", "--disable-sync", "--disable-breakpad",
             "--disable-crash-reporter", "--disable-component-update", "--disable-extensions",
             "--disable-gpu", "--no-pings", "--host-resolver-rules=MAP * ~NOTFOUND",
             f"--user-data-dir={profile}", f"--disk-cache-dir={profile / 'cache'}",
             f"--window-size={width},1080"]
    env = dict(os.environ, CHROME_LOG_FILE=str(profile.parent / "chrome.log"),
               CHROME_USER_DATA_DIR=str(profile), CHROME_HEADLESS="1")
    return subprocess.run([CHROME, *flags, mode, page.as_uri()], env=env, cwd=ROOT, timeout=50,
                          capture_output=True, check=True, creationflags=subprocess.CREATE_NO_WINDOW)


def main():
    if Path(os.environ["TEMP"]).resolve() != PROFILE or not CHROME.is_file():
        raise RuntimeError("Run through scripts/run.ps1 with an installed Chrome or FLEET_CHROME")
    html = PAGE.read_text(encoding="utf-8")
    script = (ROOT / "tests" / "workbench_browser.js").read_text(encoding="utf-8")
    with TemporaryDirectory(dir=PROFILE, prefix="wb-ui-") as scratch:
        path = Path(scratch)
        page = path / "check.html"
        tested = instrument(html, script)
        for width in (1440, 390):
            # Desktop Chrome enforces a minimum window width. Give the page a true 390px viewport.
            document = tested
            if width == 390:
                document = ('<!doctype html><meta charset="utf-8"><iframe width="390" height="1080" '
                            f'srcdoc="{escape(tested)}"></iframe><script>'
                            'window.onload=()=>document.body.replaceChildren(document.querySelector('
                            '"iframe").contentDocument.querySelector("output"));</script>')
            page.write_bytes(document.encode())
            result = chrome(page, path / str(width), width, "--dump-dom")
            output = result.stdout.decode("utf-8", errors="replace")
            status = re.search(r"<output>([^<]*)</output>", output)
            if not status or not status[1].startswith("PASS "):
                raise RuntimeError(status[1] if status else "Browser test did not run")
            if width == 390 and not status[1].endswith("at 390px"):
                raise RuntimeError("Expected 390px viewport")
            print(status[1])


if __name__ == "__main__":
    main()
