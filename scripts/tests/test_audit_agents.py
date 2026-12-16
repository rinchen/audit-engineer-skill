#!/usr/bin/env python3
"""Guard the four read-only area agents and the shared skill contracts."""

from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parents[2]
AGENTS_DIR = SKILL_ROOT / "agents"
AREA_AGENTS = ["audit-a", "audit-b", "audit-c", "audit-d"]
VERIFY_AGENT = "audit-verify"


def split_frontmatter(text: str) -> tuple[str, str]:
    parts = text.split("---", 2)
    if len(parts) != 3:
        raise AssertionError("missing YAML frontmatter")
    return parts[1], parts[2]


class AreaAgentTests(unittest.TestCase):
    def test_agents_exist_and_are_read_only(self):
        permissions_blocks = []
        for name in AREA_AGENTS:
            path = AGENTS_DIR / f"{name}.md"
            self.assertTrue(path.exists(), f"missing {path}")
            frontmatter, body = split_frontmatter(path.read_text(encoding="utf-8"))
            self.assertIn("mode: subagent", frontmatter)
            self.assertIn("permissions:", frontmatter)
            block = frontmatter[frontmatter.index("permissions:") :].strip()
            permissions_blocks.append(block)
            self.assertIn("action: edit", block)
            self.assertIn('resource: "*"', block)
            self.assertIn("effect: deny", block)
            self.assertIn("action: shell", block)
            self.assertIn('resource: "gh *"', block)
            prefix = name[-1].upper()
            self.assertIn(f"prefix `{prefix}-`", body)
            self.assertIn("read-only", body.lower())
        self.assertEqual(
            len(set(permissions_blocks)),
            1,
            "the four area agents must share one permission block",
        )

    def test_verifier_exists_and_is_read_only(self):
        path = AGENTS_DIR / f"{VERIFY_AGENT}.md"
        self.assertTrue(path.exists(), f"missing {path}")
        frontmatter, body = split_frontmatter(path.read_text(encoding="utf-8"))
        self.assertIn("mode: subagent", frontmatter)
        block = frontmatter[frontmatter.index("permissions:") :].strip()
        self.assertIn("action: edit", block)
        self.assertIn("effect: deny", block)
        self.assertIn("action: shell", block)
        self.assertIn("read-only", body.lower())

    def test_no_coauthored_by_trailers(self):
        paths = [
            *(AGENTS_DIR / f"{name}.md" for name in AREA_AGENTS),
            AGENTS_DIR / "audit.md",
            SKILL_ROOT / "SKILL.md",
            SKILL_ROOT / "references" / "packaging.md",
            SKILL_ROOT / "references" / "areas.md",
            SKILL_ROOT / "references" / "area-brief-template.md",
        ]
        for path in paths:
            text = path.read_text(encoding="utf-8")
            self.assertIsNone(
                re.search(r"Co-authored-by:\s*[A-Za-z0-9]", text),
                f"unexpected Co-authored-by trailer in {path}",
            )

    def test_area_cards_are_complete(self):
        data = json.loads(
            (SKILL_ROOT / "references" / "areas.json").read_text(encoding="utf-8")
        )
        self.assertEqual(sorted(data), ["A", "B", "C", "D"])
        for key, card in data.items():
            for field in ("name", "owns", "not_owns", "lenses"):
                self.assertTrue(card.get(field), f"{key}.{field} is empty")

    def test_template_placeholders(self):
        template = (SKILL_ROOT / "references" / "area-brief-template.md").read_text(
            encoding="utf-8"
        )
        placeholders = set(re.findall(r"\{\{([a-z_]+)\}\}", template))
        expected = {
            "area",
            "area_name",
            "prefix",
            "mode",
            "repo",
            "baseline",
            "target",
            "diff_stat",
            "diff_shape",
            "dirty_note",
            "commits",
            "file_count",
            "files",
            "assigned_globs",
            "guidance",
            "threat_model",
            "attack_classes",
            "owns",
            "not_owns",
            "lenses",
            "owner_decisions",
            "constraints",
            "prior_open",
            "schema",
        }
        self.assertEqual(placeholders, expected)

    def test_skill_documents_the_fanout(self):
        text = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
        for token in (
            "--areas",
            "--single",
            "--research-only",
            "--baseline",
            "--owner-decisions",
            "audit-a",
            "audit-d",
            "areas.md",
            "area-brief.py",
        ):
            self.assertIn(token, text, f"SKILL.md is missing {token}")


if __name__ == "__main__":
    unittest.main()
