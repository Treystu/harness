import os
from harness import web
print("enabled", web._browser_enabled())
print("available", web._browser_available())
print("LOCALAPPDATA" in os.environ, "HOME" in os.environ, "USERPROFILE" in os.environ)
print("PYTHONPATH", os.environ.get("PYTHONPATH"))
