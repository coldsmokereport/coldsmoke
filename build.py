"""Static site generator for The Cold Smoke Report.

Usage:
    conda run -n snowclim python build.py [--base ''] [--skip-data]

Reads posts/*.md and pages/*.md, renders templates/ into docs/, copies static
assets and post images, refreshes the data JSON via make_data, and writes an
Atom feed and sitemap. docs/ is committed and served by GitHub Pages (main branch /docs).
"""

import argparse
import html
import json
import re
import shutil
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import mistune
import yaml
from jinja2 import Environment, FileSystemLoader, select_autoescape

import config

POST_FNAME_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})-(.+)\.md$")
FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.DOTALL)

md = mistune.create_markdown(plugins=["table", "strikethrough", "url"])

# Raw HTML in posts is escaped by mistune, except these allowlisted embeds:
#   <iframe> whose src is on a trusted host (polls, video players)
#   <video> blocks (e.g. an MP4 loop uploaded to posts/images/)
EMBED_HOSTS = ("strawpoll.com", "www.youtube.com", "www.youtube-nocookie.com",
               "player.vimeo.com")
EMBED_RE = re.compile(r"<(iframe|video)\b[^>]*>.*?</\1\s*>", re.DOTALL | re.IGNORECASE)
IFRAME_SRC_RE = re.compile(r'\bsrc\s*=\s*["\']https://([^/"\']+)/', re.IGNORECASE)


def _allowed_embed(block: str) -> bool:
    if block[1:7].lower() == "iframe":
        m = IFRAME_SRC_RE.search(block)
        return bool(m) and m.group(1).lower() in EMBED_HOSTS
    return "<script" not in block.lower() and "javascript:" not in block.lower()


def render_markdown(text: str) -> str:
    """mistune render, passing allowlisted <iframe>/<video> embeds through verbatim."""
    keep = []

    def stash(m):
        if not _allowed_embed(m.group(0)):
            return m.group(0)                        # left for mistune to escape
        keep.append(m.group(0))
        return f"\n\nCSEMBED{len(keep) - 1}X\n\n"

    out = md(EMBED_RE.sub(stash, text))
    for i, block in enumerate(keep):
        token = f"CSEMBED{i}X"
        wrapped = f'<div class="embed">{block}</div>'
        out = out.replace(f"<p>{token}</p>", wrapped).replace(token, wrapped)
    # an all-italic paragraph right after a video/poll is its caption (styled .caption in style.css)
    out = re.sub(r'(</(?:video|iframe)></div>\s*)<p><em>((?:(?!</em>).)*)</em></p>',
                 r'\1<p class="caption">\2</p>', out, flags=re.S)
    # ...and likewise right after an image that sits in its own paragraph
    out = re.sub(r'(<p><img [^>]*>\s*</p>\s*)<p><em>((?:(?!</em>).)*)</em></p>',
                 r'\1<p class="caption">\2</p>', out, flags=re.S)
    return out


def parse_markdown_file(path: Path, base: str = config.BASE_URL) -> tuple[dict, str]:
    text = path.read_text()
    meta = {}
    m = FRONTMATTER_RE.match(text)
    if m:
        meta = yaml.safe_load(m.group(1)) or {}
        text = text[m.end():]
    # %BASE% in markdown = site base URL, so posts work in local preview too
    text = text.replace("%BASE%", base)
    return meta, render_markdown(text)


# Homepage layout: newest HOME_FULL posts in full, the next HOME_COMPACT as a
# compact title/date/excerpt list, then an "Older posts" link to the archive.
HOME_FULL = 3
HOME_COMPACT = 5
EXCERPT_CHARS = 180


def make_excerpt(body_html: str, n: int = EXCERPT_CHARS) -> str:
    """Plain-text teaser from rendered HTML (embeds and tags dropped)."""
    text = EMBED_RE.sub(" ", body_html)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(re.sub(r"\s+", " ", text)).strip()
    if len(text) <= n:
        return text
    return text[:n].rsplit(" ", 1)[0].rstrip(",;:—-") + "…"


DESCRIPTION_CHARS = 200
FIRST_IMG_RE = re.compile(r'<img\b[^>]*\bsrc="([^"]+)"', re.IGNORECASE)


def abs_url(src: str) -> str:
    """Absolute URL for a site path — link-preview crawlers need full URLs."""
    if src.startswith(("http://", "https://")):
        return src
    if config.BASE_URL and src.startswith(config.BASE_URL + "/"):
        src = src[len(config.BASE_URL):]
    return f"{config.BASE_URL_ABS}/{src.lstrip('/')}"


def first_image(body_html: str) -> str:
    """First raster image in a post, for its link-preview card ('' if none)."""
    for src in FIRST_IMG_RE.findall(body_html):
        src = html.unescape(src)
        if not src.lower().endswith(".svg"):
            return abs_url(src)
    return ""


# Places named in a post's <title> come from its tags.
SEO_TITLE_MAX = 60
SEO_PLACES = (("Bridger Bowl", {"bridger bowl", "bridger"}), ("Big Sky", {"big sky"}))


def make_seo_title(meta: dict, title: str, tags: list) -> str:
    """Browser-tab / Google title. The headline on the page stays `title`.

    'Powder for days' + tags {bridger bowl, big sky, forecast}
      -> 'Powder for days — Bridger Bowl & Big Sky Snow Forecast'
    Frontmatter `seo_title:` overrides. Titles that already name a place, and
    posts with no place tag, keep the old '<title> — <site>' form.
    """
    if meta.get("seo_title"):
        return meta["seo_title"]
    tagset = {str(t).lower() for t in tags}
    places = [name for name, keys in SEO_PLACES if tagset & keys]
    low = title.lower()
    if not places or "bridger" in low or "big sky" in low:
        return f"{title} — {config.SITE_TITLE}"
    # Longest suffix that keeps the title within Google's ~60-character display,
    # stepping down: both places + Forecast -> both places -> first place.
    kinds = ["Snow Forecast", "Snow"] if "forecast" in tagset else ["Snow"]
    options = [f"{title} — {' & '.join(places)} {k}" for k in kinds]
    options += [f"{title} — {places[0]} {k}" for k in kinds] if len(places) > 1 else []
    return next((o for o in options if len(o) <= SEO_TITLE_MAX), options[-1])


def load_posts(base: str = config.BASE_URL) -> list[dict]:
    posts = []
    for path in sorted(config.POSTS_DIR.glob("*.md")):
        m = POST_FNAME_RE.match(path.name)
        if not m:
            print(f"[posts] skipping (bad filename): {path.name}")
            continue
        meta, body = parse_markdown_file(path, base)
        if meta.get("draft"):
            continue
        date = meta.get("date")
        if isinstance(date, str):
            date = datetime.strptime(date, "%Y-%m-%d").date()
        if date is None:
            date = datetime.strptime(m.group(1), "%Y-%m-%d").date()
        posts.append({
            "slug": m.group(2),
            "title": meta.get("title", m.group(2).replace("-", " ").title()),
            "date": date,
            "tags": meta.get("tags") or [],
            "seo_title": make_seo_title(meta, meta.get("title", m.group(2).replace("-", " ").title()),
                                        meta.get("tags") or []),
            "body": body,
            "excerpt": make_excerpt(body),
            # Link-preview card: frontmatter `description:` / `image:` win,
            # else the opening lines and the first image in the post.
            "description": meta.get("description")
                           or make_excerpt(body, DESCRIPTION_CHARS),
            "image": abs_url(meta["image"]) if meta.get("image")
                     else first_image(body),
        })
    posts.sort(key=lambda p: (p["date"], p["slug"]), reverse=True)
    return posts


def jinja_env(base: str) -> Environment:
    env = Environment(
        loader=FileSystemLoader(config.TEMPLATES_DIR),
        autoescape=select_autoescape(["html", "xml"]),
    )
    env.globals.update(
        base=base,
        base_abs=config.BASE_URL_ABS,
        site_title=config.SITE_TITLE,
        home_title=config.HOME_TITLE,
        site_tagline=config.SITE_TAGLINE,
        site_author=config.SITE_AUTHOR,
        site_description=config.SITE_DESCRIPTION,
        now_year=datetime.now().year,
        disqus_shortname=config.DISQUS_SHORTNAME,
        buttondown_username=config.BUTTONDOWN_USERNAME,
        social_image=abs_url(config.SOCIAL_IMAGE),
        google_site_verification=config.GOOGLE_SITE_VERIFICATION,
    )
    env.filters["datefmt"] = lambda d, f="%B %-d, %Y": d.strftime(f)
    return env


def write(path: Path, content: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)


def copy_tree(src: Path, dest: Path):
    if src.exists():
        shutil.copytree(src, dest, dirs_exist_ok=True)


def absolutize(body: str, base_abs: str) -> str:
    """Rewrite site-relative src/href to absolute URLs for the feed."""
    site_base = base_abs.rsplit("/", 1)[0] if base_abs.count("/") > 2 else base_abs
    return re.sub(r'(src|href)="(/[^"]*)"',
                  lambda m: f'{m.group(1)}="{site_base}{m.group(2)}"', body)


def build_feed(env: Environment, posts: list[dict]) -> str:
    entries = []
    for p in posts[:20]:
        entries.append({
            **p,
            "url": f"{config.BASE_URL_ABS}/posts/{p['slug']}/",
            "body_abs": absolutize(p["body"], config.BASE_URL_ABS),
            "updated": f"{p['date'].isoformat()}T12:00:00Z",
        })
    feed_updated = entries[0]["updated"] if entries else \
        datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return env.get_template("atom.xml").render(
        entries=entries, feed_updated=feed_updated, escape=html.escape)


def build_sitemap(env: Environment, posts: list[dict], page_paths: list[str],
                  dated_paths: list[tuple[str, str]] = ()) -> str:
    """Posts plus the main pages; month/tag listings are left out as duplicates."""
    latest = posts[0]["date"].isoformat() if posts else None
    urls = [{"loc": f"{config.BASE_URL_ABS}/", "lastmod": latest}]
    urls += [{"loc": f"{config.BASE_URL_ABS}/posts/{p['slug']}/",
              "lastmod": p["date"].isoformat()} for p in posts]
    urls += [{"loc": f"{config.BASE_URL_ABS}/{path}", "lastmod": lastmod}
             for path, lastmod in dated_paths]
    urls += [{"loc": f"{config.BASE_URL_ABS}/{path}", "lastmod": None}
             for path in page_paths]
    return env.get_template("sitemap.xml").render(urls=urls)


def build_site(base: str, skip_data: bool = False):
    out = config.OUTPUT_DIR
    env = jinja_env(base)
    posts = load_posts(base)

    # Refresh data JSON first so the sidebar can show live season stats.
    # Lazy import: make_data needs pandas/numpy + HPC data paths, which the
    # GitHub Actions rebuild (--skip-data) doesn't have.
    if not skip_data:
        import make_data
        make_data.make_all()
    climo = json.loads((out / "data" / "climatology.json").read_text())
    tracker = json.loads((out / "data" / "season_tracker.json").read_text())

    # Sidebar context shared by every page
    months = defaultdict(list)  # "YYYY-MM" -> posts
    tags = defaultdict(list)
    for p in posts:
        months[p["date"].strftime("%Y-%m")].append(p)
        for t in p["tags"]:
            tags[t].append(p)
    month_list = [
        {"key": k, "label": datetime.strptime(k, "%Y-%m").strftime("%B %Y"),
         "count": len(v)}
        for k, v in sorted(months.items(), reverse=True)
    ]
    tag_list = sorted(tags.items(), key=lambda kv: (-len(kv[1]), kv[0]))
    # Group months by year for the sidebar's collapsible blog-archive tree
    years = defaultdict(lambda: {"count": 0, "months": []})
    for m in month_list:
        y = m["key"][:4]
        years[y]["count"] += m["count"]
        years[y]["months"].append({**m, "name": m["label"].split()[0]})
    year_list = [{"year": y, **v} for y, v in sorted(years.items(), reverse=True)]

    # "The lookout": season-to-date snowfall vs the station median, per resort
    lookout, lk_season, lk_through = [], "", ""
    page_by_resort = {lp["resort"]: lp["slug"] for lp in config.LANDING_PAGES}
    for key, r in tracker["resorts"].items():
        cur = r["current"]
        # percent of the median season-to-date (same basis as the tracker chart)
        end_dowy = cur["start_dowy"] + len(cur["cumulative_in"]) - 1
        median_to_date = (r["bands"]["p50"][min(end_dowy, 212) - 1]
                          if cur["cumulative_in"] else 0)
        lookout.append({
            "name": r["name"],
            "page": page_by_resort.get(key),  # forecast page, linked from the name
            "total": round(cur["total_in"]),
            "pct": round(100 * cur["total_in"] / median_to_date)
                   if median_to_date else None,
        })
        wy = cur["water_year"]
        lk_season = f"{wy - 1}–{wy % 100:02d}"
        # None until the new season's first obs arrive (template says "no snow yet")
        lk_through = (datetime.strptime(cur["last_obs_date"], "%Y-%m-%d").strftime("%b %-d")
                      if cur["last_obs_date"] else None)

    sidebar = {"recent": posts[:6], "months": month_list, "years": year_list,
               "tags": [(t, len(v)) for t, v in tag_list],
               "lookout": lookout, "lk_season": lk_season,
               "lk_through": lk_through}

    # Post pages, index, archives, tags
    for p in posts:
        write(out / "posts" / p["slug"] / "index.html",
              env.get_template("post.html").render(
                  post=p, sb=sidebar, page_path=f"posts/{p['slug']}/"))
    write(out / "index.html",
          env.get_template("index.html").render(
              posts=posts[:HOME_FULL],
              more=posts[HOME_FULL:HOME_FULL + HOME_COMPACT],
              has_older=len(posts) > HOME_FULL, sb=sidebar, page_path=""))
    for mk, plist in months.items():
        label = datetime.strptime(mk, "%Y-%m").strftime("%B %Y")
        write(out / "archive" / mk / "index.html",
              env.get_template("archive.html").render(
                  heading=label, posts=plist, sb=sidebar,
                  page_path=f"archive/{mk}/"))
    write(out / "archive" / "index.html",
          env.get_template("archive.html").render(
              heading="Archive", posts=posts, sb=sidebar, show_months=True,
              page_path="archive/"))
    for t, plist in tags.items():
        write(out / "tags" / t / "index.html",
              env.get_template("archive.html").render(
                  heading=f"Tagged “{t}”", posts=plist, sb=sidebar,
                  page_path=f"tags/{t}/"))

    # Standalone pages
    page_paths = ["tracker/", "climatology/", "archive/"]
    landing_slugs = {lp["slug"] for lp in config.LANDING_PAGES}
    for path in sorted(config.PAGES_DIR.glob("*.md")):
        if path.stem in landing_slugs:  # rendered below by forecast.html
            continue
        meta, body = parse_markdown_file(path, base)
        write(out / path.stem / "index.html",
              env.get_template("page.html").render(
                  title=meta.get("title", path.stem.title()),
                  description=meta.get("description")
                              or make_excerpt(body, DESCRIPTION_CHARS),
                  body=body, sb=sidebar, page_path=f"{path.stem}/"))
        page_paths.append(f"{path.stem}/")

    # Data pages
    write(out / "tracker" / "index.html",
          env.get_template("tracker.html").render(
              tracker=tracker, sb=sidebar, page_path="tracker/"))
    write(out / "climatology" / "index.html",
          env.get_template("climatology.html").render(
              climo=climo, figures=config.CLIMO_FIGURES, sb=sidebar,
              page_path="climatology/"))

    # Permanent forecast pages (newest post with a matching tag)
    dated_paths = []
    for lp in config.LANDING_PAGES:
        keys = {t.lower() for t in lp["tags"]}
        matches = [p for p in posts if keys & {str(t).lower() for t in p["tags"]}]
        meta, body = parse_markdown_file(config.PAGES_DIR / f"{lp['slug']}.md", base)
        look = next((x for x in lookout
                     if x["name"] == tracker["resorts"][lp["resort"]]["name"]), None)
        write(out / lp["slug"] / "index.html",
              env.get_template("forecast.html").render(
                  page=meta, body=body, latest=matches[0] if matches else None,
                  earlier=matches[1:6], look=look, lp=lp,
                  resort_name=tracker["resorts"][lp["resort"]]["name"], lk_through=lk_through,
                  lk_season=lk_season, sb=sidebar, page_path=f"{lp['slug']}/"))
        dated_paths.append((f"{lp['slug']}/",
                            matches[0]["date"].isoformat() if matches else None))

    # Feed, assets, housekeeping
    write(out / "feed.xml", build_feed(env, posts))
    write(out / "sitemap.xml", build_sitemap(env, posts, page_paths, dated_paths))
    # robots.txt opts out of AI training only; search/citation bots stay allowed.
    # __usage_ai-training = draft-kelley-aipref-training-preference-signal
    no_training = ["__usage_ai-training", "GPTBot", "ClaudeBot", "Google-Extended",
                   "Applebot-Extended", "Meta-ExternalAgent", "CCBot"]
    write(out / "robots.txt",
          "# No AI training. Search, citation and linking are welcome.\n"
          + "".join(f"User-agent: {t}\n" for t in no_training)
          + "Disallow: /\n\n"
          f"User-agent: *\nDisallow: /admin/\n\nSitemap: {config.BASE_URL_ABS}/sitemap.xml\n")
    copy_tree(config.STATIC_DIR, out / "assets")
    copy_tree(config.POSTS_DIR / "images", out / "assets" / "images")
    # site_root/ = files that must sit at the site root (e.g. Search Console verification)
    copy_tree(config.ROOT / "site_root", out)
    (out / ".nojekyll").touch()
    if config.CUSTOM_DOMAIN:
        write(out / "CNAME", config.CUSTOM_DOMAIN + "\n")

    print(f"[build] {len(posts)} post(s), {len(months)} archive month(s), "
          f"{len(tags)} tag(s) -> {out}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--base", default=config.BASE_URL,
                    help="URL prefix for internal links ('' for local preview)")
    ap.add_argument("--skip-data", action="store_true",
                    help="reuse existing docs/data/*.json instead of rebuilding")
    args = ap.parse_args()
    build_site(args.base, args.skip_data)
