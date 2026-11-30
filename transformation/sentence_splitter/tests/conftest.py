"""Keep test scratch data inside the ignored module run directory on Windows."""
from pathlib import Path
import uuid


def pytest_configure(config):
    if not config.option.basetemp:
        root = Path(__file__).resolve().parents[1] / "runs"
        root.mkdir(parents=True, exist_ok=True)
        config.option.basetemp = str(root / ("pytest-" + uuid.uuid4().hex[:12]))
