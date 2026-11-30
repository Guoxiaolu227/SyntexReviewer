import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


def pytest_configure(config):
    # Keep temp dirs inside the workspace (gitignored); the user temp dir may be inaccessible in sandboxes.
    if not config.option.basetemp:
        config.option.basetemp = ROOT / ".pytest_tmp"
