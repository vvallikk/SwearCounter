# Сборка exe: python scripts/build.py (он вызывает PyInstaller с этим файлом).
# -*- mode: python ; coding: utf-8 -*-

import re
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_dynamic_libs, collect_submodules
from PyInstaller.utils.win32.versioninfo import (
    FixedFileInfo,
    StringFileInfo,
    StringStruct,
    StringTable,
    VarFileInfo,
    VarStruct,
    VSVersionInfo,
)

VERSION = re.search(r'__version__ = "(.+?)"', Path("app/__init__.py").read_text(encoding="utf-8"))[1]
_numbers = tuple(int(n) for n in re.findall(r"\d+", VERSION)[:3])
_numbers += (0,) * (4 - len(_numbers))

# Ресурс версии: из FileDescription Windows берёт заголовок уведомлений в трее
# (без него там было бы «SwearCounter.exe»).
version_info = VSVersionInfo(
    ffi=FixedFileInfo(filevers=_numbers, prodvers=_numbers),
    kids=[
        StringFileInfo([
            StringTable("041904B0", [
                # Пустые CompanyName/LegalCopyright — один из признаков, по которым
                # эвристики антивирусов принимают exe за подозрительный.
                StringStruct("CompanyName", "vvallikk"),
                StringStruct("FileDescription", "Счётчик матов"),
                StringStruct("ProductName", "Счётчик матов"),
                StringStruct("FileVersion", VERSION),
                StringStruct("ProductVersion", VERSION),
                StringStruct("InternalName", "SwearCounter"),
                StringStruct("OriginalFilename", "SwearCounter.exe"),
                StringStruct("LegalCopyright", "Copyright (C) vvallikk. GNU GPL v3"),
                StringStruct("Comments", "https://github.com/vvallikk/SwearCounter"),
            ])
        ]),
        VarFileInfo([VarStruct("Translation", [0x0419, 1200])]),
    ],
)

sys.path.insert(0, SPECPATH)
from scripts.release_sources import prepare_sources, verify_release

stage = prepare_sources(Path(SPECPATH), Path(workpath))
sys.path.insert(0, str(stage))
a = Analysis(
    [str(stage / "swearcounter.py")],
    pathex=[],
    # libvosk.dll, onnxruntime.dll и библиотеки sherpa-onnx лежат внутри пакетов;
    # PyInstaller сам их не находит.
    binaries=collect_dynamic_libs("vosk") + collect_dynamic_libs("sherpa_onnx"),
    # Ресурсы только для чтения; изменяемые файлы (wordlists, models, sounds, настройки)
    # лежат рядом с exe — см. app/paths.py.
    datas=[(str(stage / "overlay"), "overlay"), (str(stage / "control"), "control"), ("assets", "assets"), ("wordlists", "wordlists"),
           ("docs/releases", "docs/releases")],
    # uvicorn выбирает реализации протоколов по строкам, их импорты не видны статически.
    hiddenimports=collect_submodules("uvicorn") + ["webview.platforms.winforms", "webview.platforms.edgechromium", "pystray._win32"],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "pytest"],
    # Модули лежат отдельными .pyc, а не одним архивом PYZ: крупный запакованный блок
    # байткода сильно повышает срабатывания эвристик антивирусов (проверено на VirusTotal).
    noarchive=True,
)


def _needed(entry):
    """Пустые файлы и чужеродные для Windows ресурсы: на них срабатывают эвристики антивирусов
    (Zillya: Trojan.Blank.Script на пустых файлах), а программе они не нужны."""
    name, src = entry[0], entry[1]
    if name.lower().endswith((".jar", ".dylib", ".xml")):
        return False
    path = Path(src)
    return not (path.is_file() and path.stat().st_size == 0)


a.datas = [d for d in a.datas if _needed(d)]
a.binaries = [b for b in a.binaries if _needed(b)]

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="SwearCounter",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    # Без консоли: интерфейс — окно и значок в трее (app/desktop.py), лог — в swearcounter.log.
    console=False,
    icon="assets/icon.ico",
    version=version_info,
)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="SwearCounter")
verify_release(Path(DISTPATH) / "SwearCounter" / "_internal")
