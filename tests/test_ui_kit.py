"""UI library agent rules: found in the installed package and fed to plan and build prompts."""
from pathlib import Path

from backend.adapters.skills import (CompiledStandards, StandardsRule, find_ui_kits,
                                     rules_for, run_checks, with_ui_kits)
from backend.config import Settings
from backend.core.prompting import render


def make_kit(base: Path, scope: str = "@acme", name: str = "kit-ui", full: bool = True,
             body: str = "# Kit UI\n- Use <Button> from the kit.\n") -> None:
    agents = base / "node_modules" / scope / name / "agents"
    agents.mkdir(parents=True, exist_ok=True)
    (agents / "llms.txt").write_text(body, encoding="utf-8")
    if full:
        (agents / "llms-full.txt").write_text("full reference", encoding="utf-8")


def cfg(**kw) -> Settings:
    return Settings(_env_file=None, **kw)


def test_finds_kit_in_workspace_package_once(tmp_path):
    make_kit(tmp_path)                          # hoisted copy at the top
    make_kit(tmp_path / "apps" / "web")         # and the workspace package's copy
    kits = find_ui_kits(tmp_path, ["apps/web", "apps/api"], cfg())
    assert [k.package for k in kits] == ["@acme/kit-ui"]
    assert kits[0].rules_path == "node_modules/@acme/kit-ui/agents/llms.txt"
    assert kits[0].full_path == "node_modules/@acme/kit-ui/agents/llms-full.txt"


def test_kit_only_in_package_root_scopes_the_rule_there(tmp_path):
    make_kit(tmp_path / "apps" / "web", full=False)
    merged, kits = with_ui_kits(CompiledStandards(), tmp_path, ["apps/web"], cfg())
    assert kits[0].root == "apps/web" and kits[0].full_path == ""
    rule = merged.rules[0]
    assert rule.area == "ui" and "@acme/kit-ui" in rule.text
    assert "apps/web/node_modules/@acme/kit-ui/agents/llms.txt" in rule.text
    assert "Use <Button> from the kit." in rule.text          # excerpt quoted
    assert rules_for(["apps/web/src/pages/Stats.tsx"], merged) == [rule]
    assert rules_for(["apps/api/src/routes/stats.ts"], merged) == []
    assert "@acme/kit-ui" in merged.summary


def test_no_kit_leaves_standards_unchanged(tmp_path):
    base = CompiledStandards(rules=[StandardsRule(id="R1", text="Keep it tidy.")])
    merged, kits = with_ui_kits(base, tmp_path, ["."], cfg())
    assert kits == [] and merged is base


def test_disabled_by_empty_glob(tmp_path):
    make_kit(tmp_path)
    assert find_ui_kits(tmp_path, ["."], cfg(UI_KIT_RULES_GLOB="")) == []


def test_excerpt_is_bounded(tmp_path):
    make_kit(tmp_path, body="x" * 5000)
    merged, _ = with_ui_kits(CompiledStandards(), tmp_path, ["."],
                             cfg(UI_KIT_EXCERPT_CHARS=100))
    assert "x" * 101 not in merged.rules[0].text
    assert "read the file for the rest" in merged.rules[0].text


def test_raw_control_in_new_screen_is_a_warning(tmp_path):
    make_kit(tmp_path)
    merged, _ = with_ui_kits(CompiledStandards(), tmp_path, ["."], cfg())
    diff = ("diff --git a/src/Stats.tsx b/src/Stats.tsx\n--- /dev/null\n+++ b/src/Stats.tsx\n"
            "@@ -0,0 +1,1 @@\n+export const S = () => <button>Go</button>;\n")
    found = [f for f in run_checks(diff, tmp_path, cfg(), merged)
             if f.rule_id == "ui-kit-raw-element"]
    assert len(found) == 1 and found[0].severity == "WARNING"


def test_rule_reaches_plan_and_build_prompts(tmp_path):
    make_kit(tmp_path)
    merged, _ = with_ui_kits(CompiledStandards(), tmp_path, ["."], cfg())
    plan = render("plan.md", feature="Add stats", tokens=[], repo_map="(map)",
                  standards_summary=merged.summary, standards_rules=merged.rules,
                  untested_roots=[], schema="{}")
    assert "node_modules/@acme/kit-ui/agents/llms.txt" in plan
