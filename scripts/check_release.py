"""Non-destructive smoke checks executed via stdin inside the running release image."""

import json
import os
import tomllib
from importlib.util import find_spec
from pathlib import Path
from urllib.request import urlopen

from docwatcher import __version__


def main() -> None:
    version = tomllib.loads(Path("pyproject.toml").read_text())["project"]["version"]
    if os.getuid() == 0 or os.environ.get("APP_ENV") != "production":
        raise SystemExit("Expected an unprivileged production container")
    if (
        Path("tests").exists()
        or find_spec("pytest")
        or b"--reload" in Path("/proc/1/cmdline").read_bytes()
    ):
        raise SystemExit("Unexpected development container")
    with urlopen("http://127.0.0.1:8000/health/ready", timeout=5) as ready:
        if ready.status != 200:
            raise SystemExit("Readiness check failed")
    with urlopen("http://127.0.0.1:8000/openapi.json", timeout=10) as response:
        api = json.load(response)
    if api["info"]["version"] != version or version != __version__:
        raise SystemExit("Inconsistent application versions")
    for route in ("run", "results"):
        if f"/api/v1/evaluation/{route}" not in api["paths"]:
            raise SystemExit("Evaluation routes missing")
    print(f"DocWatcher {version} ready")


if __name__ == "__main__":
    main()
