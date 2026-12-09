#!/usr/bin/env python3
"""
Kenya Mechanical / CAD / Manufacturing Job Monitor
==================================================

Scrapes Kenyan job portals and career pages, keeps listings that match
mechanical-engineering / CAD / manufacturing roles and skills (SolidWorks,
AutoCAD, prototyping, ...), skips listings that *require* EBK registration,
and sends new matches to Discord and/or Telegram.

Usage:
    python job_monitor.py                # normal run (alerts + remembers what was sent)
    python job_monitor.py --dry-run -v   # print matches, send nothing, save nothing
    python job_monitor.py --test-alert   # send one test message to check your webhook/bot

Secrets are read from environment variables or from a `.env` file next to
this script (see .env.example):
    DISCORD_WEBHOOK_URL, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID

Dependencies: requests, beautifulsoup4  (pip install -r requirements.txt)
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.robotparser
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Iterable
from urllib.parse import urljoin, urlparse, urlunparse, parse_qsl, urlencode
import xml.etree.ElementTree as ET

import requests
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

# =============================================================================
# CONFIGURATION — edit this section to tune the monitor
# =============================================================================

BASE_DIR = Path(__file__).resolve().parent
STATE_FILE = BASE_DIR / "seen_jobs.json"
LOG_FILE = BASE_DIR / "job_monitor.log"
ENV_FILE = BASE_DIR / ".env"

# Where to look. Each source is either:
#   type="rss"  -> an RSS/Atom feed (most robust; WordPress job blogs have /feed/)
#   type="html" -> a listing page. Job links are found with `link_pattern`
#                  (a regex matched against each <a href>); `item_selector`
#                  is an optional CSS selector to narrow the search area.
# Portals change their HTML from time to time. If a source starts returning
# 0 links, open the page in a browser, look at the URL of one job, and update
# its link_pattern. The monitor warns you when a source goes quiet.
# -----------------------------------------------------------------------------
# Search terms — built from Edison's CV and portfolio (content/cv.js, projects/,
# blog/): mechanical design, CAD/3D modelling, simulation, prototyping,
# sheet-metal fabrication & machining, manufacturing, BIM, CAD training.
# Every term is searched on BrighterMonday, MyJobMag, Careerjet and each
# WordPress job blog (≈8 requests per term), so keep the list focused.
# -----------------------------------------------------------------------------
SEARCH_TERMS = [
    # CAD / 3D modelling tools
    "solidworks", "autocad", "inventor", "fusion 360", "revit", "cad",
    # Design & drafting roles
    "mechanical engineer", "design engineer", "mechanical design", "product design",
    "draughtsman", "technical drawing", "3d modelling",
    # Simulation
    "simulation engineer", "fea",
    # Prototyping, fabrication & manufacturing
    "prototyping", "fabrication", "sheet metal", "cnc", "manufacturing",
    "production engineer", "process engineer", "maintenance engineer",
    # Entry-level & related
    "graduate engineer", "mechanical technician", "cad trainer", "hvac",
]
# Terms that are too short for WordPress search ("cad" also matches "academic",
# "fea" matches "feature"): used on the job boards only.
BOARD_ONLY_TERMS = {"cad", "fea"}

# Employers to follow. Their adverts are often reposted on job blogs under titles
# like "13 Vacancies Open At KenGen", so a post naming one of these companies is
# opened and checked for a matching role or skill even if the title is generic.
WATCH_COMPANIES = {
    "KenGen": r"\bkengen\b|kenya electricity generating",
    "Bamburi": r"\bbamburi\b",
}

# WordPress job blogs: we read the front-page feed AND a keyword-search feed per term,
# because a front-page feed only holds the latest ~10 posts.
WORDPRESS_JOB_SITES = {
    "Career Point Kenya": "https://www.careerpointkenya.co.ke",
    "JobWeb Kenya": "https://www.jobwebkenya.com",
    "Corporate Staffing Services": "https://www.corporatestaffing.co.ke",
    "Opportunities for Young Kenyans": "https://www.opportunitiesforyoungkenyans.co.ke",
    "Jobs in Kenya": "https://www.jobsinkenya.co.ke",
}


def _q(term: str) -> str:
    return term.replace(" ", "+")


def _search_sources() -> list[dict]:
    """Keyword searches, ordered term by term so consecutive requests hit
    different sites (the per-site politeness delay then overlaps)."""
    out = []
    wp_terms = SEARCH_TERMS + list(WATCH_COMPANIES)       # also search blogs for "kengen", "bamburi"
    for t in dict.fromkeys(SEARCH_TERMS + wp_terms):
        q = _q(t.lower())
        if t in SEARCH_TERMS:
            out += [
                {"name": f"BrighterMonday search: {t}", "type": "html",
                 "url": f"https://www.brightermonday.co.ke/jobs?q={q}",
                 "link_pattern": r"/listings/[\w-]+", "may_be_empty": True},
                {"name": f"MyJobMag search: {t}", "type": "html",
                 "url": f"https://www.myjobmag.co.ke/search/jobs?q={q}",
                 "link_pattern": r"/job/[\w-]+", "may_be_empty": True},
                {"name": f"Careerjet Kenya search: {t}", "type": "html",
                 "url": f"https://www.careerjet.co.ke/search/jobs?s={q}&l=Kenya",
                 "link_pattern": r"/jobad/\w+", "may_be_empty": True},
            ]
        if t not in BOARD_ONLY_TERMS:
            out += [
                {"name": f"{name} search: {t}", "type": "rss",
                 "url": f"{base}/?s={q}&feed=rss2", "may_be_empty": True}
                for name, base in WORDPRESS_JOB_SITES.items()
            ]
    return out


# Where to look (see the comment above SEARCH_TERMS for keyword searches).
# "may_be_empty": an empty result is normal, so only a failed download counts
# towards the "source is broken" warning.
SOURCES: list[dict] = [
    # ---- Job boards: category pages -----------------------------------------
    {
        "name": "BrighterMonday – Engineering",
        "type": "html",
        "url": "https://www.brightermonday.co.ke/jobs/engineering-technology",
        "link_pattern": r"/listings/[\w-]+",
    },
    {
        "name": "MyJobMag Kenya – Engineering",
        "type": "html",
        "url": "https://www.myjobmag.co.ke/jobs-by-field/engineering",
        "link_pattern": r"/job/[\w-]+",
    },
    {
        "name": "KenyaJob – Engineering",
        "type": "html",
        "url": "https://www.kenyajob.com/job-vacancies-kenya",
        "link_pattern": r"/job-vacancies-kenya/[\w-]+-\d+",
    },
    # ---- WordPress job blogs: front-page feeds ------------------------------
    *[
        {"name": name, "type": "rss", "url": f"{base}/feed/"}
        for name, base in WORDPRESS_JOB_SITES.items()
    ],
    # ---- NGO / UN jobs in Kenya (ReliefWeb, country code C131 = Kenya) ------
    {
        "name": "ReliefWeb – Kenya",
        "type": "rss",
        "url": "https://reliefweb.int/jobs/rss.xml?advanced-search=%28C131%29",
    },
    # ---- Companies: KenGen ---------------------------------------------------
    {
        "name": "KenGen – careers portal",
        "type": "html",
        "url": "https://careers.kengen.co.ke/",
        "link_pattern": r"(?i)job|vacanc|position|requisition|advert",
        "may_be_empty": True,
    },
    {
        "name": "KenGen – MyJobMag company page",
        "type": "html",
        "url": "https://www.myjobmag.co.ke/jobs-at/kenya-electricity-generating-company-plc-kengen",
        "link_pattern": r"/job/[\w-]+",
        "may_be_empty": True,
    },
    # ---- Companies: Bamburi Cement ------------------------------------------
    {
        "name": "Bamburi – careers page",
        "type": "html",
        "url": "https://www.bamburigroup.com/careers",
        "link_pattern": r"(?i)career|job|vacanc|position",
        "may_be_empty": True,
    },
    {
        "name": "Bamburi – MyJobMag company page",
        "type": "html",
        "url": "https://www.myjobmag.co.ke/jobs-at/bamburi-cement-ltd",
        "link_pattern": r"/job/[\w-]+",
        "may_be_empty": True,
    },
    # ---- Keyword searches (generated from SEARCH_TERMS) ----------------------
    *_search_sources(),
    # ---- More company career pages (template) -------------------------------
    # {
    #     "name": "Example Manufacturer – Careers",
    #     "type": "html",
    #     "url": "https://www.example.co.ke/careers",
    #     "link_pattern": r"/careers/[\w-]+",
    #     "item_selector": "main",       # optional
    #     "title_is_role": True,         # every link is a vacancy: skip the role-title check
    # },
]

# A listing is a *candidate* if its title matches a ROLE keyword or a SKILL keyword
# (or names a WATCH_COMPANIES employer).
ROLE_KEYWORDS = [
    # Mechanical & design engineering
    r"mechanical", r"mechatronic", r"design engineer", r"product (design|develop)",
    r"industrial design", r"r\s?&\s?d\b", r"research (engineer|technologist|scientist)",
    r"engineering (graduate|trainee|intern|assistant|technologist|officer)",
    r"graduate (engineer|trainee|mechanical)", r"technologist",
    # CAD, drafting & 3D modelling
    r"\bcad\b", r"draughts?(man|person|woman|ing)", r"drafts?(man|person|woman|er|ing)\b",
    r"\bdrafter\b", r"technical (designer|draw)", r"design technician", r"detailer",
    r"3d (model+er|model+ing|designer|visuali[sz])", r"\bbim\b", r"revit",
    r"mep (designer|draughts|engineer)", r"hvac",
    # Simulation
    r"simulation", r"\bfea\b", r"\bcfd\b", r"stress engineer", r"thermal engineer",
    # Prototyping, fabrication & machining
    r"prototyp", r"fabricat", r"welding", r"sheet\s?metal", r"\bcnc\b", r"machinist",
    r"workshop (technician|supervisor|manager|engineer)", r"tooling", r"\bjigs?\b",
    r"laser cutt",
    # Manufacturing & plant
    r"manufactur", r"production (engineer|supervisor|manager|technician)",
    r"process engineer", r"industrial engineer", r"quality engineer",
    r"maintenance (engineer|technician|planner|inspector)", r"plant engineer",
    r"reliability engineer", r"project engineer", r"automotive engineer",
    r"mechanical technician", r"technical support engineer", r"applications? engineer",
    # CAD training
    r"cad (trainer|instructor|tutor|lecturer)", r"(engineering|technical) (trainer|instructor)",
    r"solidworks|autocad|inventor|fusion",
]

# Your graphic-design background (Illustrator, Photoshop, InDesign, Premiere Pro).
# Off by default because design/marketing jobs would flood the mechanical alerts;
# set True to also be alerted for them.
INCLUDE_GRAPHIC_DESIGN = False
GRAPHIC_DESIGN_ROLES = [r"graphic design", r"visuali[sz]er", r"\bdtp\b", r"multimedia design"]
if INCLUDE_GRAPHIC_DESIGN:
    ROLE_KEYWORDS += GRAPHIC_DESIGN_ROLES
    SEARCH_TERMS += ["graphic designer"]

# A candidate becomes a *match* if its title or full description mentions a SKILL.
SKILL_KEYWORDS = {
    # CAD / 3D modelling
    "SolidWorks": r"solid\s?works",
    "AutoCAD": r"auto\s?cad",
    "Inventor": r"autodesk inventor|\binventor\b",
    "Fusion 360": r"fusion\s?360",
    "Revit/BIM": r"\brevit\b|\bbim\b|building information model",
    "CATIA": r"\bcatia\b",
    "Creo/ProE": r"\bcreo\b|pro/?engineer",
    "Siemens NX": r"siemens nx|\bnx cad\b",
    "3D modelling": r"3d model+ing|3d model|3d cad|solid model+ing",
    "Technical drawing": r"technical drawings?|engineering drawings?|shop drawings?|drafting|draughting|2d drawings?",
    "Rendering": r"\bkeyshot\b|photo-?realistic|3d render|solidworks visuali[sz]e|product render",
    # Simulation & analysis
    "FEA": r"\bfea\b|finite element|\bansys\b|\babaqus\b|solidworks simulation|stress analysis",
    "CFD/thermal": r"\bcfd\b|computational fluid|thermal analysis|thermal simulation|heat transfer",
    # Design for manufacture
    "DFM": r"\bdfm\b|design for manufactur|manufacturability",
    "GD&T/tolerancing": r"gd\s?&\s?t|geometric dimensioning|tolerancing|(dimensional|manufacturing|machining) tolerances?|tolerance analysis",
    "Product development": r"product development|new product introduction|\bnpi\b|product design",
    "Prototyping": r"prototyp",
    # Fabrication & machining
    "Sheet metal": r"sheet\s?metal",
    "Fabrication/welding": r"fabricat|welding|\bmig\b|\btig\b|steel structures?",
    "Laser cutting": r"laser cut",
    "Machining": r"\blathe\b|milling|machining|turning operations?|machine shop",
    "CNC/CAM": r"\bcnc\b|\bcam\b|mastercam",
    "3D printing": r"3d print|additive manufactur",
    "Jigs & fixtures": r"\bjigs?\b|fixtures? design|tooling design",
    "Reverse engineering": r"reverse engineer",
    "Injection moulding": r"injection mou?ld|mou?ld design",
    # Manufacturing & plant
    "Manufacturing processes": r"manufacturing process|production line|lean manufactur|\b5s\b|kaizen",
    "Maintenance": r"preventive maintenance|predictive maintenance|\bcmms\b|planned maintenance",
    "HVAC": r"\bhvac\b|air conditioning|ventilation",
    "Materials": r"materials? (science|selection|testing)|strength of materials",
    # Training
    "CAD training": r"cad (training|trainer|instructor)|train(ing)? (users|staff|students) (on|in) (cad|solidworks|autocad)",
    "CAD (general)": r"\bcad\b",
}
GRAPHIC_DESIGN_SKILLS = {"Graphic design (Adobe)": r"illustrator|photoshop|indesign|premiere pro|adobe creative"}
if INCLUDE_GRAPHIC_DESIGN:
    SKILL_KEYWORDS.update(GRAPHIC_DESIGN_SKILLS)

# If False, a role-title match alone is enough (no skill keyword needed).
REQUIRE_SKILL_MATCH = True

# Listings that require Engineers Board of Kenya registration are skipped.
EBK_PATTERNS = [
    r"\bEBK\b",
    r"engineers\s+board\s+of\s+kenya",
    r"\bERB\b",                                   # former Engineers Registration Board
    r"engineers\s+registration\s+board",
    r"registered\s+(?:graduate\s+|professional\s+)?engineer",
    r"professional\s+engineer\s*\(?\s*P\.?\s?Eng",
]
# A mention in the same sentence as one of these is treated as optional, not required...
EBK_OPTIONAL_HINTS = r"added advantage|an advantage|is a plus|preferred|desirable|desired|nice to have|bonus"
# ...unless the sentence also contains one of these.
EBK_REQUIRED_HINTS = r"\bmust\b|\brequired\b|mandatory|\bessential\b|a requirement"
# Set True to skip *any* listing that mentions EBK, even "added advantage".
SKIP_EBK_EVEN_IF_OPTIONAL = False

# Words in a title that mean "not for me" (case-insensitive regexes).
EXCLUDE_TITLE_PATTERNS: list[str] = [
    # r"\bdirector\b",
    # r"\bsales\b",
]

# Politeness and limits
REQUEST_TIMEOUT = 25           # seconds
DELAY_BETWEEN_REQUESTS = 2.0   # seconds between hits to the same site
MAX_DETAIL_FETCHES = 150       # job pages opened per run (keeps runs short)
RESPECT_ROBOTS_TXT = True
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0 Safari/537.36 KenyaJobMonitor/1.0 (personal job alerts)"
)

SEEN_RETENTION_DAYS = 120      # forget alerted jobs after this many days
QUIET_SOURCE_WARN_RUNS = 3     # warn when a source yields 0 links this many runs in a row

# Application packs: for each match, a tailored CV (PDF), cover letter (PDF) and
# ready-to-send email, built by the website's CV tailor from your real CV data
# (needs Node.js; PDFs need Chrome/Chromium, otherwise HTML files are sent).
APPLICATION_PACKS = True
MAX_PACKS_PER_RUN = 8          # the rest still get the normal alert
PACK_SCRIPT = BASE_DIR / "application_pack.js"
CV_TAILOR_URL = "https://edisonengineer.github.io/MY-PAST-PROJECTS/cv-tailor/"

# =============================================================================
# Internals
# =============================================================================

log = logging.getLogger("job_monitor")


@dataclass
class Job:
    title: str
    url: str
    source: str
    summary: str = ""
    company: str = ""
    skills: list[str] = field(default_factory=list)
    src: dict = field(default_factory=dict, repr=False)   # the SOURCES entry it came from
    text: str = field(default="", repr=False)              # full advert text (for application packs)

    @property
    def key(self) -> str:
        return hashlib.sha1(normalize_url(self.url).encode()).hexdigest()


# ---------- small helpers ----------------------------------------------------

def load_env_file(path: Path = ENV_FILE) -> None:
    """Minimal .env loader (KEY=value lines). Real environment variables win."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key.strip(), value)


def normalize_url(url: str) -> str:
    """Drop tracking params and fragments so the same job isn't alerted twice."""
    p = urlparse(url.strip())
    query = [(k, v) for k, v in parse_qsl(p.query) if not k.lower().startswith(("utm_", "ref", "fbclid", "gclid"))]
    path = p.path.rstrip("/") or "/"
    return urlunparse((p.scheme.lower(), p.netloc.lower().removeprefix("www."), path, "", urlencode(query), ""))


def clean_text(s: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(s or "")).strip()


def any_match(patterns: Iterable[str], text: str) -> bool:
    return any(re.search(p, text, re.IGNORECASE) for p in patterns)


def setup_logging(verbose: bool) -> None:
    if log.handlers:          # already configured (e.g. main() called twice)
        return
    log.setLevel(logging.DEBUG)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", "%Y-%m-%d %H:%M:%S")
    console = logging.StreamHandler(sys.stdout)
    console.setLevel(logging.DEBUG if verbose else logging.INFO)
    console.setFormatter(fmt)
    log.addHandler(console)
    try:
        fh = RotatingFileHandler(LOG_FILE, maxBytes=500_000, backupCount=2, encoding="utf-8")
        fh.setLevel(logging.DEBUG)
        fh.setFormatter(fmt)
        log.addHandler(fh)
    except OSError:
        log.warning("Cannot write log file %s; logging to console only", LOG_FILE)


# ---------- HTTP -------------------------------------------------------------

class Fetcher:
    """requests.Session with retries, per-host delays and robots.txt checks."""

    def __init__(self) -> None:
        self.session = requests.Session()
        retry = Retry(total=3, backoff_factor=2, status_forcelist=(429, 500, 502, 503, 504),
                      allowed_methods=("GET", "POST"), respect_retry_after_header=True)
        adapter = HTTPAdapter(max_retries=retry)
        self.session.mount("https://", adapter)
        self.session.mount("http://", adapter)
        self.session.headers.update({
            "User-Agent": USER_AGENT,
            "Accept-Language": "en-KE,en;q=0.9",
        })
        self._last_hit: dict[str, float] = {}
        self._robots: dict[str, urllib.robotparser.RobotFileParser | None] = {}

    def _allowed(self, url: str) -> bool:
        if not RESPECT_ROBOTS_TXT:
            return True
        host = urlparse(url).netloc
        if host not in self._robots:
            rp = urllib.robotparser.RobotFileParser()
            robots_url = f"{urlparse(url).scheme}://{host}/robots.txt"
            try:
                r = self.session.get(robots_url, timeout=REQUEST_TIMEOUT)
                rp.parse(r.text.splitlines() if r.status_code == 200 else [])
                self._robots[host] = rp
            except requests.RequestException:
                self._robots[host] = None  # unknown: allow
        rp = self._robots[host]
        return True if rp is None else rp.can_fetch(USER_AGENT, url)

    def get(self, url: str) -> str | None:
        if not self._allowed(url):
            log.info("robots.txt disallows %s — skipped", url)
            return None
        host = urlparse(url).netloc
        wait = DELAY_BETWEEN_REQUESTS - (time.monotonic() - self._last_hit.get(host, 0))
        if wait > 0:
            time.sleep(wait)
        try:
            r = self.session.get(url, timeout=REQUEST_TIMEOUT)
            self._last_hit[host] = time.monotonic()
            r.raise_for_status()
            r.encoding = r.encoding or r.apparent_encoding
            return r.text
        except requests.RequestException as e:
            self._last_hit[host] = time.monotonic()
            log.warning("Fetch failed %s: %s", url, e)
            return None


# ---------- Parsers ----------------------------------------------------------

def parse_rss(xml_text: str, source: dict) -> list[Job]:
    """Parse RSS 2.0 or Atom. Uses the post title, link and description."""
    jobs: list[Job] = []
    try:
        root = ET.fromstring(xml_text.encode("utf-8") if isinstance(xml_text, str) else xml_text)
    except ET.ParseError as e:
        log.warning("[%s] Invalid feed XML: %s", source["name"], e)
        return jobs
    atom = "{http://www.w3.org/2005/Atom}"
    content_ns = "{http://purl.org/rss/1.0/modules/content/}encoded"
    for item in root.iter("item"):
        title = clean_text(item.findtext("title", ""))
        link = clean_text(item.findtext("link", ""))
        desc = item.findtext(content_ns) or item.findtext("description") or ""
        summary = clean_text(BeautifulSoup(desc, "html.parser").get_text(" "))
        if title and link:
            jobs.append(Job(title=title, url=link, source=source["name"], summary=summary))
    for entry in root.iter(f"{atom}entry"):
        title = clean_text(entry.findtext(f"{atom}title", ""))
        link_el = entry.find(f"{atom}link")
        link = link_el.get("href", "") if link_el is not None else ""
        desc = entry.findtext(f"{atom}content") or entry.findtext(f"{atom}summary") or ""
        summary = clean_text(BeautifulSoup(desc, "html.parser").get_text(" "))
        if title and link:
            jobs.append(Job(title=title, url=link, source=source["name"], summary=summary))
    return jobs


def parse_html_listing(page: str, source: dict) -> list[Job]:
    """Find job links on a listing page via the source's link_pattern regex."""
    soup = BeautifulSoup(page, "html.parser")
    scope = soup.select_one(source["item_selector"]) if source.get("item_selector") else None
    scope = scope or soup
    pattern = re.compile(source.get("link_pattern", r"/jobs?/[\w-]+"))
    found: dict[str, Job] = {}
    for a in scope.find_all("a", href=True):
        href = a["href"]
        if not pattern.search(href):
            continue
        url = urljoin(source["url"], href)
        title = clean_text(a.get_text(" ")) or clean_text(a.get("title", ""))
        if not (4 <= len(title) <= 200):
            continue
        key = normalize_url(url)
        # Several <a> can point at one job (logo, title, "Apply"); keep the longest text.
        if key not in found or len(title) > len(found[key].title):
            # Nearby text (company, location, snippet) from the enclosing card
            card = a.find_parent(["article", "li", "div"])
            card_text = clean_text(card.get_text(" ")) if card else ""
            # A huge "card" is really the whole list: don't mix other jobs' text in
            summary = card_text if len(card_text) <= 800 else ""
            found[key] = Job(title=title, url=url, source=source["name"], summary=summary)
    return list(found.values())


def extract_main_text(page: str) -> str:
    """Visible text of a job detail page, without nav/footer/scripts."""
    soup = BeautifulSoup(page, "html.parser")
    for tag in soup(["script", "style", "noscript", "nav", "footer", "header", "form", "aside"]):
        tag.decompose()
    main = soup.find("article") or soup.find("main") or soup.body or soup
    return clean_text(main.get_text(" "))


# ---------- Filtering --------------------------------------------------------

def watched_company(text: str) -> str:
    """Name of the WATCH_COMPANIES employer mentioned in text, or ''."""
    for name, pat in WATCH_COMPANIES.items():
        if re.search(pat, text, re.IGNORECASE):
            return name
    return ""


def is_candidate(job: Job, source: dict) -> bool:
    if any_match(EXCLUDE_TITLE_PATTERNS, job.title):
        return False
    if source.get("title_is_role"):
        return True
    if watched_company(job.title):          # e.g. "13 Vacancies Open At KenGen"
        return True
    return any_match(ROLE_KEYWORDS, job.title) or any_match(SKILL_KEYWORDS.values(), job.title)


def find_skills(text: str) -> list[str]:
    hits = [name for name, pat in SKILL_KEYWORDS.items() if re.search(pat, text, re.IGNORECASE)]
    # "CAD (general)" adds nothing if a specific CAD tool already matched
    if len(hits) > 1 and "CAD (general)" in hits:
        hits.remove("CAD (general)")
    return hits


def requires_ebk(text: str) -> bool:
    """True if the text requires EBK/ERB registration (not just 'an added advantage')."""
    sentences = re.split(r"(?<=[.!?;])\s+|\s+[•●▪\-–]\s+|\n", text)
    for s in sentences:
        if not any_match(EBK_PATTERNS, s):
            continue
        if SKIP_EBK_EVEN_IF_OPTIONAL:
            return True
        optional = re.search(EBK_OPTIONAL_HINTS, s, re.IGNORECASE)
        required = re.search(EBK_REQUIRED_HINTS, s, re.IGNORECASE)
        if required or not optional:
            return True
    return False


# ---------- State ------------------------------------------------------------

def load_state() -> dict:
    try:
        state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        state = {}
    state.setdefault("seen", {})          # job key -> {"t": iso time, "title": ..., "url": ...}
    state.setdefault("rejected", {})      # job key -> iso time (EBK / no skill) so we don't refetch
    state.setdefault("source_empty_runs", {})
    return state


def save_state(state: dict) -> None:
    cutoff = datetime.now(timezone.utc) - timedelta(days=SEEN_RETENTION_DAYS)

    def fresh(ts: str) -> bool:
        try:
            return datetime.fromisoformat(ts) >= cutoff
        except ValueError:
            return False

    state["seen"] = {k: v for k, v in state["seen"].items() if fresh(v.get("t", ""))}
    state["rejected"] = {k: v for k, v in state["rejected"].items() if fresh(v)}
    # Atomic write so a crash never leaves a half-written file
    fd, tmp = tempfile.mkstemp(dir=STATE_FILE.parent, prefix=".seen_", suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=1, ensure_ascii=False)
    os.replace(tmp, STATE_FILE)


# ---------- Notifiers --------------------------------------------------------

def send_discord(webhook: str, jobs: list[Job], session: requests.Session, header: str = "") -> bool:
    ok = True
    for i in range(0, len(jobs), 10):           # Discord: max 10 embeds per message
        batch = jobs[i:i + 10]
        payload = {
            "username": "Kenya Job Monitor",
            "content": header if i == 0 and header else None,
            "embeds": [{
                "title": j.title[:256],
                "url": j.url,
                "description": (f"**Employer:** {j.company}\n" if j.company else "")
                               + (f"**Skills:** {', '.join(j.skills)}\n" if j.skills else "")
                               + f"**Source:** {j.source}",
                "color": 0x1F8B4C,
            } for j in batch],
        }
        for attempt in range(3):
            r = session.post(webhook, json=payload, timeout=REQUEST_TIMEOUT)
            if r.status_code == 429:                       # rate limited
                time.sleep(float(r.json().get("retry_after", 2)) + 0.5)
                continue
            if r.status_code >= 300:
                log.error("Discord error %s: %s", r.status_code, r.text[:300])
                ok = False
            break
        time.sleep(1)
    return ok


def send_telegram(token: str, chat_id: str, jobs: list[Job], session: requests.Session, header: str = "") -> bool:
    lines = [f"<b>{html.escape(header)}</b>"] if header else []
    for j in jobs:
        skills = f"\n   🛠 {html.escape(', '.join(j.skills))}" if j.skills else ""
        if j.company:
            skills = f"\n   🏢 {html.escape(j.company)}" + skills
        lines.append(f"• <a href=\"{html.escape(j.url, quote=True)}\">{html.escape(j.title)}</a>"
                     f"{skills}\n   📍 {html.escape(j.source)}")
    # Telegram: 4096 chars per message; split on job boundaries
    chunks, cur = [], ""
    for line in lines:
        if len(cur) + len(line) + 2 > 4000:
            chunks.append(cur)
            cur = ""
        cur += line + "\n\n"
    if cur:
        chunks.append(cur)
    ok = True
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    for chunk in chunks:
        r = session.post(url, timeout=REQUEST_TIMEOUT, data={
            "chat_id": chat_id, "text": chunk, "parse_mode": "HTML",
            "disable_web_page_preview": "true",
        })
        if r.status_code == 429:
            time.sleep(int(r.json().get("parameters", {}).get("retry_after", 3)) + 1)
            r = session.post(url, timeout=REQUEST_TIMEOUT, data={
                "chat_id": chat_id, "text": chunk, "parse_mode": "HTML",
                "disable_web_page_preview": "true",
            })
        if not r.ok:
            log.error("Telegram error %s: %s", r.status_code, r.text[:300])
            ok = False
        time.sleep(1)
    return ok


# ---------- Application packs -----------------------------------------------

def build_packs(jobs: list[Job], out_dir: Path) -> list[dict]:
    """Run application_pack.js for these jobs. Returns its JSON list ([] on any problem)."""
    node = shutil.which("node")
    if not APPLICATION_PACKS or not jobs:
        return []
    if not node or not PACK_SCRIPT.exists():
        log.warning("Application packs skipped: Node.js or %s not found", PACK_SCRIPT.name)
        return []
    payload = [{"id": j.key, "title": j.title, "company": j.company, "url": j.url,
                "text": (j.text or j.title)[:20000]} for j in jobs]
    jobs_file = out_dir / "jobs.json"
    jobs_file.write_text(json.dumps(payload), encoding="utf-8")
    try:
        r = subprocess.run([node, str(PACK_SCRIPT), str(jobs_file), str(out_dir)],
                           capture_output=True, text=True, timeout=900)
    except subprocess.TimeoutExpired:
        log.error("Application packs timed out")
        return []
    if r.stderr.strip():
        log.warning("application_pack.js: %s", r.stderr.strip()[:500])
    if r.returncode != 0:
        log.error("application_pack.js failed (exit %s)", r.returncode)
        return []
    try:
        return json.loads(r.stdout or "[]")
    except json.JSONDecodeError:
        log.error("application_pack.js returned invalid JSON")
        return []


def pack_message(job: Job, pack: dict, html_mode: bool) -> str:
    """Summary sent with the PDFs. html_mode: Telegram HTML; otherwise Discord markdown."""
    e = html.escape if html_mode else (lambda x: x)
    b = (lambda x: f"<b>{x}</b>") if html_mode else (lambda x: f"**{x}**")
    fit = pack.get("fit", {})
    em = pack.get("email", {})
    role = pack.get("role") or job.title
    lines = [b(e(f"📄 Application pack: {role}" + (f" at {pack['company']}" if pack.get("company") else "")))]
    lines.append(f"🔗 {e(job.url)}")
    lines.append(f"✅ Fit {fit.get('coverage', '?')}% · matched: {e(', '.join(fit.get('matched', [])[:8]) or '–')}")
    if fit.get("gaps"):
        lines.append(f"❌ Not on your CV (never claimed): {e(', '.join(fit['gaps'][:6]))}")
    for c in fit.get("checks", []):
        lines.append(f"⚠️ {e(c)}")
    if pack.get("general"):
        lines.append("⚠️ This post lists several vacancies: the CV is tailored to the whole post. "
                     "Choose your role and adjust in the CV tailor.")
    lines.append("")
    lines.append(f"✉️ To: {e(em['to'])} (found in the advert; check it)" if em.get("to")
                 else "✉️ No email in the advert: apply the way the advert says (portal / link).")
    subjects = em.get("subjects") or []
    if subjects:
        lines.append(f"Subject: {e(subjects[0])}")
    body = em.get("body", "")
    if body:
        lines.append(f"<pre>{e(body)}</pre>" if html_mode else f"```\n{body}\n```")
    lines.append(("Review before sending. Every fact comes from your website CV. Fine-tune: " + CV_TAILOR_URL))
    return "\n".join(lines)


def send_pack_telegram(token: str, chat_id: str, job: Job, pack: dict, session: requests.Session) -> bool:
    api = f"https://api.telegram.org/bot{token}"
    text = pack_message(job, pack, html_mode=True)
    if len(text) > 4000:  # keep within Telegram's limit: drop the email body block
        text = re.sub(r"<pre>.*?</pre>", "(email text too long for one message: see the cover letter)", text, flags=re.S)
    r = session.post(f"{api}/sendMessage", timeout=REQUEST_TIMEOUT, data={
        "chat_id": chat_id, "text": text[:4096], "parse_mode": "HTML", "disable_web_page_preview": "true"})
    ok = r.ok
    if not ok:
        log.error("Telegram pack message error %s: %s", r.status_code, r.text[:200])
    for f in pack.get("files", []):
        path = Path(f)
        if not path.exists():
            continue
        with path.open("rb") as fh:
            r = session.post(f"{api}/sendDocument", timeout=120,
                             data={"chat_id": chat_id}, files={"document": (path.name, fh)})
        if not r.ok:
            log.error("Telegram file error %s: %s", r.status_code, r.text[:200])
            ok = False
        time.sleep(1)
    return ok


def send_pack_discord(webhook: str, job: Job, pack: dict, session: requests.Session) -> bool:
    text = pack_message(job, pack, html_mode=False)
    if len(text) > 1990:
        text = re.sub(r"```.*?```", "(email text: see the cover letter)", text, flags=re.S)[:1990]
    files, handles = {}, []
    try:
        for i, f in enumerate(pack.get("files", [])):
            path = Path(f)
            if path.exists():
                fh = path.open("rb")
                handles.append(fh)
                files[f"files[{i}]"] = (path.name, fh)
        r = session.post(webhook, timeout=120, files=files,
                         data={"payload_json": json.dumps({"username": "Kenya Job Monitor", "content": text})})
    finally:
        for fh in handles:
            fh.close()
    if r.status_code >= 300:
        log.error("Discord pack error %s: %s", r.status_code, r.text[:200])
        return False
    return True


def send_packs(jobs: list[Job], session: requests.Session) -> int:
    """Build and send application packs for up to MAX_PACKS_PER_RUN jobs. Returns packs sent."""
    discord = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
    tg_token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    tg_chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not discord and not (tg_token and tg_chat):
        return 0
    chosen = jobs[:MAX_PACKS_PER_RUN]
    with tempfile.TemporaryDirectory(prefix="packs-") as tmp:
        packs = build_packs(chosen, Path(tmp))
        by_id = {p.get("id"): p for p in packs}
        sent = 0
        for job in chosen:
            pack = by_id.get(job.key)
            if not pack:
                continue
            try:
                ok = False
                if tg_token and tg_chat:
                    ok = send_pack_telegram(tg_token, tg_chat, job, pack, session) or ok
                if discord:
                    ok = send_pack_discord(discord, job, pack, session) or ok
                sent += ok
            except requests.RequestException as e:
                log.error("Sending pack failed: %s", e)
            time.sleep(1)
    log.info("Application packs sent: %d of %d", sent, len(chosen))
    return sent


def notify_text(text: str, session: requests.Session) -> None:
    """Plain-text message (used for health warnings)."""
    discord = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
    tg_token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    tg_chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    try:
        if discord:
            session.post(discord, json={"username": "Kenya Job Monitor", "content": text[:2000]},
                         timeout=REQUEST_TIMEOUT)
        if tg_token and tg_chat:
            session.post(f"https://api.telegram.org/bot{tg_token}/sendMessage",
                         data={"chat_id": tg_chat, "text": text[:4000]}, timeout=REQUEST_TIMEOUT)
    except requests.RequestException as e:
        log.error("Warning message failed: %s", e)


def notify(jobs: list[Job], session: requests.Session, header: str) -> bool:
    """Send to every configured channel. Returns True if at least one succeeded."""
    discord = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
    tg_token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    tg_chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not discord and not (tg_token and tg_chat):
        log.error("No alert channel configured: set DISCORD_WEBHOOK_URL and/or "
                  "TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID (in .env or the environment).")
        return False
    results = []
    try:
        if discord:
            results.append(send_discord(discord, jobs, session, header))
        if tg_token and tg_chat:
            results.append(send_telegram(tg_token, tg_chat, jobs, session, header))
    except requests.RequestException as e:
        log.error("Alert sending failed: %s", e)
        results.append(False)
    return any(results)


# ---------- Main pipeline ----------------------------------------------------

def collect(fetcher: Fetcher, state: dict) -> tuple[list[Job], list[str]]:
    """Returns (all listings found, names of sources that look broken)."""
    all_jobs: dict[str, Job] = {}
    quiet: list[str] = []
    for src in SOURCES:
        if src.get("enabled", True) is False:
            continue
        page = fetcher.get(src["url"])
        jobs = []
        if page:
            jobs = parse_rss(page, src) if src["type"] == "rss" else parse_html_listing(page, src)
        log.info("[%s] %d listings", src["name"], len(jobs))
        # Healthy = got listings, or (for searches) at least downloaded the page
        healthy = bool(jobs) or (src.get("may_be_empty", False) and page is not None)
        empty = state["source_empty_runs"]
        empty[src["name"]] = 0 if healthy else empty.get(src["name"], 0) + 1
        if empty[src["name"]] == QUIET_SOURCE_WARN_RUNS:
            quiet.append(src["name"])
        for j in jobs:
            j.src = src
            all_jobs.setdefault(j.key, j)
    return list(all_jobs.values()), quiet


def evaluate(jobs: list[Job], fetcher: Fetcher, state: dict, fetch_details: bool) -> list[Job]:
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    matches: list[Job] = []
    detail_budget = MAX_DETAIL_FETCHES
    for job in jobs:
        if job.key in state["seen"] or job.key in state["rejected"]:
            continue
        if not is_candidate(job, job.src):
            continue
        text = f"{job.title}. {job.summary}"
        # RSS items often carry the whole post already; no need to open the page
        has_full_text = job.src.get("type") == "rss" and len(job.summary) > 800
        if has_full_text:
            pass
        elif fetch_details and detail_budget > 0:
            detail_budget -= 1
            page = fetcher.get(job.url)
            if page:
                text += " " + extract_main_text(page)
        elif fetch_details:
            log.debug("Detail budget used up; judging %r on listing text only", job.title)

        if requires_ebk(text):
            log.info("SKIP (EBK required): %s", job.title)
            state["rejected"][job.key] = now
            continue
        job.skills = find_skills(text)
        job.company = watched_company(f"{job.title} {job.src.get('name', '')}")
        # Watched employers: a generic "Vacancies at KenGen" post counts if the
        # full text has a matching role or skill.
        if job.company and not job.skills and not any_match(ROLE_KEYWORDS, text):
            log.debug("SKIP (%s post with no matching role): %s", job.company, job.title)
            state["rejected"][job.key] = now
            continue
        if REQUIRE_SKILL_MATCH and not job.skills and not job.company:
            log.debug("SKIP (no skill keyword): %s", job.title)
            state["rejected"][job.key] = now
            continue
        job.text = text
        log.info("MATCH: %s  [%s]  %s", job.title, ", ".join(job.skills) or "role", job.url)
        matches.append(job)
    return matches


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Kenya mechanical/CAD job monitor")
    ap.add_argument("--dry-run", action="store_true", help="print matches; send nothing, save nothing")
    ap.add_argument("--test-alert", action="store_true", help="send a test alert and exit")
    ap.add_argument("--no-details", action="store_true", help="don't open individual job pages")
    ap.add_argument("--no-packs", action="store_true", help="don't build application packs")
    ap.add_argument("--packs-dir", help="with --dry-run: write application packs to this folder to preview them")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args(argv)

    load_env_file()
    setup_logging(args.verbose)
    fetcher = Fetcher()

    if args.test_alert:
        demo = Job(title="TEST – Mechanical Design Engineer (SolidWorks)",
                   url="https://example.com/job/test", source="job_monitor.py --test-alert",
                   skills=["SolidWorks", "Prototyping"])
        ok = notify([demo], fetcher.session, "✅ Kenya Job Monitor is connected")
        log.info("Test alert %s", "sent" if ok else "FAILED")
        return 0 if ok else 1

    state = load_state()
    started = time.monotonic()
    jobs, quiet_sources = collect(fetcher, state)
    if not jobs:
        log.error("No listings fetched from any source (network blocked or all sites changed?)")
    matches = evaluate(jobs, fetcher, state, fetch_details=not args.no_details)
    log.info("Run finished in %.0fs: %d listings, %d new matches",
             time.monotonic() - started, len(jobs), len(matches))

    if args.dry_run:
        for j in matches:
            print(f"- {j.title} [{', '.join(j.skills)}]\n  {j.url}")
        if args.packs_dir and matches and not args.no_packs:
            out = Path(args.packs_dir)
            out.mkdir(parents=True, exist_ok=True)
            for p in build_packs(matches[:MAX_PACKS_PER_RUN], out):
                print(f"  pack: {p.get('role') or '(general)'} @ {p.get('company') or '?'} -> {', '.join(p.get('files', []))}")
        return 0

    if matches:
        header = f"🔧 {len(matches)} new mechanical/CAD job{'s' if len(matches) != 1 else ''} in Kenya"
        if notify(matches, fetcher.session, header):
            now = datetime.now(timezone.utc).isoformat(timespec="seconds")
            for j in matches:
                state["seen"][j.key] = {"t": now, "title": j.title, "url": j.url}
            if not args.no_packs:
                send_packs(matches, fetcher.session)
        else:
            log.error("Alerts not delivered; matches will be retried next run")
    if quiet_sources:
        log.warning("Sources quiet for %d runs: %s", QUIET_SOURCE_WARN_RUNS, quiet_sources)
        notify_text("⚠️ Job monitor: these sources returned 0 listings "
                    f"{QUIET_SOURCE_WARN_RUNS} runs in a row (site down, blocked, or layout changed — "
                    "check its URL / link_pattern in job_monitor.py):\n- " + "\n- ".join(quiet_sources),
                    fetcher.session)
    save_state(state)
    return 0 if jobs else 2


if __name__ == "__main__":
    sys.exit(main())
