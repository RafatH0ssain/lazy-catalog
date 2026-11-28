import json
import unittest
import urllib.error

from lazycatalog import jellyfin


class Response:
    def __init__(self, data):
        self.data = data

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return json.dumps(self.data).encode("utf-8")


class ItemIdsTest(unittest.TestCase):
    ITEMS = [
        {"Id": "one", "Path": "/media/movies/Her (2013)/Her.mp4"},
        {"Id": "two", "Path": "/media/tv/Hannibal"},
        {"Id": "three", "Path": "/media/movies/Leviticus.2026.1080p.mkv"},
        {"Id": "four", "Path": "/elsewhere/Brokeback Mountain/broken.mkv"},
    ]
    ROOTS = {"movies", "tv"}

    def opener(self, items=None, error=None):
        calls = []

        def open_request(request, timeout):
            calls.append((request, timeout))
            if error:
                raise error
            return Response({"Items": items if items is not None else self.ITEMS})

        return open_request, calls

    def test_it_maps_each_library_key_to_an_id(self):
        opener, calls = self.opener()
        ids = jellyfin.item_ids("http://192.168.0.76:8096/", "secret",
                                self.ROOTS, opener=opener)
        self.assertEqual(ids, {
            "Her (2013)": "one",
            "Hannibal": "two",
            "Leviticus.2026.1080p.mkv": "three",
        })
        request, timeout = calls[0]
        self.assertEqual(timeout, 10)
        self.assertIn("/Items?Recursive=true&IncludeItemTypes=Movie,Series&Fields=Path",
                      request.full_url)
        headers = {k.lower(): v for k, v in request.header_items()}
        self.assertEqual(headers["x-emby-token"], "secret")

    def test_a_url_error_returns_empty(self):
        opener, _ = self.opener(error=urllib.error.URLError("offline"))
        self.assertEqual(jellyfin.item_ids("http://jellyfin", "key", self.ROOTS,
                                           opener=opener), {})

    def test_an_empty_key_does_not_call_the_opener(self):
        opener, calls = self.opener()
        self.assertEqual(jellyfin.item_ids("http://jellyfin", "", self.ROOTS,
                                           opener=opener), {})
        self.assertEqual(calls, [])
        self.assertEqual(jellyfin.item_ids("", "key", self.ROOTS, opener=opener), {})
        self.assertEqual(calls, [])

    def test_malformed_json_returns_empty(self):
        def opener(request, timeout):
            class Bad:
                def __enter__(self):
                    return self

                def __exit__(self, *exc):
                    return False

                def read(self):
                    return b"not json"

            return Bad()

        self.assertEqual(jellyfin.item_ids("http://jellyfin", "key", self.ROOTS,
                                           opener=opener), {})


class LinkTest(unittest.TestCase):
    BASE = "http://192.168.0.76:8096/"

    def test_a_matched_id_gives_a_detail_link(self):
        link = jellyfin.link(self.BASE, {"key": "Her (2013)", "title": "Her"},
                             {"Her (2013)": "abc"})
        self.assertEqual(link, "http://192.168.0.76:8096/web/#/details?id=abc")

    def test_an_unmatched_title_gives_a_quoted_search(self):
        link = jellyfin.link(self.BASE, {"key": "Her (2013)", "title": "Her"},
                             {})
        self.assertEqual(link, "http://192.168.0.76:8096/web/#/search?query=Her")
        link = jellyfin.link(self.BASE, {"key": "A B", "title": "A B"}, {})
        self.assertEqual(link, "http://192.168.0.76:8096/web/#/search?query=A%20B")

    def test_an_unmatched_title_falls_back_to_the_key(self):
        link = jellyfin.link(self.BASE, {"key": "A B"}, {})
        self.assertIn("query=A%20B", link)

    def test_no_url_gives_no_link(self):
        self.assertEqual(jellyfin.link("", {"key": "Her"}, {"Her": "abc"}), "")


if __name__ == "__main__":
    unittest.main()
