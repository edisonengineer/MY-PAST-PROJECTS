"""Offline tests: python -m unittest test_job_monitor -v"""
import json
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
             mock.patch.object(jm, "notify", side_effect=lambda jobs, s, h: sent.append(jobs) or True):
            self.assertEqual(jm.main([]), 0)
            titles = sorted(j.title for j in sent[0])
            # Mechanical (SolidWorks, EBK optional) + Draughtsman (AutoCAD via RSS) only
            self.assertEqual(titles, ["Draughtsman Job at Kenya Steel Ltd", "Mechanical Design Engineer"])
            # Second run: nothing new is re-sent
            sent.clear()
            jm.main([])
            self.assertEqual(sent, [])
        state = json.loads((tmp / "seen.json").read_text())
        self.assertEqual(len(state["seen"]), 2)
        self.assertEqual(len(state["rejected"]), 2)  # CAD tech (EBK) + production eng (no skill)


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
             mock.patch.object(jm, "notify", side_effect=lambda jobs, s, h: sent.extend(jobs) or True):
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


if __name__ == "__main__":
    unittest.main()
