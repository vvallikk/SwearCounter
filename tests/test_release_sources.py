from pathlib import Path

import pytest

from scripts.release_sources import prepare_sources, strip_dev, verify_release

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("text", ["# DEV-END", "// DEV-BEGIN", "/* DEV-BEGIN */\n/* DEV-BEGIN */"])
def test_invalid_markers_abort(text):
    with pytest.raises(ValueError):
        strip_dev(text)


def test_release_inputs(tmp_path):
    stage = prepare_sources(ROOT, tmp_path)
    for name in ("app/server.py", "app/stats.py", "app/events.py", "app/main.py", "control/words.js",
                 "control/index.html", "control/control.js", "control/words.css", "control/i18n.js"):
        assert "DEV-BEGIN" in (ROOT / name).read_text("utf8")
        assert "DEV-BEGIN" not in (stage / name).read_text("utf8")
    assert "/api/stats/words" in (stage / "app/server.py").read_text("utf8")
    assert 'id="wr-settings"' in (stage / "control/index.html").read_text("utf8")
    assert "return date.today()" in (stage / "app/events.py").read_text("utf8")


def test_archive_rejects_old_bytecode(tmp_path):
    import py_compile

    (tmp_path / "app").mkdir()
    (tmp_path / "control").mkdir()
    (tmp_path / "control/index.html").write_text("<html></html>")
    for name in ("server", "main", "stats"):
        py_compile.compile(str(ROOT / f"app/{name}.py"), cfile=str(tmp_path / f"app/{name}.pyc"), doraise=True)
    with pytest.raises(ValueError, match="Development code"):
        verify_release(tmp_path)
