"""One bot-wall rule (0293): the browser service's challenge.py and INSIGHT's kinds/bot_wall.py hold the same code below
their rule line, and both judge the shared synthetic cases (backend/insight_core/tests/fixtures/bot_walls.json) as
the fixture says. No Docker, no network:  python3 -m unittest browser.tests.test_challenge -v
"""
from __future__ import annotations

import importlib.util
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SERVICE = ROOT / "browser" / "service" / "challenge.py"
BACKEND = ROOT / "backend" / "insight_core" / "ingestion" / "kinds" / "bot_wall.py"
CASES = json.loads((ROOT / "backend" / "insight_core" / "tests" / "fixtures" / "bot_walls.json").read_text())["cases"]
RULE_LINE = "# ---- the rule:"


def _load(path: Path):
    spec = importlib.util.spec_from_file_location(f"rule_{path.stem}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class OneRule(unittest.TestCase):
    def test_both_files_hold_the_same_rule(self):
        rules = [p.read_text().split(RULE_LINE, 1) for p in (SERVICE, BACKEND)]
        self.assertTrue(all(len(r) == 2 for r in rules))
        self.assertEqual(rules[0][1], rules[1][1])

    def test_the_shared_cases(self):
        for module in (_load(SERVICE), _load(BACKEND)):
            for case in CASES:
                self.assertEqual(module.marker(case["html"]) is not None, case["challenge"], (module.__name__,
                                                                                             case["name"]))


if __name__ == "__main__":
    unittest.main()
