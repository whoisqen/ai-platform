#!/usr/bin/env python3
"""Keeps docs/threat-model.md complete and in step with the repository (003 T025)."""

import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
DOCUMENT = ROOT / "docs" / "threat-model.md"
SECTIONS = ("Assets", "Actors", "Trust boundaries", "Threats and controls", "Requirements of spec 003",
            "Residual risks", "Not verified")
TOP = ("apps", "assistants", "clusters", "docs", "images", "infra", "observability", "platform", "policies",
       "scripts", "serving", "specs", "talos", "tests", ".github", ".claude", ".specify")


class ThreatModel(unittest.TestCase):
    def text(self):
        self.assertTrue(DOCUMENT.is_file(), f"{DOCUMENT.relative_to(ROOT)} is missing")
        return DOCUMENT.read_text(encoding="utf-8")

    def section(self, name):
        parts = re.split(rf"(?m)^## {name}$", self.text())
        self.assertEqual(len(parts), 2, f"section {name}")
        return parts[1].split("\n## ", 1)[0].strip()

    def test_required_sections_have_content(self):
        for name in SECTIONS:
            self.assertTrue(self.section(name), name)

    def test_every_requirement_of_the_spec_has_a_status(self):
        spec = (ROOT / "specs/003-identity-security/spec.md").read_text(encoding="utf-8")
        required = re.findall(r"(?m)^- \*\*(FR-\d+)\*\*", spec)
        self.assertEqual(len(required), 8)
        rows = dict(re.findall(r"(?m)^\| (FR-\d+) \| (Met in code|Partly|Not met) \|", self.section(SECTIONS[4])))
        self.assertEqual(sorted(rows), required)

    def test_every_repository_path_exists(self):
        text = self.text()
        named = [t for t in re.findall(r"`([^`\n]+)`", text) if t.split("/")[0] in TOP and "/" in t]
        self.assertGreater(len(named), 10)
        missing = [t for t in named if not (ROOT / t).exists()]
        links = re.findall(r"\]\((?!https?:)([^)#]+)", text)
        missing += [t for t in links if not (DOCUMENT.parent / t).exists()]
        self.assertEqual(missing, [])

    def test_every_make_target_exists(self):
        makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
        targets = set(re.findall(r"\bmake ([a-z][a-z0-9-]*)", " ".join(re.findall(r"`([^`\n]+)`", self.text()))))
        self.assertTrue(targets)
        self.assertEqual([t for t in sorted(targets) if not re.search(rf"(?m)^{t}:", makefile)], [])

    def test_no_addresses(self):
        self.assertEqual(re.findall(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", self.text()), [])


if __name__ == "__main__":
    unittest.main()
