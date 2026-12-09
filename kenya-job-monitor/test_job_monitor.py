"""Offline tests: python -m unittest test_job_monitor -v"""
import json
import re
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import job_monitor as jm

LISTING_HTML = """
<html><body><nav><a href="/listings/login">Login</a></nav>
<main>
 <article><a href="/listings/mechanical-design-engineer-abc123"><img alt=""></a>
   <a href="/listings/mechanical-design-engineer-abc123?utm_source=x">Mechanical Design Engineer</a>
   <p>Acme Manufacturing · Nairobi</p></article>
 <article><a href="/listings/cad-technician-def456">CAD Technician</a><p>Thika</p></article>
 <article><a href="/listings/senior-civil-engineer-ghi789">Senior Civil Engineer</a></article>
 <article><a href="/listings/accountant-jkl000">Accountant</a></article>
 <article><a href="/listings/production-engineer-zzz111">Production Engineer</a></article>
</main></body></html>
"""

DETAILS = {
    "mechanical-design-engineer-abc123":
        "<article><h1>Mechanical Design Engineer</h1><ul><li>3 years with SolidWorks and rapid prototyping</li>"
        "<li>Registration with EBK is an added advantage.</li></ul></article>",
    "cad-technician-def456":
        "<article><p>Proficiency in AutoCAD. Must be registered with the Engineers Board of Kenya (EBK).</p></article>",
    "production-engineer-zzz111":
        "<article><p>Run the bottling line. Strong people skills.</p></article>",
}

RSS = """<?xml version="1.0"?><rss version="2.0"
 xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel>
 <item><title>Draughtsman Job at Kenya Steel Ltd</title><link>https://blog.example/draughtsman</link>
   <content:encoded><![CDATA[<p>Use AutoCAD and Inventor daily.</p>]]></content:encoded></item>
 <item><title>Sales Executive</title><link>https://blog.example/sales</link><description>Sell.</description></item>
</channel></rss>"""


def fake_get(url):
    if url.endswith("/feed/"):
        return RSS
    if "listings" in url and "/listings/" in url:
        slug = url.rsplit("/", 1)[-1].split("?")[0]
        return DETAILS.get(slug, "")
    if "blog.example" in url:
        return ""  # detail fetch for RSS item: rely on feed content
    return LISTING_HTML


def setUpModule():
    # Never pick up real client profiles or secrets while testing
    patcher = mock.patch.dict(jm.os.environ, {"CLIENTS_JSON": "", "TELEGRAM_CHAT_ID": "", "DISCORD_WEBHOOK_URL": "",
                                              "TELEGRAM_BOT_TOKEN": "", "ALERTS_KEY": "", "ALERTS_URL": ""})
    patcher.start()
    unittest.addModuleCleanup(patcher.stop)
    d = mock.patch.object(jm, "CLIENTS_DIR", Path(tempfile.mkdtemp()) / "none")
    d.start()
    unittest.addModuleCleanup(d.stop)


class FilterTests(unittest.TestCase):
    def test_ebk_required_vs_optional(self):
        self.assertTrue(jm.requires_ebk("Must be registered with the Engineers Board of Kenya."))
        self.assertTrue(jm.requires_ebk("Requirements: EBK registration."))
        self.assertTrue(jm.requires_ebk("Registered Graduate Engineer with EBK"))
        self.assertFalse(jm.requires_ebk("EBK registration will be an added advantage."))
        self.assertFalse(jm.requires_ebk("Registration with ERB is preferred."))
        self.assertTrue(jm.requires_ebk("EBK registration is preferred but required for this grade."))
        self.assertFalse(jm.requires_ebk("Experience with SolidWorks."))
        self.assertFalse(jm.requires_ebk("Webkit developer"))  # 'EBK' inside a word

    def test_skills(self):
        self.assertEqual(jm.find_skills("Solid Works and Auto CAD"), ["SolidWorks", "AutoCAD"])
        self.assertEqual(jm.find_skills("Good CAD skills"), ["CAD (general)"])
        self.assertEqual(jm.find_skills("Prototyping new products"), ["Prototyping"])
        self.assertEqual(jm.find_skills("Decadent cadence"), [])

    def test_normalize_url(self):
        self.assertEqual(jm.normalize_url("https://www.X.com/a/?utm_source=t&id=2#top"),
                         jm.normalize_url("https://x.com/a?id=2"))

    def test_html_listing_parse(self):
        src = {"name": "t", "url": "https://bm.example/jobs", "link_pattern": r"/listings/[\w-]+"}
        titles = sorted(j.title for j in jm.parse_html_listing(LISTING_HTML, src))
        self.assertIn("Mechanical Design Engineer", titles)
        self.assertEqual(titles.count("Mechanical Design Engineer"), 1)  # deduped
        self.assertNotIn("", titles)


class PipelineTest(unittest.TestCase):
    def test_end_to_end(self):
        tmp = Path(tempfile.mkdtemp())
        sources = [
            {"name": "Board", "type": "html", "url": "https://bm.example/jobs", "link_pattern": r"/listings/[\w-]+"},
            {"name": "Blog", "type": "rss", "url": "https://blog.example/feed/"},
        ]
        sent = []
        with mock.patch.multiple(jm, SOURCES=sources, STATE_FILE=tmp / "seen.json",
                                 LOG_FILE=tmp / "log.txt", ENV_FILE=tmp / ".env"), \
             mock.patch.object(jm.Fetcher, "get", side_effect=lambda self_url: fake_get(self_url)), \
             mock.patch.object(jm, "notify", side_effect=lambda jobs, s, h, **kw: sent.append(jobs) or True):
            self.assertEqual(jm.main([]), 0)
            titles = sorted(j.title for j in sent[0])
            # Mechanical (SolidWorks, EBK optional) + Draughtsman (AutoCAD via RSS) only
            self.assertEqual(titles, ["Draughtsman Job at Kenya Steel Ltd", "Mechanical Design Engineer"])
            # Second run: nothing new is re-sent
            sent.clear()
            jm.main([])
            self.assertEqual(sent, [])
        state = json.loads((tmp / "seen.json").read_text())
        me = state["clients"]["me"]
        self.assertEqual(len(me["seen"]), 2)
        self.assertEqual(len(me["rejected"]), 2)  # CAD tech (EBK) + production eng (no skill)


class BackgroundCoverageTests(unittest.TestCase):
    def cand(self, title, src_name="x"):
        return jm.is_candidate(jm.Job(title=title, url="https://x/1", source=src_name), {"name": src_name})

    def test_roles_from_cv_are_candidates(self):
        for t in ["Graduate Engineer Trainee", "CAD Technician", "Draughtsman (Civil/Mechanical)",
                  "Revit BIM Modeller", "FEA Simulation Engineer", "Fabrication Supervisor",
                  "CNC Machinist", "Product Development Engineer", "Workshop Technician",
                  "Maintenance Inspector", "3D Modeller", "SolidWorks Trainer", "R&D Technologist",
                  "HVAC Design Engineer", "Sheet Metal Designer", "13 Vacancies Open At KenGen"]:
            self.assertTrue(self.cand(t), t)

    def test_unrelated_roles_are_not(self):
        for t in ["Accountant", "Software Engineer", "Sales Executive", "Nurse", "Civil Engineer",
                  "Graphic Designer"]:   # graphic design is off by default
            self.assertFalse(self.cand(t), t)

    def test_portal_links_need_a_role_title(self):
        self.assertFalse(self.cand("Login", "KenGen – careers portal"))
        self.assertTrue(self.cand("Mechanical Technician", "Bamburi – MyJobMag company page"))

    def test_new_skills(self):
        skills = jm.find_skills("Experience with Revit, Abaqus, laser cutting, lathe work and DFM.")
        for k in ["Revit/BIM", "FEA", "Laser cutting", "Machining", "DFM"]:
            self.assertIn(k, skills)

    def test_common_ad_phrases_are_not_skills(self):
        self.assertEqual(jm.find_skills("We have zero tolerance to corruption. Rendering support to the team."), [])

    def test_watched_company_post_needs_role_in_text(self):
        tmp = Path(tempfile.mkdtemp())
        rss = """<rss><channel>
          <item><title>7 Vacancies Open At KenGen</title><link>https://b.example/kengen-1</link>
            <description>Mechanical Technician (Olkaria). Diploma in Mechanical Engineering.</description></item>
          <item><title>4 Vacancies Open At KenGen</title><link>https://b.example/kengen-2</link>
            <description>Accountant and HR officer roles.</description></item>
          <item><title>Vacancies At KenGen</title><link>https://b.example/kengen-3</link>
            <description>Mechanical Engineer. Must be registered with EBK.</description></item>
        </channel></rss>"""
        sent = []
        with mock.patch.multiple(jm, SOURCES=[{"name": "Blog", "type": "rss", "url": "https://b.example/feed/"}],
                                 STATE_FILE=tmp / "s.json"), \
             mock.patch.object(jm.Fetcher, "get", side_effect=lambda u: rss if u.endswith("/feed/") else ""), \
             mock.patch.object(jm, "notify", side_effect=lambda jobs, s, h, **kw: sent.extend(jobs) or True):
            jm.main([])
        self.assertEqual([(j.title, j.company) for j in sent], [("7 Vacancies Open At KenGen", "KenGen")])


class SourceHealthTests(unittest.TestCase):
    def test_empty_search_is_not_broken_but_failed_download_is(self):
        tmp = Path(tempfile.mkdtemp())
        sources = [
            {"name": "Search", "type": "rss", "url": "https://s.example/?s=x&feed=rss2", "may_be_empty": True},
            {"name": "Down", "type": "rss", "url": "https://down.example/feed/", "may_be_empty": True},
            {"name": "Category", "type": "rss", "url": "https://c.example/feed/"},
        ]
        empty_feed = "<rss><channel></channel></rss>"
        get = lambda url: None if "down" in url else empty_feed
        with mock.patch.multiple(jm, SOURCES=sources, STATE_FILE=tmp / "seen.json"), \
             mock.patch.object(jm.Fetcher, "get", side_effect=get):
            state = jm.load_state()
            quiet = []
            for _ in range(jm.QUIET_SOURCE_WARN_RUNS):
                quiet += jm.collect(jm.Fetcher(), state)[1]
        self.assertEqual(sorted(quiet), ["Category", "Down"])


class NotifierTests(unittest.TestCase):
    def test_telegram_escapes_and_chunks(self):
        session = mock.Mock()
        session.post.return_value = mock.Mock(ok=True, status_code=200)
        jobs = [jm.Job(title=f"Engineer <{i}> & Co", url=f"https://x/{i}?a=1&b=2", source="S",
                       skills=["AutoCAD"]) for i in range(80)]
        with mock.patch.object(jm.time, "sleep"):
            self.assertTrue(jm.send_telegram("T", "C", jobs, session, "hdr"))
        self.assertGreater(session.post.call_count, 1)
        for call in session.post.call_args_list:
            text = call.kwargs["data"]["text"]
            self.assertLessEqual(len(text), 4096)
            self.assertNotIn("<0>", text)

    def test_discord_batches_of_ten(self):
        session = mock.Mock()
        session.post.return_value = mock.Mock(status_code=204)
        jobs = [jm.Job(title=f"J{i}", url=f"https://x/{i}", source="S") for i in range(23)]
        with mock.patch.object(jm.time, "sleep"):
            self.assertTrue(jm.send_discord("https://discord/webhook", jobs, session, "hdr"))
        self.assertEqual(session.post.call_count, 3)
        self.assertEqual(len(session.post.call_args_list[0].kwargs["json"]["embeds"]), 10)


JD = ("Mechanical Design Engineer at Acme Manufacturing Ltd, Nairobi. Responsibilities: 3D models and 2D drawings "
      "in SolidWorks, prototyping and sheet metal fabrication. Requirements: BSc Mechanical Engineering, SolidWorks, "
      "AutoCAD, DFM. ANSYS preferred. Send your CV to jobs@acme.co.ke or info@jobsite.example")


@unittest.skipUnless(shutil.which("node"), "Node.js not installed")
class ApplicationPackTests(unittest.TestCase):
    def test_builds_cv_letter_and_email(self):
        job = jm.Job(title="Mechanical Design Engineer Job at Acme Manufacturing Ltd",
                     url="https://www.jobsite.example/job/1", source="S", text=JD)
        with tempfile.TemporaryDirectory() as tmp:
            packs = jm.build_packs([job], Path(tmp))
            self.assertEqual(len(packs), 1)
            p = packs[0]
            self.assertEqual((p["role"], p["company"]), ("Mechanical Design Engineer", "Acme Manufacturing Ltd"))
            self.assertIn("SolidWorks", p["fit"]["matched"])
            self.assertIn("ANSYS", " ".join(p["fit"]["gaps"]))        # a gap, never claimed
            self.assertEqual(p["email"]["to"], "jobs@acme.co.ke")      # not the job site's own address
            self.assertEqual(len(p["files"]), 2)
            for f in p["files"]:
                self.assertTrue(Path(f).exists() and Path(f).stat().st_size > 1000, f)
                if f.endswith(".pdf"):
                    pages = len(__import__("re").findall(rb"/Type\s*/Page(?![s\w])", Path(f).read_bytes()))
                    self.assertEqual(pages, 1, f)


class PackMessageTests(unittest.TestCase):
    PACK = {"id": "k", "role": "Design <Engineer>", "company": "Acme & Co", "general": False,
            "fit": {"coverage": 90, "matched": ["SolidWorks"], "gaps": ["ANSYS"], "checks": ["Asks for 3+ years experience."]},
            "email": {"to": "jobs@acme.co.ke", "subjects": ["Application: Design Engineer"], "body": "Dear Hiring Team,\n<hi>"},
            "files": []}

    def test_telegram_message_is_escaped(self):
        job = jm.Job(title="t", url="https://x/1?a=1&b=2", source="S")
        msg = jm.pack_message(job, self.PACK, html_mode=True)
        self.assertIn("Design &lt;Engineer&gt; at Acme &amp; Co", msg)
        self.assertIn("<pre>Dear Hiring Team,\n&lt;hi&gt;</pre>", msg)
        self.assertIn("jobs@acme.co.ke", msg)
        self.assertIn("never claimed", msg)

    def test_telegram_sends_message_and_files(self):
        session = mock.Mock()
        session.post.return_value = mock.Mock(ok=True, status_code=200)
        with tempfile.TemporaryDirectory() as tmp:
            files = []
            for n in ("CV.pdf", "Cover-Letter.pdf"):
                (Path(tmp) / n).write_bytes(b"%PDF-1.4 test")
                files.append(str(Path(tmp) / n))
            pack = dict(self.PACK, files=files)
            with mock.patch.object(jm.time, "sleep"):
                self.assertTrue(jm.send_pack_telegram("T", "C", jm.Job(title="t", url="https://x", source="S"), pack, session))
        urls = [c.args[0] for c in session.post.call_args_list]
        self.assertEqual(sum(u.endswith("/sendMessage") for u in urls), 1)
        self.assertEqual(sum(u.endswith("/sendDocument") for u in urls), 2)

    def test_packs_follow_alerts_but_not_dry_runs(self):
        tmp = Path(tempfile.mkdtemp())
        rss = "<rss><channel><item><title>CAD Designer</title><link>https://b.example/1</link>" \
              "<description>AutoCAD drawings.</description></item></channel></rss>"
        with mock.patch.multiple(jm, SOURCES=[{"name": "B", "type": "rss", "url": "https://b.example/feed/"}],
                                 STATE_FILE=tmp / "s.json"), \
             mock.patch.object(jm.Fetcher, "get", side_effect=lambda u: rss if u.endswith("/feed/") else ""), \
             mock.patch.object(jm, "notify", return_value=True), \
             mock.patch.object(jm, "send_packs") as packs:
            jm.main(["--dry-run"])
            packs.assert_not_called()
            jm.main([])
            packs.assert_called_once()
            self.assertEqual([j.title for j in packs.call_args.args[0]], ["CAD Designer"])
            self.assertIn("AutoCAD", packs.call_args.args[0][0].text)


CLIENT_CV = {"format": "nexus-cv-tailor", "version": 1, "cv": {
    "person": {"name": "Sample Client", "title": "Civil Engineer", "location": "Nakuru, Kenya", "phone": "+254 700 000 000"},
    "summary": "Civil engineering graduate with AutoCAD Civil 3D and site supervision experience.",
    "experience": [{"role": "Graduate Civil Engineer", "org": "Rift Roads Ltd", "dates": "2025 – Present",
                    "points": ["Prepared road drawings in AutoCAD Civil 3D.", "Supervised culvert works on site."]}],
    "education": [{"title": "BSc Civil Engineering", "org": "JKUAT", "dates": "2020 – 2024"}],
    "skills": ["AutoCAD Civil 3D", "Site supervision"]}}

CIVIL = {"id": "c01", "name": "Sample client", "telegram_chat_id": "111", "cv": CLIENT_CV,
         "include_default_keywords": False, "role_keywords": ["civil engineer", "site engineer"],
         "skill_keywords": {"AutoCAD": "auto\\s?cad", "Civil 3D": "civil 3d"},
         "search_terms": ["civil engineer"], "skip_ebk": False}


class ClientProfileTests(unittest.TestCase):
    def test_profiles_from_env_secret_and_owner_added(self):
        env = {"CLIENTS_JSON": json.dumps({"clients": [CIVIL, {"id": "Jane Doe", "telegram_chat_id": "1"}]}),
               "TELEGRAM_CHAT_ID": "999"}
        with mock.patch.dict(jm.os.environ, env):
            profiles = jm.load_profiles()
        self.assertEqual([p.id for p in profiles], ["me", "c01"])     # the bad id (a name) is skipped
        me, c01 = profiles
        self.assertEqual((me.chat_id, me.cv, me.admin), ("999", "website", True))
        self.assertEqual(c01.cv["person"]["name"], "Sample Client")      # backup unwrapped
        self.assertNotIn("mechanical", " ".join(c01.role_keywords))    # defaults replaced
        self.assertFalse(c01.admin)
        self.assertIn("civil engineer", c01.search_terms)

    def test_profiles_from_folder_with_cv_file(self):
        d = Path(tempfile.mkdtemp())
        (d / "jane-cv.json").write_text(json.dumps(CLIENT_CV))           # a backup file: not a profile
        (d / "c01.json").write_text(json.dumps(dict(CIVIL, cv="jane-cv.json")))
        (d / "c02.json").write_text(json.dumps({"id": "c02", "telegram_chat_id": "222", "active": False}))
        (d / "c03.json").write_text(json.dumps({"id": "c03", "telegram_chat_id": "333",
                                                "role_keywords": ["piping (designer|engineer)", "[broken"]}))
        with mock.patch.object(jm, "CLIENTS_DIR", d):
            profiles = jm.load_profiles()
        self.assertEqual([p.id for p in profiles], ["c01", "c03"])     # c02 paused; no "me" without channels
        self.assertEqual(profiles[0].cv["person"]["name"], "Sample Client")
        c03 = profiles[1]
        self.assertIn("mechanical", c03.role_keywords)                   # defaults kept, extras added
        self.assertIn(re.escape("[broken"), c03.role_keywords)           # invalid regex matched literally
        self.assertIsNone(c03.cv)                                        # no CV: alerts only, no packs

    def test_old_single_user_state_moves_to_me(self):
        tmp = Path(tempfile.mkdtemp()) / "seen.json"
        tmp.write_text(json.dumps({"seen": {"k": {"t": "2026-12-01T00:00:00+00:00"}}, "rejected": {"r": "x"}}))
        with mock.patch.object(jm, "STATE_FILE", tmp):
            st = jm.load_state()
        self.assertEqual(list(st["clients"]["me"]["seen"]), ["k"])
        self.assertNotIn("seen", st)


class MultiUserPipelineTests(unittest.TestCase):
    RSS = """<rss><channel>
      <item><title>Mechanical Design Engineer</title><link>https://b.example/mech</link></item>
      <item><title>Civil Engineer</title><link>https://b.example/civil</link></item>
      <item><title>Accountant</title><link>https://b.example/acc</link></item>
    </channel></rss>"""
    PAGES = {"https://b.example/mech": "<article>SolidWorks and prototyping.</article>",
             "https://b.example/civil": "<article>AutoCAD Civil 3D. Must be registered with EBK.</article>"}

    def run_main(self, tmp, sent, gets, argv=()):
        def get(url):
            gets.append(url)
            return self.RSS if url.endswith("/feed/") else self.PAGES.get(url, "")
        env = {"CLIENTS_JSON": json.dumps([CIVIL]), "TELEGRAM_CHAT_ID": "999", "TELEGRAM_BOT_TOKEN": "T"}
        with mock.patch.dict(jm.os.environ, env), \
             mock.patch.multiple(jm, SOURCES=[{"name": "B", "type": "rss", "url": "https://b.example/feed/"}],
                                 STATE_FILE=tmp / "s.json"), \
             mock.patch.object(jm.Fetcher, "get", side_effect=get), \
             mock.patch.object(jm, "_search_sources", return_value=[]), \
             mock.patch.object(jm, "notify", side_effect=lambda jobs, s, h, profile=None: sent.append((profile.id, [j.title for j in jobs])) or True), \
             mock.patch.object(jm, "send_packs") as packs:
            jm.main(list(argv))
        return packs

    def test_each_client_gets_their_own_jobs(self):
        tmp = Path(tempfile.mkdtemp())
        sent, gets = [], []
        packs = self.run_main(tmp, sent, gets)
        self.assertEqual(sorted(sent), [("c01", ["Civil Engineer"]),            # EBK allowed for c01
                                        ("me", ["Mechanical Design Engineer"])])
        self.assertEqual(gets.count("https://b.example/mech"), 1)    # each job page opened once
        self.assertEqual(gets.count("https://b.example/civil"), 1)
        self.assertEqual({c.kwargs["profile"].id for c in packs.call_args_list}, {"me", "c01"})
        # Second run: nothing is repeated, for anyone
        sent.clear()
        self.run_main(tmp, sent, [])
        self.assertEqual(sent, [])
        st = json.loads((tmp / "s.json").read_text())
        self.assertEqual(set(st["clients"]), {"me", "c01"})
        civil = jm.Job(title="", url="https://b.example/civil", source="").key
        self.assertIn(civil, st["clients"]["c01"]["seen"])
        self.assertNotIn(civil, st["clients"]["me"]["seen"])

    def test_client_search_terms_join_the_shared_scrape(self):
        with mock.patch.dict(jm.os.environ, {"CLIENTS_JSON": json.dumps([CIVIL])}), \
             mock.patch.object(jm, "collect", return_value=([], [])) as collect, \
             mock.patch.object(jm, "STATE_FILE", Path(tempfile.mkdtemp()) / "s.json"):
            jm.main(["--dry-run"])
        names = [s["name"] for s in collect.call_args.args[2]]
        self.assertIn("BrighterMonday search: civil engineer", names)
        self.assertEqual(len(names), len(set(names)))


@unittest.skipUnless(shutil.which("node"), "Node.js not installed")
class ClientPackTests(unittest.TestCase):
    def test_pack_uses_the_clients_own_cv(self):
        job = jm.Job(title="Civil Engineer at Rift Roads Ltd", url="https://x.example/1", source="S",
                     text="Civil Engineer at Rift Roads Ltd. Requirements: AutoCAD Civil 3D, site supervision. ANSYS a plus.")
        with tempfile.TemporaryDirectory() as tmp:
            packs = jm.build_packs([job], Path(tmp), CLIENT_CV["cv"])
            self.assertEqual(len(packs), 1)
            self.assertIn("Sample Client", packs[0]["email"]["body"])
            self.assertNotIn("Edison", packs[0]["email"]["body"])
            self.assertNotIn("Nexus", packs[0]["email"]["body"])
            self.assertEqual(len(packs[0]["files"]), 2)


SHEET_CLIENTS = [
    {"id": "a1b2c3d4", "field": "civil", "keywords": "Site Engineer, Revit (BIM), x", "ebk": True, "chat_id": "555", "cv": CLIENT_CV["cv"]},
    {"id": "a9f8e7d6", "field": "graphic", "keywords": "", "ebk": False, "chat_id": "556", "cv": None},
    {"id": "aaaa0000", "field": "mechanical", "keywords": "", "ebk": False, "chat_id": "999", "cv": None},   # Edison connected too
    {"id": "Bad Name!", "field": "civil", "chat_id": "557"},
]


class SheetClientTests(unittest.TestCase):
    def sheet(self, clients, ok=True):
        resp = mock.Mock()
        resp.json.return_value = {"ok": ok, "clients": clients, "error": None if ok else "key"}
        session = mock.Mock()
        session.post.return_value = resp
        return session

    def test_nothing_is_fetched_without_the_key(self):
        session = self.sheet(SHEET_CLIENTS)
        self.assertEqual(jm.fetch_sheet_clients(session), [])
        session.post.assert_not_called()

    def test_website_clients_join_with_their_field_presets(self):
        session = self.sheet(SHEET_CLIENTS)
        with mock.patch.dict(jm.os.environ, {"ALERTS_KEY": "k", "TELEGRAM_CHAT_ID": "999"}):
            profiles = jm.load_profiles(session)
        self.assertEqual(session.post.call_args.kwargs["data"], {"action": "alerts-list", "key": "k"})
        self.assertIn("script.google.com", session.post.call_args.args[0])            # address from js/config.js
        self.assertEqual([p.id for p in profiles], ["me", "a1b2c3d4", "a9f8e7d6"])      # same chat as you: skipped; bad id: skipped
        civil, graphic = profiles[1], profiles[2]
        self.assertFalse(civil.skip_ebk)                                               # EBK-registered
        self.assertEqual(civil.cv["person"]["name"], "Sample Client")
        self.assertIn(re.escape("revit (bim)"), civil.role_keywords)                   # extras are words, not patterns
        self.assertIn("site engineer", civil.search_terms)
        self.assertNotIn("x", civil.search_terms)                                      # too short
        self.assertIsNone(graphic.cv)
        p = lambda title, prof: jm.is_candidate(jm.Job(title=title, url="https://x/1", source="S"), {}, prof)
        self.assertTrue(p("Structural Engineer", civil))
        self.assertFalse(p("Mechanical Design Engineer", civil))
        self.assertTrue(p("Graphic Designer", graphic))
        self.assertFalse(p("Civil Engineer", graphic))

    def test_sheet_problems_never_stop_your_alerts(self):
        with mock.patch.dict(jm.os.environ, {"ALERTS_KEY": "wrong", "TELEGRAM_CHAT_ID": "999"}):
            self.assertEqual([p.id for p in jm.load_profiles(self.sheet([], ok=False))], ["me"])
            broken = mock.Mock()
            broken.post.side_effect = jm.requests.ConnectionError("down")
            self.assertEqual([p.id for p in jm.load_profiles(broken)], ["me"])

    def test_website_client_gets_matching_jobs(self):
        rss = """<rss><channel><item><title>Structural Engineer</title><link>https://b.example/s</link>
                 <description>ETABS and AutoCAD Civil 3D. Must be registered with EBK.</description></item></channel></rss>"""
        sent = []
        session = self.sheet(SHEET_CLIENTS[:1])
        with mock.patch.dict(jm.os.environ, {"ALERTS_KEY": "k", "TELEGRAM_BOT_TOKEN": "T"}), \
             mock.patch.multiple(jm, SOURCES=[{"name": "B", "type": "rss", "url": "https://b.example/feed/"}],
                                 STATE_FILE=Path(tempfile.mkdtemp()) / "s.json"), \
             mock.patch.object(jm, "Fetcher") as F, \
             mock.patch.object(jm, "_search_sources", return_value=[]), \
             mock.patch.object(jm, "notify", side_effect=lambda jobs, s, h, profile=None: sent.append((profile.id, [j.title for j in jobs])) or True), \
             mock.patch.object(jm, "send_packs") as packs:
            F.return_value.session = session
            F.return_value.get.side_effect = lambda u: rss if u.endswith("/feed/") else ""
            jm.main([])
        self.assertEqual(sent, [("a1b2c3d4", ["Structural Engineer"])])
        self.assertEqual(packs.call_args.kwargs["profile"].cv["person"]["name"], "Sample Client")


if __name__ == "__main__":
    unittest.main()


class JobAgeTests(unittest.TestCase):
    NOW = jm.datetime(2026, 12, 9, 9, 0, tzinfo=jm.timezone.utc)

    def test_parse_date_formats(self):
        for s in ("2026-11-20", "2026-11-20T10:00:00+03:00", "Fri, 20 Nov 2026 07:00:00 +0000",
                  "20 November 2026", "20th Nov, 2026", "November 20, 2026", "Sept 20 2026", "20/11/2026"):
            d = jm.parse_date(s)
            self.assertIsNotNone(d, s)
            self.assertEqual((d.month, d.year), (11 if "Sep" not in s else 9, 2026), s)
        self.assertIsNone(jm.parse_date("soon"))
        self.assertIsNone(jm.parse_date(""))

    def test_listing_text(self):
        f = lambda t: jm.posted_from_text(t, self.NOW)
        self.assertEqual(f("Acme · Nairobi · 3 days ago"), self.NOW - jm.timedelta(days=3))
        self.assertEqual(f("2 months ago"), self.NOW - jm.timedelta(days=60))
        self.assertEqual(f("an hour ago").date(), self.NOW.date())
        self.assertEqual(f("Posted: yesterday"), self.NOW - jm.timedelta(days=1))
        self.assertEqual(f("Posted on 12 Oct 2026").date().isoformat(), "2026-10-12")
        # A bare date may be the deadline: not used
        self.assertIsNone(f("Deadline 30 Dec 2026"))
        self.assertIsNone(f("Acme Manufacturing · Nairobi"))

    def test_page_dates(self):
        page = ('<script type="application/ld+json">{"@context":"https://schema.org","@graph":['
                '{"@type":"WebPage","datePublished":"2026-12-01"},'
                '{"@type":"JobPosting","datePosted":"2026-10-01","validThrough":"2026-10-30T23:59"}]}</script>')
        posted, closes = jm.page_dates(page)
        self.assertEqual(posted.date().isoformat(), "2026-10-01")       # JobPosting wins over the page
        self.assertEqual(closes.date().isoformat(), "2026-10-30")
        wp = '<meta property="article:published_time" content="2026-12-05T08:00:00+00:00"><p>x</p>'
        self.assertEqual(jm.page_dates(wp)[0].date().isoformat(), "2026-12-05")
        t = '<time class="entry-date published" datetime="2026-12-02T09:00:00+03:00">2 Dec</time>'
        self.assertEqual(jm.page_dates(t)[0].date().isoformat(), "2026-12-02")
        self.assertEqual(jm.page_dates("<p>No dates here</p>"), (None, None))
        self.assertEqual(jm.page_dates('<script type="application/ld+json">{broken</script>'), (None, None))

    def test_too_old(self):
        J = lambda **kw: jm.Job(title="x", url="https://x/1", source="s", **kw)
        d = lambda n: self.NOW - jm.timedelta(days=n)
        self.assertEqual(jm.too_old(J(posted=d(29)), self.NOW), "")
        self.assertIn("over 30 days", jm.too_old(J(posted=d(31)), self.NOW))
        self.assertEqual(jm.too_old(J(), self.NOW), "")                   # unknown date: kept
        self.assertIn("closed", jm.too_old(J(posted=d(5), closes=d(3)), self.NOW))
        self.assertEqual(jm.too_old(J(posted=d(5), closes=d(-3)), self.NOW), "")
        with mock.patch.object(jm, "MAX_JOB_AGE_DAYS", 0):
            self.assertEqual(jm.too_old(J(posted=d(400)), self.NOW), "")
        self.assertEqual(jm.age_label(J(posted=d(3), closes=d(-11)), self.NOW), "posted 3 days ago · closes 20 Dec")
        self.assertEqual(jm.age_label(J(posted=self.NOW), self.NOW), "posted today")

    def test_pipeline_skips_old_posts(self):
        now = jm.datetime.now(jm.timezone.utc)
        rfc = lambda n: jm.email.utils.format_datetime(now - jm.timedelta(days=n))
        rss = f"""<?xml version="1.0"?><rss version="2.0"><channel>
          <item><title>Draughtsman Job at Kenya Steel</title><link>https://blog.example/new</link>
            <pubDate>{rfc(4)}</pubDate><description>AutoCAD and Inventor daily. {"x " * 450}</description></item>
          <item><title>CAD Draughtsman at Old Co</title><link>https://blog.example/old</link>
            <pubDate>{rfc(75)}</pubDate><description>AutoCAD daily.</description></item>
          <item><title>Mechanical Design Engineer</title><link>https://blog.example/closed</link>
            <pubDate>{rfc(6)}</pubDate><description>SolidWorks.</description></item>
        </channel></rss>"""
        closed_page = ('<script type="application/ld+json">{"@type":"JobPosting","validThrough":"'
                       + (now - jm.timedelta(days=2)).date().isoformat() + '"}</script><article>SolidWorks</article>')
        pages = {"https://feed.example/": rss, "https://blog.example/closed": closed_page}
        fetcher = mock.Mock()
        fetcher.get.side_effect = lambda u: pages.get(u, "")
        src = {"name": "Blog", "url": "https://feed.example/", "type": "rss"}
        state = {"source_empty_runs": {}, "clients": {}}
        jobs, _ = jm.collect(fetcher, state, [src])
        found = jm.evaluate(jobs, fetcher, state, True)["me"]
        self.assertEqual([j.url for j in found], ["https://blog.example/new"])
        self.assertIn("posted 4 days ago", jm.age_label(found[0]))
        rejected = jm.client_state(state, "me")["rejected"]
        self.assertIn(jm.Job("", "https://blog.example/old", "").key, rejected)
        self.assertIn(jm.Job("", "https://blog.example/closed", "").key, rejected)
        # The old post was judged from the feed date alone: its page was never opened
        self.assertNotIn(mock.call("https://blog.example/old"), fetcher.get.call_args_list)


class SamplePackTests(unittest.TestCase):
    def test_falls_back_to_built_in_advert_and_remembers_nothing(self):
        sent = {}
        fetcher = mock.Mock()
        fetcher.get.return_value = None
        with mock.patch.object(jm, "SOURCES", [{"name": "Down", "url": "https://down.example/", "type": "html"}]), \
             mock.patch.object(jm, "notify", lambda jobs, s, header, profile=None: sent.setdefault("alert", (jobs, header)) or True), \
             mock.patch.object(jm, "send_packs", lambda jobs, s, profile=None: sent.setdefault("pack", (jobs, profile)) and 1), \
             mock.patch.object(jm, "save_state") as save:
            self.assertEqual(jm.sample_pack(fetcher, jm.default_profile()), 0)
            save.assert_not_called()
        jobs, header = sent["alert"]
        self.assertIn("SAMPLE", header)
        self.assertIn("made-up example", header)
        self.assertEqual(jobs[0].url, jm.SAMPLE_ADVERT.url)
        self.assertIn("SolidWorks", jobs[0].skills)
        self.assertEqual(sent["pack"][1].max_packs, 1)

    def test_prefers_a_real_match_even_if_already_seen(self):
        sent = {}
        src = {"name": "Feed", "url": "https://feed.example/", "type": "rss"}
        rss = ('<?xml version="1.0"?><rss version="2.0"><channel><item><title>CAD Draughtsman</title>'
               '<link>https://b.example/cad</link><description>AutoCAD and SolidWorks drawings. ' + "x " * 450 +
               '</description></item></channel></rss>')
        fetcher = mock.Mock()
        fetcher.get.side_effect = lambda u: rss if u == src["url"] else ""
        with mock.patch.object(jm, "SOURCES", [src]), \
             mock.patch.object(jm, "notify", lambda jobs, s, header, profile=None: sent.setdefault("alert", (jobs, header)) or True), \
             mock.patch.object(jm, "send_packs", lambda jobs, s, profile=None: 1):
            self.assertEqual(jm.sample_pack(fetcher, jm.default_profile()), 0)
        self.assertEqual(sent["alert"][0][0].url, "https://b.example/cad")
        self.assertIn("real recent advert", sent["alert"][1])

    def test_skip_leaves_out_a_named_company(self):
        sent = {}
        src = {"name": "Feed", "url": "https://feed.example/", "type": "rss"}
        item = ('<item><title>{t}</title><link>{u}</link><description>AutoCAD and SolidWorks drawings. '
                + "x " * 450 + '</description></item>')
        rss = ('<?xml version="1.0"?><rss version="2.0"><channel>'
               + item.format(t="Mechanical Engineer at Octavia Carbon", u="https://b.example/octavia")
               + item.format(t="CAD Draughtsman", u="https://b.example/cad") + '</channel></rss>')
        fetcher = mock.Mock()
        fetcher.get.side_effect = lambda u: rss if u == src["url"] else ""
        with mock.patch.object(jm, "SOURCES", [src]), \
             mock.patch.object(jm, "notify", lambda jobs, s, header, profile=None: sent.setdefault("alert", (jobs, header)) or True), \
             mock.patch.object(jm, "send_packs", lambda jobs, s, profile=None: 1):
            self.assertEqual(jm.sample_pack(fetcher, jm.default_profile(), ["octavia", " "]), 0)
        self.assertEqual(sent["alert"][0][0].url, "https://b.example/cad")


class FieldPresetTests(unittest.TestCase):
    def client(self, field, ebk=False, keywords=""):
        return jm.profile_from_sheet({"id": "h1", "field": field, "keywords": keywords, "ebk": ebk, "chat_id": "1", "cv": None})

    def judge(self, profile, title, text):
        job = jm.Job(title=title, url="https://x.example/" + re.sub(r"\W+", "-", title), source="s", summary=text)
        job.src = {"name": "s", "type": "rss"}
        if not jm.is_candidate(job, job.src, profile):
            return False
        if profile.skip_ebk and jm.requires_ebk(text, False):
            return False
        return bool(jm.find_skills(f"{title}. {text}", profile.skill_keywords))

    def test_every_preset_is_valid(self):
        for name in jm.FIELD_PRESETS:
            p = self.client(name)
            self.assertTrue(p.role_keywords and p.skill_keywords and p.search_terms, name)
            for pat in p.role_keywords + list(p.skill_keywords.values()):
                re.compile(pat)

    def test_health_jobs_reach_health_clients(self):
        cases = [
            ("nursing", "Registered Nurse - ICU", "KRCHN with a valid practising licence from the Nursing Council of Kenya. BLS certified."),
            ("clinical", "Clinical Officer", "Diploma in Clinical Medicine, registered with the Clinical Officers Council. HIV care experience."),
            ("pharmacy", "Pharmaceutical Technologist", "Registered with the Pharmacy and Poisons Board. Dispensing and pharmacovigilance."),
            ("lab", "Medical Laboratory Technologist", "Registered with KMLTTB. Haematology, biochemistry, ISO 15189."),
            ("public_health", "Community Health Officer", "Coordinate CHVs, health promotion and DHIS2 reporting."),
            ("nutrition", "Nutrition Officer", "IMAM programme, MUAC screening, registered with KNDI."),
            ("imaging", "Radiographer", "X-ray and CT imaging, radiation protection."),
            ("rehab", "Physiotherapist", "Rehabilitation of stroke and musculoskeletal patients. Physiotherapy Council licence."),
            ("health_records", "Health Records and Information Officer", "Manage EMR, ICD-10 coding and KHIS reporting."),
        ]
        for field, title, text in cases:
            self.assertTrue(self.judge(self.client(field), title, text), (field, title))
            self.assertFalse(self.judge(jm.default_profile(), title, text), ("engineering profile got", title))

    def test_health_clients_skip_unrelated_jobs(self):
        self.assertFalse(self.judge(self.client("clinical"), "Water Treatment Plant Operator", "Operate the treatment plant. Emergency response."))
        self.assertFalse(self.judge(self.client("pharmacy"), "Inventory Controller", "Stock control, inventory and supply chain."))
        self.assertFalse(self.judge(self.client("nursing"), "Nursery School Teacher", "Care for children aged 3-5."))
        self.assertFalse(self.judge(self.client("health_records"), "Data Entry Clerk", "Data entry and data management for a bank."))

    def test_registration_filter_only_for_engineering(self):
        nurse = self.client("nursing")
        self.assertFalse(nurse.skip_ebk)                 # nurses must be licensed: that's normal, never a reason to skip
        self.assertFalse(nurse.skills_in_title)
        self.assertTrue(self.client("chemical").skip_ebk)
        self.assertFalse(self.client("chemical", ebk=True).skip_ebk)
        self.assertTrue(self.judge(self.client("chemical"), "Process Engineer", "Aspen HYSYS and HAZOP studies. EBK registration is an added advantage."))
        self.assertFalse(self.judge(self.client("chemical"), "Process Engineer", "Aspen HYSYS. Must be registered with EBK as a professional engineer."))

    def test_new_engineering_fields(self):
        self.assertTrue(self.judge(self.client("biomedical"), "Biomedical Engineer", "Preventive maintenance and calibration of ventilators and patient monitors."))
        self.assertTrue(self.judge(self.client("agricultural"), "Irrigation Technician", "Design drip irrigation systems in AutoCAD."))
        self.assertTrue(self.judge(self.client("environmental"), "WASH Officer", "Borehole and sanitation projects, NEMA EIA."))


class AdvertTextTests(unittest.TestCase):
    ADVERT = ("Welding Engineer. Supervise MIG and TIG welding of vehicle bodies, prepare welding procedure "
              "specifications and inspect joints. Requirements: degree in mechanical engineering, 3 years in fabrication.")

    def test_myjobmag_layout_keeps_only_the_advert(self):
        page = f"""<html><body>
          <div id="search" class="dsearch-class2"><div class="content-wrap"><form class="search-form">
            <select><option>Injection Moulding</option><option>Banking</option></select></form></div></div>
          <section id="read-job-section"><div id="read-content-wrap" class="content-wrap"><div class="read-job-section-in">
            <div class="read-left-section"><ul class="read-ul">
              <li class="read-head"><ul class="read-h1"><li><h1>Welding Engineer at CFAO Mobility Kenya</h1></li></ul></li>
              <li id="printable" class="job-description"><div class="job-details"><p>{self.ADVERT}</p></div></li></ul>
              <div class="latest-job-box"><h2 class="simillar-job-head">Related Companies Hiring Now</h2>
                <ul class="simillar-jobs sj-rows"><li><a><span class="sj-t">Injection Moulding Machine Attendant</span></a></li></ul></div>
            </div>
            <div class="right-ad"><h2>Career Advice</h2><p>How to write a CV for product development roles in SolidWorks.</p></div>
          </div></div></section></body></html>"""
        text = jm.extract_main_text(page)
        self.assertIn("welding procedure", text)
        for noise in ("Injection", "Banking", "SolidWorks", "Career Advice"):
            self.assertNotIn(noise, text)
        self.assertNotIn("Injection moulding", jm.find_skills(text))

    def test_expired_myjobmag_page_has_no_skills(self):
        page = """<html><body><div id="search" class="dsearch-class2"><form class="search-form"><select>
          <option>Injection Moulding</option><option>Mechanical Engineering</option></select></form></div>
          <section id="read-job-section"><div class="right-ad"><p>Learn SolidWorks prototyping today</p></div></section></body></html>"""
        self.assertEqual(jm.find_skills(jm.extract_main_text(page)), [])

    def test_related_jobs_inside_the_article_are_dropped(self):
        page = f"""<html><body><article class="job"><div class="entry-content"><div id="wpjb-main">
          <div class="wpjb-job-content"><div class="wpjb-job-text"><p>{self.ADVERT}</p></div></div>
          <div class="wpjb-job-content wpjb-related-jobs"><h3>Related Jobs</h3><a>CNC Machinist</a><a>AutoCAD Draughtsman</a></div>
          <div id="jp-relatedposts" class="jp-relatedposts"><a>3D printing technician</a></div>
          <div class="sharedaddy sd-sharing-enabled">Share this</div></div></div></article></body></html>"""
        text = jm.extract_main_text(page)
        self.assertIn("welding procedure", text)
        for noise in ("CNC Machinist", "AutoCAD", "3D printing", "Share this"):
            self.assertNotIn(noise, text)

    def test_page_builder_widget_wrapper_is_not_mistaken_for_noise(self):
        page = f"""<html><body><div class="elementor-widget elementor-widget-container widget-area">
          <h1>Welding Engineer</h1><p>{self.ADVERT}</p></div><div class="widget-area">Latest posts: CNC jobs</div></body></html>"""
        text = jm.extract_main_text(page)
        self.assertIn("welding procedure", text)
        self.assertNotIn("CNC jobs", text)

    def test_career_point_posts_list_is_dropped(self):
        page = f"""<html><body><article class="entry single-entry"><div class="entry-content">
          <div class="kb-row-layout-wrap"><h1>Welding Engineer Job</h1><p>Choose your goal below:</p>
            <div class="kb-buttons-wrap header-buttons"><a>Browse Latest Jobs</a></div></div>
          <div class="kb-row-layout-wrap"><p>{self.ADVERT}</p></div>
          <ul class="wp-block-kadence-posts kb-posts"><li class="kb-post-list-item"><article class="entry loop-entry">
            <h3 class="entry-title"><a>AutoCAD Draughtsman Job</a></h3></article></li></ul></div></article></body></html>"""
        text = jm.extract_main_text(page)
        self.assertIn("welding procedure", text)
        self.assertNotIn("AutoCAD", text)
        self.assertNotIn("Browse Latest Jobs", text)

    def test_jobposting_data_wins(self):
        page = ('<script type="application/ld+json">{"@type":"JobPosting","title":"Welding Engineer","description":"<p>'
                + self.ADVERT + '</p>"}</script><body><div class="similar">AutoCAD jobs</div><p>Injection moulding</p></body>')
        self.assertEqual(jm.extract_main_text(page), self.ADVERT)

    def test_generic_skill_alone_in_a_title_is_not_enough(self):
        me = jm.default_profile()
        src = {"name": "s", "type": "html"}
        J = lambda t: jm.Job(title=t, url="https://x.example/1", source="s")
        self.assertFalse(jm.is_candidate(J("Product Development Officer - Consolidated Bank"), src, me))
        self.assertFalse(jm.is_candidate(J("Materials Handler"), src, me))
        self.assertTrue(jm.is_candidate(J("AutoCAD Draughtsman"), src, me))        # a tool in the title still counts
        self.assertTrue(jm.is_candidate(J("Maintenance Engineer"), src, me))       # via the role keywords
        self.assertTrue(jm.is_candidate(J("Product Design Engineer"), src, me))
