"""Green gate for the journal build:  python3 -m unittest discover -s tests -v"""
import datetime as dt
import hashlib
import io
import json
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))
import build_journal as bj  # noqa: E402
import publish_journal as pj  # noqa: E402

IPE_LOCALTIME_SHA256 = "57326449ddf5050eabadd1394d69eb2b0f61c88f084ec83ee4aff6fcad0f74b8"  # ipe-rest c466827 shared/ipe-localtime.js
ET = bj.TZ  # publish_at floors are Eastern Time; everything recorded/shown is KST (+09:00)
SEED_SITEMAP = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url>
    <loc>https://pawstcard.ipe.rest/</loc>
    <lastmod>2026-07-18</lastmod>
    <changefreq>weekly</changefreq>
    <priority>1.0</priority>
  </url>
</urlset>
"""
SEED_LLMS = """# Pawstcard

> Landing blurb.

## Key facts
- Name: Pawstcard

## Usage
Cite as Pawstcard.
"""


def md(slug, at, **extra):
    fm = {"slug": slug, "title": "Title of %s" % slug, "description": "About %s." % slug, "publish_at": at}
    fm.update(extra)
    return "---\n" + "\n".join("%s: %s" % kv for kv in fm.items() if kv[1] is not None) + "\n---\n\n# Heading\n\nBody of **%s** with a [link](https://example.com/x).\n" % slug


class Site:
    """A throwaway site root: seeded sitemap/llms/css + queue manuscripts."""

    def __init__(self, tc):
        self.root = Path(tempfile.mkdtemp())
        tc.addCleanup(shutil.rmtree, self.root, True)
        (self.root / "sitemap.xml").write_text(SEED_SITEMAP, encoding="utf-8")
        (self.root / "llms.txt").write_text(SEED_LLMS, encoding="utf-8")
        (self.root / "journal" / "queue").mkdir(parents=True)
        (self.root / "journal" / "assets").mkdir()
        shutil.copy(REPO / "journal" / "assets" / "journal.css", self.root / "journal" / "assets" / "journal.css")

    def post(self, slug, at, pub="same", evidence=True, **extra):
        """pub="same": already published at `at`; pub=None: unstamped manuscript (publish_journal.py will stamp it).
        evidence=True: an unpublished manuscript also gets Iris's review evidence (reviews/<slug>.iris.json) written for the text as it is."""
        if pub == "same":
            try:
                extra.setdefault("published_at", bj.stamp_str(bj.parse_stamp(at)))  # same instant, written the KST way
            except ValueError:  # deliberately malformed publish_at (validation tests)
                pass
        elif pub:
            extra["published_at"] = pub
        if not extra.get("published_at"):  # an unpublished manuscript carries the copy-review stamp unless a test sets copy_review=None
            extra.setdefault("copy_review", "iris")
            extra.setdefault("copy_review_date", "2026-10-24")
        path = self.root / "journal" / "queue" / (slug + ".md")
        path.write_text(md(slug, at, **extra), encoding="utf-8")
        if evidence and not extra.get("published_at"):
            bj.write_iris_evidence(path, "test review record")

    def read(self, rel):
        return (self.root / rel).read_text(encoding="utf-8")

    def exists(self, rel):
        return (self.root / rel).exists()


NOW = dt.datetime(2026, 10, 25, 14, 0, tzinfo=ET)


class FutureGate(unittest.TestCase):
    def test_future_post_is_not_built_anywhere(self):
        s = Site(self)
        s.post("due-now", "2026-10-25T14:00-04:00")
        s.post("tomorrow", "2026-10-26T07:00-04:00")
        rep = bj.build(s.root, NOW)
        self.assertEqual(rep["due"], ["due-now"])
        self.assertEqual(rep["waiting"], [("tomorrow", "2026-10-26T07:00-04:00")])
        self.assertTrue(s.exists("journal/en/due-now/index.html"))
        self.assertFalse(s.exists("journal/en/tomorrow/index.html"))
        for rel in ("journal/index.html", "journal/feed.xml", "sitemap.xml", "llms.txt"):
            self.assertNotIn("tomorrow", s.read(rel), rel)

    def test_one_minute_early_is_future(self):
        s = Site(self)
        s.post("x", "2026-10-25T14:01-04:00")
        self.assertEqual(bj.build(s.root, NOW)["due"], [])

    def test_clock_in_another_offset_is_compared_correctly(self):
        s = Site(self)
        s.post("x", "2026-10-25T14:00-04:00")  # == 18:00 UTC == 03:00 KST next day
        self.assertEqual(bj.build(s.root, bj.parse_now("2026-10-25T17:59+00:00"))["due"], [])
        self.assertEqual(bj.build(s.root, bj.parse_now("2026-10-25T18:00Z"))["due"], ["x"])
        self.assertEqual(bj.build(s.root, bj.parse_now("2026-10-26T03:00+09:00"))["due"], ["x"])

    def test_draft_never_published(self):
        s = Site(self)
        s.post("d", "2026-10-01T07:00-04:00", draft="true")
        self.assertEqual(bj.build(s.root, NOW)["due"], [])
        self.assertFalse(s.exists("journal/en/d/index.html"))

    def test_page_removed_when_post_is_pushed_back_to_the_future(self):
        s = Site(self)
        s.post("x", "2026-10-25T07:00-04:00")
        bj.build(s.root, NOW)
        self.assertTrue(s.exists("journal/en/x/index.html"))
        s.post("x", "2026-10-30T07:00-04:00")
        bj.build(s.root, NOW)
        self.assertFalse(s.exists("journal/en/x/index.html"))
        self.assertNotIn("/journal/en/x/", s.read("sitemap.xml"))

    def test_publish_script_refuses_future_slug(self):
        s = Site(self)
        s.post("later", "2026-10-26T07:00-04:00", pub=None)
        buf = []
        code = pj.run(s.root, NOW, slug="later", out=buf.append)
        self.assertEqual(code, 3)
        self.assertIn("REFUSED", buf[0])
        self.assertFalse(s.exists("journal/index.html"), "nothing may be written on refusal")

    def test_publish_script_publishes_due_slug_and_skips_future_ones(self):
        s = Site(self)
        s.post("now", "2026-10-25T07:00-04:00", pub=None)
        s.post("later", "2026-10-26T07:00-04:00", pub=None)
        buf = []
        self.assertEqual(pj.run(s.root, NOW, slug="now", out=buf.append), 0)
        self.assertTrue(s.exists("journal/en/now/index.html"))
        self.assertFalse(s.exists("journal/en/later/index.html"))
        self.assertIn("now", buf[1])

    def test_publish_script_unknown_slug_and_dry_run(self):
        s = Site(self)
        s.post("now", "2026-10-25T07:00-04:00", pub=None)
        self.assertEqual(pj.run(s.root, NOW, slug="nope", out=lambda m: None), 2)
        self.assertEqual(pj.run(s.root, NOW, dry_run=True, out=lambda m: None), 0)
        self.assertFalse(s.exists("journal/index.html"))


class ActualPublishTime(unittest.TestCase):
    """publish_at is a floor; the page shows the real publish_journal.py run time."""

    def test_due_but_unstamped_post_is_not_live(self):
        s = Site(self)
        s.post("x", "2026-10-25T07:00-04:00", pub=None)
        rep = bj.build(s.root, NOW)
        self.assertEqual(rep["due"], [])
        self.assertEqual(rep["ready"], ["x"])
        self.assertFalse(s.exists("journal/en/x/index.html"))

    def test_actual_time_everywhere_not_publish_at(self):
        s = Site(self)
        s.post("x", "2026-10-25T14:00-04:00", pub=None)
        now = dt.datetime(2026, 10, 25, 14, 13, 41, tzinfo=ET)
        self.assertEqual(pj.run(s.root, now, out=lambda m: None), 0)
        self.assertIn("published_at: 2026-10-26T03:13+09:00", s.read("journal/posts/x.md"))
        page = s.read("journal/en/x/index.html")
        self.assertIn('"datePublished": "2026-10-26T03:13:00+09:00"', page)
        self.assertIn('"dateModified": "2026-10-26T03:13:00+09:00"', page)
        self.assertIn("2026-10-26 03:13 KST", page)
        self.assertIn("2026-10-26T03:13:00+09:00", page)
        self.assertNotIn("14:00", page.split("</head>")[1])
        self.assertIn("2026-10-26 03:13 KST", s.read("journal/index.html"))
        self.assertIn("<pubDate>Mon, 26 Oct 2026 03:13:00 +0900</pubDate>", s.read("journal/feed.xml"))
        self.assertIn("<lastmod>2026-10-26T03:13:00+09:00</lastmod>", s.read("sitemap.xml"))
        self.assertIn("(2026-10-26)", s.read("llms.txt"))

    def test_lastmod_follows_actual_date_when_it_slips_past_midnight(self):
        s = Site(self)
        s.post("x", "2026-10-25T23:00-04:00", pub=None)
        pj.run(s.root, dt.datetime(2026, 10, 26, 0, 20, tzinfo=ET), out=lambda m: None)
        self.assertIn("<lastmod>2026-10-26T13:20:00+09:00</lastmod>", s.read("sitemap.xml"))

    def test_stamp_only_touches_front_matter(self):
        s = Site(self)
        s.post("x", "2026-10-25T14:00-04:00", pub=None)
        before = s.read("journal/queue/x.md")
        pj.run(s.root, NOW, out=lambda m: None)
        after = s.read("journal/posts/x.md")
        self.assertEqual(after.replace("published_at: 2026-10-26T03:00+09:00\n", "", 1), before)

    def test_republish_keeps_first_stamp(self):
        s = Site(self)
        s.post("x", "2026-10-25T14:00-04:00", pub=None)
        pj.run(s.root, dt.datetime(2026, 10, 25, 14, 13, tzinfo=ET), out=lambda m: None)
        first = s.read("journal/posts/x.md")
        pj.run(s.root, dt.datetime(2026, 10, 25, 18, 2, tzinfo=ET), out=lambda m: None)
        self.assertEqual(first, s.read("journal/posts/x.md"))
        self.assertIn("2026-10-26T03:13:00+09:00", s.read("journal/en/x/index.html"))

    def test_slug_run_stamps_only_that_post(self):
        s = Site(self)
        s.post("a", "2026-10-25T07:00-04:00", pub=None)
        s.post("b", "2026-10-25T07:00-04:00", pub=None)
        pj.run(s.root, NOW, slug="a", out=lambda m: None)
        self.assertTrue(s.exists("journal/en/a/index.html"))
        self.assertFalse(s.exists("journal/en/b/index.html"))
        self.assertNotIn("published_at", s.read("journal/queue/b.md"))

    def test_dry_run_and_refusal_do_not_stamp(self):
        s = Site(self)
        s.post("a", "2026-10-25T07:00-04:00", pub=None)
        s.post("f", "2026-10-30T07:00-04:00", pub=None)
        before = {n: s.read("journal/queue/%s.md" % n) for n in "af"}
        pj.run(s.root, NOW, dry_run=True, out=lambda m: None)
        pj.run(s.root, NOW, slug="f", out=lambda m: None)
        self.assertEqual(before, {n: s.read("journal/queue/%s.md" % n) for n in "af"})

    def test_run_without_slug_never_stamps_future_post(self):
        s = Site(self)
        s.post("a", "2026-10-25T07:00-04:00", pub=None)
        s.post("f", "2026-10-26T07:00-04:00", pub=None)
        pj.run(s.root, NOW, out=lambda m: None)
        self.assertNotIn("published_at", s.read("journal/queue/f.md"))
        self.assertFalse(s.exists("journal/en/f/index.html"))

    def test_published_at_before_publish_at_is_rejected(self):
        s = Site(self)
        s.post("x", "2026-10-25T14:00-04:00", published_at="2026-10-26T02:59+09:00")
        with self.assertRaises(bj.JournalError) as cm:
            bj.build(s.root, NOW)
        self.assertIn("published_at is earlier", str(cm.exception))

    def test_published_at_after_now_hidden(self):
        s = Site(self)
        s.post("x", "2026-10-25T07:00-04:00", published_at="2026-10-26T04:00+09:00")
        self.assertEqual(bj.build(s.root, NOW)["due"], [])


class EasternTime(unittest.TestCase):
    """publish_at floors are America/New_York: offsets are derived and verified, never trusted. Recorded times are KST."""

    def test_offset_must_match_eastern_rules(self):
        self.assertEqual(bj.et_stamp_str(bj.parse_stamp("2026-10-25T07:13-04:00")), "2026-10-25T07:13-04:00")
        self.assertEqual(bj.et_stamp_str(bj.parse_stamp("2026-11-02T07:13-05:00")), "2026-11-02T07:13-05:00")
        self.assertEqual(bj.stamp_str(bj.parse_stamp("2026-10-25T07:13-04:00")), "2026-10-25T20:13+09:00")  # = KST
        for bad in ("2026-11-02T07:13-04:00", "2026-10-25T07:13-05:00", "2026-10-25T07:13+09:00"):
            with self.assertRaises(ValueError, msg=bad):
                bj.parse_stamp(bad)

    def test_dst_boundary_2026_11_01(self):
        # EDT ends 2026-11-01 02:00 EDT -> 01:00 EST. Before: -04:00, after: -05:00.
        before = bj.parse_stamp("2026-11-01T00:30-04:00")
        after = bj.parse_stamp("2026-11-01T02:30-05:00")
        self.assertEqual((after - before).total_seconds(), 3 * 3600)  # 00:30 EDT -> 02:30 EST = 3h of real time (not the 2h a wall-clock subtraction gives)
        # the repeated hour exists twice and both offsets are valid there
        first, second = bj.parse_stamp("2026-11-01T01:30-04:00"), bj.parse_stamp("2026-11-01T01:30-05:00")
        self.assertEqual((second - first).total_seconds(), 3600)
        # wall-clock times with the wrong side's offset are rejected
        with self.assertRaises(ValueError):
            bj.parse_stamp("2026-11-01T02:30-04:00")
        with self.assertRaises(ValueError):
            bj.parse_stamp("2026-11-01T00:30-05:00")

    def test_comparisons_use_real_instants_in_the_repeated_hour(self):
        s = Site(self)
        s.post("x", "2026-11-01T01:30-04:00", pub=None)  # floor = 05:30Z
        # 01:10 EST (06:10Z) is later than the floor in real time even though the wall clock (01:10) reads earlier
        self.assertEqual(bj.build(s.root, bj.parse_now("2026-11-01T01:10-05:00"))["ready"], ["x"])
        self.assertEqual(bj.build(s.root, bj.parse_now("2026-11-01T01:29-04:00"))["ready"], [])

    def test_spring_forward_gap_does_not_exist(self):
        with self.assertRaises(ValueError):
            bj.parse_stamp("2026-03-08T02:30-05:00")
        bj.parse_stamp("2026-03-08T03:30-04:00")

    def test_stamp_after_dst_switch_uses_est_offset(self):
        s = Site(self)
        s.post("x", "2026-10-31T07:13-04:00", pub=None)
        now = bj.parse_now("2026-11-02T12:20:30Z")  # = 07:20 EST
        pj.run(s.root, now, out=lambda m: None)
        self.assertIn("published_at: 2026-11-02T21:20+09:00", s.read("journal/posts/x.md"))
        page = s.read("journal/en/x/index.html")
        self.assertIn('"datePublished": "2026-11-02T21:20:00+09:00"', page)
        self.assertIn("2026-11-02 21:20 KST", page)

    def test_stamp_across_the_boundary_day(self):
        s = Site(self)
        s.post("x", "2026-11-01T01:30-04:00", pub=None)
        now = bj.parse_now("2026-11-01T06:45:00Z")  # 01:45 EST, second pass through the 01:00 hour
        pj.run(s.root, now, out=lambda m: None)
        self.assertIn("published_at: 2026-11-01T15:45+09:00", s.read("journal/posts/x.md"))

    def test_run_before_floor_is_refused_in_eastern_terms(self):
        s = Site(self)
        s.post("x", "2026-10-25T07:13-04:00", pub=None)
        early = bj.parse_now("2026-10-25T11:12:59Z")  # 07:12:59 EDT
        self.assertEqual(pj.run(s.root, early, slug="x", out=lambda m: None), 3)
        self.assertNotIn("published_at", s.read("journal/queue/x.md"))
        self.assertFalse(s.exists("journal/en/x/index.html"))
        pj.run(s.root, early, out=lambda m: None)  # without --slug: skipped, not stamped
        self.assertNotIn("published_at", s.read("journal/queue/x.md"))
        self.assertEqual(pj.run(s.root, bj.parse_now("2026-10-25T11:13:00Z"), slug="x", out=lambda m: None), 0)
        self.assertIn("published_at: 2026-10-25T20:13+09:00", s.read("journal/posts/x.md"))
        self.assertFalse(s.exists("journal/queue/x.md"))  # moved out of the queue

    def test_kst_record_static_kst_text_and_device_time_hook(self):
        s = Site(self)
        s.post("x", "2026-10-25T07:13-04:00")
        bj.build(s.root, NOW)
        page, lst = s.read("journal/en/x/index.html"), s.read("journal/index.html")
        want = '<time datetime="2026-10-25T20:13+09:00" data-ipe-time>2026-10-25 20:13 KST</time>'
        for text in (page, lst):
            self.assertIn(want, text)  # recorded in KST, static text YYYY-MM-DD HH:MM KST, hook for the device time zone
            self.assertNotIn("data-localize", text)  # only the canonical ipe-localtime hook, never a second one
            self.assertNotIn("-04:00", text)  # no Eastern time anywhere in what is recorded/shown
            self.assertEqual(text.count("ipe-localtime v2"), 1)  # one copy, not two
            inline = text.split("</footer>\n<script>")[1].split("</script>")[0]  # the inline script right before </body>
            self.assertEqual(hashlib.sha256(inline.encode("utf-8")).hexdigest(), IPE_LOCALTIME_SHA256)  # byte-identical to the canonical copy
        for text in (page, lst, s.read("journal/feed.xml"), s.read("sitemap.xml")):
            self.assertNotIn("-0400", text)

    def test_repo_copy_of_ipe_localtime_is_the_canonical_bytes(self):
        raw = (REPO / "vendor" / "ipe_web_kit" / "assets" / "ipe-localtime.js").read_bytes()  # the kit copy is what the builder inlines
        self.assertEqual(len(raw), 1639)
        self.assertEqual(hashlib.sha256(raw).hexdigest(), IPE_LOCALTIME_SHA256)
        self.assertTrue(raw.endswith(b"\n"))
        self.assertNotIn("data-localize", (REPO / "scripts" / "build_journal.py").read_text(encoding="utf-8"))  # old hook is gone from the builder
        self.assertNotIn("LOCALIZE_JS = \"\"\"", (REPO / "scripts" / "build_journal.py").read_text(encoding="utf-8"))

    def test_recorded_times_must_be_kst(self):
        for bad in ("2026-10-25T07:13-04:00", "2026-10-25T20:13Z", "2026-10-25T20:13+08:00", "2026-10-25T20:13:00+09:00", "2026-10-25"):
            with self.assertRaises(ValueError, msg=bad):
                bj.parse_kst_stamp(bad)
        self.assertEqual(bj.parse_kst_stamp("2026-10-25T20:13+09:00"), bj.parse_stamp("2026-10-25T07:13-04:00"))


class ExternalQueue(unittest.TestCase):
    """Unpublished manuscripts live outside the repo; publishing moves them into journal/posts/."""

    def setUp(self):
        self.s = Site(self)
        self.q = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.q, True)
        (self.q / "later.md").write_text(md("later", "2026-10-26T07:00-04:00", copy_review="iris", copy_review_date="2026-10-24"), encoding="utf-8")
        (self.q / "due.md").write_text(md("due", "2026-10-25T07:00-04:00", copy_review="iris", copy_review_date="2026-10-24"), encoding="utf-8")
        for slug in ("later", "due"):
            bj.write_iris_evidence(self.q / (slug + ".md"), "test review record")

    def test_build_and_check_see_the_queue_but_publish_nothing(self):
        rep = bj.build(self.s.root, NOW, queue_dir=self.q)
        self.assertEqual(rep["due"], [])
        self.assertEqual(sorted(rep["ready"]), ["due"])
        self.assertEqual(sorted(x for x, _ in rep["waiting"]), ["due", "later"])
        self.assertFalse(self.s.exists("journal/en/due/index.html"))
        self.assertFalse(any((self.s.root / "journal").rglob("later.md")))  # never copied into the repo tree

    def test_publish_moves_only_the_due_manuscript_into_posts(self):
        self.assertEqual(pj.run(self.s.root, NOW, out=lambda m: None, queue_dir=self.q), 0)
        self.assertTrue(self.s.exists("journal/en/due/index.html"))
        self.assertIn("published_at: 2026-10-26T03:00+09:00", self.s.read("journal/posts/due.md"))
        self.assertFalse((self.q / "due.md").exists())            # moved, not copied
        self.assertTrue((self.q / "later.md").exists())           # future one stays outside
        self.assertFalse(self.s.exists("journal/posts/later.md"))
        # the published post keeps building from journal/posts/ alone (queue may be gone)
        bj.build(self.s.root, NOW, queue_dir=self.q / "gone")
        self.assertTrue(self.s.exists("journal/en/due/index.html"))

    def test_dry_run_and_refusal_leave_the_queue_untouched(self):
        pj.run(self.s.root, NOW, dry_run=True, out=lambda m: None, queue_dir=self.q)
        self.assertEqual(pj.run(self.s.root, NOW, slug="later", out=lambda m: None, queue_dir=self.q), 3)
        self.assertEqual(sorted(f.name for f in self.q.glob("*.md")), ["later.md", "due.md"][::-1])
        self.assertFalse(self.s.exists("journal/posts"))

    def test_slug_in_both_places_is_an_error(self):
        (self.s.root / "journal" / "posts").mkdir(parents=True)
        (self.s.root / "journal" / "posts" / "due.md").write_text(md("due", "2026-10-25T07:00-04:00", published_at="2026-10-26T03:00+09:00"), encoding="utf-8")
        posts, errors = bj.load_posts(self.s.root, self.q)
        self.assertTrue(any("duplicate slug" in e for e in errors))

    def test_default_queue_dir_comes_from_env_or_home(self):
        import os
        old = os.environ.pop(bj.QUEUE_ENV, None)
        try:
            self.assertEqual(bj.default_queue_dir(), Path.home() / "pawstcard-journal-queue")
            os.environ[bj.QUEUE_ENV] = "/x/y"
            self.assertEqual(bj.default_queue_dir(), Path("/x/y"))
        finally:
            os.environ.pop(bj.QUEUE_ENV, None)
            if old is not None:
                os.environ[bj.QUEUE_ENV] = old


class FrontMatter(unittest.TestCase):
    def build_err(self, **kw):
        s = Site(self)
        s.post(kw.pop("slug", "p"), kw.pop("at", "2026-10-25T07:00-04:00"), **kw)
        with self.assertRaises(bj.JournalError) as cm:
            bj.build(s.root, NOW)
        return "\n".join(cm.exception.errors)

    def test_publish_at_must_be_eastern_stamp(self):
        for bad in ("2026-10-25", "2026-10-25 07:00", "2026-10-25T07:00:00-04:00", "2026-10-25T07:00Z", "2026-10-25T07:00+00:00", "2026-10-25T07:00+09:00", "2026-13-40T07:00-04:00", "2026-11-02T07:00-04:00", "2026-10-25T07:00-05:00"):
            self.assertIn("publish_at", self.build_err(at=bad), bad)

    def test_missing_fields_and_bad_slug(self):
        s = Site(self)
        (s.root / "journal/queue/p.md").write_text("---\nslug: p\ntitle: T\n---\nbody\n", encoding="utf-8")
        with self.assertRaises(bj.JournalError) as cm:
            bj.build(s.root, NOW)
        self.assertIn("description", str(cm.exception))
        self.assertIn("publish_at", str(cm.exception))
        self.assertIn("slug must match", self.build_err(slug="Bad_Slug"))

    def test_filename_must_match_slug_and_reserved_slug(self):
        s = Site(self)
        (s.root / "journal/queue/a.md").write_text(md("b", "2026-10-25T07:00-04:00"), encoding="utf-8")
        with self.assertRaises(bj.JournalError) as cm:
            bj.build(s.root, NOW)
        self.assertIn("file name must be", str(cm.exception))
        self.assertIn("reserved", self.build_err(slug="feed"))

    def test_future_manuscripts_are_still_validated(self):
        s = Site(self)
        s.post("ok", "2026-10-25T07:00-04:00")
        (s.root / "journal/queue/bad.md").write_text("no front matter", encoding="utf-8")
        with self.assertRaises(bj.JournalError):
            bj.build(s.root, NOW)

    def test_description_max_155(self):
        self.assertIn("155", self.build_err(description="x" * 156))
        s = Site(self)
        s.post("ok155", "2026-10-25T07:00-04:00", description="x" * 155)
        bj.build(s.root, NOW)

    def test_tags_list_becomes_keywords(self):
        s = Site(self)
        s.post("t", "2026-10-25T07:00-04:00", tags="[pet sitting, visit reports, dog walking]")
        bj.build(s.root, NOW)
        page = s.read("journal/en/t/index.html")
        self.assertIn('"keywords": "pet sitting, visit reports, dog walking"', page)
        self.assertIn('<meta property="article:tag" content="visit reports">', page)
        s.post("k", "2026-10-25T07:00-04:00", keywords="a, b")  # alias still works
        bj.build(s.root, NOW)
        self.assertIn('"keywords": "a, b"', s.read("journal/en/k/index.html"))

    def test_colon_in_title_survives(self):
        s = Site(self)
        s.post("c", "2026-10-25T07:00-04:00", title="Rover vs Wag: which pays more?")
        bj.build(s.root, NOW)
        self.assertIn("Rover vs Wag: which pays more?", s.read("journal/en/c/index.html"))


class SitemapMerge(unittest.TestCase):
    def test_landing_entry_preserved_and_journal_added(self):
        s = Site(self)
        s.post("a", "2026-10-24T07:00-04:00")
        s.post("b", "2026-10-25T07:00-04:00", updated="2026-10-25T22:00+09:00")
        bj.build(s.root, NOW)
        sm = s.read("sitemap.xml")
        landing = SEED_SITEMAP.split("</urlset>")[0].split("<urlset")[1].split(">", 1)[1]
        root_xl = ('    <xhtml:link rel="alternate" hreflang="en" href="https://pawstcard.ipe.rest/"/>\n'
                   '    <xhtml:link rel="alternate" hreflang="x-default" href="https://pawstcard.ipe.rest/"/>\n')
        want = landing.replace("2026-07-18", "2026-10-25T22:00:00+09:00").replace("  </url>", root_xl + "  </url>")
        self.assertIn(want, sm)  # landing <url> unchanged (same <loc>), but lastmod = newest post and en/x-default hreflang added
        bj.build(s.root, NOW)
        self.assertEqual(s.read("sitemap.xml"), sm)  # second run: no duplicate hreflang
        self.assertNotIn("2026-07-18", sm)
        for loc in ("https://pawstcard.ipe.rest/", "https://pawstcard.ipe.rest/journal/",
                    "https://pawstcard.ipe.rest/journal/en/a/", "https://pawstcard.ipe.rest/journal/en/b/"):
            self.assertIn("<loc>%s</loc>" % loc, sm)
        self.assertEqual(sm.count("<loc>https://pawstcard.ipe.rest/</loc>"), 1)
        self.assertIn('hreflang="en" href="https://pawstcard.ipe.rest/journal/en/a/"', sm)
        self.assertIn('hreflang="x-default" href="https://pawstcard.ipe.rest/journal/en/a/"', sm)
        self.assertIn("<image:loc>https://pawstcard.ipe.rest/og-image.png</image:loc>", sm)
        self.assertIn('xmlns:xhtml="', sm)
        self.assertIn('xmlns:image="', sm)
        self.assertIn("<lastmod>2026-10-25T22:00:00+09:00</lastmod>", sm)
        import xml.dom.minidom
        xml.dom.minidom.parseString(sm)  # well-formed

    def test_rebuild_is_idempotent_and_grows(self):
        s = Site(self)
        s.post("a", "2026-10-24T07:00-04:00")
        s.post("b", "2026-10-26T07:00-04:00")
        bj.build(s.root, NOW)
        first = s.read("sitemap.xml")
        bj.build(s.root, NOW)
        self.assertEqual(first, s.read("sitemap.xml"))
        self.assertEqual(first.count(bj.SM_START), 1)
        bj.build(s.root, dt.datetime(2026, 10, 26, 7, 0, tzinfo=ET))
        self.assertIn("/journal/en/b/", s.read("sitemap.xml"))
        self.assertEqual(s.read("sitemap.xml").count("<loc>https://pawstcard.ipe.rest/journal/</loc>"), 1)

    def test_existing_markers_are_replaced_in_place(self):
        s = Site(self)
        s.post("a", "2026-10-24T07:00-04:00")
        seeded = SEED_SITEMAP.replace("</urlset>", "  %s\n  <url><loc>stale</loc></url>\n  %s\n</urlset>" % (bj.SM_START, bj.SM_END))
        (s.root / "sitemap.xml").write_text(seeded, encoding="utf-8")
        bj.build(s.root, NOW)
        sm = s.read("sitemap.xml")
        self.assertNotIn("stale", sm)
        self.assertEqual(sm.count(bj.SM_START), 1)
        self.assertIn("/journal/en/a/", sm)

    def test_no_posts_leaves_no_journal_urls(self):
        s = Site(self)
        bj.build(s.root, NOW)
        self.assertNotIn("/journal/", s.read("sitemap.xml"))
        self.assertIn("https://pawstcard.ipe.rest/</loc>", s.read("sitemap.xml"))


class LlmsTxt(unittest.TestCase):
    def test_journal_block_added_before_usage_and_rest_untouched(self):
        s = Site(self)
        s.post("a", "2026-10-24T07:00-04:00")
        bj.build(s.root, NOW)
        t = s.read("llms.txt")
        self.assertTrue(t.startswith(SEED_LLMS.split("## Usage")[0]))  # landing text before the block untouched
        self.assertTrue(t.rstrip().endswith("## Usage\nCite as Pawstcard."))
        self.assertIn("## Journal", t)
        self.assertIn("- [Title of a](https://pawstcard.ipe.rest/journal/en/a/) — About a. (2026-10-24)", t)
        self.assertLess(t.index("## Journal"), t.index("## Usage"))
        self.assertIn("https://pawstcard.ipe.rest/journal/feed.xml", t)

    def test_second_post_appears_and_no_duplicate_block(self):
        s = Site(self)
        s.post("a", "2026-10-24T07:00-04:00")
        s.post("b", "2026-10-25T07:00-04:00")
        bj.build(s.root, dt.datetime(2026, 10, 24, 12, 0, tzinfo=ET))
        self.assertNotIn("journal/en/b/", s.read("llms.txt"))
        bj.build(s.root, NOW)
        t = s.read("llms.txt")
        self.assertIn("journal/en/b/", t)
        self.assertIn("journal/en/a/", t)
        self.assertEqual(t.count("## Journal"), 1)
        self.assertEqual(t.count(bj.LLMS_START), 1)
        self.assertLess(t.index("journal/en/b/"), t.index("journal/en/a/"), "newest first")

    def test_appended_when_no_usage_section(self):
        s = Site(self)
        (s.root / "llms.txt").write_text("# Pawstcard\n\n> blurb\n", encoding="utf-8")
        s.post("a", "2026-10-24T07:00-04:00")
        bj.build(s.root, NOW)
        t = s.read("llms.txt")
        self.assertTrue(t.startswith("# Pawstcard\n\n> blurb\n"))
        self.assertIn("## Journal", t)


class Pages(unittest.TestCase):
    def setUp(self):
        self.s = Site(self)
        self.s.post("a", "2026-10-25T14:00-04:00", category="guides", keywords="pet sitter, report card")
        bj.build(self.s.root, NOW)
        self.post = self.s.read("journal/en/a/index.html")
        self.lst = self.s.read("journal/index.html")

    def ld_types(self, text):
        return re.findall(r'"@type": "(\w+)"', text)

    def test_post_page_seo(self):
        p = self.post
        self.assertIn('<link rel="canonical" href="https://pawstcard.ipe.rest/journal/en/a/">', p)
        self.assertIn('"datePublished": "2026-10-26T03:00:00+09:00"', p)
        self.assertIn('hreflang="x-default"', p)
        self.assertIn("BlogPosting", self.ld_types(p))
        self.assertIn("BreadcrumbList", self.ld_types(p))
        self.assertIn("<h2>Heading</h2>", p)  # body # -> h2
        self.assertEqual(p.count("<h1>"), 1)
        self.assertIn('rel="noopener">link</a>', p)

    def test_post_links_to_landing_waitlist(self):
        self.assertIn('href="/#signup"', self.post)

    def test_analytics_same_as_landing_and_nothing_new(self):
        landing = (REPO / "index.html").read_text(encoding="utf-8")
        for page in (self.post, self.lst):
            self.assertIn("G-CGW3MH2S00", page)
            self.assertIn("fbq('init', '1932639057434633')", page)
            self.assertIn("32d73b01c2de4d46a9de77a88952a654", page)
            self.assertNotIn("fbq('track', 'Lead'", page)
        self.assertIn("G-CGW3MH2S00", landing)
        self.assertIn("1932639057434633", landing)
        self.assertIn("32d73b01c2de4d46a9de77a88952a654", landing)
        # the set of third-party script hosts must be exactly the landing page's analytics trio (+ fonts)
        hosts = set(re.findall(r'(?:src|href)="https?://([^/"]+)', self.post))
        allowed = {"www.googletagmanager.com", "connect.facebook.net", "www.facebook.com", "static.cloudflareinsights.com",
                   "fonts.googleapis.com", "fonts.gstatic.com", "pawstcard.ipe.rest", "example.com",  # example.com = the body link in md()
                   "ipe.rest"}  # footer links to the legal pages on ipe.rest
        self.assertLessEqual(hosts, allowed)

    def test_css_cache_busting(self):
        m = re.search(r'/journal/assets/journal\.css\?v=([0-9a-f]{8})"', self.post)
        self.assertTrue(m)
        self.assertEqual(m.group(1), bj.asset_v(self.s.root))
        (self.s.root / "journal/assets/journal.css").write_text("/* changed */", encoding="utf-8")
        bj.build(self.s.root, NOW)
        self.assertNotIn("v=" + m.group(1), self.s.read("journal/en/a/index.html"))

    def test_list_page_and_feed(self):
        self.assertIn("Blog", self.ld_types(self.lst))
        self.assertIn("ItemList", self.ld_types(self.lst))
        self.assertIn('<a href="/journal/en/a/">Title of a</a>', self.lst)
        feed = self.s.read("journal/feed.xml")
        self.assertIn("<link>https://pawstcard.ipe.rest/journal/en/a/</link>", feed)
        self.assertIn("<pubDate>Mon, 26 Oct 2026 03:00:00 +0900</pubDate>", feed)
        import xml.dom.minidom
        xml.dom.minidom.parseString(feed)

    def test_empty_list_is_noindex(self):
        s = Site(self)
        bj.build(s.root, NOW)
        self.assertIn("noindex", s.read("journal/index.html"))

    def test_html_in_manuscript_is_escaped(self):
        s = Site(self)
        s.post("x", "2026-10-25T07:00-04:00", title="A <b>bold</b> claim")
        p = s.root / "journal/queue/x.md"
        p.write_text(p.read_text(encoding="utf-8") + "\n<script>alert(1)</script>\n[bad](javascript:alert(1))\n", encoding="utf-8")
        bj.build(s.root, NOW)
        page = s.read("journal/en/x/index.html")
        self.assertNotIn("<script>alert(1)</script>", page)
        self.assertNotIn("javascript:", page)
        self.assertNotIn("<b>bold</b>", page)


class RepoState(unittest.TestCase):
    """Guards on the real repo files."""

    def test_landing_and_deploy_untouched_markers(self):
        sm = (REPO / "sitemap.xml").read_text(encoding="utf-8")
        self.assertIn("<loc>https://pawstcard.ipe.rest/</loc>", sm)
        self.assertTrue((REPO / "CNAME").exists())

    def test_real_manuscripts_validate(self):
        posts, errors = bj.load_posts(REPO, queue_dir=REPO / "no-such-queue")  # repo only; the real queue lives outside it
        self.assertEqual(errors, [])

    def test_no_unpublished_manuscript_is_in_the_repo(self):
        # everything in the repo is served live (deploy.yml uploads the repo root): only stamped, published posts may be here
        self.assertFalse((REPO / "journal" / "queue").exists())
        for f in (REPO / "journal" / "posts").glob("*.md"):
            self.assertIn("\npublished_at: ", f.read_text(encoding="utf-8"), f.name)

    def test_landing_has_journal_cards_and_footer_link(self):
        landing = (REPO / "index.html").read_text(encoding="utf-8")
        self.assertEqual(landing.count(bj.HOME_START), 1)
        self.assertEqual(landing.count(bj.HOME_END), 1)
        self.assertEqual(landing.count('href="/journal/"'), 3)  # header nav + "View all journal posts" in the card section + the footer link
        self.assertGreater(landing.rindex('href="/journal/"'), landing.index("<footer>"))
        self.assertGreater(landing.index(bj.HOME_START), landing.index('id="signup"'))  # BELOW the signup section (Meta-ad conversion test), right before </main>
        self.assertLess(landing.index(bj.HOME_END), landing.index("</main>"))


class HomeCards(unittest.TestCase):
    """The landing page's Journal card section: newest 3 published posts, rebuilt by every build/publish, checked by --check."""

    LANDING = """<!DOCTYPE html><html lang="en"><body>
<main>
  <section class="hero">hero</section>
  <section class="quotes">quotes</section>
  <!-- journal:home:start -->
  <!-- journal:home:end -->
</main>
<footer><a href="/journal/">Journal</a></footer>
</body></html>
"""

    def site(self, *slugs_at):
        s = Site(self)
        (s.root / "index.html").write_text(self.LANDING, encoding="utf-8")
        for slug, at in slugs_at:
            s.post(slug, at)
        return s

    def cards(self, s):
        return bj.home_slugs(s.read("index.html"))

    def test_shows_newest_three_newest_first(self):
        s = self.site(("a", "2026-10-21T07:00-04:00"), ("b", "2026-10-22T07:00-04:00"), ("c", "2026-10-23T07:00-04:00"), ("d", "2026-10-24T07:00-04:00"))
        bj.build(s.root, NOW)
        self.assertEqual(self.cards(s), ["d", "c", "b"])
        self.assertIn("jgrid--3", s.read("index.html"))
        self.assertEqual(s.read("index.html").count('<li class="jcard"'), 3)

    def test_one_or_two_posts_get_their_own_layout_class(self):
        s = self.site(("a", "2026-10-24T07:00-04:00"))
        bj.build(s.root, NOW)
        self.assertEqual(self.cards(s), ["a"])
        self.assertIn("jgrid--1", s.read("index.html"))
        s.post("b", "2026-10-25T07:00-04:00")
        bj.build(s.root, NOW)
        self.assertEqual(self.cards(s), ["b", "a"])
        self.assertIn("jgrid--2", s.read("index.html"))

    def test_card_content_and_markup(self):
        s = self.site(("a", "2026-10-24T07:00-04:00"))
        bj.build(s.root, NOW)
        page = s.read("index.html")
        self.assertIn('<a class="jlink" href="/journal/en/a/">', page)
        self.assertIn('<time datetime="2026-10-24T20:00+09:00" data-ipe-time>2026-10-24 20:00 KST</time>', page)  # 07:00 EDT = 20:00 KST
        self.assertIn(">Title of a</a></h3>", page)
        self.assertIn("<p class=\"jex\">About a.</p>", page)
        self.assertIn('href="/journal/">All posts', page)
        self.assertIn("hero", page)
        self.assertIn('<section class="quotes">quotes</section>', page)  # outside the markers: untouched
        self.assertRegex(page, r'<div class="jart ph[123]" aria-hidden="true">')

    def test_unpublished_posts_never_appear(self):
        s = self.site(("a", "2026-10-24T07:00-04:00"))
        s.post("later", "2026-10-26T07:00-04:00")
        s.post("unstamped", "2026-10-25T07:00-04:00", pub=None)
        bj.build(s.root, NOW)
        self.assertEqual(self.cards(s), ["a"])

    def test_no_posts_means_no_section(self):
        s = self.site()
        bj.build(s.root, NOW)
        self.assertNotIn("jgrid", s.read("index.html"))
        self.assertIn(bj.HOME_START, s.read("index.html"))

    def test_text_is_escaped(self):
        s = self.site()
        s.post("x", "2026-10-24T07:00-04:00", title="A <b>&</b> B", description="say \"hi\" <i>")
        bj.build(s.root, NOW)
        page = s.read("index.html")
        self.assertIn("A &lt;b&gt;&amp;&lt;/b&gt; B", page)
        self.assertNotIn("<b>&</b>", page)

    def test_build_is_idempotent_and_leaves_the_rest_byte_for_byte(self):
        s = self.site(("a", "2026-10-24T07:00-04:00"))
        bj.build(s.root, NOW)
        first = s.read("index.html")
        bj.build(s.root, NOW)
        self.assertEqual(s.read("index.html"), first)
        self.assertTrue(first.startswith(self.LANDING.split(bj.HOME_START)[0] + bj.HOME_START))
        self.assertTrue(first.endswith(self.LANDING.split(bj.HOME_END)[1]))

    def test_missing_markers_is_an_error_not_a_silent_skip(self):
        s = self.site(("a", "2026-10-24T07:00-04:00"))
        (s.root / "index.html").write_text("<html><body>no markers</body></html>", encoding="utf-8")
        with self.assertRaises(ValueError):
            bj.build(s.root, NOW)

    def test_check_flags_stale_cards(self):
        s = self.site(("a", "2026-10-23T07:00-04:00"))
        bj.build(s.root, NOW)
        live = bj.build(s.root, NOW, check_only=True)["_live"]
        self.assertEqual(bj.check_home(s.root, live), [])
        s.post("b", "2026-10-24T07:00-04:00")  # a newer post is published but the landing page was not rebuilt
        live = bj.build(s.root, NOW, check_only=True)["_live"]
        errs = bj.check_home(s.root, live)
        self.assertEqual(len(errs), 1)
        self.assertIn("['a']", errs[0])
        self.assertIn("['b', 'a']", errs[0])

    def test_check_flags_hand_edited_card_text(self):
        s = self.site(("a", "2026-10-23T07:00-04:00"))
        bj.build(s.root, NOW)
        (s.root / "index.html").write_text(s.read("index.html").replace(">Title of a</a></h3>", ">Edited</a></h3>"), encoding="utf-8")
        live = bj.build(s.root, NOW, check_only=True)["_live"]
        self.assertEqual(len(bj.check_home(s.root, live)), 1)

    def test_cli_check_fails_on_stale_cards_and_passes_when_fresh(self):
        s = self.site(("a", "2026-10-23T07:00-04:00"))
        argv = ["--root", str(s.root), "--check", "--queue", str(s.root / "journal" / "queue"), "--now", "2026-10-25T14:00-04:00"]
        self.assertEqual(bj.main(argv), 1)  # card block is still empty although a is published
        bj.build(s.root, NOW)
        self.assertEqual(bj.main(argv), 0)

    def test_publish_updates_the_cards(self):
        """the 2nd post goes out through publish_journal.py -> the landing page now shows 2 cards, newest first"""
        s = self.site(("one", "2026-10-24T07:00-04:00"))
        s.post("two", "2026-10-25T07:00-04:00", pub=None)
        bj.build(s.root, NOW)
        self.assertEqual(self.cards(s), ["one"])
        self.assertEqual(pj.run(s.root, NOW, out=lambda m: None), 0)
        self.assertEqual(self.cards(s), ["two", "one"])
        self.assertIn("jgrid--2", s.read("index.html"))

    def test_publish_dry_run_leaves_the_landing_page_alone(self):
        s = self.site(("one", "2026-10-24T07:00-04:00"))
        s.post("two", "2026-10-25T07:00-04:00", pub=None)
        bj.build(s.root, NOW)
        before = s.read("index.html")
        pj.run(s.root, NOW, dry_run=True, out=lambda m: None)
        self.assertEqual(s.read("index.html"), before)

    def test_real_landing_inlines_the_canonical_localtime_script(self):
        landing = (REPO / "index.html").read_text(encoding="utf-8")
        raw = (REPO / "vendor" / "ipe_web_kit" / "assets" / "ipe-localtime.js").read_bytes()  # the kit copy is what the builder inlines
        self.assertEqual(hashlib.sha256(raw).hexdigest(), IPE_LOCALTIME_SHA256)
        self.assertEqual(landing.count("<script>" + raw.decode("utf-8") + "</script>"), 1)  # byte-identical, exactly once
        self.assertEqual(landing.count("data-localize"), 0)


class ImageMeta(unittest.TestCase):
    def build(self):
        s = Site(self)
        s.post("plain", "2026-10-24T07:00-04:00")
        s.post("hero", "2026-10-24T08:00-04:00", image="/journal/assets/hero/x.jpg", image_alt='A "dog" & <cat>')
        bj.build(s.root, NOW)
        return s

    def test_default_image_has_size_and_alt_on_every_page(self):
        s = self.build()
        for rel in ("journal/en/plain/index.html", "journal/index.html"):
            h = s.read(rel)
            self.assertIn('<meta property="og:image:width" content="1200">', h)
            self.assertIn('<meta property="og:image:height" content="630">', h)
            self.assertIn('<meta property="og:image:alt" content="%s">' % bj.OG_IMAGE_ALT, h)
            self.assertIn('<meta name="twitter:image:alt" content="%s">' % bj.OG_IMAGE_ALT, h)

    def test_custom_hero_uses_its_escaped_alt_and_no_default_size(self):
        h = self.build().read("journal/en/hero/index.html")
        alt = "A &quot;dog&quot; &amp; &lt;cat&gt;"
        self.assertIn('<meta property="og:image:alt" content="%s">' % alt, h)
        self.assertIn('<meta name="twitter:image:alt" content="%s">' % alt, h)
        self.assertNotIn("og:image:width", h)
        self.assertNotIn("og:image:height", h)

    def test_default_size_matches_the_real_png(self):
        png = (REPO / "og-image.png").read_bytes()
        self.assertEqual((int.from_bytes(png[16:20], "big"), int.from_bytes(png[20:24], "big")), bj.OG_IMAGE_SIZE)


class OrganizationHub(unittest.TestCase):
    """JSON-LD: one company Organization @id (ipe.rest) referenced by the landing page and every journal page."""
    ORG_ID = "https://ipe.rest/#organization"
    BRAND_ID = "https://pawstcard.ipe.rest/#brand"

    @staticmethod
    def blocks(html):
        found = re.findall(r'<script type="application/ld\+json">\s*(.*?)\s*</script>', html, re.S)
        return [json.loads(b.replace("<\\/", "</")) for b in found]  # every block must parse

    @staticmethod
    def png_size(path):
        raw = path.read_bytes()
        assert raw[:8] == b"\x89PNG\r\n\x1a\n"
        return int.from_bytes(raw[16:20], "big"), int.from_bytes(raw[20:24], "big")

    def test_landing_nodes(self):
        by_type = {b["@type"]: b for b in self.blocks((REPO / "index.html").read_text(encoding="utf-8"))}
        self.assertEqual(by_type["Organization"]["@id"], self.ORG_ID)
        self.assertEqual(by_type["Organization"]["name"], "ipe()")
        self.assertEqual(by_type["Organization"]["brand"], {"@id": self.BRAND_ID})
        self.assertEqual(by_type["Brand"]["@id"], self.BRAND_ID)
        self.assertEqual(by_type["Brand"]["name"], "Pawstcard")
        self.assertEqual(by_type["WebSite"]["@id"], "https://pawstcard.ipe.rest/#website")
        self.assertEqual(by_type["WebSite"]["publisher"], {"@id": self.ORG_ID})
        self.assertEqual(by_type["SoftwareApplication"]["publisher"], {"@id": self.ORG_ID})

    def test_images_are_real_square_icon_and_og_with_true_sizes(self):
        icon = bj.APP_ICON
        w, h = self.png_size(REPO / "app-icon.png")
        self.assertEqual((icon["width"], icon["height"]), (w, h))
        self.assertEqual(w, h)
        self.assertGreaterEqual(w, 512)
        self.assertEqual((bj.OG_IMAGE["width"], bj.OG_IMAGE["height"]), self.png_size(REPO / "og-image.png"))
        brand = {b["@type"]: b for b in self.blocks((REPO / "index.html").read_text(encoding="utf-8"))}["Brand"]
        self.assertEqual(brand["logo"], icon)

    def test_generated_pages_point_at_the_same_id(self):
        self.assertEqual(bj.ORG_ID, self.ORG_ID)
        s = Site(self)
        s.post("a", "2026-10-25T14:00-04:00")
        bj.build(s.root, NOW)
        post = {b["@type"]: b for b in self.blocks(s.read("journal/en/a/index.html"))}["BlogPosting"]
        for key in ("author", "publisher"):
            self.assertEqual(post[key]["@id"], self.ORG_ID)
            self.assertEqual(post[key]["name"], "ipe()")
            self.assertEqual(post[key]["url"], "https://ipe.rest/")
            self.assertEqual(post[key]["brand"]["name"], "Pawstcard")
        self.assertEqual(post["publisher"]["logo"], bj.APP_ICON)
        self.assertEqual(post["image"], bj.OG_IMAGE)
        blog = {b["@type"]: b for b in self.blocks(s.read("journal/index.html"))}["Blog"]
        self.assertEqual(blog["publisher"]["@id"], self.ORG_ID)
        self.assertEqual(blog["publisher"]["logo"], bj.APP_ICON)
        entry = blog["blogPost"][0]
        self.assertEqual(entry["author"], {"@id": self.ORG_ID})
        self.assertEqual(entry["description"], "About a.")
        self.assertEqual(entry["image"], bj.OG_IMAGE)

    def test_custom_hero_image_is_an_image_object_with_url(self):
        s = Site(self)
        s.post("a", "2026-10-25T14:00-04:00", image="/journal/assets/a/hero.jpg")
        bj.build(s.root, NOW)
        post = {b["@type"]: b for b in self.blocks(s.read("journal/en/a/index.html"))}["BlogPosting"]
        self.assertEqual(post["image"], {"@type": "ImageObject", "url": "https://pawstcard.ipe.rest/journal/assets/a/hero.jpg"})


class PrePublishLint(unittest.TestCase):
    LONG = " ".join(["word"] * 420)

    def lint(self, s, now=NOW):
        posts, errors = bj.load_posts(s.root)
        self.assertEqual(errors, [])
        return bj.lint(posts, now.astimezone(dt.timezone.utc), s.root)

    def body(self, s, slug, text):
        f = s.root / "journal" / "queue" / (slug + ".md")
        f.write_text(f.read_text(encoding="utf-8").split("\n---\n", 1)[0] + "\n---\n\n" + text + "\n", encoding="utf-8")
        if f.read_text(encoding="utf-8").count("copy_review:"):  # the body is part of the text Iris reviews: re-record the evidence for it
            bj.write_iris_evidence(f, "test review record")

    def test_clean_post_has_no_errors_and_no_warnings(self):
        s = Site(self)
        s.post("a", "2026-10-25T07:00-04:00")
        self.body(s, "a", self.LONG)
        self.assertEqual(self.lint(s), ([], []))

    def test_short_long_title_and_long_description_warn_but_do_not_fail(self):
        s = Site(self)
        s.post("a", "2026-10-25T07:00-04:00", title="T" * 70, description="d" * 155)
        errors, warnings = self.lint(s)
        self.assertEqual(errors, [])
        text = "\n".join(warnings)
        self.assertIn("a.md: 8 words (< 300 minimum, target 400)", text)
        self.assertIn("<title> is 70 characters (> 60)", text)
        s2 = Site(self)
        s2.post("b", "2026-10-25T07:00-04:00")
        self.assertEqual(bj.lint([dict(bj.load_posts(s2.root)[0][0], description="d" * 161)], NOW.astimezone(dt.timezone.utc))[1][-1],
                         "b.md: description is 161 characters (> 160)")

    def test_warnings_never_change_the_exit_code_of_check(self):
        s = Site(self)
        s.post("a", "2026-10-25T07:00-04:00", title="T" * 70)  # long title + short body
        out = io.StringIO()
        err = io.StringIO()
        import contextlib
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = bj.main(["--root", str(s.root), "--check", "--now", "2026-10-25T14:00-04:00", "--queue", str(s.root / "journal" / "queue")])
        self.assertEqual(code, 0, err.getvalue())
        self.assertIn("warning: a.md: ", out.getvalue())

    def words(self, n):
        return " ".join(["word"] * n)

    def test_word_count_converts_cjk_two_characters_to_a_word(self):
        self.assertEqual(bj.word_count("one two three"), 3)
        self.assertEqual(bj.word_count("가" * 800), 400)
        self.assertEqual(bj.word_count("가" * 600), 300)
        self.assertEqual(bj.word_count("가" * 599), 300)   # rounds up
        self.assertEqual(bj.word_count("日本語 のテスト ok"), 4 + 1)  # 7 CJK characters -> 4 words (rounded up), plus "ok"
        self.assertEqual(bj.word_count(""), 0)

    def test_target_boundaries_for_a_published_post(self):
        for n, expect in ((399, "(< 400 target)"), (400, None), (299, "(< 300 minimum, target 400)"), (300, "(< 400 target)")):
            s = Site(self)
            s.post("a", "2026-10-25T07:00-04:00")  # stamped = published
            self.body(s, "a", self.words(n))
            errors, warnings = self.lint(s)
            self.assertEqual(errors, [])
            joined = "\n".join(w for w in warnings if " words " in w)
            if expect is None:
                self.assertEqual(joined, "", n)
            else:
                self.assertIn(expect, joined, n)
                self.assertNotIn("WARN:", joined, "a published post only warns quietly")

    def test_new_post_under_300_is_an_error_only_in_the_queue_check(self):
        s = Site(self)
        s.post("short", "2026-10-25T07:00-04:00", pub=None)
        self.body(s, "short", self.words(299))
        s.post("ok", "2026-10-25T07:00-04:00", pub=None)
        self.body(s, "ok", self.words(300))
        posts, _ = bj.load_posts(s.root)
        now = NOW.astimezone(dt.timezone.utc)
        errors, warnings = bj.lint(posts, now, s.root, queue_check=True)
        self.assertEqual(errors, ["short.md: 299 words — a new post needs at least 300 (target 400)"])
        errors, warnings = bj.lint(posts, now, s.root)  # normal / publish path: no error, a loud WARN instead
        self.assertEqual(errors, [])
        self.assertTrue(any(w.startswith("WARN: short.md: only 299 words") and "published anyway" in w for w in warnings))
        self.assertFalse(any("ok.md" in w and w.startswith("WARN:") for w in warnings))

    def test_check_queue_exit_code_but_plain_check_stays_green(self):
        import contextlib
        s = Site(self)
        s.post("short", "2026-10-25T07:00-04:00", pub=None)
        self.body(s, "short", self.words(120))
        args = ["--root", str(s.root), "--now", "2026-10-25T14:00-04:00", "--queue", str(s.root / "journal" / "queue")]
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(bj.main(args + ["--check"]), 0)
            self.assertEqual(bj.main(args + ["--check-queue"]), 1)
        self.assertIn("short.md: 120 words", err.getvalue())
        self.assertIn("WARN: short.md", out.getvalue())

    def test_publish_goes_ahead_with_a_warn_for_a_short_new_post(self):
        s = Site(self)
        s.post("short", "2026-10-25T07:00-04:00", pub=None)
        self.body(s, "short", self.words(120))
        out = []
        self.assertEqual(pj.run(s.root, NOW, out=out.append), 0)
        self.assertTrue(s.exists("journal/posts/short.md"))
        self.assertTrue(s.exists("journal/en/short/index.html"))
        self.assertTrue(any(l.strip().startswith("WARN: short.md: only 120 words") for l in out), out)

    def test_duplicate_title_warns(self):
        s = Site(self)
        s.post("a", "2026-10-25T07:00-04:00", title="Same")
        s.post("b", "2026-10-25T08:00-04:00", title="Same")
        self.assertTrue(any("duplicate <title>" in w for w in self.lint(s)[1]))

    def test_placeholder_text_fails(self):
        s = Site(self)
        s.post("a", "2026-10-25T07:00-04:00", description="TODO write this")
        s.post("b", "2026-10-25T07:00-04:00")
        self.body(s, "b", self.LONG + " published on YYYY-MM-DD")
        errors, _ = self.lint(s)
        self.assertEqual(sorted(errors), ["a.md: placeholder text in description", "b.md: placeholder text in the body"])

    def test_stamped_date_in_the_future_fails_but_a_future_publish_at_floor_is_fine(self):
        s = Site(self)
        s.post("a", "2026-10-25T07:00-04:00", pub="2026-10-27T10:00+09:00")  # stamped, after NOW
        s.post("b", "2026-10-30T07:00-04:00", pub=None)                       # unpublished, floor in the future: normal
        errors, _ = self.lint(s)
        self.assertEqual(errors, ["a.md: published_at 2026-10-27T10:00+09:00 is in the future"])

    def test_missing_local_image_fails(self):
        s = Site(self)
        s.post("a", "2026-10-25T07:00-04:00", image="/journal/assets/a/hero.jpg")
        self.assertEqual(self.lint(s)[0], ["a.md: image /journal/assets/a/hero.jpg does not exist"])
        (s.root / "journal" / "assets" / "a").mkdir()
        (s.root / "journal" / "assets" / "a" / "hero.jpg").write_bytes(b"x")
        self.assertEqual(self.lint(s)[0], [])

    def test_required_fields_and_duplicate_slugs_are_still_rejected_by_the_loader(self):
        s = Site(self)
        (s.root / "journal" / "queue" / "a.md").write_text("---\nslug: a\ntitle: T\n---\nbody\n", encoding="utf-8")
        posts, errors = bj.load_posts(s.root)
        self.assertIn("missing front matter: description, publish_at", errors[0])

    def test_publish_refuses_a_placeholder_before_stamping_anything(self):
        s = Site(self)
        s.post("a", "2026-10-25T07:00-04:00", pub=None, description="TBD")
        out = []
        code = pj.run(s.root, NOW, out=out.append)
        self.assertEqual(code, 1)
        self.assertIn("placeholder text in description", "\n".join(out))
        self.assertTrue(s.exists("journal/queue/a.md"))
        self.assertFalse(s.exists("journal/posts/a.md"))


class PostLinks(unittest.TestCase):
    def build(self, n):
        s = Site(self)
        for i in range(n):
            s.post("p%d" % i, "2026-10-%02dT07:00-04:00" % (10 + i))
        bj.build(s.root, NOW)
        return s

    def test_single_post_has_no_links_block(self):
        page = self.build(1).read("journal/en/p0/index.html")
        self.assertNotIn("post-nav", page)
        self.assertNotIn("related", page)

    def test_middle_post_has_prev_older_next_newer_and_three_related_newest_first(self):
        s = self.build(5)  # p4 newest ... p0 oldest
        page = s.read("journal/en/p2/index.html")
        self.assertIn('class="post-nav__prev" href="/journal/en/p1/" rel="prev"', page)
        self.assertIn('class="post-nav__next" href="/journal/en/p3/" rel="next"', page)
        related = page[page.index('class="related"'):]
        self.assertEqual(re.findall(r'<li><a href="(/journal/en/p\d/)"', related), ["/journal/en/p4/", "/journal/en/p3/", "/journal/en/p1/"])

    def test_newest_has_no_next_and_oldest_has_no_previous(self):
        s = self.build(3)
        newest, oldest = s.read("journal/en/p2/index.html"), s.read("journal/en/p0/index.html")
        self.assertNotIn("post-nav__next", newest)
        self.assertIn("post-nav__prev", newest)
        self.assertNotIn("post-nav__prev", oldest)
        self.assertIn("post-nav__next", oldest)

    def test_titles_in_links_are_escaped(self):
        s = Site(self)
        s.post("a", "2026-10-24T07:00-04:00", title="A <b> & B")
        s.post("b", "2026-10-25T07:00-04:00")
        bj.build(s.root, NOW)
        page = s.read("journal/en/b/index.html")
        self.assertIn("A &lt;b&gt; &amp; B", page)
        self.assertNotIn("<b>", page.split('class="post-nav"')[1])


class SeoBasics(unittest.TestCase):
    def test_landing_has_hreflang_en_and_x_default_matching_canonical(self):
        html = (REPO / "index.html").read_text(encoding="utf-8")
        url = bj.SITE + "/"
        self.assertIn('<link rel="canonical" href="%s">' % url, html)
        self.assertIn('<link rel="alternate" hreflang="en" href="%s">' % url, html)
        self.assertIn('<link rel="alternate" hreflang="x-default" href="%s">' % url, html)
        self.assertEqual(html.count("hreflang="), 2)
        sm = (REPO / "sitemap.xml").read_text(encoding="utf-8")
        entry = sm.split("<loc>%s</loc>" % url, 1)[1].split("</url>", 1)[0]
        self.assertIn('hreflang="en" href="%s"' % url, entry)
        self.assertIn('hreflang="x-default" href="%s"' % url, entry)

    ICONS = ('rel="icon" href="/favicon.ico"', 'rel="apple-touch-icon" href="/apple-touch-icon.png"')

    def test_post_title_gets_a_short_suffix_only_when_it_fits(self):
        self.assertEqual(bj.post_title("Short title"), "Short title | Pawstcard")
        long_title = "x" * 60
        self.assertEqual(bj.post_title(long_title), long_title)

    def test_titles_and_no_duplicate_h2(self):
        s = Site(self)
        s.post("a", "2026-10-25T14:00-04:00")  # md() body starts with '# Heading', unlike the title
        s.post("b", "2026-10-25T14:00-04:00")
        f = s.root / "journal" / "queue" / "b.md"
        f.write_text(f.read_text(encoding="utf-8").replace("# Heading", "# Title of b") + "\n## Real section\n\ntext\n", encoding="utf-8")
        bj.build(s.root, NOW)
        page_a, page_b = s.read("journal/en/a/index.html"), s.read("journal/en/b/index.html")
        self.assertIn("<title>Title of a | Pawstcard</title>", page_a)
        self.assertIn("<h2>Heading</h2>", page_a)             # a different first heading is content, keep it
        self.assertNotIn("<h2>Title of b</h2>", page_b)       # a copy of the h1 is dropped
        self.assertIn("<h2>Real section</h2>", page_b)
        self.assertIn("<title>%s</title>" % bj.LIST_TITLE, s.read("journal/index.html"))
        self.assertTrue(40 <= len(bj.LIST_TITLE) <= 60)

    def test_icons_are_linked_everywhere_and_exist(self):
        for name in ("favicon.ico", "apple-touch-icon.png", "icon-192.png"):
            self.assertTrue((REPO / name).is_file(), name)
        s = Site(self)
        s.post("a", "2026-10-25T14:00-04:00")
        bj.build(s.root, NOW)
        pages = [s.read("journal/en/a/index.html"), s.read("journal/index.html"),
                 (REPO / "index.html").read_text(encoding="utf-8"), (REPO / "404.html").read_text(encoding="utf-8")]
        for page in pages:
            for needle in self.ICONS:
                self.assertIn(needle, page)

    def test_404_page_is_noindex_and_self_contained(self):
        page = (REPO / "404.html").read_text(encoding="utf-8")
        self.assertIn('content="noindex, follow"', page)
        self.assertIn('href="/"', page)
        self.assertIn('href="/journal/"', page)
        self.assertNotIn("googletagmanager", page)

    def test_landing_reserves_the_typed_text_height_and_defers_third_parties(self):
        landing = (REPO / "index.html").read_text(encoding="utf-8")
        typed_example = landing.split('<div class="pc-note">', 1)[1].split('<div class="pc-stats">', 1)[0]
        self.assertNotIn("aria-live", typed_example)
        self.assertIn('<div id="typed" aria-hidden="true"></div>', typed_example)
        example_text = (
            "Bella crushed her afternoon walk today! 🐾 We did two laps around the park and she made a very "
            "dignified new friend (a golden named Max). Two successful potty breaks, dinner finished to the "
            "last kibble, and she's now snoozing in her favorite sunny spot. See you tomorrow, sweet girl!"
        )
        self.assertEqual(typed_example.count(example_text), 1)
        self.assertIn(f'<div class="typed-ghost" id="typed-ghost">{example_text}', typed_example)
        self.assertIn("document.getElementById('typed-ghost')", landing)
        self.assertIn('id="ea-survey" aria-live="polite"', landing)
        # no render-blocking stylesheet, no eager third-party <script src>
        self.assertNotIn('rel="stylesheet">\n<style>', landing)
        self.assertNotRegex(landing, r'<script[^>]+src="https://www\.googletagmanager\.com')
        self.assertNotIn("<script async src=\"https://connect.facebook.net", landing)
        for needle in ("fbq('init'", "fbq('track', 'PageView')", "gtag('config', 'G-CGW3MH2S00')",
                       "https://www.googletagmanager.com/gtag/js?id=G-CGW3MH2S00", "https://connect.facebook.net/en_US/fbevents.js"):
            self.assertIn(needle, landing)


if __name__ == "__main__":
    unittest.main()
