import os, sys
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "tools")]      # test this checkout, not an installed copy


@pytest.fixture(autouse=True)
def no_real_usage_file(tmp_path, monkeypatch):
    if os.name == "nt":
        from familiar import app
        monkeypatch.setattr(app, "USAGE", str(tmp_path / "usage.json"))
