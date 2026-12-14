import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
# never touch the real data folder from tests
os.environ.setdefault("PRISM_DATA", tempfile.mkdtemp(prefix="prism-test-"))
