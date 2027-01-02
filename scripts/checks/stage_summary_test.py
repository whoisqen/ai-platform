"""Checks that docs/verification/summary.md covers every success criterion with honest evidence (009 T018)."""

import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
SUMMARY = ROOT / "docs/verification/summary.md"
GROUPS = {"**Local**": "Local", "**Код prod без хмари**": "Prod code", "**Nebius**": "Nebius"}
STATUSES = {"met", "not met", "not measured"}
CI_RUN = re.compile(r"https://github\.com/whoisqen/ai-platform/actions/runs/\d+")
LINK = re.compile(r"\]\(([^)\s]+)\)")


def criteria():
    """Returns {"001 SC-001": group} from every stage specification."""
    found = {}
    for spec in sorted(ROOT.glob("specs/*/spec.md")):
        group = None
        for line in spec.read_text(encoding="utf-8").splitlines():
            group = GROUPS.get(line.strip(), group)
            match = re.match(r"- \*\*(SC-\d{3})\*\*", line)
            if match:
                found[f"{spec.parent.name[:3]} {match.group(1)}"] = group
    return found


def problems(text, expected):
    errors, seen = [], set()
    for line in text.splitlines():
        if not re.match(r"\| \d{3} SC-", line):
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) != 5:
            errors.append(f"{cells[0]}: expected 5 columns")
            continue
        key, target, group, status, evidence = cells
        if key in seen:
            errors.append(f"{key}: listed twice")
        seen.add(key)
        if key not in expected:
            errors.append(f"{key}: not in any specification")
        elif group != expected[key]:
            errors.append(f"{key}: group is {expected[key]}, not {group}")
        if status not in STATUSES:
            errors.append(f"{key}: unknown status '{status}'")
        if not target or not evidence:
            errors.append(f"{key}: empty target or evidence")
        links = LINK.findall(evidence)
        files = [link.split("#")[0] for link in links if not link.startswith(("http:", "https:", "#"))]
        errors += [f"{key}: broken link {name}" for name in files if not (SUMMARY.parent / name).exists()]
        if status == "met":
            reports = [name for name in files if re.search(r"(^|/)(verification/)?[\w-]+\.md$", name)]
            if not reports and not any(CI_RUN.fullmatch(link) for link in links):
                errors.append(f"{key}: met without a CI run or a report")
            if group == "Nebius" and not any((SUMMARY.parent / name).resolve().parent == SUMMARY.parent for name in files):
                errors.append(f"{key}: a Nebius criterion needs a report in docs/verification/")
    errors += [f"{key}: missing" for key in expected if key not in seen]
    return errors


class StageSummaryTest(unittest.TestCase):
    expected = {"001 SC-001": "Local", "001 SC-007": "Nebius"}
    good = (
        "| 001 SC-001 | a | Local | met | [run](https://github.com/whoisqen/ai-platform/actions/runs/1) |\n"
        "| 001 SC-007 | b | Nebius | not measured | no account |\n"
    )

    def test_summary(self):
        self.assertTrue(SUMMARY.is_file(), "docs/verification/summary.md is missing")
        self.assertEqual(problems(SUMMARY.read_text(encoding="utf-8"), criteria()), [])

    def test_criteria_are_read_from_every_stage(self):
        found = criteria()
        self.assertEqual({key[:3] for key in found}, {f"{number:03}" for number in range(1, 10)})
        self.assertNotIn(None, found.values())

    def test_accepts_a_valid_table(self):
        self.assertEqual(problems(self.good, self.expected), [])

    def test_rejects_bad_tables(self):
        first, second = self.good.splitlines(keepends=True)
        cases = {
            "missing": first,
            "listed twice": self.good + second,
            "not in any specification": self.good + second.replace("SC-007", "SC-099"),
            "group is": self.good.replace("| Nebius |", "| Local |"),
            "unknown status": self.good.replace("not measured", "done"),
            "empty target or evidence": self.good.replace("no account", ""),
            "broken link": self.good.replace("no account", "[x](no-such.md)"),
            "met without": self.good.replace("[run](https://github.com/whoisqen/ai-platform/actions/runs/1)", "a test exists"),
            "needs a report": self.good.replace("not measured | no account", "met | [r](https://github.com/whoisqen/ai-platform/actions/runs/1)"),
        }
        for message, text in cases.items():
            with self.subTest(message):
                self.assertIn(message, "\n".join(problems(text, self.expected)))


if __name__ == "__main__":
    unittest.main()
