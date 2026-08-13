#!/usr/bin/env python
"""Convenience launcher: `python run.py` is equivalent to
`streamlit run app/main.py`, with a couple of friendly pre-flight checks.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
MAIN = ROOT / "app" / "main.py"


def preflight() -> None:
    if sys.version_info < (3, 10):
        sys.exit(f"Python 3.10+ is required (you have {sys.version.split()[0]}).")

    try:
        import streamlit  # noqa: F401
    except ImportError:
        sys.exit(
            "Streamlit is not installed.\n"
            "Activate your virtualenv and run: pip install -r requirements.txt"
        )

    if not (ROOT / ".env").exists():
        print("!  No .env file found. Copy .env.example to .env and add your keys.")
        print("   The app will start, but nothing will generate without an API key.\n")


def main() -> None:
    preflight()
    port = "8501"
    args = sys.argv[1:]
    if "--port" in args:
        port = args[args.index("--port") + 1]

    cmd = [
        sys.executable, "-m", "streamlit", "run", str(MAIN),
        "--server.port", port,
        "--server.headless", "false",
    ]
    print(f"Starting AI Job Agent on http://localhost:{port}\n")
    try:
        subprocess.run(cmd, check=True)
    except KeyboardInterrupt:
        print("\nStopped.")
    except subprocess.CalledProcessError as exc:
        sys.exit(f"Streamlit exited with code {exc.returncode}")


if __name__ == "__main__":
    main()
