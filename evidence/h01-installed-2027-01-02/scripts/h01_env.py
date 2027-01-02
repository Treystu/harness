import os, pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
EXE = r"C:/Users/SCM/Harness-install/checkout-3f24019a/.venv/Scripts/harness.exe"
VENV_PY = r"C:/Users/SCM/Harness-install/checkout-3f24019a/.venv/Scripts/python.exe"
KEYFILE = pathlib.Path(os.path.expanduser("~/.config/scmorc/openrouter_fusion.env"))
EMPTY_HOME = pathlib.Path(r"C:/Users/SCM/AppData/Local/Temp/harness-h01-empty-home")


def launcher():
    """Command prefix for the installed copy.

    Default is the installed console entry point (harness.exe).
    H01_LAUNCHER=venv-python uses the installed copy's own interpreter.
    """
    if os.environ.get("H01_LAUNCHER", "exe") == "venv-python":
        return [VENV_PY, "-m", "harness"]
    return [EXE]


def read_openrouter_key():
    for line in KEYFILE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            if k.strip() == "OPENROUTER_API_KEY":
                return v.strip().strip('"').strip("'")
    raise SystemExit("openrouter key not found")


def isolated_env(config_dir):
    EMPTY_HOME.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    for k in ("HARNESS_JEV_KEY", "TYPESAFE_API_KEY", "JEV_API_KEY",
              "NVIDIA_API_KEY", "HARNESS_NVIDIA_KEY", "ZAI_API_KEY",
              "GROQ_API_KEY", "CEREBRAS_API_KEY", "FIREWORKS_API_KEY"):
        env.pop(k, None)
    env.update({
        "HARNESS_CONFIG_DIR": str(config_dir),
        "HOME": str(EMPTY_HOME),
        "USERPROFILE": str(EMPTY_HOME),
        "HOMEDRIVE": EMPTY_HOME.drive,
        "HOMEPATH": str(EMPTY_HOME)[2:],
        "PYTHONUTF8": "1",
        "NO_COLOR": "1",
        "OPENROUTER_API_KEY": read_openrouter_key(),
    })
    return env
