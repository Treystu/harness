# STATUS — m-20260922-lingparse

- **phase:** in_progress
- **request:** Implement canon row DF-LING-1: fix chat.py _extract_json to loop over successive '{' candidates instead of giving up after the first failed parse, and add a family-precise Ling reasoning hint to _REASONING_HINTS so looks_reasoning('inclusionai/ling-3.0-flash') is True without matching unrelated ids like 'inkling'.
- **success_definition:** tests/test_chat.py extract cases and tests/test_extra.py test_looks_reasoning_heuristic pass; ruff/compileall/unittest/audit bar met/jev-phase --all --local-only false_complete empty; PR opened, not merged
- **scope.in_scope:** harness/chat.py, tests/test_chat.py, tests/test_extra.py, CHANGELOG.md
- **scope.out_of_scope:** (none)
- **limits.max_cost_usd:** 0.5
- **terminal_reserve.cost_usd:** 0.05
- **verifier.kind:** claude-isolated-mission
- **budget.spent:** 0.0
- **budget.terminal_reserve_cost_usd:** 0.05
- **budget.working_remaining:** 0.45
- **budget.terminal_available:** 0.5
- **budget.phase:** attempt
- **receipts:** 1
- **jev_evals:** 0
- **resume.attempts:** 0
- **artifacts:** scout-r1.json
- **terminal:** no
