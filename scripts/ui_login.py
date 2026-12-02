"""One-time interactive login that saves the Smartsheet browser session for unattended runs.

Why not let Playwright launch Edge: on this managed machine Edge terminates the Playwright-launched
window when SSO sign-in completes. Instead this starts a normal Edge (own profile in auth\\edge_profile,
remote-debugging port 9222), you sign in, and the script attaches over CDP to read the session.

Usage: python scripts\\ui_login.py
Sign in in the Edge window that opens; leave it alone afterwards. Every 10 s the script checks (in a
separate tab) whether Smartsheet opens without a login redirect; then it writes
auth\\smartsheet_state.json (gitignored) and closes Edge. Re-run only when ui_extract.py exits with 3.
"""
import subprocess
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
STATE = ROOT / "auth" / "smartsheet_state.json"
PROFILE = ROOT / "auth" / "edge_profile"
EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
PORT = 9222
LOGIN_MARKERS = ("/login", "/sso", "/auth", "/mfa", "login.microsoftonline", "okta", "saml")


def probe(ctx):
    pg = ctx.new_page()
    try:
        pg.goto("https://app.smartsheet.com/b/home", wait_until="domcontentloaded", timeout=30000)
        pg.wait_for_timeout(4000)
        url = pg.url
        return url.startswith("https://app.smartsheet.com/") and not any(m in url for m in LOGIN_MARKERS)
    except Exception:
        return False
    finally:
        try:
            pg.close()
        except Exception:
            pass


def main():
    STATE.parent.mkdir(exist_ok=True)
    proc = subprocess.Popen([EDGE, f"--remote-debugging-port={PORT}", f"--user-data-dir={PROFILE}",
                             "--no-first-run", "--window-size=1824,1068",
                             "https://app.smartsheet.com/login"])
    time.sleep(8)
    ok = False
    with sync_playwright() as p:
        browser = None
        for _ in range(10):
            try:
                browser = p.chromium.connect_over_cdp(f"http://127.0.0.1:{PORT}")
                break
            except Exception:
                time.sleep(3)
        if not browser:
            print("Could not attach to Edge on port", PORT)
            return 1
        ctx = browser.contexts[0]
        start = time.time()
        while time.time() - start < 900 and not ok:
            time.sleep(10)
            try:
                ok = probe(ctx)
                print(f"probe {int(time.time() - start)}s: {'signed in' if ok else 'not yet'}; "
                      f"{len(ctx.pages)} tabs", flush=True)
            except Exception as e:
                print("browser went away:", str(e)[:80], flush=True)
                break
        if ok:
            ctx.storage_state(path=str(STATE))
            print("Saved", STATE)
        try:
            browser.new_browser_cdp_session().send("Browser.close")
        except Exception:
            pass
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
