"""Restore _sha256_text's return, and let test helpers install the launcher."""
import pathlib

repo = pathlib.Path("C:/Users/SCM/Documents/GitHub/Harness-laptop-vision-20261122")
ctl = repo / "harness" / "laptop_driver_ctl.py"
s = ctl.read_text(encoding="utf-8")

NEEDLE = "    normalized = text.replace(crlf, chr(10)).replace(chr(13), chr(10))\n"
assert s.count(NEEDLE) == 1
if 'return hashlib.sha256(normalized.encode("utf-8")).hexdigest()' not in s:
    s = s.replace(
        NEEDLE,
        NEEDLE + '    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()\n',
        1)
ctl.write_text(s, encoding="utf-8")

tests = repo / "tests" / "test_laptop_driver_ctl.py"
t = tests.read_text(encoding="utf-8")
OLD = '''    def _install_shim(self, namespace):
        (self.watch / "run-watch.py").write_text(
            namespace["_pinned_shim_templates"](self.REPO)[0], encoding="utf-8")
'''
NEW = '''    def _install_shim(self, namespace):
        shim, launcher, _detail = namespace["_pinned_shim_templates"](self.REPO)
        (self.watch / "run-watch.py").write_text(shim, encoding="utf-8")
        (self.watch / "watch-hidden.vbs").write_text(launcher, encoding="utf-8")
'''
assert t.count(OLD) == 1
t = t.replace(OLD, NEW)
tests.write_text(t, encoding="utf-8")

from harness import laptop_driver_ctl as c  # noqa: E402  (path set below)
print("return present:", "return hashlib.sha256" in c._RUN_WATCH_PY)
