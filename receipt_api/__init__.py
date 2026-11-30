"""The local owner-assisted receipt service."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
VERSION = "0.14.0"
