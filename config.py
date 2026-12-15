"""Site-wide configuration for The Cold Smoke Report."""

from pathlib import Path

# ===== Identity =====
SITE_TITLE = "The Cold Smoke Report"
SITE_TAGLINE = "Snow forecasts for Bridger Bowl, Big Sky & Bozeman"
SITE_AUTHOR = "Trey"
SITE_DESCRIPTION = (
    "Daily forecast discussions, a season snowfall tracker, and deep snow "
    "climatology for southwest Montana — Bridger Bowl, Big Sky, and Bozeman."
)

# ===== URLs =====
# Served at the root of the custom domain (was /coldsmoke on github.io until 2026-10-16).
BASE_URL = ""
# Absolute URL used in the Atom feed.
BASE_URL_ABS = "https://coldsmokereport.com"
# GitHub Pages custom domain; build.py writes it to docs/CNAME. Empty = no CNAME.
CUSTOM_DOMAIN = "coldsmokereport.com"

# ===== Link previews / search =====
# Browser-tab / Google title for the homepage (link-preview cards keep SITE_TITLE).
HOME_TITLE = "Bridger Bowl & Big Sky Snow Forecast | The Cold Smoke Report"
# Permanent forecast pages: always show the newest post carrying one of `tags`.
# Evergreen text lives in pages/<slug>.md (not rendered as a plain page).
# Linked from the resort name in the sidebar's "The lookout" box.
LANDING_PAGES = [
    {"slug": "bridger-bowl-forecast", "resort": "bridger",
     "tags": ["bridger bowl", "bridger"]},
    {"slug": "big-sky-forecast", "resort": "bigsky",
     "tags": ["big sky"]},
]
# Fallback image for link-preview cards (a post uses its own first image instead).
# Regenerate with make_social_card.py.
SOCIAL_IMAGE = "assets/social-card.png"
# Google Search Console "HTML tag" verification code (just the content="..." value).
# Empty = no tag.
GOOGLE_SITE_VERIFICATION = "-B49wlRzas7Iu1hZ_PhaqBeMyuBanAkhfAszXJUmGQ0"

# ===== Comments (Disqus) =====
# Site shortname from disqus.com (Admin -> Settings -> General). Empty = comments hidden.
# (Cusdis, used until 2026-10-04, shut down its hosted service.)
DISQUS_SHORTNAME = "https-coldsmokereport-github-io-coldsmoke"

# ===== Email subscriptions (Buttondown) =====
# Buttondown newsletter username — the sidebar sign-up form posts to it.
# Empty = sign-up box hidden. Sending is done by email_new_posts.py in CI,
# switched on by the BUTTONDOWN_API_KEY repo secret.
BUTTONDOWN_USERNAME = "coldsmokereport"

# ===== Repo paths =====
ROOT = Path(__file__).resolve().parent
POSTS_DIR = ROOT / "posts"
PAGES_DIR = ROOT / "pages"
TEMPLATES_DIR = ROOT / "templates"
STATIC_DIR = ROOT / "static"
OUTPUT_DIR = ROOT / "docs"

# ===== mtnsnow pipeline sources (READ-ONLY) =====
MTNSNOW_BLOG = Path("/home/trey/mtnsnow/blog")
MTNSNOW_DERIVED = Path("/data/trey/mtnsnow/obs/derived")
MTNSNOW_FIGS = Path("/data/trey/mtnsnow/figures")

RESORTS = {
    "bridger": {"name": "Bridger Bowl", "base_ft": 6100, "summit_ft": 8700},
    "bigsky": {"name": "Big Sky", "base_ft": 7500, "summit_ft": 11166},
}

# Curated climatology figures copied into the site (source name -> caption).
CLIMO_FIGURES = [
    ("phase2/monthly_climo_bridger.png",
     "Monthly snowfall climatology at Bridger Bowl."),
    ("phase2/monthly_climo_bigsky.png",
     "Monthly snowfall climatology at Big Sky."),
    ("phase2/seasonal_totals_bridger.png",
     "Season snowfall totals at Bridger Bowl"),
    ("phase2/seasonal_totals_bigsky.png",
     "Season snowfall totals at Big Sky."),
    # Trimmed for launch simplicity (2026-07) — restore any of these later:
    # ("phase2/resort_compare.png",
    #  "Bridger Bowl vs. Big Sky: overlapping-season comparison."),
    # ("phase2/slr_monthly.png",
    #  "Snow-to-liquid ratio by month — why the cold smoke is so light."),
    # ("phase3/snow_rose.png",
    #  "Snow rose: which 700-mb wind directions deliver the goods."),
    # ("phase3/regime_snow_heatmap.png",
    #  "Snowfall odds by synoptic regime."),
    # ("phase3/regime_composites_k5.png",
    #  "The five synoptic regimes of SW Montana winters (500-mb composites)."),
]

MONTH_ORDER = [10, 11, 12, 1, 2, 3, 4, 5]  # water-year display order Oct..May
MONTH_NAMES = {10: "Oct", 11: "Nov", 12: "Dec", 1: "Jan", 2: "Feb",
               3: "Mar", 4: "Apr", 5: "May"}
