"""The public source tree, walkthrough and waveform must agree with the desktop demo."""

from html.parser import HTMLParser
import json
import re
import unittest

from studio import ROOT
from studio.vcd import load_vcd
from tools.export_source import BINARY, DEMO, ROOT_FILES, RULES, allowed, collect


class Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.lang = ""
        self.resources = []
        self.ids = set()
        self.refs = []
        self.presets = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "html":
            self.lang = attrs["lang"]
        if "id" in attrs:
            if attrs["id"] in self.ids:
                raise AssertionError("Repeated page ID")
            self.ids.add(attrs["id"])
        if tag in {"script", "img"}:
            self.resources.append(attrs["src"])
        if "data-image" in attrs:
            self.resources.append("media/" + attrs["data-image"])
        if "data-a" in attrs:
            self.presets.append((int(attrs["data-a"]), int(attrs["data-b"])))
        if "href" in attrs:
            self.refs.append(attrs["href"])


class PublicSourceTests(unittest.TestCase):
    def test_excluded_before_opening(self):
        for bad in (
            ".env", ".env.dev", "outputs/results.json", "docs/verification/summary.json",
            "docs/screenshots/old.png", "dist/VerilogStudio.exe", "build/native/module.pyd",
            "examples/pulse_counter/.verilog-studio/local.json", "studio/../profile.json",
            "docs/../README.md", "README.md:alternate", "web/.npmrc", "web/node_modules/x.js",
            "tools/private.log", ".git/config", "tools/test.py/../x.py", "studio/./ai.py",
        ):
            self.assertFalse(allowed(bad), bad)
        for name in ROOT_FILES | DEMO | BINARY:
            self.assertTrue(allowed(name), name)
        marker = b"client_secret = '" + b"offline_" * 5 + b"'"
        self.assertTrue(any(rule.search(marker) for _, rule in RULES))

    def test_source_manifest_and_local_assets(self):
        files = collect()
        self.assertEqual(
            {f.relative_to(ROOT).as_posix() for f in (ROOT / "studio").rglob("*.py")},
            {name for name in files if name.startswith("studio/")},
        )
        self.assertIn("studio/ai.py", files)
        self.assertNotIn(b"docs/screenshots/", files["MANUAL.md"])
        for document, lang in (("index.html", "zh-CN"), ("en.html", "en")):
            page = Page()
            page.feed(files["docs/" + document].decode("utf-8"))
            self.assertEqual(page.lang, lang)
            self.assertEqual(page.presets, [(115, 125), (60, 80), (152, 160)])
            self.assertIn("release.js", page.resources)
            self.assertEqual(len({r for r in page.resources if r.endswith(".png")}), 3)
            for path in page.resources + page.refs:
                if path.startswith("#"):
                    self.assertIn(path[1:], page.ids)
                elif path.startswith("https://github.com/wyhack/VerilogStudio"):
                    continue
                else:
                    self.assertIn("docs/" + path, files)
            self.assertFalse(any("://" in ref for ref in page.resources))

    def test_interactive_trace_matches_reference_every_ns(self):
        js = (ROOT / "docs/release.js").read_text("utf-8")
        trace = load_vcd(ROOT / "assets/reference.vcd")
        self.assertEqual(trace.end, trace.parse_time("200 ns"))
        signals = {s.name: s for s in trace.defaults()}
        for name in ("clk", "rst_n", "enable", "count", "carry"):
            entries = json.loads(re.search(rf"^\s+{name}: (\[\[.*\]\]),$", js, re.MULTILINE)[1])
            self.assertEqual(entries, sorted(entries))
            self.assertEqual(entries[0][0], 0)
            for ns in range(201):
                value = next(v for t, v in reversed(entries) if t <= ns)
                self.assertEqual(signals[name].value(trace.parse_time(f"{ns} ns")), str(value), (name, ns))
