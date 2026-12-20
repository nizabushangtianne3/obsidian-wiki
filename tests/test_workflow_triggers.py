"""Regression guard for the CI trigger surface.

GitHub disables Actions on a fork after a period of inactivity and does not
replay past pushes when they are re-enabled. A commit whose push landed while
Actions were off therefore has no CI evidence unless its workflow can be
dispatched by hand. ``tests.yml`` is the workflow that carries that evidence,
so it must keep a ``workflow_dispatch`` trigger next to ``push``/``pull_request``.
"""

from __future__ import annotations

from pathlib import Path
import re
import unittest


ROOT = Path(__file__).resolve().parents[1]


class WorkflowTriggerTest(unittest.TestCase):
    def _trigger_block(self, text: str) -> str:
        lines = text.splitlines()
        start = next(i for i, line in enumerate(lines) if line.strip() == "on:")
        block: list[str] = []
        for line in lines[start + 1 :]:
            if line.strip() and not line.startswith(" "):
                break
            block.append(line)
        return "\n".join(block)

    def _require_dispatchable(self, text: str) -> None:
        block = self._trigger_block(text)
        for trigger in ("pull_request:", "push:", "workflow_dispatch:"):
            self.assertIn(trigger, block, f"trigger block must declare `{trigger}`")
        # re.M: these are per-line shapes, not a match against the whole block.
        self.assertRegex(block, r"(?m)^\s+branches:\s*$", "push must be scoped to branches")
        self.assertRegex(block, r"(?m)^\s+- main\s*$", "push must cover main")

    def test_tests_workflow_can_be_dispatched_by_hand(self) -> None:
        self._require_dispatchable((ROOT / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8"))

    def test_setup_workflow_can_be_dispatched_by_hand(self) -> None:
        """`setup.yml` is the only place `setup.sh` is executed; without a
        manual trigger a push that lands while Actions are off leaves the
        script with no execution evidence at all."""
        self._require_dispatchable((ROOT / ".github" / "workflows" / "setup.yml").read_text(encoding="utf-8"))

    def test_guard_rejects_a_workflow_without_manual_dispatch(self) -> None:
        # The guard is only worth having if it goes red on the regression it
        # exists for: a push/pull_request-only trigger block.
        with self.assertRaises(AssertionError):
            self._require_dispatchable("name: Tests\non:\n  pull_request:\n  push:\n    branches:\n      - main\n")

    def test_guard_accepts_the_canonical_shape(self) -> None:
        # Positive control for the mutation above: the same body with the
        # manual trigger present must pass, so the red result cannot be a
        # regex that simply never matches.
        self._require_dispatchable("name: Tests\non:\n  pull_request:\n  push:\n    branches:\n      - main\n  workflow_dispatch:\n")


if __name__ == "__main__":
    unittest.main()
