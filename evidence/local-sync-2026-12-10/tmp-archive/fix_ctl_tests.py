"""Seed the fake driver roots with the ctl module the R10 check reads."""
import pathlib

p = pathlib.Path("C:/Users/SCM/Documents/GitHub/Harness-laptop-vision-20261122/tests/test_laptop_driver_ctl.py")
s = p.read_text(encoding="utf-8")

HELPER = '''    def _seed_shim_templates(self):
        """A driver root that the watch may run carries the ctl module.

        R10 verifies the scheduler's shim against the templates in
        ``harness/laptop_driver_ctl.py`` at the pinned checkout, so a fake root
        that stands in for a checkout has to carry that file or the tick is
        right to refuse it.
        """
        target = Path(self.tmp) / "harness"
        target.mkdir(parents=True, exist_ok=True)
        (target / "__init__.py").write_text("", encoding="utf-8")
        shutil.copyfile(laptop_driver_ctl.__file__, target / "laptop_driver_ctl.py")

'''
anchor = "    def test_a_checkout_without_the_producer_reports_unavailable_and_keeps_working(self):"
assert s.count(anchor) == 1
s = s.replace(anchor, HELPER + anchor, 1)

OLD = "        res = laptop_driver_ctl.install_laptop_watch(driver_root=self.tmp)\n"
NEW = OLD + "        self._seed_shim_templates()\n"
count = s.count(OLD)
assert count == 5, f"expected 5 install sites, found {count}"
s = s.replace(OLD, NEW)

p.write_text(s, encoding="utf-8")
print("seeded", count, "fake roots")
