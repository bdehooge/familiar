import os, sys
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "tools")]      # test this checkout, not an installed copy


@pytest.fixture(autouse=True)
def temporary_home(tmp_path, monkeypatch):
    from familiar import install, sources
    for key in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(key, str(tmp_path))
    for key in ("CODEX_HOME", "CLAUDE_CONFIG_DIR", "OPENCLAW_STATE_DIR"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(install, "HOME", str(tmp_path))
    monkeypatch.setattr(install, "CONFIG", str(tmp_path / ".familiar" / "config.json"))
    monkeypatch.setattr(sources, "HOME", str(tmp_path))
    monkeypatch.setattr(sources, "CLAUDE_DIR", str(tmp_path / ".claude"))
    if os.name == "nt":
        from familiar import app
        monkeypatch.setattr(app, "CFG_DIR", str(tmp_path))
        monkeypatch.setattr(app, "LOGF", str(tmp_path / "familiar.log"))
        monkeypatch.setattr(app, "USAGE", str(tmp_path / "usage.json"))
