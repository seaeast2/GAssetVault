"""Read the canonical version without importing the application."""

import re
import sys
from pathlib import Path

source = Path(__file__).resolve().parents[1] / "src/gasset_vault/__init__.py"
match = re.search(r'^__version__\s*=\s*"(\d+\.\d+\.\d+)"$', source.read_text("utf-8"), re.M)
if not match:
    sys.exit("Expected a numeric major.minor.patch version")
version = match[1]
if sys.argv[1:] and sys.argv[1] != f"v{version}":
    sys.exit(f"Expected tag v{version}")
print(version)
