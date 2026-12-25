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

    def test_every_workflow_can_be_dispatched_by_hand(self) -> None:
        """Every workflow, enumerated — not a list of the ones that existed
        when this test was written. `setup.yml` is the only place `setup.sh`
        is executed and `readme-sync.yml` is the only thing watching the
        translations; a workflow added next month has the same exposure.

        Only the manual trigger is required of every file. `publish.yml` runs
        on tags and must not run on PRs. The CI workflows — the ones that
        produce evidence for a commit on main — are held to the full push +
        pull_request + dispatch shape below.
        """
        workflows = sorted((ROOT / ".github" / "workflows").glob("*.yml"))
        self.assertTrue(workflows, "no workflows found")
        for workflow in workflows:
            with self.subTest(workflow=workflow.name):
                self.assertIn("workflow_dispatch:", self._trigger_block(workflow.read_text(encoding="utf-8")),
                              f"{workflow.name} cannot be rerun by hand")

    def test_every_action_is_pinned_to_a_commit_sha(self) -> None:
        """A `uses:` at a tag names whatever the tag points at on the day it
        runs: the tag can be moved to different code after review. Every
        workflow here pins by SHA; one that does not is the one to look at.
        """
        uses = re.compile(r"^\s*-?\s*uses:\s*(\S+)", re.M)
        pinned = re.compile(r"@[0-9a-f]{40}$")
        for workflow in sorted((ROOT / ".github" / "workflows").glob("*.yml")):
            for action in uses.findall(workflow.read_text(encoding="utf-8")):
                if action.startswith(("./", "docker://")):
                    continue  # local composite action / base image, not a ref
                with self.subTest(workflow=workflow.name, action=action):
                    self.assertRegex(action, pinned, f"{action} is not pinned to a 40-hex commit SHA")

    def test_evidence_workflows_run_on_push_pr_and_dispatch(self) -> None:
        """The workflows whose green check is the evidence a commit needs."""
        for name in ("tests.yml", "setup.yml", "readme-sync.yml"):
            with self.subTest(workflow=name):
                self._require_dispatchable((ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8"))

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
