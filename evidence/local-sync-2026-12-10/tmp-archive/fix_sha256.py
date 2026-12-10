"""Rewrite _sha256_text in the shim template without backslash escapes."""
import pathlib

p = pathlib.Path("C:/Users/SCM/Documents/GitHub/Harness-laptop-vision-20261122/harness/laptop_driver_ctl.py")
s = p.read_text(encoding="utf-8")

OLD = 'def _sha256_text(text: str) -> str:\n    normalized = text.replace("\r\n", "\n").replace("\r", "\n")\n'
NEW = (
    'def _sha256_text(text: str) -> str:\n'
    '    # Escapes are built with chr(): this code is a template *string* in the\n'
    '    # module that carries it, so a literal backslash-r here is a carriage\n'
    '    # return by the time the shim compiles.\n'
    '    crlf = chr(13) + chr(10)\n'
    '    normalized = text.replace(crlf, chr(10)).replace(chr(13), chr(10))\n'
)
if OLD not in s:
    # The escape may already have been mangled by an earlier write: rebuild from
    # the function boundary instead.
    start = s.index('def _sha256_text(text: str) -> str:')
    end = s.index('    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()\n', start)
    end += len('    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()\n')
    s = s[:start] + NEW + s[end:]
else:
    s = s.replace(OLD, NEW)
p.write_text(s, encoding="utf-8")

import importlib.util
spec = importlib.util.spec_from_file_location("ctl_probe", p)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
namespace = {"__name__": "probe"}
exec(compile(module._RUN_WATCH_PY, "run-watch.py", "exec"), namespace)
print("helpers:", [n for n in ("_ensure_shim", "_task_entry", "_sha256_text", "SHIM_PATH") if n in namespace])
print("sha equal for CRLF/LF:", namespace["_sha256_text"]("a\r\nb") == namespace["_sha256_text"]("a\nb"))
print("task:", namespace["_task_entry"]())
templates = namespace["_pinned_shim_templates"]("C:/Users/SCM/Documents/GitHub/Harness-laptop-vision-20261122")
print("templates ok:", bool(templates[0]), "| detail:", templates[2][:60])
