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
import dataclasses
import email.utils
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
# Every term is searched on BrighterMonday, MyJobMag and each
# WordPress job blog (≈6 requests per term), so keep the list focused.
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
    "Jobs in Kenya": "https://www.jobsinkenya.co.ke",
}


def _q(term: str) -> str:
    return term.replace(" ", "+")


def _search_sources(terms: list[str] | None = None, companies: Iterable[str] | None = None) -> list[dict]:
    """Keyword searches, ordered term by term so consecutive requests hit
    different sites (the per-site politeness delay then overlaps)."""
    terms = list(SEARCH_TERMS if terms is None else terms)
    companies = list(WATCH_COMPANIES if companies is None else companies)
    out = []
    for t in dict.fromkeys(terms + companies):           # also search blogs for "kengen", "bamburi"
        q = _q(t.lower())
        if t in terms:
            out += [
                {"name": f"BrighterMonday search: {t}", "type": "html",
                 "url": f"https://www.brightermonday.co.ke/jobs?q={q}",
                 "link_pattern": r"/listings/[\w-]+", "may_be_empty": True},
                {"name": f"MyJobMag search: {t}", "type": "html",
                 "url": f"https://www.myjobmag.co.ke/search/jobs?q={q}",
                 "link_pattern": r"/job/[\w-]+", "may_be_empty": True},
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
    r"mechanical", r"mechatronic", r"design engineer", r"product (design|development) (engineer|technologist|technician|specialist|intern)|product designer",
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
# Skills too general to make a job title a candidate on their own ("Product Development Officer"
# at a bank). They still count in the advert's text once the title matched a role.
TITLE_GENERIC_SKILLS = {"Product development", "Maintenance", "Materials", "Manufacturing processes"}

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
MAX_JOB_AGE_DAYS = 30          # skip adverts posted longer ago than this (0 = no limit).
                               # Adverts with no date we can read are kept; adverts whose
                               # stated closing date has passed are skipped.
QUIET_SOURCE_WARN_RUNS = 3     # warn when a source yields 0 links this many runs in a row

# Application packs: for each match, a tailored CV (PDF), cover letter (PDF) and
# ready-to-send email, built by the website's CV tailor from your real CV data
# (needs Node.js; PDFs need Chrome/Chromium, otherwise HTML files are sent).
APPLICATION_PACKS = True
MAX_PACKS_PER_RUN = 8          # the rest still get the normal alert
PACK_SCRIPT = BASE_DIR / "application_pack.js"
CV_TAILOR_URL = "https://nexuscadstudio.github.io/cv-tailor/"

# Clients (multi-user). Profiles are read from the CLIENTS_JSON environment
# variable (e.g. a GitHub secret) or from the CLIENTS_DIR folder (default:
# ./clients, git-ignored). With no profiles, the monitor runs for you alone,
# exactly as before. See README → "Clients".
CLIENTS_DIR = Path(os.environ.get("CLIENTS_DIR", BASE_DIR / "clients"))

# Clients who connect themselves from the website's CV tailor ("Get job alerts on
# Telegram") are read from the Google Sheet script at every run. Needs the
# ALERTS_KEY secret (shown by the sheet's menu "Connect the job-alerts Telegram
# bot"). The script's address is read from js/config.js unless ALERTS_URL is set.
SITE_CONFIG_JS = BASE_DIR.parent / "js" / "config.js"

# Keywords for the fields clients can pick on the website. "mechanical" = your own
# keyword lists above. Clients' extra job titles / tools are added on top.
FIELD_PRESETS: dict[str, dict] = {
    "civil": {
        "roles": [r"civil", r"structural", r"site (engineer|supervisor|agent)", r"resident engineer", r"clerk of works",
                  r"construction (engineer|manager|supervisor)", r"highway|road (engineer|design)", r"water (engineer|resources)",
                  r"geotechnical", r"draughts?(man|person|woman)", r"\bbim\b", r"quantity survey"],
        "skills": {"AutoCAD": r"auto\s?cad", "Civil 3D": r"civil 3d", "Revit/BIM": r"\brevit\b|\bbim\b",
                   "Structural analysis": r"\betabs\b|\bsap\s?2000\b|\bstaad|\bprokon\b|\btekla\b|\brobot structural",
                   "Codes": r"eurocode|bs\s?8110|bs\s?5950", "BOQ": r"\bboq\b|bills? of quantities",
                   "Site supervision": r"site supervision|supervis\w+ (of )?(construction|works)", "GIS": r"\bgis\b|arcgis|qgis",
                   "Planning tools": r"ms project|primavera", "Concrete/steel design": r"reinforced concrete|steel design|concrete design"},
        "search": ["civil engineer", "structural engineer", "site engineer", "civil technician", "construction"],
    },
    "electrical": {
        "roles": [r"electrical", r"electronic", r"electrician", r"instrumentation", r"control (engineer|technician)",
                  r"power (engineer|systems)", r"automation (engineer|technician)", r"\bplc\b", r"solar", r"telecom",
                  r"mechatronic", r"maintenance (engineer|technician)"],
        "skills": {"AutoCAD Electrical": r"auto\s?cad", "PLC/SCADA": r"\bplc\b|\bscada\b", "Power systems": r"power systems?|\betap\b|load flow",
                   "Switchgear HV/LV": r"switchgear|\b(hv|mv|lv)\b|transformers?", "Solar PV": r"solar|photovoltaic|\bpv\b",
                   "Wiring regulations": r"wiring|bs\s?7671|iee regulations", "Instrumentation": r"instrumentation|calibration",
                   "MATLAB/Simulink": r"matlab|simulink", "Embedded": r"arduino|embedded|microcontroller", "Motors & drives": r"\bvfd\b|variable speed drive|motor control"},
        "search": ["electrical engineer", "electrical technician", "electronics", "instrumentation", "solar", "plc"],
    },
    "graphic": {
        "roles": [r"graphic", r"visuali[sz]er", r"multimedia", r"motion (graphics|designer)", r"brand(ing)? designer",
                  r"creative designer", r"layout artist", r"\bdtp\b", r"ui\s?/?\s?ux|ux\s?/?\s?ui", r"illustrator"],
        "skills": {"Illustrator": r"illustrator", "Photoshop": r"photoshop", "InDesign": r"indesign", "Premiere/After Effects": r"premiere|after effects",
                   "CorelDRAW": r"corel\s?draw", "Figma": r"\bfigma\b", "Canva": r"\bcanva\b", "Branding": r"brand identity|branding",
                   "Typography/layout": r"typography|layout"},
        "search": ["graphic designer", "graphic design", "multimedia designer", "creative designer"],
    },

    # ---- More engineering ----
    "chemical": {
        "roles": [r"chemical (engineer|technologist|technician)", r"process (engineer|technologist|technician)", r"production (engineer|chemist)",
                  r"\bchemist\b", r"quality (assurance|control) (officer|analyst|technologist)", r"\bqa\s?/?\s?qc\b", r"food (technologist|scientist)",
                  r"brew(er|ing)", r"water treatment", r"petroleum|oil and gas|refinery", r"plant (engineer|operator|manager)"],
        "skills": {"Process design": r"process (design|engineering|optimi[sz]ation)|mass (and|&) energy balance", "Aspen/HYSYS": r"\baspen\b|\bhysys\b",
                   "Unit operations": r"distillation|evaporat\w+|heat exchangers?|reactors?|unit operations", "QA/QC lab": r"quality control|quality assurance|laboratory analysis",
                   "HACCP/ISO 22000": r"\bhaccp\b|iso\s?22000|fssc|food safety", "ISO 9001/14001": r"iso\s?9001|iso\s?14001", "Water treatment": r"water treatment|wastewater|effluent",
                   "GMP": r"\bgmp\b|good manufacturing practice", "Safety/HAZOP": r"\bhazop\b|process safety|osha"},
        "search": ["chemical engineer", "process engineer", "quality assurance", "food technologist", "production chemist"],
    },
    "biomedical": {
        "roles": [r"biomedical", r"bio-?medical", r"clinical engineer", r"medical (equipment|engineer|devices?)", r"electro-?medical",
                  r"hospital (engineer|maintenance)", r"maintenance (engineer|technician)", r"field service (engineer|technician)", r"imaging equipment"],
        "skills": {"Medical equipment maintenance": r"medical equipment|biomedical equipment|preventive maintenance|planned preventive",
                   "Calibration": r"calibrat\w+", "Imaging equipment": r"x-?ray|\bct\b|\bmri\b|ultrasound|imaging", "Lab/ICU equipment": r"ventilators?|anaesthe\w+ machines?|patient monitors?|analy[sz]ers?",
                   "Electronics": r"electronics?|circuit|troubleshoot\w*", "Regulation": r"\bkebs\b|\bppb\b|iso\s?13485|iec\s?60601", "Asset management": r"asset (register|management)|inventory"},
        "search": ["biomedical engineer", "biomedical technician", "medical equipment", "clinical engineer"],
    },
    "agricultural": {
        "roles": [r"agricultural (engineer|technician|mechani)", r"agri(cultural)?-?engineer", r"irrigation", r"farm (machinery|mechani|manager)",
                  r"post-?harvest", r"agro-?process", r"soil (and|&) water", r"biosystems", r"tractor", r"agronom"],
        "skills": {"Irrigation design": r"irrigation|drip|sprinkler", "Farm machinery": r"farm machinery|tractors?|implements|mechani[sz]ation",
                   "Post-harvest/processing": r"post-?harvest|agro-?processing|food processing|drying|storage", "Soil & water": r"soil (and|&) water|soil conservation|water harvesting",
                   "AutoCAD": r"auto\s?cad", "GIS": r"\bgis\b|arcgis|qgis", "Greenhouse": r"greenhouses?|hydroponics?"},
        "search": ["agricultural engineer", "irrigation engineer", "irrigation technician", "farm machinery", "agronomist"],
    },
    "environmental": {
        "roles": [r"environment(al)?", r"water (engineer|resources|quality|officer)", r"wash (officer|engineer|coordinator)", r"\bwash\b",
                  r"sanitation", r"hydrolog", r"wastewater", r"\behs\b|\bhse\b|\bshe\b|safety (officer|manager)", r"climate", r"sustainability", r"\besia?\b"],
        "skills": {"EIA/audits": r"\beia\b|\besia\b|environmental (impact|audit)|\bnema\b", "Water & sanitation": r"water supply|sanitation|\bwash\b|boreholes?",
                   "Wastewater": r"wastewater|effluent|sewer", "Hydrology/GIS": r"hydrolog\w+|\bgis\b|arcgis|qgis|hec-?ras|epanet",
                   "HSE": r"\bhse\b|\bosha\b|health and safety|iso\s?45001|iso\s?14001", "Climate/energy": r"climate|carbon|renewable|energy audit",
                   "AutoCAD": r"auto\s?cad"},
        "search": ["environmental engineer", "water engineer", "wash officer", "environmental officer", "hse officer"],
    },

    # ---- Health ----
    "nursing": {
        "roles": [r"\bnurs(e|es|ing)\b", r"midwi(fe|ves|fery)", r"\bkrchn\b|\bkrn\b|\bkrm\b|\bbscn\b", r"\bicu\b|critical care|theatre", r"\bnurse aide\b|caregiver"],
        "skills": {"Nursing licence (NCK)": r"nursing council|\bnck\b|valid (practising|practicing) licen[cs]e", "KRCHN/BScN": r"\bkrchn\b|\bkrn\b|\bbscn\b|diploma in nursing|registered nurse",
                   "Midwifery": r"midwif\w+|maternity|labour ward|antenatal|postnatal", "BLS/ACLS": r"\bbls\b|\bacls\b|\bpals\b|basic life support",
                   "Critical care/theatre": r"\bicu\b|critical care|theatre|perioperative|emergency|a&e|casualty", "Patient care": r"patient care|nursing care|bedside|triage|wound care",
                   "IPC": r"infection prevention|\bipc\b", "HIV/TB care": r"\bhiv\b|\bart\b|\bpmtct\b|tuberculosis|\btb\b", "EMR": r"\bemr\b|kenyaemr|electronic medical records"},
        "search": ["nurse", "nursing officer", "registered nurse", "midwife", "icu nurse", "theatre nurse"],
    },
    "clinical": {
        "roles": [r"clinical officer", r"medical officer", r"\bdoctor\b|physician|\bgp\b|general practitioner", r"consultant (physician|surgeon|paediatrician|pediatrician)",
                  r"surgeon", r"paediatric|pediatric", r"anaesthe|anesthe", r"\bmo\b intern|\bco\b intern", r"clinician", r"\bdental\b|dentist"],
        "skills": {"Licence (KMPDC/COC)": r"\bkmpdc\b|medical practitioners and dentists|clinical officers council|\bcoc\b|valid (practising|practicing) licen[cs]e",
                   "Diagnosis & treatment": r"diagnos\w+|treatment|case management|clinical (care|management)", "Emergency care": r"emergency|casualty|a&e|\bacls\b|\batls\b|\bbls\b",
                   "HIV/TB": r"\bhiv\b|\bart\b|tuberculosis|\btb\b|\bpmtct\b", "Maternal & child health": r"maternal|\bmch\b|antenatal|paediatric|pediatric|immuni[sz]ation",
                   "Minor surgery": r"minor (surgery|theatre)|surgical", "EMR": r"\bemr\b|kenyaemr|electronic medical records"},
        "search": ["clinical officer", "medical officer", "doctor", "general practitioner", "dentist"],
    },
    "pharmacy": {
        "roles": [r"pharmac(y|ist|eutical)", r"dispens(er|ing)", r"medical (rep|representative)", r"\bppb\b", r"drug store|chemist attendant", r"supply chain.*(health|medical|pharma)"],
        "skills": {"Licence (PPB)": r"pharmacy and poisons board|\bppb\b|valid (practising|practicing) licen[cs]e", "Dispensing": r"dispens\w+|prescriptions?|counsel\w+ patients",
                   "Medicines stock": r"(pharmaceutical|medical|drug) (stock|inventory|commodities)|\bkemsa\b", "Pharmacovigilance": r"pharmacovigilance|adverse drug",
                   "Clinical pharmacy": r"clinical pharmacy|drug therapy|ward rounds", "GMP/QA": r"\bgmp\b|quality assurance|regulatory affairs", "Medical detailing": r"detailing|medical rep\w*"},
        "search": ["pharmacist", "pharmaceutical technologist", "pharmacy technician", "medical representative"],
    },
    "lab": {
        "roles": [r"laborator(y|ies)|\blab\b", r"medical lab", r"phlebotom", r"microbiolog", r"histolog|cytolog|patholog", r"blood (bank|transfusion)", r"\bkmlttb\b"],
        "skills": {"Licence (KMLTTB)": r"\bkmlttb\b|medical laboratory technicians and technologists board|valid (practising|practicing) licen[cs]e",
                   "Haematology/biochemistry": r"haematolog\w+|hematolog\w+|biochemistry|clinical chemistry", "Microbiology": r"microbiolog\w+|culture|sensitivity",
                   "Phlebotomy & sampling": r"phlebotomy|sample collection|specimens?", "QA (ISO 15189)": r"iso\s?15189|quality (control|assurance)|\beqa\b|accreditation",
                   "Molecular/PCR": r"\bpcr\b|molecular|genexpert|viral load", "LIMS": r"\blims\b|laboratory information"},
        "search": ["laboratory technologist", "medical laboratory", "lab technician", "phlebotomist"],
    },
    "public_health": {
        "roles": [r"public health", r"community health", r"health (promotion|officer|programme|program|coordinator|advisor|adviser)",
                  r"epidemiolog", r"\bhiv\b|\btb\b|malaria", r"\bm\s?&\s?e\b|monitoring (and|&) evaluation", r"surveillance", r"\bwash\b|hygiene", r"reproductive health|family planning"],
        "skills": {"Community health": r"community health|\bchvs?\b|\bchps?\b|outreach|health education|health promotion",
                   "DHIS2/KHIS": r"\bdhis\s?2\b|\bkhis\b", "Epidemiology": r"epidemiolog\w+|surveillance|outbreak", "HIV/TB/malaria": r"\bhiv\b|tuberculosis|\btb\b|malaria",
                   "RMNCAH/FP": r"\brmncah\b|maternal|family planning|reproductive health|immuni[sz]ation"},
        "search": ["public health officer", "community health", "health programme officer", "monitoring and evaluation health", "epidemiologist"],
    },
    "nutrition": {
        "roles": [r"nutrition", r"dietitian|dietician", r"\bimam\b|\bcmam\b", r"food security"],
        "skills": {"Licence (KNDI)": r"\bkndi\b|nutritionists and dieticians institute|valid (practising|practicing) licen[cs]e", "Clinical nutrition": r"clinical nutrition|therapeutic diets?|nutrition assessment",
                   "IMAM/CMAM": r"\bimam\b|\bcmam\b|malnutrition|\bmuac\b", "Community nutrition": r"community nutrition|infant (and|&) young child|\biycf\b|growth monitoring",
                   "Food security": r"food security|livelihoods"},
        "search": ["nutritionist", "nutrition officer", "dietitian"],
    },
    "imaging": {
        "roles": [r"radiograph", r"radiolog", r"sonograph|ultrasound", r"imaging", r"x-?ray", r"\bct\b|\bmri\b"],
        "skills": {"Licence (KNRA/SRK)": r"\bknra\b|radiation protection|society of radiography|valid (practising|practicing) licen[cs]e",
                   "X-ray/CT/MRI": r"x-?ray|\bct\b|\bmri\b|fluoroscopy|mammograph\w+", "Ultrasound": r"ultrasound|sonograph\w+", "Radiation safety": r"radiation (safety|protection)|alara",
                   "PACS/RIS": r"\bpacs\b|\bris\b"},
        "search": ["radiographer", "sonographer", "imaging technologist"],
    },
    "rehab": {
        "roles": [r"physiotherap", r"occupational therap", r"orthopaedic (technologist|technician)|orthopedic (technologist|technician)", r"speech (therap|and language)", r"rehabilitat", r"orthotic|prosthetic"],
        "skills": {"Licence (PCK/OTCK)": r"physiotherapy council|occupational therapy council|valid (practising|practicing) licen[cs]e", "Rehabilitation": r"rehabilitation|physiotherapy|occupational therapy",
                   "Musculoskeletal/neuro": r"musculoskeletal|neuro\w*|stroke|sports", "Paediatric therapy": r"paediatric|pediatric|cerebral palsy|special needs", "Orthotics/prosthetics": r"orthotics?|prosthe\w+"},
        "search": ["physiotherapist", "occupational therapist", "orthopaedic technologist"],
    },
    "health_records": {
        "roles": [r"health records", r"medical records", r"\bhmis\b|health information", r"records (officer|clerk)", r"medical (coder|coding|billing)"],
        "skills": {"HMIS": r"\bhmis\b|health information (system|management)", "EMR": r"\bemr\b|\behr\b|kenyaemr|electronic (medical|health) records", "DHIS2/KHIS": r"\bdhis\s?2\b|\bkhis\b",
                   "ICD coding": r"\bicd-?1[01]\b|clinical coding|medical coding", "Insurance/claims": r"\bnhif\b|\bsha\b|medical claims|health insurance"},
        "search": ["health records officer", "medical records", "health information officer"],
    },
}

# Fields where the EBK / engineering-registration filter applies (it means nothing for health or design jobs)
ENGINEERING_FIELDS = {"mechanical", "civil", "electrical", "chemical", "biomedical", "agricultural", "environmental"}
# Health fields: only the job title's role counts (skills like "treatment" or "inventory" appear in many unrelated titles)
HEALTH_FIELDS = {"nursing", "clinical", "pharmacy", "lab", "public_health", "nutrition", "imaging", "rehab", "health_records"}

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
    posted: datetime | None = None                         # when the advert was posted, if known
    closes: datetime | None = None                         # application deadline, if known

    @property
    def key(self) -> str:
        return hashlib.sha1(normalize_url(self.url).encode()).hexdigest()


@dataclass
class Profile:
    """Who gets alerts, and what counts as a match for them. Defaults = your own settings above."""
    id: str
    name: str = ""                 # for you only; never logged
    chat_id: str = ""              # Telegram chat (the bot token is shared: TELEGRAM_BOT_TOKEN)
    discord: str = ""              # optional Discord webhook
    cv: object = "website"         # "website" = your site's CV; or a raw CV dict (CV tailor backup)
    role_keywords: list = field(default_factory=list)
    skill_keywords: dict = field(default_factory=dict)
    watch_companies: dict = field(default_factory=dict)
    search_terms: list = field(default_factory=list)
    exclude_title_patterns: list = field(default_factory=list)
    require_skill_match: bool = True
    skip_ebk: bool = True
    skip_ebk_even_if_optional: bool = False
    packs: bool = True
    max_packs: int = 8
    admin: bool = False            # gets "source is broken" warnings
    skills_in_title: bool = True   # a skill in the title ("AutoCAD Draughtsman") makes a job a candidate
    active: bool = True


def default_profile(pid: str = "me") -> Profile:
    """Your own profile, from the settings at the top of this file and the .env channels."""
    return Profile(
        id=pid, chat_id=os.environ.get("TELEGRAM_CHAT_ID", "").strip(),
        discord=os.environ.get("DISCORD_WEBHOOK_URL", "").strip(), cv="website",
        role_keywords=list(ROLE_KEYWORDS), skill_keywords=dict(SKILL_KEYWORDS),
        watch_companies=dict(WATCH_COMPANIES), search_terms=list(SEARCH_TERMS),
        exclude_title_patterns=list(EXCLUDE_TITLE_PATTERNS), require_skill_match=REQUIRE_SKILL_MATCH,
        skip_ebk=True, skip_ebk_even_if_optional=SKIP_EBK_EVEN_IF_OPTIONAL,
        packs=APPLICATION_PACKS, max_packs=MAX_PACKS_PER_RUN, admin=True)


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


# ---------- Dates ------------------------------------------------------------

_MONTHS = "jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec"
_DATE_FORMATS = ("%d %B %Y", "%d %b %Y", "%B %d %Y", "%b %d %Y", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y")


def parse_date(value: str) -> datetime | None:
    """ISO 8601, RSS (RFC 822) or a written date such as '12 Nov 2026' / 'November 12, 2026'.
    Returns an aware UTC datetime, or None. Numeric d/m/y is read day first (Kenyan style)."""
    s = clean_text(str(value or ""))
    if not s:
        return None
    dt = None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        try:
            dt = email.utils.parsedate_to_datetime(s)
        except (TypeError, ValueError, IndexError):
            t = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", s, flags=re.I).replace(",", " ")
            t = re.sub(r"\bsept\b", "Sep", re.sub(r"\s+", " ", t).strip(), flags=re.I)
            for fmt in _DATE_FORMATS:
                try:
                    dt = datetime.strptime(t, fmt)
                    break
                except ValueError:
                    continue
    if dt is None:
        return None
    if dt.tzinfo is None:
        if (dt.hour, dt.minute, dt.second) == (0, 0, 0):
            dt = dt.replace(hour=12)                             # a date alone: midday, so the day stays right
        dt = dt.replace(tzinfo=timezone(timedelta(hours=3)))     # East Africa Time
    return dt.astimezone(timezone.utc)


_AGO = re.compile(r"\b(\d+|an?|one)\s+(minute|hour|day|week|month|year)s?\s+ago\b", re.I)
_UNIT_DAYS = {"minute": 1 / 1440, "hour": 1 / 24, "day": 1, "week": 7, "month": 30, "year": 365}
_POSTED_DATE = re.compile(
    r"\b(?:posted|published|date posted|posted on|listed)\s*(?:on)?\s*[:\-]?\s*"
    rf"(\d{{1,2}}(?:st|nd|rd|th)?\s+(?:{_MONTHS})[a-z]*,?\s+\d{{4}}"
    rf"|(?:{_MONTHS})[a-z]*\s+\d{{1,2}}(?:st|nd|rd|th)?,?\s+\d{{4}}"
    r"|\d{1,2}[/.-]\d{1,2}[/.-]\d{4}|\d{4}-\d{2}-\d{2})", re.I)


def posted_from_text(text: str, now: datetime | None = None) -> datetime | None:
    """'3 days ago', 'today', 'yesterday', or 'Posted: 12 Nov 2026' in listing text.
    Other dates are ignored on purpose: a card's date may be the deadline."""
    now = now or datetime.now(timezone.utc)
    t = text or ""
    m = _AGO.search(t)
    if m:
        n = 1 if not m.group(1).isdigit() else int(m.group(1))
        return now - timedelta(days=n * _UNIT_DAYS[m.group(2).lower()])
    if re.search(r"\b(?:posted|published)\s*:?\s*today\b|\bjust now\b", t, re.I):
        return now
    if re.search(r"\b(?:posted|published)\s*:?\s*yesterday\b", t, re.I):
        return now - timedelta(days=1)
    m = _POSTED_DATE.search(t)
    return parse_date(m.group(1)) if m else None


def _walk_ld(node):
    if isinstance(node, list):
        for n in node:
            yield from _walk_ld(n)
    elif isinstance(node, dict):
        yield node
        for k in ("@graph", "mainEntity", "itemListElement"):
            if k in node:
                yield from _walk_ld(node[k])


def page_dates(page: str) -> tuple[datetime | None, datetime | None]:
    """(posted, closes) from a job page: schema.org JobPosting (datePosted, validThrough),
    else the article's published date (WordPress/Yoast, meta tags, <time>)."""
    soup = BeautifulSoup(page, "html.parser")
    posted = closes = article = None
    for tag in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(tag.string or tag.get_text() or "")
        except (ValueError, TypeError):
            continue
        for node in _walk_ld(data):
            kind = node.get("@type")
            kinds = kind if isinstance(kind, list) else [kind]
            if "JobPosting" in kinds:
                posted = posted or parse_date(node.get("datePosted", ""))
                closes = closes or parse_date(node.get("validThrough", ""))
            elif article is None and node.get("datePublished"):
                article = parse_date(node.get("datePublished", ""))
    if posted is None:
        meta = soup.find("meta", attrs={"property": "article:published_time"}) or \
            soup.find("meta", attrs={"itemprop": "datePosted"}) or \
            soup.find("meta", attrs={"itemprop": "datePublished"})
        if meta and meta.get("content"):
            article = article or parse_date(meta["content"])
        if article is None:
            t = soup.find("time", class_=re.compile(r"published|entry-date|posted", re.I))
            if t is not None:
                article = parse_date(t.get("datetime") or t.get_text(" "))
        posted = article
    return posted, closes


def age_label(job: Job, now: datetime | None = None) -> str:
    """'posted today' / 'posted 3 days ago' / 'closes 20 Dec', for alerts ('' if unknown)."""
    now = now or datetime.now(timezone.utc)
    parts = []
    if job.posted and job.posted <= now + timedelta(days=1):
        days = (now - job.posted).days
        parts.append("posted today" if days <= 0 else "posted yesterday" if days == 1
                     else f"posted {days} days ago")
    if job.closes and job.closes >= now:
        parts.append(f"closes {job.closes.astimezone(timezone(timedelta(hours=3))):%d %b}")
    return " · ".join(parts)


def too_old(job: Job, now: datetime | None = None) -> str:
    """Why a job is out of date ('' if it isn't, or if we can't tell)."""
    now = now or datetime.now(timezone.utc)
    if job.closes and job.closes < now - timedelta(days=1):
        return f"closed {job.closes:%d %b %Y}"
    if MAX_JOB_AGE_DAYS and job.posted and job.posted < now - timedelta(days=MAX_JOB_AGE_DAYS):
        return f"posted {job.posted:%d %b %Y}, over {MAX_JOB_AGE_DAYS} days ago"
    return ""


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
        posted = parse_date(item.findtext("pubDate") or item.findtext("{http://purl.org/dc/elements/1.1/}date") or "")
        if title and link:
            jobs.append(Job(title=title, url=link, source=source["name"], summary=summary, posted=posted))
    for entry in root.iter(f"{atom}entry"):
        title = clean_text(entry.findtext(f"{atom}title", ""))
        link_el = entry.find(f"{atom}link")
        link = link_el.get("href", "") if link_el is not None else ""
        desc = entry.findtext(f"{atom}content") or entry.findtext(f"{atom}summary") or ""
        summary = clean_text(BeautifulSoup(desc, "html.parser").get_text(" "))
        posted = parse_date(entry.findtext(f"{atom}published") or entry.findtext(f"{atom}updated") or "")
        if title and link:
            jobs.append(Job(title=title, url=link, source=source["name"], summary=summary, posted=posted))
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
            found[key] = Job(title=title, url=url, source=source["name"], summary=summary,
                             posted=posted_from_text(summary))
    return list(found.values())


# Parts of a job page that are not the advert: lists of other jobs, sidebars, share and
# subscribe boxes, pop-ups. MyJobMag's "similar jobs" list once made a lecturer post match.
_NOISE = re.compile(r"related|similar|simillar|latest-job|recent-?(jobs|posts)|more-jobs|sidebar|widget-area|right-ad|"
                    r"share|sharedaddy|jp-relatedposts|subscri|newsletter|pop-|popup|modal|comment|breadcrumb|"
                    r"\bsearch\b|search-form|dsearch|cookie|kb-posts|kadence-posts|loop-entry|post-list|header-buttons", re.I)
# Where boards put the advert itself (first one with real text wins)
_ADVERT_SELECTORS = ["#printable", ".job-description", ".job-details", ".wpjb-job-text", "[itemprop=description]",
                     ".job_description", ".job-desc", ".single-job-content", ".entry-content", "article", "main", "#content"]


def _jsonld_description(soup) -> str:
    for tag in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(tag.string or tag.get_text() or "")
        except (ValueError, TypeError):
            continue
        for node in _walk_ld(data):
            kind = node.get("@type")
            if "JobPosting" in (kind if isinstance(kind, list) else [kind]) and node.get("description"):
                return clean_text(BeautifulSoup(str(node["description"]), "html.parser").get_text(" "))
    return ""


def extract_main_text(page: str) -> str:
    """The advert's own text: the board's JobPosting data if it has it, else the advert's
    container, without menus, forms, sidebars or lists of other jobs."""
    soup = BeautifulSoup(page, "html.parser")
    ld = _jsonld_description(soup)
    if len(ld) >= 120:
        return ld
    for tag in soup(["script", "style", "noscript", "nav", "footer", "form", "aside", "iframe"]):
        tag.decompose()
    body = soup.body or soup
    for el in body.find_all(True):
        if getattr(el, "decomposed", False):      # inside a part already removed
            continue
        marks = " ".join([el.get("id") or ""] + list(el.get("class") or []))
        # Never a part holding the advert's heading or text: page builders put "widget" classes around it
        if marks and _NOISE.search(marks) and not el.find("h1") and not any(el.select_one(x) for x in _ADVERT_SELECTORS[:7]):
            el.decompose()
    for sel in _ADVERT_SELECTORS:
        el = body.select_one(sel)
        if el is not None and len(el.get_text(" ", strip=True)) >= 200:
            return clean_text(el.get_text(" "))
    return clean_text(body.get_text(" "))


# ---------- Filtering --------------------------------------------------------

def watched_company(text: str, companies: dict | None = None) -> str:
    """Name of the watched employer mentioned in text, or ''."""
    for name, pat in (WATCH_COMPANIES if companies is None else companies).items():
        if re.search(pat, text, re.IGNORECASE):
            return name
    return ""


def is_candidate(job: Job, source: dict, profile: Profile | None = None) -> bool:
    p = profile or default_profile()
    if any_match(p.exclude_title_patterns, job.title):
        return False
    if source.get("title_is_role"):
        return True
    if watched_company(job.title, p.watch_companies):   # e.g. "13 Vacancies Open At KenGen"
        return True
    title_skills = (v for k, v in p.skill_keywords.items() if k not in TITLE_GENERIC_SKILLS)
    return any_match(p.role_keywords, job.title) or (p.skills_in_title and any_match(title_skills, job.title))


def find_skills(text: str, skills: dict | None = None) -> list[str]:
    hits = [name for name, pat in (SKILL_KEYWORDS if skills is None else skills).items()
            if re.search(pat, text, re.IGNORECASE)]
    # "CAD (general)" adds nothing if a specific CAD tool already matched
    if len(hits) > 1 and "CAD (general)" in hits:
        hits.remove("CAD (general)")
    return hits


def requires_ebk(text: str, even_if_optional: bool | None = None) -> bool:
    """True if the text requires EBK/ERB registration (not just 'an added advantage')."""
    strict = SKIP_EBK_EVEN_IF_OPTIONAL if even_if_optional is None else even_if_optional
    sentences = re.split(r"(?<=[.!?;])\s+|\s+[•●▪\-–]\s+|\n", text)
    for s in sentences:
        if not any_match(EBK_PATTERNS, s):
            continue
        if strict:
            return True
        optional = re.search(EBK_OPTIONAL_HINTS, s, re.IGNORECASE)
        required = re.search(EBK_REQUIRED_HINTS, s, re.IGNORECASE)
        if required or not optional:
            return True
    return False


# ---------- Clients -----------------------------------------------------------

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")


def _patterns(items) -> list[str]:
    """Keywords may be plain words or regexes; anything that isn't a valid regex is matched literally."""
    out = []
    for x in items or []:
        x = str(x).strip()
        if not x:
            continue
        try:
            re.compile(x)
            out.append(x)
        except re.error:
            out.append(re.escape(x))
    return out


def _load_cv(value, base: Path):
    """'website', a CV tailor backup file name, or a CV dict. Returns 'website' or a raw CV dict."""
    if value in (None, "", "website"):
        return "website"
    if isinstance(value, str):
        value = json.loads((base / value).read_text(encoding="utf-8"))
    if isinstance(value, dict) and value.get("format") == "nexus-cv-tailor":
        value = value.get("cv")
    if not isinstance(value, dict) or not isinstance(value.get("person"), dict):
        raise ValueError("cv is not a CV tailor backup")
    return value


def profile_from_dict(d: dict, base: Path = CLIENTS_DIR) -> Profile:
    pid = str(d.get("id", "")).strip().lower()
    if not _ID_RE.match(pid):
        raise ValueError(f"bad id {pid!r}: use a short code like c01 (letters, digits, - or _), never a name")
    me = default_profile(pid)
    keep_defaults = d.get("include_default_keywords", True)
    roles = _patterns(d.get("role_keywords"))
    skills = {str(k): _patterns([v])[0] for k, v in (d.get("skill_keywords") or {}).items() if _patterns([v])}
    companies = {str(k): _patterns([v])[0] for k, v in (d.get("watch_companies") or {}).items() if _patterns([v])}
    return Profile(
        id=pid, name=str(d.get("name", "")),
        chat_id=str(d.get("telegram_chat_id", "") or (me.chat_id if pid == "me" else "")).strip(),
        discord=str(d.get("discord_webhook", "") or (me.discord if pid == "me" else "")).strip(),
        cv=_load_cv(d.get("cv", "website" if pid == "me" else None), base) if (d.get("cv") or pid == "me") else None,
        role_keywords=(me.role_keywords if keep_defaults else []) + roles,
        skill_keywords={**(me.skill_keywords if keep_defaults else {}), **skills},
        watch_companies={**(me.watch_companies if pid == "me" else {}), **companies},
        search_terms=list(dict.fromkeys((me.search_terms if keep_defaults else []) + [str(t).lower() for t in d.get("search_terms") or []])),
        exclude_title_patterns=_patterns(d.get("exclude_title_patterns")),
        require_skill_match=bool(d.get("require_skill_match", True)),
        skip_ebk=bool(d.get("skip_ebk", True)),
        skip_ebk_even_if_optional=bool(d.get("skip_ebk_even_if_optional", False)),
        packs=bool(d.get("application_packs", True)),
        max_packs=int(d.get("max_packs_per_run", MAX_PACKS_PER_RUN)),
        admin=bool(d.get("admin", pid == "me")),
        active=bool(d.get("active", True)),
    )


def alerts_url() -> str:
    """The Google Sheet script's address: ALERTS_URL, else the one in the website's js/config.js."""
    url = os.environ.get("ALERTS_URL", "").strip()
    if url:
        return url
    try:
        m = re.search(r"https://script\.google\.com/macros/s/[\w-]+/exec", SITE_CONFIG_JS.read_text(encoding="utf-8"))
        return m.group(0) if m else ""
    except OSError:
        return ""


def fetch_sheet_clients(session: requests.Session | None = None) -> list[dict]:
    """Clients who connected from the CV tailor (Google Sheet "Job alerts" tab). [] if not set up or unreachable."""
    key = os.environ.get("ALERTS_KEY", "").strip()
    url = alerts_url()
    if not key or not url:
        return []
    try:
        r = (session or requests).post(url, data={"action": "alerts-list", "key": key}, timeout=60)
        data = r.json()
    except (requests.RequestException, ValueError) as e:
        log.error("Could not read website clients from the Google Sheet: %s", e)
        return []
    if not data.get("ok"):
        log.error("The Google Sheet refused the client list (%s): check the ALERTS_KEY secret", data.get("error"))
        return []
    return [c for c in data.get("clients", []) if isinstance(c, dict)]


def profile_from_sheet(c: dict) -> Profile:
    """A client who connected on the website: their field's keywords plus their extra titles / tools."""
    pid = str(c.get("id", "")).strip().lower()
    if not _ID_RE.match(pid) or pid == "me":
        raise ValueError(f"bad client code {pid!r}")
    field_name = c.get("field") if c.get("field") in FIELD_PRESETS else "mechanical"
    me = default_profile(pid)
    if field_name == "mechanical":
        roles, skills, search = me.role_keywords, me.skill_keywords, me.search_terms
    else:
        preset = FIELD_PRESETS[field_name]
        roles, skills, search = list(preset["roles"]), dict(preset["skills"]), list(preset["search"])
    extras = [k.strip().lower() for k in str(c.get("keywords", "")).split(",") if 2 <= len(k.strip()) <= 60][:15]
    cv = c.get("cv")
    return Profile(
        id=pid, chat_id=str(c.get("chat_id", "")).strip(), discord="",
        cv=cv if isinstance(cv, dict) and isinstance(cv.get("person"), dict) else None,
        role_keywords=roles + [re.escape(k) for k in extras],          # extras are words, not patterns
        skill_keywords=skills, watch_companies={}, search_terms=list(dict.fromkeys(search + extras)),
        exclude_title_patterns=[], require_skill_match=True,
        skip_ebk=field_name in ENGINEERING_FIELDS and not c.get("ebk", False), skip_ebk_even_if_optional=False,
        packs=True, max_packs=5, admin=False, active=True, skills_in_title=field_name not in HEALTH_FIELDS)


def load_profiles(session: requests.Session | None = None) -> list[Profile]:
    """Active profiles: you, your clients (CLIENTS_JSON / clients/) and website clients (Google Sheet).
    Without any clients: just you (single-user mode)."""
    raw: list[tuple[dict, Path]] = []
    env = os.environ.get("CLIENTS_JSON", "").strip()
    if env:
        data = json.loads(env)
        items = data.get("clients", []) if isinstance(data, dict) else data
        raw += [(d, CLIENTS_DIR) for d in items]
    elif CLIENTS_DIR.is_dir():
        for f in sorted(CLIENTS_DIR.glob("*.json")):
            try:
                d = json.loads(f.read_text(encoding="utf-8"))
            except json.JSONDecodeError as e:
                log.error("Client file %s is not valid JSON: %s", f.name, e)
                continue
            if isinstance(d, dict) and "id" in d:          # skip CV backup files in the same folder
                raw.append((d, CLIENTS_DIR))
    profiles: list[Profile] = []
    for d, base in raw:
        try:
            profiles.append(profile_from_dict(d, base))
        except (ValueError, OSError, json.JSONDecodeError) as e:
            log.error("Skipping a client profile: %s", e)
    ids = [p.id for p in profiles]
    if len(ids) != len(set(ids)):
        raise SystemExit("Two client profiles have the same id")
    sheet = fetch_sheet_clients(session)
    if "me" not in ids:
        me = default_profile()
        if me.chat_id or me.discord or not (profiles or sheet):
            profiles.insert(0, me)
    # Website clients: skip anyone already set up by hand (same id or same Telegram chat, e.g. you)
    taken_ids = {p.id for p in profiles}
    taken_chats = {p.chat_id for p in profiles if p.chat_id}
    for c in sheet:
        try:
            sp = profile_from_sheet(c)
        except ValueError as e:
            log.error("Skipping a website client: %s", e)
            continue
        if sp.id in taken_ids or not sp.chat_id or sp.chat_id in taken_chats:
            continue
        profiles.append(sp)
        taken_ids.add(sp.id)
        taken_chats.add(sp.chat_id)
    return [p for p in profiles if p.active]


# ---------- State ------------------------------------------------------------

def load_state() -> dict:
    try:
        state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        state = {}
    clients = state.setdefault("clients", {})
    # Files from the single-user version: their lists belong to you ("me")
    if "seen" in state or "rejected" in state:
        me = clients.setdefault("me", {})
        me.setdefault("seen", {}).update(state.pop("seen", {}))
        me.setdefault("rejected", {}).update(state.pop("rejected", {}))
    state.setdefault("source_empty_runs", {})
    return state


def client_state(state: dict, pid: str) -> dict:
    """{"seen": {job key: {...}}, "rejected": {job key: time}} for one client."""
    c = state["clients"].setdefault(pid, {})
    c.setdefault("seen", {})
    c.setdefault("rejected", {})
    return c


def save_state(state: dict) -> None:
    cutoff = datetime.now(timezone.utc) - timedelta(days=SEEN_RETENTION_DAYS)

    def fresh(ts: str) -> bool:
        try:
            return datetime.fromisoformat(ts) >= cutoff
        except ValueError:
            return False

    for c in state["clients"].values():
        c["seen"] = {k: v for k, v in c.get("seen", {}).items() if fresh(v.get("t", ""))}
        c["rejected"] = {k: v for k, v in c.get("rejected", {}).items() if fresh(v)}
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
                               + f"**Source:** {j.source}"
                               + (f"\n🗓 {age_label(j)}" if age_label(j) else ""),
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
                     f"{skills}\n   📍 {html.escape(j.source)}"
                     + (f"\n   🗓 {age_label(j)}" if age_label(j) else ""))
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

def build_packs(jobs: list[Job], out_dir: Path, cv: object = "website") -> list[dict]:
    """Run application_pack.js for these jobs, with your website CV or a client's raw CV.
    Returns its JSON list ([] on any problem)."""
    node = shutil.which("node")
    if not APPLICATION_PACKS or not jobs or not cv:
        return []
    if not node or not PACK_SCRIPT.exists():
        log.warning("Application packs skipped: Node.js or %s not found", PACK_SCRIPT.name)
        return []
    cv_file = ""
    if isinstance(cv, dict):
        cv_file = str(out_dir / "cv.json")
        Path(cv_file).write_text(json.dumps(cv), encoding="utf-8")
    payload = [{"id": j.key, "title": j.title, "company": j.company, "url": j.url,
                "text": (j.text or j.title)[:20000], "cv_file": cv_file} for j in jobs]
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
    if age_label(job):
        lines.append(f"🗓 {age_label(job)}")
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
    lines.append(("Review before sending. Every fact comes from your own CV. Fine-tune: " + CV_TAILOR_URL))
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


def _channels(profile: Profile | None) -> tuple[str, str, str]:
    """(discord webhook, telegram token, telegram chat) for a profile (default: you, from .env)."""
    p = profile or default_profile()
    return p.discord, os.environ.get("TELEGRAM_BOT_TOKEN", "").strip(), p.chat_id


def send_packs(jobs: list[Job], session: requests.Session, profile: Profile | None = None) -> int:
    """Build and send application packs for up to the profile's limit. Returns packs sent."""
    p = profile or default_profile()
    discord, tg_token, tg_chat = _channels(p)
    if not p.packs or not p.cv or (not discord and not (tg_token and tg_chat)):
        return 0
    chosen = jobs[:p.max_packs]
    with tempfile.TemporaryDirectory(prefix="packs-") as tmp:
        packs = build_packs(chosen, Path(tmp), p.cv)
        by_id = {x.get("id"): x for x in packs}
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
    log.info("[%s] Application packs sent: %d of %d", p.id, sent, len(chosen))
    return sent


def notify_text(text: str, session: requests.Session, profile: Profile | None = None) -> None:
    """Plain-text message (used for health warnings)."""
    discord, tg_token, tg_chat = _channels(profile)
    try:
        if discord:
            session.post(discord, json={"username": "Kenya Job Monitor", "content": text[:2000]},
                         timeout=REQUEST_TIMEOUT)
        if tg_token and tg_chat:
            session.post(f"https://api.telegram.org/bot{tg_token}/sendMessage",
                         data={"chat_id": tg_chat, "text": text[:4000]}, timeout=REQUEST_TIMEOUT)
    except requests.RequestException as e:
        log.error("Warning message failed: %s", e)


def notify(jobs: list[Job], session: requests.Session, header: str, profile: Profile | None = None) -> bool:
    """Send to the profile's channels. Returns True if at least one succeeded."""
    discord, tg_token, tg_chat = _channels(profile)
    if not discord and not (tg_token and tg_chat):
        log.error("[%s] No alert channel: set TELEGRAM_BOT_TOKEN plus a chat id, or a Discord webhook.",
                  (profile or default_profile()).id)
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

def collect(fetcher: Fetcher, state: dict, sources: list[dict] | None = None) -> tuple[list[Job], list[str]]:
    """Returns (all listings found, names of sources that look broken)."""
    all_jobs: dict[str, Job] = {}
    quiet: list[str] = []
    for src in (SOURCES if sources is None else sources):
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


def evaluate(jobs: list[Job], fetcher: Fetcher, state: dict, fetch_details: bool,
             profiles: list[Profile] | None = None) -> dict[str, list[Job]]:
    """Matches per profile id. Each job page is opened at most once, whoever it is for."""
    profiles = profiles or [default_profile()]
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    matches: dict[str, list[Job]] = {p.id: [] for p in profiles}
    budget = [MAX_DETAIL_FETCHES]
    texts: dict[str, str] = {}

    def full_text(job: Job) -> str:
        if job.key in texts:
            return texts[job.key]
        text = f"{job.title}. {job.summary}"
        # RSS items often carry the whole post already; no need to open the page
        if job.src.get("type") == "rss" and len(job.summary) > 800:
            pass
        elif fetch_details and budget[0] > 0:
            budget[0] -= 1
            page = fetcher.get(job.url)
            if page:
                text += " " + extract_main_text(page)
                posted, closes = page_dates(page)
                if posted and not job.posted:
                    job.posted = posted
                job.closes = job.closes or closes
        elif fetch_details:
            log.debug("Detail budget used up; judging %r on listing text only", job.title)
        texts[job.key] = text
        return text

    for job in jobs:
        for p in profiles:
            cs = client_state(state, p.id)
            if job.key in cs["seen"] or job.key in cs["rejected"]:
                continue
            if not is_candidate(job, job.src, p):
                continue
            old = too_old(job)                  # date from the feed or listing: no page needed
            if old:
                log.info("[%s] SKIP (%s): %s", p.id, old, job.title)
                cs["rejected"][job.key] = now
                continue
            text = full_text(job)
            old = too_old(job)                  # date found on the job page itself
            if old:
                log.info("[%s] SKIP (%s): %s", p.id, old, job.title)
                cs["rejected"][job.key] = now
                continue
            if p.skip_ebk and requires_ebk(text, p.skip_ebk_even_if_optional):
                log.info("[%s] SKIP (EBK required): %s", p.id, job.title)
                cs["rejected"][job.key] = now
                continue
            skills = find_skills(text, p.skill_keywords)
            company = watched_company(f"{job.title} {job.src.get('name', '')}", p.watch_companies)
            # Watched employers: a generic "Vacancies at KenGen" post counts if the
            # full text has a matching role or skill.
            if company and not skills and not any_match(p.role_keywords, text):
                log.debug("[%s] SKIP (%s post with no matching role): %s", p.id, company, job.title)
                cs["rejected"][job.key] = now
                continue
            if p.require_skill_match and not skills and not company:
                log.debug("[%s] SKIP (no skill keyword): %s", p.id, job.title)
                cs["rejected"][job.key] = now
                continue
            log.info("[%s] MATCH: %s  [%s]  %s", p.id, job.title, ", ".join(skills) or "role", job.url)
            matches[p.id].append(dataclasses.replace(job, skills=skills, company=company, text=text))
    return matches


def export_clients() -> int:
    """clients/*.json, with each CV file embedded, as compact JSON for a GitHub secret."""
    out = []
    for f in sorted(CLIENTS_DIR.glob("*.json")):
        d = json.loads(f.read_text(encoding="utf-8"))
        if not (isinstance(d, dict) and "id" in d):
            continue
        profile_from_dict(d, CLIENTS_DIR)                     # validate (raises on a bad profile)
        if isinstance(d.get("cv"), str) and d["cv"] != "website":
            d = dict(d, cv=_load_cv(d["cv"], CLIENTS_DIR))
        out.append(d)
    text = json.dumps({"clients": out}, ensure_ascii=False, separators=(",", ":"))
    print(text)
    size = len(text.encode("utf-8"))
    print(f"\n{len(out)} profiles, {size / 1024:.1f} KB" + ("  ⚠️ over GitHub's 48 KB secret limit" if size > 48 * 1024 else ""),
          file=sys.stderr)
    return 0 if size <= 48 * 1024 else 1


SAMPLE_ADVERT = Job(
    title="Mechanical Design Engineer (SAMPLE ADVERT)",
    url="https://example.com/sample-mechanical-design-engineer",
    source="built-in sample advert",
    company="Sample Manufacturing Ltd",
    summary="",
    text=("Mechanical Design Engineer (SAMPLE ADVERT). Sample Manufacturing Ltd, Nairobi. "
          "We design and fabricate food-processing machinery and steel structures. "
          "Responsibilities: produce 3D models and detailed 2D manufacturing drawings in SolidWorks and AutoCAD; "
          "apply GD&T and prepare bills of materials; build and test prototypes with the workshop; "
          "run basic FEA checks on frames and brackets; support CNC machining and sheet-metal fabrication; "
          "improve designs for manufacturability and cost. "
          "Requirements: BSc/BEng in Mechanical Engineering or related; 1-3 years in mechanical design; "
          "strong SolidWorks and AutoCAD; experience with prototyping and 3D printing; good communication. "
          "Registration with EBK is an added advantage. "
          "Apply by sending your CV and cover letter to careers@example.com before 31 December 2026."),
)


def sample_pack(fetcher: "Fetcher", profile: Profile, skip: Iterable[str] = ()) -> int:
    """Send one sample alert + application pack to profile: the best recent real match (even if it
    was sent before), else SAMPLE_ADVERT. Adverts naming any word in skip (e.g. a company you've
    already seen a sample for) are left out. Remembers nothing."""
    skip = [w.strip().lower() for w in skip if w.strip()]
    log.info("[%s] Sample pack: looking for a recent real advert that matches", profile.id)
    state = {"source_empty_runs": {}, "clients": {}}
    quick = [s for s in SOURCES if "search" not in s["name"].lower()]
    jobs, _ = collect(fetcher, state, quick)
    candidates = [j for j in jobs if is_candidate(j, j.src, profile) and not too_old(j)][:15]
    found = evaluate(candidates, fetcher, state, True, [profile])[profile.id]
    found = [j for j in found if not any(w in f"{j.title} {j.url} {j.text}".lower() for w in skip)]
    found.sort(key=lambda j: (len(j.skills), len(j.text)), reverse=True)
    if found:
        job, note = found[0], "a real recent advert (you may have had it already)"
    else:
        job = dataclasses.replace(SAMPLE_ADVERT, skills=find_skills(SAMPLE_ADVERT.text, profile.skill_keywords))
        note = "a made-up example advert (no recent real one matched)"
    log.info("[%s] Sample pack for: %s (%s)", profile.id, job.title, note)
    if not notify([job], fetcher.session, f"🧪 SAMPLE alert: how your alerts look. Built from {note}", profile=profile):
        return 1
    sent = send_packs([job], fetcher.session, profile=dataclasses.replace(profile, packs=True, max_packs=1))
    return 0 if sent else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Kenya job monitor (you and your clients)")
    ap.add_argument("--dry-run", action="store_true", help="print matches; send nothing, save nothing")
    ap.add_argument("--test-alert", action="store_true", help="send a test alert to every active profile and exit")
    ap.add_argument("--sample-pack", action="store_true",
                    help="send one sample alert with its CV, cover letter and email to you (or --client) and exit; remembers nothing")
    ap.add_argument("--sample-skip", help="with --sample-pack: leave out adverts naming any of these comma-separated words (e.g. a company)")
    ap.add_argument("--client", help="run for this profile id only (e.g. c01)")
    ap.add_argument("--no-details", action="store_true", help="don't open individual job pages")
    ap.add_argument("--no-packs", action="store_true", help="don't build application packs")
    ap.add_argument("--packs-dir", help="with --dry-run: write application packs to this folder to preview them")
    ap.add_argument("--export-clients", action="store_true",
                    help="print the clients/ folder (profiles with their CVs) as one line for the CLIENTS_JSON secret")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args(argv)

    if args.export_clients:
        return export_clients()
    load_env_file()
    setup_logging(args.verbose)
    fetcher = Fetcher()
    profiles = load_profiles(fetcher.session)
    if args.client:
        profiles = [p for p in profiles if p.id == args.client]
        if not profiles:
            log.error("No active profile with id %r", args.client)
            return 1
    log.info("Profiles: %s", ", ".join(p.id for p in profiles))

    if args.sample_pack:
        target = next((p for p in profiles if p.id == (args.client or "me")), None) or (profiles[0] if profiles else None)
        if target is None:
            log.error("No profile to send the sample to")
            return 1
        return sample_pack(fetcher, target, (args.sample_skip or "").split(","))

    if args.test_alert:
        demo = Job(title="TEST – your job alerts are connected",
                   url="https://example.com/job/test", source="job_monitor.py --test-alert",
                   skills=["SolidWorks", "Prototyping"])
        results = {p.id: notify([demo], fetcher.session, "✅ Kenya Job Monitor is connected", profile=p) for p in profiles}
        log.info("Test alerts: %s", ", ".join(f"{k} {'sent' if v else 'FAILED'}" for k, v in results.items()))
        return 0 if all(results.values()) else 1

    # One shared scrape: your sources plus every client's extra search terms and companies
    extra_terms = [t for t in dict.fromkeys(t for p in profiles for t in p.search_terms) if t not in SEARCH_TERMS]
    extra_companies = [c for c in dict.fromkeys(c for p in profiles for c in p.watch_companies) if c not in WATCH_COMPANIES]
    sources = SOURCES + (_search_sources(extra_terms, extra_companies) if extra_terms or extra_companies else [])

    state = load_state()
    started = time.monotonic()
    jobs, quiet_sources = collect(fetcher, state, sources)
    if not jobs:
        log.error("No listings fetched from any source (network blocked or all sites changed?)")
    matches = evaluate(jobs, fetcher, state, not args.no_details, profiles)
    log.info("Run finished in %.0fs: %d listings; new matches: %s", time.monotonic() - started, len(jobs),
             ", ".join(f"{pid} {len(m)}" for pid, m in matches.items()))

    if args.dry_run:
        for p in profiles:
            for j in matches[p.id]:
                print(f"[{p.id}] {j.title} [{', '.join(j.skills)}]\n  {j.url}")
            if args.packs_dir and matches[p.id] and not args.no_packs and p.cv:
                out = Path(args.packs_dir) / p.id
                out.mkdir(parents=True, exist_ok=True)
                for x in build_packs(matches[p.id][:p.max_packs], out, p.cv):
                    print(f"  [{p.id}] pack: {x.get('role') or '(general)'} @ {x.get('company') or '?'} -> {', '.join(x.get('files', []))}")
        return 0

    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for p in profiles:
        found = matches[p.id]
        if not found:
            continue
        header = f"💼 {len(found)} new job{'s' if len(found) != 1 else ''} in Kenya matching your profile"
        if notify(found, fetcher.session, header, profile=p):
            cs = client_state(state, p.id)
            for j in found:
                cs["seen"][j.key] = {"t": now, "title": j.title, "url": j.url}
            if not args.no_packs:
                send_packs(found, fetcher.session, profile=p)
        else:
            log.error("[%s] Alerts not delivered; matches will be retried next run", p.id)
    if quiet_sources:
        log.warning("Sources quiet for %d runs: %s", QUIET_SOURCE_WARN_RUNS, quiet_sources)
        for p in (x for x in profiles if x.admin):
            notify_text("⚠️ Job monitor: these sources returned 0 listings "
                        f"{QUIET_SOURCE_WARN_RUNS} runs in a row (site down, blocked, or layout changed — "
                        "check its URL / link_pattern in job_monitor.py):\n- " + "\n- ".join(quiet_sources),
                        fetcher.session, profile=p)
    save_state(state)
    return 0 if jobs else 2


if __name__ == "__main__":
    sys.exit(main())
