"""Print GAssetVault.__version__ for build scripts."""

from pathlib import Path
import re

text = (Path(__file__).resolve().parents[1] / "src" / "gasset_vault" / "__init__.py").read_text(encoding="utf-8")
match = re.search(r'__version__\s*=\s*"([^"]+)"', text)
print(match.group(1) if match else "0.0.2")
