from pathlib import Path

path = Path(r"C:\Users\SCM\.codex\worktrees\pr141-civicscope-contract\Harness\tests\test_jev.py")
content = path.read_text(encoding="utf-8")
old_block = """    def test_explicit_disable_is_distinct_from_missing_key(self):
        with mock.patch.dict("os.environ", {"HARNESS_JEV_DISABLE": "1"}):
            disabled = load_settings({"jev_api_key": "configured"})
        local = JevEvaluator(settings=disabled, transport=FakeTransport()).evaluate(
            {"code": "x = 1"})
        missing = JevEvaluator(settings=load_settings({'jev_api_key': None})).evaluate(
            {"code": "x = 1"})
        self.assertEqual(local.fallback_reason, "explicit_disable")
        self.assertEqual(missing.fallback_reason, "missing_key")"""

new_block = """    def test_explicit_disable_is_distinct_from_missing_key(self):
        with mock.patch.dict("os.environ", {"HARNESS_JEV_DISABLE": "1"}):
            disabled = load_settings({"jev_api_key": "configured"})
        local = JevEvaluator(settings=disabled, transport=FakeTransport()).evaluate(
            {"code": "x = 1"})
        with mock.patch("harness.config.resolve_jev_key", return_value=None):
            missing = JevEvaluator(settings=load_settings({"jev_api_key": ""})).evaluate(
                {"code": "x = 1"})
        self.assertEqual(local.fallback_reason, "explicit_disable")
        self.assertEqual(missing.fallback_reason, "missing_key")"""

if old_block in content:
    content = content.replace(old_block, new_block)
    path.write_text(content, encoding="utf-8")
    print("Replaced in test_jev.py")
else:
    print("Old block not found!")
