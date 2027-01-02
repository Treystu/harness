"""Baseline gate: the controller's shape is a contract, and it holds today.

`harness/laptop_driver_ctl.py` is a thin controller plus two embedded artifacts:
``_RUN_WATCH_PY`` (the watch script it writes to
``<watch_dir>\\runner\\watch.py``) and ``_DRIVER_CTL_PS1`` (the scheduled-task
shim). Everything that looks like driver internals -- ``LOCK_BOUND_SECONDS``,
``TICK_ENVELOPE_SECONDS``, ``_acquire_lock``, ``lock_expired`` -- belongs to the
*emitted script*, not to the controller module, which is why ``dir(harness.
laptop_driver_ctl)`` does not carry them and must not.

The failure this guards against is the one the shape invites: if either triple
quote closes early (or late), code silently slides into a string literal. The
module still imports, the emitted script quietly loses functions, and nothing
complains until a driver cannot take its lock. These tests pin both halves --
the controller's own surface, and the emitted script's namespace -- and prove
the check has teeth by feeding it a swallowed copy.
"""

from __future__ import annotations

import ast
import unittest

from harness import laptop_driver_ctl as ctl

#: The controller's own module-level surface. Readers of this module (the CLI,
#: the tests, ``install_laptop_watch``) call exactly these.
CONTROLLER_SURFACE = (
    "dispatch_issue", "watch_dir", "control_path", "status_path", "log_path",
    "run_cli", "driver_watch_status", "driver_watch_control",
    "install_laptop_watch", "_read_json", "_atomic_write_json", "_utc_now",
)

#: The names the emitted runner script must bind. A driver that cannot read its
#: own envelope or take its own lock cannot report a tick at all.
EMITTED_SURFACE = (
    "LOCK_BOUND_SECONDS", "TICK_ENVELOPE_SECONDS", "_acquire_lock",
    "lock_expired", "_expire_lock", "run_tick", "main",
)


def module_level_names(source):
    """Every name bound at module level of ``source``, or a SyntaxError as data.

    Returns ``(names, error)``: a swallowed string literal is not a parse error,
    so the *names* are what catch it, while a genuinely broken file reports why.
    """
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        return set(), exc
    names = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            names.update(t.id for t in node.targets if isinstance(t, ast.Name))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
    return names, None


def missing_from(source, expected):
    names, error = module_level_names(source)
    if error is not None:
        return {name: f"SyntaxError: {error.msg}" for name in expected}
    return {name: "not bound at module level" for name in expected
            if name not in names}


class ControllerSurfaceTests(unittest.TestCase):
    def test_the_controller_binds_its_own_surface(self):
        self.assertEqual(missing_from(open(ctl.__file__, encoding="utf-8").read(),
                                      CONTROLLER_SURFACE), {})

    def test_the_lock_helpers_are_not_controller_attributes(self):
        """They belong to the emitted script; binding them here would be a
        second copy of the lock logic, which is the defect this module avoids."""
        for name in EMITTED_SURFACE:
            self.assertFalse(hasattr(ctl, name), name)


class EmittedScriptTests(unittest.TestCase):
    def test_the_emitted_runner_binds_every_name_the_driver_needs(self):
        self.assertEqual(missing_from(ctl._RUN_WATCH_PY, EMITTED_SURFACE), {})

    def test_the_emitted_runner_is_valid_python(self):
        names, error = module_level_names(ctl._RUN_WATCH_PY)
        self.assertIsNone(error)
        self.assertIn("run_tick", names)

    def test_the_emitted_runner_has_exactly_one_entry_point(self):
        self.assertEqual(ctl._RUN_WATCH_PY.count('if __name__ == "__main__":'), 1)

    def test_the_emitted_size_is_pinned(self):
        """A silent slide of code into or out of the literal changes this."""
        self.assertEqual(len(ctl._RUN_WATCH_PY), 32896)

    def test_the_powershell_shim_carries_its_parameter_block(self):
        self.assertTrue(ctl._DRIVER_CTL_PS1.startswith("param("))
        self.assertIn("__PYTHON__", ctl._DRIVER_CTL_PS1)


class TheGuardHasTeethTests(unittest.TestCase):
    def test_a_swallowed_literal_is_reported_rather_than_passing(self):
        """Close the literal early: the module still imports, the names vanish."""
        swallowed = ctl._RUN_WATCH_PY[:1200] + "\n"
        missing = missing_from(swallowed, EMITTED_SURFACE)
        self.assertIn("run_tick", missing)
        self.assertIn("lock_expired", missing)

    def test_a_syntax_error_is_reported_with_its_reason(self):
        broken = "def f(:\n"
        missing = missing_from(broken, EMITTED_SURFACE)
        self.assertTrue(all("SyntaxError" in why for why in missing.values()))


if __name__ == "__main__":
    unittest.main()
