"""Prepare release inputs before PyInstaller analysis and check the packaged files."""

import re
import tempfile
from pathlib import Path

MARKER = re.compile(r"(?:#|//|/\*|<!--) DEV-(BEGIN|END)(?: \*/| -->)?")
FORBIDDEN = (
    "DEV-BEGIN", "DEV-END", "DemoChoice", "demo_stats", "/api/stats/demo", "swearcounter-demo",
    "wr-generator", "wr-dev", "wr-demo-status", "demo-stats", "changeDemo", "Test data · DEV",
    "SWEARCOUNTER_EVENT_DATE", "run_console", "--console", "--list-devices", "window.translateText =",
    "Распознано: %r", "Промежуточный текст: %r",
)


def strip_dev(source: str) -> str:
    output = []
    inside = False
    for line in source.splitlines(keepends=True):
        marker = MARKER.fullmatch(line.strip())
        if marker:
            if inside == (marker[1] == "BEGIN"):
                raise ValueError(f"Unexpected {line.strip()}")
            inside = not inside
        elif not inside:
            output.append(line)
    if inside:
        raise ValueError("Missing DEV-END")
    return "".join(output)


def check_content(path: Path, content: bytes) -> None:
    for token in FORBIDDEN:
        if token.encode() in content:
            raise ValueError(f"Development code in {path}: {token}")


def prepare_sources(root: Path, work: Path) -> Path:
    stage = Path(tempfile.mkdtemp(prefix="release-", dir=work))
    files = [root / "swearcounter.py", *(root / "app").rglob("*.py")]
    for folder in ("control", "overlay"):
        files.extend(p for p in (root / folder).rglob("*") if p.is_file())
    for src in files:
        dest = stage / src.relative_to(root)
        dest.parent.mkdir(parents=True, exist_ok=True)
        content = src.read_bytes()
        if src.suffix in {".py", ".html", ".js", ".css"}:
            content = strip_dev(content.decode()).encode()
            check_content(src, content)
        if src.suffix == ".py":
            compile(content, str(src), "exec")
        dest.write_bytes(content)
    return stage


def verify_release(folder: Path) -> None:
    # noarchive=True in SwearCounter.spec keeps application bytecode inspectable.
    for name in ("app/server.pyc", "app/main.pyc", "app/stats.pyc", "control/index.html"):
        if not (folder / name).is_file():
            raise ValueError(f"Missing release file: {folder / name}")
    for directory in ("app", "control", "overlay"):
        for path in (folder / directory).rglob("*"):
            if path.suffix in {".py", ".pyc", ".js", ".html", ".css"}:
                check_content(path, path.read_bytes())
