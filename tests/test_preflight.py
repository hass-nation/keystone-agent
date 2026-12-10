"""Tests for scripts/preflight.py with the host probes stubbed in process."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
KEYS = ("HF_TOKEN", "VERTEXAI_PROJECT", "MODEL_PROXY_URL", "MODEL_PROXY_KEY")


def load():
    """Loads the script as a module without running its main guard."""
    spec = importlib.util.spec_from_file_location(
        "preflight", ROOT / "scripts" / "preflight.py"
    )
    module = importlib.util.module_from_spec(spec)
    # dataclasses resolves the class module through sys.modules.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def fake_kit(root: Path) -> Path:
    """Builds the two kit files the preflight looks for; CI has no checkout."""
    (root / "eval").mkdir()
    (root / "eval" / "run.py").write_text("")
    (root / "kit").mkdir()
    (root / "kit" / "spec.py").write_text("")
    return root


def stubbed(kit: Path):
    """Returns a module whose host probes answer as a ready machine would."""
    module = load()
    module.KIT = kit
    module.shutil.which = lambda name: f"/stub/{name}"
    module.run = lambda *args: (True, "" if args[0] == "git" else "stub")
    # The host's free space is not the test's subject, and CI runs on small
    # runners too.
    module.shutil.disk_usage = lambda path: type(
        "Usage", (), {"total": 0, "used": 0, "free": 100 * 1024**3}
    )()
    return module


def main() -> int:
    """Runs the ready path and the partial-proxy path, and prints each check."""
    failures: list[str] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        print(("PASS  " if ok else "FAIL  ") + name + ("" if ok else f": {detail}"))
        if not ok:
            failures.append(name)

    saved = {key: os.environ.get(key) for key in KEYS}
    try:
        for key in KEYS:
            os.environ.pop(key, None)
        for key in KEYS:
            os.environ[key] = "x"

        with tempfile.TemporaryDirectory(prefix="preflight-kit-") as tmp:
            kit = fake_kit(Path(tmp))
            sys.argv = ["preflight"]
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = stubbed(kit).main()
            text = out.getvalue()
            check("ready machine exits 0", code == 0, text)
            check("ready machine says ready", "ready:" in text, text)
            check(
                "ready machine has no next steps",
                "Next steps" not in text,
                text,
            )

            os.environ.pop("MODEL_PROXY_URL", None)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = stubbed(kit).main()
            text = out.getvalue()
            check("partial proxy exits 1", code == 1, text)
            check(
                "partial proxy names the missing key", "MODEL_PROXY_URL" in text, text
            )
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
    if failures:
        print(f"{len(failures)} check(s) failed: {failures}")
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
