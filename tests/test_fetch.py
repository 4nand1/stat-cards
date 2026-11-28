"""Offline tests for fetch.py: config loading, fields, commands, per-card refresh and stale fallback.
Run: python3 -m unittest discover tests"""
import http.server, json, os, shutil, sys, tempfile, threading, time, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

class Handler(http.server.BaseHTTPRequestHandler):
    hits = 0
    def do_GET(self):
        Handler.hits += 1
        body = json.dumps({"coin": {"usd": 123.456, "chg": -1.5}, "items": [{"name": "first"}]}).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers(); self.wfile.write(body)
    def log_message(self, *a): pass

class FetchTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.srv.server_port}/"

    @classmethod
    def tearDownClass(cls): cls.srv.shutdown(); cls.srv.server_close()

    def setUp(self):
        # a fresh copy of fetch.py per test, so config.json and .cache.json are isolated
        self.dir = tempfile.mkdtemp()
        shutil.copy(os.path.join(ROOT, "fetch.py"), self.dir)
        sys.path.insert(0, self.dir)
        sys.modules.pop("fetch", None)
        import fetch
        self.f = fetch

    def tearDown(self):
        sys.path.remove(self.dir); shutil.rmtree(self.dir)

    def run_cfg(self, cfg):
        with open(os.path.join(self.dir, "config.json"), "w") as fh:
            fh.write(cfg if isinstance(cfg, str) else json.dumps(cfg))
        return self.f.main()

    def test_pluck(self):
        d = {"a": {"b": [10, {"c": "x"}]}}
        self.assertEqual(self.f.pluck(d, "a.b.1.c"), "x")
        self.assertEqual(self.f.pluck(d, ""), d)
        with self.assertRaises(KeyError): self.f.pluck(d, "a.z")

    def test_url_fields(self):
        out = self.run_cfg({"cards": [{"title": "T", "url": self.url, "fields": [
            {"label": "p", "path": "coin.usd"}, {"label": "n", "path": "items.0.name"}, {"label": "m", "path": "nope.x"}]}]})
        vals = [f["value"] for f in out["cards"][0]["fields"]]
        self.assertEqual(vals, [123.456, "first", None])
        self.assertEqual(out["lang"], "en")

    def test_command_json_and_text(self):
        out = self.run_cfg({"lang": "mn", "cards": [
            {"command": "echo '{\"a\": 5}'", "fields": [{"path": "a"}]},
            {"command": "echo hello world"}]})
        self.assertEqual(out["lang"], "mn")
        self.assertEqual(out["cards"][0]["fields"][0]["value"], 5)
        self.assertEqual(out["cards"][1]["fields"][0]["value"], "hello world")

    def test_errors(self):
        out = self.run_cfg({"cards": [{"title": "empty"}, {"url": "http://127.0.0.1:9/", "fields": [{}]}, "not a card"]})
        self.assertEqual([c.get("error") for c in out["cards"]], ["noSource", "unreachable"])
        self.assertEqual(self.run_cfg("{ broken")["error"], "config")

    def test_every_reuses_cached_value(self):
        cfg = {"cards": [{"url": self.url, "every": 600, "fields": [{"path": "coin.usd"}]}]}
        Handler.hits = 0
        first = self.run_cfg(cfg); second = self.run_cfg(cfg)
        self.assertEqual(Handler.hits, 1)
        self.assertEqual(first["cards"], second["cards"])

    def test_stale_when_source_goes_down(self):
        good = {"cards": [{"title": "S", "url": self.url, "fields": [{"path": "coin.usd"}]}]}
        self.run_cfg(good)
        cache = json.load(open(os.path.join(self.dir, ".cache.json")))
        key = next(iter(cache))
        # same card config, but now its source is down: point the cached key at a dead URL
        down = json.loads(key); down["url"] = "http://127.0.0.1:9/"
        cache = {json.dumps(down, sort_keys=True): next(iter(cache.values()))}
        json.dump(cache, open(os.path.join(self.dir, ".cache.json"), "w"))
        c = self.run_cfg({"cards": [down]})["cards"][0]
        self.assertTrue(c.get("stale"))
        self.assertEqual(c["fields"][0]["value"], 123.456)
        self.assertLessEqual(c["updated"], int(time.time()))

    def test_cache_drops_removed_cards(self):
        self.run_cfg({"cards": [{"command": "echo 1"}, {"command": "echo 2"}]})
        self.run_cfg({"cards": [{"command": "echo 2"}]})
        cache = json.load(open(os.path.join(self.dir, ".cache.json")))
        self.assertEqual(len(cache), 1)

    def test_paths_lists_leaves(self):
        got = dict(self.f.paths({"a": {"b": 1}, "l": [{"x": 1}, {"x": 2}, {"x": 3}, {"x": 4}], "s": "t"}))
        self.assertEqual(got, {"a.b": 1, "l.0.x": 1, "l.1.x": 2, "l.2.x": 3, "s": "t"})
        self.assertEqual(dict(self.f.paths("plain")), {"": "plain"})

    def test_position_passes_through(self):
        out = self.run_cfg({"top": 100, "left": 500, "width": 300, "cards": []})
        self.assertEqual((out["top"], out["left"], out["width"]), (100, 500, 300))
        self.assertNotIn("top", self.run_cfg({"cards": []}))

    def test_example_config_is_valid(self):
        cfg = json.load(open(os.path.join(ROOT, "config.example.json")))
        self.assertTrue(all("type" in c or "url" in c or "command" in c for c in cfg["cards"]))

if __name__ == "__main__":
    unittest.main()
