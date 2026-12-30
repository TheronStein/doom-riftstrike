#!/usr/bin/env python3
"""Run the rules and script checks in isolation. Pass --acc to compile the ACS library."""

import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import tomllib
import unittest

ROOT = Path(__file__).resolve().parents[1]
ACS = ROOT / "src" / "acs"
TOOLS = ROOT / "tools"
COMPILE = "--acc" in sys.argv


def tool(name: str, *args: Path, error: str | None = None) -> str:
    """Run a command in the full roster configuration and verify its outcome."""
    env = os.environ.copy()
    env.pop("RS_WITHOUT", None)
    result = subprocess.run(
        [sys.executable, "-I", TOOLS / name, *args],
        cwd=ROOT, env=env, capture_output=True, text=True,
    )
    if error is None and result.returncode:
        raise AssertionError(result.stderr or result.stdout)
    if error and (result.returncode == 0 or error not in result.stderr):
        raise AssertionError(f"Expected failure containing {error!r}. Got {result.stderr!r}")
    return result.stdout


class SourceChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        """Generate both includes once, outside the source tree."""
        work = tempfile.TemporaryDirectory()
        cls.addClassCleanup(work.cleanup)
        cls.work = Path(work.name)
        cls.generated = cls.work / "tables"
        cls.generated.mkdir()
        cls.units = cls.generated / "rs_units.acs"
        cls.plans = cls.generated / "rs_ai_plans.acs"
        tool("gen-tables.py", TOOLS / "units.toml", cls.units)
        tool("gen-ai-plans.py", TOOLS / "ai-strategies.toml",
             TOOLS / "build-orders.toml", cls.units, cls.plans)

    def test_include_graph_and_limits(self) -> None:
        """Check that the entry point reaches every shipping module and generated table."""
        includes = {p.name: p for d in (ACS / "inc", self.generated) for p in d.glob("*.acs")}
        pending, visited = [ACS / "riftstrike.acs"], set()
        while pending:
            source = pending.pop()
            for name in re.findall(r'^#include "([^"]+)"', source.read_text(), re.MULTILINE):
                if name == "zcommon.acs":
                    continue  # Supplied by ACC.
                self.assertNotIn(name, visited, f"Repeated include in {source.name}")
                visited.add(name)
                pending.append(includes[name])
        self.assertEqual(set(includes), visited)
        print(tool("lint-acs.py", ACS, self.generated).strip())

    def test_order_encoding(self) -> None:
        """Decode the opening in the same field order as RS_AI_OrderTurn."""
        rules = tomllib.loads((TOOLS / "units.toml").read_text())
        plans = self.plans.read_text()
        match = re.search(r"rs_order_items\[\w+\] = \{ (.+?) \};", plans)
        self.assertIsNotNone(match)
        items = [int(i) for i in match[1].split(",")]
        orders = tomllib.loads((TOOLS / "build-orders.toml").read_text())["order"]
        expected = sum(len(w) for order in orders for w in order["waves"])
        self.assertEqual(len(items), expected)
        decoded = [(n // 524288, n // 65536 % 8, n // 64 % 1024, n % 64) for n in items]
        unit_id = list(rules["unit"]).index("shotgunguy")
        self.assertEqual(decoded[:3], [(1, 0, unit_id, 8), (2, 1, 0, 1), (2, 0, unit_id, 2)])
        print(f"Decoded {len(items)} purchases across {len(orders)} build orders")

    def test_invalid_order(self) -> None:
        """A misspelled unit should stop compilation at its wave."""
        orders = self.work / "bad.toml"
        orders.write_text('[[order]]\nkey="typo"\nwaves=[["nonexistent-unit"]]\n')
        tool("gen-ai-plans.py", TOOLS / "ai-strategies.toml", orders,
             self.units, self.work / "bad.acs", error="unknown unit")

    def test_lint_failures(self) -> None:
        """Prove that both case collisions and variable overflow fail the check."""
        source = self.work / "limits.acs"
        source.write_text("int rs_slot;\nfunction int RS_SLOT(void) { return 0; }\n")
        tool("lint-acs.py", source, error="ACC names ignore case")
        source.write_text("".join(f"int var{i};\n" for i in range(129)))
        tool("lint-acs.py", source, error="129 map variables")

    def test_match_report(self) -> None:
        """Use a synthetic event stream to exercise both the score and the wave table."""
        log = self.work / "match-sample.log"
        log.write_text(
            "RSLOG wave=1 slot=0 player 0 cmd=A gold=18 income/min=60 tier=1 geysers=0/0 army=3\n"
            "RSLOG wave=1 slot=3 ai cmd=B gold=15 income/min=60 tier=1 geysers=0/0 army=4\n"
            "RSLOG winner=Red wave=1\n"
        )
        tool("match-report.py", log)
        report = log.with_suffix(".md").read_text()
        self.assertIn("Red won at wave 1 (you won)", report)
        self.assertIn("army 3 gold 18", report)
        self.assertIn("army 4 gold 15", report)

    @unittest.skipUnless(COMPILE, "Pass --acc with Zandronum ACC installed")
    def test_compile(self) -> None:
        """Compile the script interface without distributing engine code or game data."""
        output = self.work / "riftstrike.o"
        subprocess.run(
            ["acc", "-i", self.generated, "-i", ACS / "inc", ACS / "riftstrike.acs", output],
            cwd=self.work, check=True,
        )
        self.assertTrue(output.stat().st_size)


if __name__ == "__main__":
    if COMPILE:
        sys.argv.remove("--acc")
    unittest.main(verbosity=2)
