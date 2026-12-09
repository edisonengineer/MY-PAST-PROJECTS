"""Offline tests: python -m unittest test_job_monitor -v"""
import json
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


if __name__ == "__main__":
    unittest.main()
