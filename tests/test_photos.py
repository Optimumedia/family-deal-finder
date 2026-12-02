"""Photos for hotels no source pictured: the hotel's own site's preview image (no network)."""
import json
import tempfile
import unittest
from datetime import date
from pathlib import Path

from trips import photos, ratings, run
from trips.http import Blocked
from tests.test_ratings import Fake

CFG = run.load_config(Path(__file__).resolve().parents[1] / "config.toml", local=None)
PAGE = """<html><head><meta property="og:title" content="Sani">
<meta content="/img/sani-beach-aerial.jpg" property="og:image">
<meta name="twitter:image" content="https://cdn.example.com/tw.jpg"></head></html>"""


class Preview(unittest.TestCase):
    def test_og_image_made_absolute(self):
        self.assertEqual(photos.preview_image(PAGE, "https://www.sani-resort.com/en/"),
                         "https://www.sani-resort.com/img/sani-beach-aerial.jpg")

    def test_twitter_fallback_and_http_upgrade(self):
        page = '<meta name="twitter:image" content="http://h.gr/a/pool.jpg">'
        self.assertEqual(photos.preview_image(page, "http://h.gr/"), "https://h.gr/a/pool.jpg")

    def test_logos_and_missing_ignored(self):
        self.assertIsNone(photos.preview_image('<meta property="og:image" content="/logo.png">', "https://h.gr/"))
        self.assertIsNone(photos.preview_image("<html></html>", "https://h.gr/"))
        self.assertIsNone(photos.preview_image('<meta property="og:image" content="/Upload/logolar/1.png">', "https://h.tr/"))
        self.assertEqual(photos.preview_image('<meta property="og:image" content="/sites/default/files/pool.jpg">',
                                              "https://h.gr/"), "https://h.gr/sites/default/files/pool.jpg")


class Session:
    def __init__(self, pages):
        self.pages, self.calls = pages, []

    def get(self, url):
        self.calls.append(url)
        v = self.pages[url]
        if isinstance(v, Exception):
            raise v
        return v


class Apply(unittest.TestCase):
    def cfg(self, d):
        rc = Path(d) / "r.json"
        rc.write_text(json.dumps({
            "h1": {"checked": "2026-12-01", "rating": {"source": "Google", "score": 4.6, "scale": 5,
                                                         "count": 900, "website": "https://h1.gr/"}},
            "h2": {"checked": "2026-12-01", "rating": {"source": "Google", "score": 4.5, "scale": 5,
                                                         "count": 90, "website": "https://h2.gr/"}},
            "h3": {"checked": "2026-12-01", "rating": None}}), encoding="utf-8")
        return {**CFG, "ratings": {**CFG.get("ratings", {}), "cache": str(rc)},
                "photos": {"cache": str(Path(d) / "p.json")}}

    def test_reads_sites_then_serves_cache(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = self.cfg(d)
            s = Session({"https://h1.gr/": PAGE, "https://h2.gr/": Blocked("robots")})
            hotels = {k: {"id": k, "name": k} for k in ("h1", "h2", "h3")}
            st = photos.apply(hotels, {"h1", "h2", "h3"}, cfg, date(2026, 12, 2), session=s,
                              check=lambda _s, url: url.endswith(".jpg"))
            self.assertEqual(hotels["h1"]["image"], "https://h1.gr/img/sani-beach-aerial.jpg")
            self.assertNotIn("image", hotels["h2"])
            self.assertEqual((st["read"], st["found"]), (2, 1))
            again = {k: {"id": k} for k in ("h1", "h2")}
            photos.apply(again, {"h1", "h2"}, cfg, date(2026, 12, 3), session=s, offline=True)
            self.assertEqual(again["h1"]["image"], "https://h1.gr/img/sani-beach-aerial.jpg")
            self.assertEqual(len(s.calls), 2)          # cached hit and cached miss: no new requests

    def test_not_a_photo_is_dropped(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = self.cfg(d)
            s = Session({"https://h1.gr/": PAGE, "https://h2.gr/": "<html></html>"})
            hotels = {"h1": {"id": "h1"}}
            photos.apply(hotels, {"h1"}, cfg, date(2026, 12, 2), session=s, check=lambda _s, url: False)
            self.assertNotIn("image", hotels["h1"])


class Website(unittest.TestCase):
    def test_only_lodging_matches(self):
        st = ratings.settings(CFG)
        h = {"name": "Mesut", "lat": 37.86, "lng": 27.26}
        pide = {"displayName": {"text": "Hasnazilli Pide Mesut"}, "types": ["restaurant", "food"],
                "location": {"latitude": 37.86, "longitude": 27.26}}
        self.assertFalse(ratings.match(h, pide, st))
        self.assertTrue(ratings.match(h, {**pide, "displayName": {"text": "Hotel Mesut"}, "types": ["hotel", "lodging"]}, st))

    def test_google_website_kept_and_rechecked_for_photo_less_hotels(self):
        with tempfile.TemporaryDirectory() as d:
            c = Path(d) / "c.json"
            c.write_text(json.dumps({"h1": {"checked": "2026-12-01", "rating": {
                "source": "Google", "score": 4.6, "scale": 5, "count": 1200, "name": "Anastasia Resort"}}}), encoding="utf-8")
            cfg = {**CFG, "ratings": {**CFG.get("ratings", {}), "google_api_key": "k", "cache": str(c)}}
            fake = Fake([{"displayName": {"text": "Anastasia Resort & Spa"}, "rating": 4.6, "userRatingCount": 1210,
                          "location": {"latitude": 39.95, "longitude": 23.53}, "websiteUri": "https://anastasia.gr/",
                          "types": ["resort_hotel", "lodging"]}])
            h = {"h1": {"id": "h1", "name": "Xenios Anastasia Resort & Spa", "lat": 39.95, "lng": 23.53}}
            ratings.apply(h, cfg, date(2026, 12, 2), post=fake)                       # fresh cache: no call
            self.assertEqual(fake.calls, 0)
            ratings.apply(h, cfg, date(2026, 12, 2), post=fake, need_website={"h1"})  # no photo: ask once
            ratings.apply(h, cfg, date(2026, 12, 2), post=fake, need_website={"h1"})
            self.assertEqual(fake.calls, 1)
            self.assertEqual(ratings.websites(cfg), {"h1": "https://anastasia.gr/"})

    def test_old_unnamed_match_rechecked_and_dropped(self):
        with tempfile.TemporaryDirectory() as d:
            c = Path(d) / "c.json"
            c.write_text(json.dumps({"h1": {"checked": "2026-12-01", "rating": {
                "source": "Google", "score": 4.1, "scale": 5, "count": 40}}}), encoding="utf-8")
            cfg = {**CFG, "ratings": {**CFG.get("ratings", {}), "google_api_key": "k", "cache": str(c)}}
            fake = Fake([{"displayName": {"text": "Hasnazilli Pide Mesut"}, "rating": 4.1, "types": ["restaurant"],
                          "location": {"latitude": 37.86, "longitude": 27.26}}])
            h = {"h1": {"id": "h1", "name": "Mesut", "lat": 37.86, "lng": 27.26}}
            ratings.apply(h, cfg, date(2026, 12, 2), post=fake)
            self.assertEqual(fake.calls, 1)
            self.assertIsNone(json.loads(c.read_text(encoding="utf-8"))["h1"]["rating"])
            self.assertEqual(h["h1"]["family"]["ratings"], [])


if __name__ == "__main__":
    unittest.main()
