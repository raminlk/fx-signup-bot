#!/usr/bin/env python3
"""Firefox/Mozilla account signup bot.

Automates: temp mailbox (maildrop.cc) -> accounts.firefox.com signup ->
email confirmation code -> saved credentials.

Captcha note: Fastly's bot challenge is NOT solvable by OCR/Whisper reliably.
A persistent Chromium profile keeps the solved-challenge cookie, so the
challenge only asks for a code again when that cookie expires — the script
then saves the captcha image, prints its path and waits for you to type it.

Usage:
    python fx_signup_bot.py                 # create an account
    python fx_signup_bot.py --password X    # pick your own password
"""
import argparse
import json
import os
import random
import re
import secrets
import string
import sys
import time
import urllib.request

from playwright.sync_api import sync_playwright

HERE = os.path.dirname(os.path.abspath(__file__))
PROFILE = os.path.join(HERE, "fx_bot_profile")
OUT = os.path.join(HERE, "fx_bot_accounts.jsonl")
MAILDROP = "https://api.maildrop.cc/graphql"
CHROME = os.environ.get("CHROME_PATH") or ("/usr/bin/chromium" if os.path.exists("/usr/bin/chromium") else None)


# ---------------------------------------------------------------- temp mailbox
def maildrop_get(mailbox: str) -> list:
    q = '{ inbox(mailbox: "%s") { id headerfrom subject date html } }' % mailbox
    req = urllib.request.Request(
        MAILDROP,
        data=json.dumps({"query": q}).encode(),
        headers={"Content-Type": "application/json"},
    )
    data = json.loads(urllib.request.urlopen(req, timeout=30).read().decode())
    if "errors" in data:
        raise RuntimeError("maildrop: %s" % data["errors"])
    return data.get("data", {}).get("inbox") or []


def new_address() -> tuple:
    tag = "fx" + "".join(random.choices(string.ascii_lowercase + string.digits, k=8))
    return tag + "@maildrop.cc", tag


def wait_for_code(mailbox: str, timeout=90) -> str:
    end = time.time() + timeout
    while time.time() < end:
        for m in maildrop_get(mailbox):
            hay = "%s %s" % (m.get("subject") or "", m.get("html") or "")
            codes = re.findall(r"\b(\d{6})\b", hay)
            if codes:
                return codes[0]
        time.sleep(3)
    raise TimeoutError("no confirmation code in mailbox")


def strong_password() -> str:
    alphabet = string.ascii_letters + string.digits
    body = "".join(secrets.choice(alphabet) for _ in range(12))
    return "Fx" + body + "!9"


# ------------------------------------------------------------------------ flow
def land_on_email_entry(page, log, tries=3):
    """Make sure the email input is visible; walk back from the
    'remembered account' sign-in page if the profile redirects there."""
    for _ in range(tries):
        if page.locator("input[name=email]").count():
            return True
        if "Client Challenge" in page.title():
            return False
        clicked = False
        for label in ("Use a different account", "Sign out"):
            clicked = page.evaluate("""(label) => {
                const el = Array.from(document.querySelectorAll('button,a')).find(
                    e => (e.textContent || '').trim() === label ||
                         (e.getAttribute('aria-label') || '').includes(label));
                if (el) { el.click(); return true; }
                return false;
            }""", label)
            if clicked:
                log("clicked:", label)
                page.wait_for_timeout(4000)
                break
        if page.locator("input[name=email]").count():
            return True
        if not clicked:
            page.goto("https://accounts.firefox.com/signup", wait_until="domcontentloaded", timeout=90000)
            page.wait_for_timeout(3000)
    return page.locator("input[name=email]").count() > 0


def wait_until(page, fn, timeout_s=30, step_ms=500):
    end = time.time() + timeout_s
    while time.time() < end:
        try:
            if fn():
                return True
        except Exception:
            pass
        page.wait_for_timeout(step_ms)
    return False


def make_account(password=None, headless=True, captcha_solver=None, log_fn=None, proxy=None):
    address, mailbox = new_address()
    password = password or strong_password()
    log = lambda *a: print("[bot]", *a, flush=True)

    with sync_playwright() as p:
        kw = {}
        if proxy:
            kw["proxy"] = {"server": proxy if "://" in proxy else "http://" + proxy}
        ctx = p.chromium.launch_persistent_context(
            PROFILE,
            headless=headless,
            viewport={"width": 1280, "height": 900},
            args=["--no-sandbox", "--disable-blink-features=AutomationControlled"],
            **({"executable_path": CHROME} if CHROME else {}),
            **kw,
        )
        page = ctx.new_page()
        for attempt in range(3):
            try:
                page.goto("https://accounts.firefox.com/signup",
                          wait_until="domcontentloaded", timeout=90000)
                break
            except Exception as e:
                log("goto failed (attempt %d): %s" % (attempt + 1, str(e)[:90]))
                page.wait_for_timeout(3000)
        wait_until(page, lambda: page.locator("input[name=email]").count() > 0
                   or "Client Challenge" in page.title(), 45)

        # if the persistent profile remembers the previous account, pick
        # "Use a different account" so we land on the email entry page
        land_on_email_entry(page, log)

        # --- 1. captcha challenge (only when the cookie is missing/expired)
        for attempt in range(5):
            if "Client Challenge" not in page.title():
                break
            log("captcha challenge shown (attempt %d)" % (attempt + 1))
            page.wait_for_selector("#captchaImage", timeout=45000)
            src = page.eval_on_selector("#captchaImage", "el => el.src")
            img_path = os.path.join(HERE, "captcha_last.jpg")
            import base64
            open(img_path, "wb").write(base64.b64decode(src.split(",", 1)[1]))
            if captcha_solver is not None:
                code = (captcha_solver(img_path) or "").strip()
            else:
                print("\nکپچا ذخیره شد در:", img_path, flush=True)
                code = ""
                while not code:
                    code = input("کد کپچا را وارد کنید: ").strip()
            page.fill("#capInput", code)
            page.click("#capSubmit")
            wait_until(page, lambda: "Client Challenge" not in page.title(), 15)
            if "Client Challenge" in page.title():
                err = page.inner_text("body")[:300].replace("\n", " | ")
                log("rejected, page says:", err)
        if "Client Challenge" in page.title():
            raise RuntimeError("captcha rejected 5 times")

        # after the challenge, the profile may redirect to the "remembered
        # account" sign-in page — walk back to the email entry form
        land_on_email_entry(page, log)

        # --- 2. email entry page
        if not page.locator("input[name=email]").count():
            raise RuntimeError("no email form: %s | %s | %s" % (
                page.url, page.title(), page.inner_text("body")[:160].replace("\n", " ")))
        page.fill("input[name=email]", address)
        page.evaluate("document.querySelector('form').requestSubmit()")
        wait_until(page, lambda: page.locator("input[name=newPassword]").count() > 0
                   or "blocked for security" in page.inner_text("body"), 25)
        log("email submitted:", address)

        body = page.inner_text("body")
        if "blocked for security reasons" in body:
            raise RuntimeError("email domain blocked by Mozilla, use another mailbox")

        # --- 3. password page
        if page.locator("input[name=newPassword]").count() == 0:
            raise RuntimeError("unexpected page after email: %s | %s" % (
                page.url, body[:160].replace("\n", " ")))
        page.fill("input[name=newPassword]", password)
        page.evaluate("document.querySelector('form').requestSubmit()")
        wait_until(page, lambda: page.locator("input[name=code]").count() > 0
                   or "too many times" in page.inner_text("body"), 25)
        log("password set")

        body = page.inner_text("body")
        if "too many times" in body:
            raise RuntimeError(
                'RATE_LIMIT: Mozilla says "You have tried too many times. Please try again in a day."')

        # --- 4. confirmation code
        if "confirm_signup_code" not in page.url and page.locator("input[name=code]").count() == 0:
            raise RuntimeError("unexpected page after password: %s | %s | %s" % (
                page.url, page.title(), page.inner_text("body")[:200].replace("\n", " ")))

        code = wait_for_code(mailbox)
        log("confirmation code received")
        page.fill("input[name=code]", code)
        page.evaluate("document.querySelector('form').requestSubmit()")
        wait_until(page, lambda: "Account confirmed successfully" in page.inner_text("body")
                   or "/settings" in page.url, 25)
        log("confirmed page:", page.url)

        body_now = page.inner_text("body")
        ok = ("Account confirmed successfully" in body_now) or ("/settings" in page.url)
        if not ok:
            raise RuntimeError("account not confirmed: %s | %s" % (page.url, page.title()))

        acct = {
            "email": address,
            "password": password,
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "mailbox": mailbox,
        }
        with open(OUT, "a") as f:
            f.write(json.dumps(acct) + "\n")
        log("DONE", json.dumps(acct))
        ctx.close()
        return acct


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--password")
    ap.add_argument("--headless", action="store_true", default=True)
    args = ap.parse_args()
    acct = make_account(password=args.password, headless=args.headless)
    print("\nACCOUNT:", acct["email"], "/", acct["password"])


if __name__ == "__main__":
    main()
