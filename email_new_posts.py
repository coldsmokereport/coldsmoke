"""Email newly published posts to Buttondown subscribers.

Runs in the GitHub Actions rebuild (.github/workflows/build.yml) after every
push that touches posts. For each public post (Draft off) that hasn't been
emailed yet, it sends the title, the opening paragraph, and a link to the full
post.

"Already emailed" = the slug is in email_seed.json (posts that were live before
email went on) OR some email on Buttondown already links to the post's URL.
Buttondown is the record of what was sent, so CI never commits anything and a
post can't go out twice however many times it is re-saved.

Usage:
    python email_new_posts.py                     # dry run: list what would be sent
    python email_new_posts.py --send              # send (needs BUTTONDOWN_API_KEY)
    python email_new_posts.py --check             # test the API key, show recent emails
    python email_new_posts.py --seed              # rewrite email_seed.json from current posts
    python email_new_posts.py --preview SLUG [--out FILE]   # HTML preview of one email

Frontmatter `email: false` (CMS: "Email to subscribers" off) skips a post;
switching it back on later sends it on the next build.
"""

import argparse
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

import build
import config

API = "https://api.buttondown.com/v1"
API_VERSION = "2026-04-01"      # pinned: status defaults to draft; sending needs the confirm header
SEED_PATH = config.ROOT / "email_seed.json"
MAX_PER_RUN = 3                 # more pending than this = something is off; send nothing
LIVE_WAIT_S = 480               # wait for GitHub Pages to deploy the post before emailing
USER_AGENT = "coldsmoke-email/1.0"

P_RE = re.compile(r"<p>(.*?)</p>", re.S)
IMG_RE = re.compile(r"<img\b[^>]*>", re.I)
TAG_RE = re.compile(r"<[^>]+>")


# ---------- posts ----------

def public_posts() -> list[dict]:
    """Every non-draft post, newest first, with absolute URLs in its body."""
    posts = []
    for path in sorted(config.POSTS_DIR.glob("*.md")):
        m = build.POST_FNAME_RE.match(path.name)
        if not m:
            continue
        meta, body = build.parse_markdown_file(path, base="")
        if meta.get("draft"):
            continue
        date = meta.get("date")
        if isinstance(date, str):
            date = datetime.strptime(date, "%Y-%m-%d").date()
        if date is None:
            date = datetime.strptime(m.group(1), "%Y-%m-%d").date()
        slug = m.group(2)
        posts.append({
            "slug": slug,
            "title": meta.get("title", slug.replace("-", " ").title()),
            "date": date,
            "email": meta.get("email") is not False,
            "body": build.absolutize(body, config.BASE_URL_ABS),
            "url": f"{config.BASE_URL_ABS}/posts/{urllib.parse.quote(slug)}/",   # CMS keeps non-ASCII (…, ñ) in slugs
        })
    posts.sort(key=lambda p: (p["date"], p["slug"]), reverse=True)
    return posts


OPENING_MIN_CHARS = 120   # a short lead-in line ("Update 11/19 PM:") pulls in the next paragraph
OPENING_MAX_PARAS = 3


def opening_paragraphs(body_html: str) -> list[str]:
    """Inner HTML of the post's first paragraph — plus the next one or two when
    it is only a short label line. Image-only paragraphs and embeds are skipped."""
    out, chars = [], 0
    for m in P_RE.finditer(body_html):
        inner = IMG_RE.sub("", m.group(1)).strip()
        text = html.unescape(TAG_RE.sub("", inner)).strip()
        if not text:
            continue
        out.append(inner)
        chars += len(text)
        if chars >= OPENING_MIN_CHARS or len(out) >= OPENING_MAX_PARAS:
            break
    return out


def email_body(p: dict) -> str:
    """HTML body for Buttondown. Its footer (unsubscribe, manage) is added on send."""
    # ?ref=email tags email clicks so GoatCounter shows them as referrer "email"
    # (email apps send no referrer). The bare URL stays a substring, so the
    # already-sent check in main() still matches old and new emails.
    url = html.escape(p["url"] + "?ref=email", quote=True)
    parts = [
        "<!-- buttondown-editor-mode: fancy -->",
        f'<h2><a href="{url}">{html.escape(p["title"])}</a></h2>',
        f'<p><em>{p["date"].strftime("%A, %B %-d, %Y")}</em></p>',
    ]
    parts += [f"<p>{para}</p>" for para in opening_paragraphs(p["body"])]
    parts.append(f'<p><a href="{url}"><strong>Read the rest of the post →</strong></a></p>')
    return "\n".join(parts)


def load_seed() -> set[str]:
    if not SEED_PATH.exists():
        return set()
    return set(json.loads(SEED_PATH.read_text())["slugs"])


# ---------- Buttondown API ----------

def api(method: str, url: str, key: str, payload: dict | None = None,
        confirm: bool = False):
    if not url.startswith("http"):
        url = API + url
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Authorization", f"Token {key}")
    req.add_header("X-API-Version", API_VERSION)
    req.add_header("Accept", "application/json")
    req.add_header("User-Agent", USER_AGENT)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    if confirm:   # required to actually send under API version >= 2026-04-01
        req.add_header("X-Buttondown-Live-Dangerously", "true")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read()
    except urllib.error.HTTPError as e:
        detail = e.read()[:600].decode(errors="replace")
        sys.exit(f"[email] Buttondown {method} {url} -> HTTP {e.code}: {detail}")
    return json.loads(raw) if raw else None


def buttondown_emails(key: str) -> list[dict]:
    """All emails on the account (any status). Stops the run if the reply looks wrong."""
    out, nxt = [], "/emails"
    for _ in range(100):
        page = api("GET", nxt, key)
        if not isinstance(page, dict) or not isinstance(page.get("results"), list):
            sys.exit("[email] unexpected reply from GET /emails — sending nothing "
                     f"(safety stop). Got: {str(page)[:300]}")
        out += page["results"]
        nxt = page.get("next")
        if not nxt:
            return out
    sys.exit("[email] GET /emails paged past 100 pages — sending nothing (safety stop)")


def wait_until_live(url: str, limit_s: int = LIVE_WAIT_S) -> bool:
    """Poll the post page so readers don't click through to a 404."""
    t0 = time.time()
    while True:
        try:
            req = urllib.request.Request(url, method="HEAD",
                                         headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=20) as r:
                if r.status == 200:
                    return True
        except (urllib.error.URLError, TimeoutError):
            pass
        if time.time() - t0 > limit_s:
            return False
        time.sleep(20)


# ---------- modes ----------

def pending_posts(posts: list[dict], seed: set[str]) -> list[dict]:
    todo = []
    for p in posts:
        if p["slug"] in seed:
            continue
        if not p["email"]:
            print(f"[email] skip (email: false): {p['slug']}")
            continue
        todo.append(p)
    return todo


def do_send(dry_run: bool):
    posts = public_posts()
    seed = load_seed()
    if not SEED_PATH.exists():
        sys.exit("[email] email_seed.json missing — run --seed first so old posts aren't emailed")
    todo = pending_posts(posts, seed)

    key = os.environ.get("BUTTONDOWN_API_KEY", "").strip()
    if not todo:
        print("[email] nothing new to email")
        return
    if not key:
        print(f"[email] {len(todo)} post(s) not yet emailed, but BUTTONDOWN_API_KEY "
              "is not set — skipping (email is off)")
        for p in todo:
            print(f"        {p['slug']}")
        return

    # Drop posts that some Buttondown email already links to.
    sent_bodies = [e.get("body") or "" for e in buttondown_emails(key)]
    todo = [p for p in todo if not any(p["url"] in b for b in sent_bodies)]
    if not todo:
        print("[email] nothing new to email (all already on Buttondown)")
        return
    if len(todo) > MAX_PER_RUN:
        sys.exit(f"[email] {len(todo)} posts look unsent (> {MAX_PER_RUN}) — sending "
                 "nothing. If that's wrong, re-run --seed; if right, send by hand.\n  "
                 + "\n  ".join(p["slug"] for p in todo))

    for p in sorted(todo, key=lambda p: (p["date"], p["slug"])):   # oldest first
        if dry_run:
            print(f"[email] WOULD SEND: {p['title']!r} -> {p['url']}")
            continue
        if not wait_until_live(p["url"]):
            print(f"[email] warning: {p['url']} not live after {LIVE_WAIT_S}s — sending anyway")
        resp = api("POST", "/emails", key, {
            "subject": p["title"],
            "body": email_body(p),
            "status": "about_to_send",
        }, confirm=True)
        status = (resp or {}).get("status")
        print(f"[email] sent {p['title']!r} (id {(resp or {}).get('id')}, status {status})")
        if status == "draft":
            sys.exit("[email] Buttondown saved it as a DRAFT, not sent — check the dashboard")


def do_check():
    key = os.environ.get("BUTTONDOWN_API_KEY", "").strip()
    if not key:
        sys.exit("[email] set BUTTONDOWN_API_KEY first")
    emails = buttondown_emails(key)
    print(f"[email] API key OK — {len(emails)} email(s) on the account")
    for e in emails[:5]:
        print(f"   {e.get('status')!s:14} {e.get('subject')!r}")
    if emails:
        print(f"   fields: {sorted(emails[0].keys())}")


def do_seed():
    posts = public_posts()
    SEED_PATH.write_text(json.dumps({
        "note": "Posts that were live before email went on; never emailed. "
                "Written by email_new_posts.py --seed.",
        "seeded_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "slugs": [p["slug"] for p in posts],
    }, indent=2) + "\n")
    print(f"[email] seeded {len(posts)} post(s) -> {SEED_PATH.name}")


def do_preview(slug: str, out: str):
    p = next((p for p in public_posts() if p["slug"] == slug), None)
    if p is None:
        sys.exit(f"[email] no public post with slug {slug!r}")
    page = f"""<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Email preview — {html.escape(p['title'])}</title>
<style>
 body {{ margin:0; background:#eef1f4; font:16px/1.55 Georgia, serif; color:#16222e; }}
 .meta {{ max-width:600px; margin:24px auto 0; font:13px/1.5 system-ui, sans-serif; color:#4c5a68; }}
 .mail {{ max-width:600px; margin:8px auto 40px; background:#fff; padding:28px 32px;
          border:1px solid #dde2e7; }}
 a {{ color:#1c5cab; }} h2 {{ margin:0 0 4px; font-size:24px; line-height:1.25; }}
 h2 a {{ color:#16222e; text-decoration:none; }}
 .foot {{ margin-top:28px; padding-top:12px; border-top:1px solid #e3e7ec;
          font:12px/1.5 system-ui, sans-serif; color:#8a939c; }}
</style></head><body>
<div class="meta"><b>From:</b> The Cold Smoke Report &nbsp;·&nbsp; <b>Subject:</b> {html.escape(p['title'])}</div>
<div class="mail">
{email_body(p)}
<div class="foot">(Buttondown adds its footer here: unsubscribe · manage subscription)</div>
</div></body></html>
"""
    with open(out, "w") as f:
        f.write(page)
    print(f"[email] preview -> {out}")


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--send", action="store_true", help="actually send")
    g.add_argument("--check", action="store_true", help="test the API key")
    g.add_argument("--seed", action="store_true", help="mark all current posts as handled")
    g.add_argument("--preview", metavar="SLUG", help="write an HTML preview of one email")
    ap.add_argument("--out", default="email_preview.html", help="preview output file")
    a = ap.parse_args()
    if a.check:
        do_check()
    elif a.seed:
        do_seed()
    elif a.preview:
        do_preview(a.preview, a.out)
    else:
        do_send(dry_run=not a.send)


if __name__ == "__main__":
    main()
