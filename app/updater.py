"""Обновление программы по релизам GitHub.

Проверка: список релизов репозитория через API GitHub, без токена.
Предлагается самый новый релиз, а тип обновления задаёт пометка в его описании
(docs/releases/vX.Y.Z.md), невидимый HTML-комментарий:

    без пометки                       — обычное: можно пропустить;
    <!-- update: full-force -->        — обязательное для всех версий ниже этой;
    <!-- update: force 0.2.0 0.2.1 --> — обязательное только для перечисленных версий.

Пометки смотрятся у всех релизов новее текущей версии, а не только у последнего:
обычный релиз, вышедший после обязательного, не отменяет обязательность.
Обязательное обновление в собранной программе блокирует её (Updater.locked),
пока пользователь не обновится.

В конце описания релиз сам дописывает раздел с SHA-256 архива, отчётом VirusTotal
и подписью (scripts/release_checks.py). Он начинается с пометки CHECKS_MARKER,
и в окне программы заметки показываются без него.

Установка (только собранный exe): zip релиза качается и распаковывается в
update/ рядом с exe, затем apply.cmd ждёт выхода программы, заменяет только
программные файлы (SwearCounter.exe и _internal) и запускает новую версию.
Данные пользователя рядом с exe (settings.json, counter.json, counters.json, stats.json, wordlists,
models, sounds, presets, webview) не трогаются.
"""

import asyncio
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import zipfile
from collections.abc import Awaitable, Callable
from pathlib import Path

from . import __version__
from .autostart import AUTOSTART_ARG
from .paths import DATA_DIR, RESOURCE_DIR
from .settings import Settings
from .stt.downloader import DownloadCancelled, fetch_to_file

log = logging.getLogger(__name__)

REPO = "vvallikk/SwearCounter"
RELEASES_URL = f"https://api.github.com/repos/{REPO}/releases?per_page=100"
ASSET_NAME = re.compile(r"SwearCounter-v[\w.\-]+-windows\.zip")
APP_FOLDER = "SwearCounter"  # папка внутри zip релиза (scripts/build.py)
EXE_NAME = "SwearCounter.exe"
RELEASES_DIR = RESOURCE_DIR / "docs" / "releases"  # заметки всех версий внутри сборки
CHECK_INTERVAL = 6 * 60 * 60  # автопроверка не чаще, чем раз в 6 часов
PROGRESS_INTERVAL = 0.5
RESTART_DELAY = 0.5  # дать интерфейсу получить состояние перед остановкой сервера
FROZEN = bool(getattr(sys, "frozen", False))
CREATE_NO_WINDOW = 0x08000000
CREATE_NEW_PROCESS_GROUP = 0x00000200


def parse_version(text: str) -> tuple[int, ...] | None:
    """'v1.2.3' или '1.2.3' -> (1, 2, 3); нестандартные теги (rc, beta) -> None."""
    match = re.fullmatch(r"v?(\d+(?:\.\d+)*)", text.strip())
    return tuple(int(part) for part in match.group(1).split(".")) if match else None


def is_newer(latest: str, current: str) -> bool:
    new, old = parse_version(latest), parse_version(current)
    if new is None or old is None:
        return False
    width = max(len(new), len(old))  # 1.2 == 1.2.0
    return new + (0,) * (width - len(new)) > old + (0,) * (width - len(old))


def same_version(a: str, b: str) -> bool:
    return parse_version(a) is not None and not is_newer(a, b) and not is_newer(b, a)


CHECKS_MARKER = "<!-- checks -->"
MARKER = re.compile(r"<!--\s*update\s*:(.*?)-->", re.IGNORECASE | re.DOTALL)
MINOR = {"type": "minor", "versions": []}


def update_policy(notes: str) -> dict:
    """Тип обновления из пометки в описании релиза; ValueError, если пометка неверная."""
    markers = MARKER.findall(notes or "")
    if not markers:
        return MINOR
    if len(markers) > 1:
        raise ValueError("в описании больше одной пометки update")
    words = markers[0].replace(",", " ").split()
    kind, versions = (words[0].lower() if words else ""), words[1:]
    if kind == "minor" and not versions:
        return MINOR
    if kind == "full-force" and not versions:
        return {"type": "full-force", "versions": []}
    if kind == "force" and versions:
        bad = [v for v in versions if parse_version(v) is None]
        if bad:
            raise ValueError(f"неверные версии в пометке force: {', '.join(bad)}")
        return {"type": "force", "versions": [v.lstrip("v") for v in versions]}
    raise ValueError(
        "пометка должна быть <!-- update: full-force --> или <!-- update: force 0.2.0 0.2.1 -->"
    )


def release_notes(body: str) -> str:
    """Заметки для окна программы: описание релиза без раздела "Проверка файла"."""
    return (body or "").split(CHECKS_MARKER, 1)[0].rstrip()


def forces(release: dict, current: str) -> bool:
    """Обязателен ли этот релиз для версии current (сам релиз должен быть новее)."""
    try:
        policy = update_policy(release.get("body") or "")
    except ValueError as e:
        log.warning("Релиз %s: %s; считаем обновление обычным", release.get("tag_name"), e)
        return False
    if policy["type"] == "full-force":
        return True
    return any(same_version(v, current) for v in policy["versions"])


def split_notes(text: str) -> dict:
    """Заметки релиза по языкам: разделы "Что нового" (ru) и "What's new" (en).

    Пометки update и раздел проверки файла отбрасываются; если разделов нет,
    весь текст годится для обоих языков, а если нет одного из них — берётся другой.
    """
    text = MARKER.sub("", release_notes(text))
    sections: dict[str, list[str]] = {}
    current: list[str] | None = None
    for line in text.splitlines():
        heading = re.match(r"#{1,3}\s+(.*)", line)
        if heading:
            title = heading.group(1).lower()
            lang = "ru" if "что нового" in title else "en" if re.search(r"what.?s new", title) else None
            current = sections.setdefault(lang, []) if lang else None
        elif current is not None:
            current.append(line)
    notes = {lang: "\n".join(lines).strip() for lang, lines in sections.items()}
    fallback = notes.get("ru") or notes.get("en") or text.strip()
    return {"ru": notes.get("ru") or fallback, "en": notes.get("en") or fallback}


def load_history(directory: Path = RELEASES_DIR) -> list[dict]:
    """Заметки всех версий из docs/releases (они лежат в сборке), новые сверху."""
    found = []
    for path in Path(directory).glob("v*.md"):
        version = path.stem.lstrip("v")
        if parse_version(version) is None:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as e:
            log.warning("Не удалось прочитать заметки %s: %s", path.name, e)
            continue
        found.append({"version": version, **split_notes(text)})
    return sorted(found, key=lambda item: parse_version(item["version"]), reverse=True)


def pick_asset(release: dict) -> dict | None:
    for asset in release.get("assets") or []:
        if ASSET_NAME.fullmatch(asset.get("name", "")):
            return asset
    return None


def sha256_of(asset: dict) -> str | None:
    """Хеш из поля digest вида "sha256:<64 hex>"; None, если GitHub его не дал."""
    digest = asset.get("digest")
    if isinstance(digest, str) and re.fullmatch(r"sha256:[0-9a-f]{64}", digest.lower()):
        return digest[len("sha256:"):].lower()
    return None


def file_sha256(path: Path) -> str:
    sha = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1024 * 1024):
            sha.update(chunk)
    return sha.hexdigest()


def release_info(release: dict, current: str = __version__) -> dict | None:
    """Сведения об обновлении из одного релиза GitHub; None, если обновлять не на что."""
    tag = release.get("tag_name") or ""
    asset = pick_asset(release)
    if release.get("draft") or release.get("prerelease") or asset is None:
        return None
    if not is_newer(tag, current):
        return None
    return {
        "latest": tag.lstrip("v"),
        "url": asset["browser_download_url"],
        # GitHub считает SHA-256 каждого файла релиза: им проверяем, что архив скачался целым.
        "sha256": sha256_of(asset),
        "size": asset.get("size", 0),
        "notes": release_notes(release.get("body") or ""),
        "html_url": release.get("html_url") or f"https://github.com/{REPO}/releases",
        "force": forces(release, current),
        "for_version": current,
    }


def pick_update(releases: list, current: str = __version__) -> dict | None:
    """Самый новый подходящий релиз; обязательный, если обязателен любой релиз новее current."""
    newer = [r for r in releases if isinstance(r, dict) and release_info(r, current) is not None]
    if not newer:
        return None
    newest = max(newer, key=lambda r: parse_version(r["tag_name"]) + (0,) * 8)
    info = release_info(newest, current)
    info["force"] = any(forces(r, current) for r in newer)
    return info


def fetch_releases(url: str = RELEASES_URL) -> list:
    request = urllib.request.Request(
        url, headers={"User-Agent": "SwearCounter", "Accept": "application/vnd.github+json"}
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            releases = json.loads(response.read().decode("utf-8"))
            return releases if isinstance(releases, list) else []
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return []  # релизов ещё нет
        if e.code in (403, 429):
            raise RuntimeError("GitHub временно ограничил запросы, попробуйте позже") from None
        raise RuntimeError(f"GitHub ответил ошибкой {e.code}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        reason = getattr(e, "reason", e)
        raise RuntimeError(f"нет связи с GitHub ({reason})") from None


def apply_script(pid: int, source: Path, target: Path, update_dir: Path, hidden: bool = False) -> str:
    """apply.cmd: дождаться выхода программы, заменить программные файлы, запустить."""
    return "\r\n".join(
        [
            "@echo off",
            "chcp 65001 >nul",
            ":wait",
            f'tasklist /FI "PID eq {pid}" /NH 2>nul | find "{pid}" >nul && '
            "(timeout /t 1 /nobreak >nul & goto wait)",
            # Только программа: данные пользователя рядом с exe не трогаем.
            f'robocopy "{source / "_internal"}" "{target / "_internal"}" /MIR /R:10 /W:1 /NFL /NDL /NJH /NJS /NP >nul',
            "if errorlevel 8 exit /b 1",
            f'copy /Y "{source / EXE_NAME}" "{target / EXE_NAME}" >nul || exit /b 1',
            'set "PYINSTALLER_RESET_ENVIRONMENT=1"',
            f'start "" "{target / EXE_NAME}"' + (f" {AUTOSTART_ARG}" if hidden else ""),
            # Удаляем папку обновления вместе с самим скриптом.
            f'(goto) 2>nul & rmdir /S /Q "{update_dir}"',
            "",
        ]
    )


class Updater:
    def __init__(
        self,
        settings: Settings,
        install_dir: Path = DATA_DIR,
        frozen: bool = FROZEN,
        current: str = __version__,
        releases_dir: Path = RELEASES_DIR,
    ):
        self.settings = settings
        self.releases_dir = Path(releases_dir)
        self.install_dir = Path(install_dir)
        self.update_dir = self.install_dir / "update"
        self._package_dir = self.update_dir / "new" / APP_FOLDER
        self._ready_file = self.update_dir / "ready.json"
        self.frozen = frozen
        self.current = current
        self.status = "idle"  # idle, checking, none, available, downloading, extracting, ready, error
        self.info: dict | None = None
        self.error: str | None = None
        self.retry_download = False
        self.done_bytes = 0
        self.total_bytes = 0
        self.cancelled = threading.Event()
        self.applied = False  # apply.cmd запущен: после выхода не запускать ничего из этой папки
        self.loop: asyncio.AbstractEventLoop | None = None
        self._task: asyncio.Task | None = None
        self._checking = False
        # Подключаются снаружи: рассылка состояния, уведомление трея, выход из программы.
        self.on_change: Callable[[dict], Awaitable[None]] | None = None
        self.on_found: Callable[[str], None] | None = None
        self.quit: Callable[[], None] | None = None
        self._background_download = False
        self._restart_pending = False
        self._restart_available = False
        self._restart_hidden = False
        if self.frozen:
            self._restore_ready()
        # Установка с нуля: показывать "Что нового" нечего. Старая установка без записи
        # о показанной версии (обновились с версии без этого окна) своё окно получит.
        if settings.get("whatsnew_seen") is None and settings.get("update_checked_at") is None:
            settings.set("whatsnew_seen", current)

    @property
    def auto(self) -> bool:
        return bool(self.settings.get("update_auto", True))

    def set_auto(self, enabled: bool) -> None:
        self.settings.set("update_auto", enabled)

    @property
    def auto_install(self) -> bool:
        """Настройка по умолчанию для новых релизов."""
        return bool(self.settings.get("update_install", True))

    @property
    def auto_install_current(self) -> bool:
        return self._release_preference("update_install", self.auto_install)

    @property
    def restart_immediately(self) -> bool:
        return bool(self.settings.get("update_restart", True))

    @property
    def restart_immediately_current(self) -> bool:
        return self._release_preference("update_restart", self.restart_immediately)

    def _release_preference(self, key: str, default: bool) -> bool:
        choice = self.settings.get(f"{key}_choice")
        if self.info and isinstance(choice, dict) and choice.get("version") == self.info["latest"]:
            return bool(choice.get("enabled", default))
        return default

    def _set_preference(self, key: str, enabled: bool, version: str | None) -> None:
        if version is None:
            self.settings.set(key, enabled)
        else:
            if not self.info or self.info["latest"] != version:
                raise ValueError("Нет доступного обновления")
            self.settings.set(f"{key}_choice", {"version": version, "enabled": enabled})

    async def set_auto_install(self, enabled: bool, version: str | None = None) -> None:
        self._set_preference("update_install", enabled, version)
        if not self.auto_install_current and self._background_download:
            self.cancelled.set()
        else:
            self._maybe_download(retry=enabled)
        await self._changed()

    async def set_restart_immediately(self, enabled: bool, version: str | None = None) -> None:
        self._set_preference("update_restart", enabled, version)
        await self._changed()

    @property
    def announce(self) -> str | None:
        """Что показать в окне "Что нового": доступное обновление или итоги установленного."""
        seen = self.settings.get("update_announced")
        auto_install_enabled = self.frozen and self.auto_install_current
        if self.info is not None and self.info.get("latest") != seen and not auto_install_enabled:
            return "available"
        if self.settings.get("whatsnew_seen") != self.current:
            return "installed"
        return None

    def dismiss(self, version: str | None = None) -> None:
        """Отмечает просмотренными заметки версии, показанной в закрытом окне."""
        if version is None or version == self.current:
            self.settings.set("whatsnew_seen", self.current)
        if self.info is not None and (version is None or version == self.info["latest"]):
            self.settings.set("update_announced", self.info.get("latest"))

    def whatsnew(self) -> dict:
        history = load_history(self.releases_dir)
        installed = next((item for item in history if same_version(item["version"], self.current)), None)
        new = None
        if self.info is not None:
            new = {"version": self.info["latest"], **split_notes(self.info.get("notes") or "")}
            history = [new] + [item for item in history if not same_version(item["version"], new["version"])]
        return {"current": self.current, "new": new, "installed": installed, "history": history}

    @property
    def forced(self) -> bool:
        return bool(self.info and self.info.get("force"))

    @property
    def locked(self) -> bool:
        """Программа заблокирована до установки обязательного обновления (только exe)."""
        return self.frozen and self.forced

    @property
    def busy(self) -> bool:
        return self.status in ("checking", "downloading", "extracting")

    def state(self) -> dict:
        progress = self.done_bytes / self.total_bytes if self.total_bytes else 0.0
        return {
            "current": self.current,
            "auto": self.auto,
            "auto_install": self.auto_install,
            "auto_install_current": self.auto_install_current,
            "restart_immediately": self.restart_immediately,
            "restart_immediately_current": self.restart_immediately_current,
            "announce": self.announce,
            "can_install": self.frozen,
            "status": "applying" if self.applied else self.status,
            "progress": min(progress, 1.0),
            "error": self.error,
            "retry_download": self.retry_download,
            "force": False,
            **(self.info or {}),
            "locked": self.locked,
        }

    async def _changed(self) -> None:
        if self.on_change is not None:
            await self.on_change(self.state())

    async def _set(self, status: str, error: str | None = None, *, retry_download: bool = False) -> None:
        self.status, self.error = status, error
        self.retry_download = retry_download
        await self._changed()

    async def check(self, quiet: bool = False) -> str:
        """Проверяет релизы; возвращает новый статус.

        quiet — тихая проверка при выключенной автопроверке: без «проверяем» и ошибок,
        показывается только обязательное обновление.
        """
        if self._checking or self.busy or self.status == "ready":
            return self.status
        self._checking = True
        try:
            if not quiet:
                await self._set("checking")
            try:
                releases = await asyncio.to_thread(fetch_releases)
            except Exception as e:
                log.warning("Проверка обновлений: %s", e)
                if not quiet:
                    await self._set("error", f"Не удалось проверить обновления: {e}")
                return self.status
            info = pick_update(releases, self.current)
            self.settings.set("update_checked_at", time.time())
            self.settings.set("update_last", info)
            await self._show(info, quiet)
            return self.status
        finally:
            self._checking = False

    async def _show(self, info: dict | None, quiet: bool) -> None:
        if info is None or (quiet and not info.get("force")):
            if not quiet:
                self.info = None
                await self._set("none")
            return
        self.info = info
        kind = "обязательное обновление" if info.get("force") else "обновление"
        log.info("Доступно %s %s", kind, info["latest"])
        await self._set("available")
        if self.on_found is not None:
            self.on_found(info["latest"])
        self._maybe_download()

    def _maybe_download(self, *, retry: bool = False) -> None:
        can_start = self.status == "available" or (retry and self.retry_download)
        if can_start and self.frozen and self.info and self.auto_install_current:
            self.start_download(background=True)

    async def auto_check(self, now: float | None = None) -> None:
        """Проверка при запуске: не чаще CHECK_INTERVAL, иначе — по прошлому результату.

        При выключенной автопроверке всё равно проверяем, но тихо: обязательное
        обновление нельзя обойти, сняв галочку.
        """
        self.loop = asyncio.get_running_loop()
        if self._checking or self.busy or self.status == "ready":
            return
        quiet = not self.auto
        now = time.time() if now is None else now
        last = self.settings.get("update_last")
        fresh = now - float(self.settings.get("update_checked_at") or 0) < CHECK_INTERVAL
        # Прошлый результат годится, только если он посчитан для этой же версии.
        if fresh and (last is None or (isinstance(last, dict) and last.get("for_version") == self.current)):
            if last is not None and is_newer(str(last.get("latest", "")), self.current):
                # При каждом запуске напоминаем, что обновление ждёт.
                await self._show(last, quiet)
        else:
            await self.check(quiet=quiet)

    def check_threadsafe(self, timeout: float = 30) -> str:
        """Проверка из другого потока (меню трея)."""
        if self.loop is None:
            return "error"
        return asyncio.run_coroutine_threadsafe(self.check(), self.loop).result(timeout)

    def start_download(self, *, background: bool = False) -> None:
        if not self.frozen:
            raise ValueError("Обновление ставится только в собранной программе (exe)")
        if self.info is None:
            raise ValueError("Нет доступного обновления")
        if self.busy or self.status == "ready":
            return
        self.cancelled.clear()
        self._background_download = background
        self.done_bytes = self.total_bytes = 0
        self.status, self.error = "downloading", None
        self.retry_download = False
        self._task = asyncio.create_task(self._download())

    def cancel(self) -> bool:
        if self.status not in ("downloading", "extracting"):
            return False
        if self._background_download:
            self._set_preference("update_install", False, self.info["latest"])
        self.cancelled.set()
        return True

    async def stop(self) -> None:
        self._background_download = False
        self._restart_pending = False
        self.cancelled.set()
        if self._task is not None and not self._task.done():
            await asyncio.gather(self._task, return_exceptions=True)

    async def _download(self) -> None:
        await self._changed()
        job = asyncio.create_task(asyncio.to_thread(self._install))
        while not job.done():
            await asyncio.wait({job}, timeout=PROGRESS_INTERVAL)
            await self._changed()
        try:
            job.result()
        except DownloadCancelled:
            resume = self._background_download and self.auto_install_current
            self._background_download = False
            log.info("Скачивание обновления прервано")
            self.status, self.error = "available", None
            if resume:
                self._maybe_download()
            await self._changed()
            return
        except Exception as e:
            self._background_download = False
            log.error("Не удалось скачать обновление: %s", e)
            error = f"Не удалось скачать обновление: {e}"
            if isinstance(e, (TimeoutError, ConnectionError)) or (
                isinstance(e, urllib.error.URLError) and not isinstance(e, urllib.error.HTTPError)
            ):
                error = "Не удалось скачать обновление. Проверьте подключение к интернету и повторите загрузку."
            await self._set("error", error, retry_download=True)
            return
        self._background_download = False
        log.info("Обновление %s скачано", self.info["latest"])
        self._restart_pending = self._should_restart()
        await self._set("ready")
        await self._maybe_restart()

    def _should_restart(self) -> bool:
        return self.auto_install_current and self.restart_immediately_current and not self.cancelled.is_set()

    async def enable_immediate_restart(self, *, hidden: bool = False) -> None:
        """Оконный режим готов корректно завершить работу при перезапуске."""
        self._restart_available = True
        self._restart_hidden = hidden
        await self._maybe_restart()

    async def _maybe_restart(self) -> None:
        if not self._restart_pending or not self._restart_available or self.quit is None:
            return
        self._restart_pending = False
        if not self._should_restart() or self.applied:
            return
        try:
            self.apply_and_restart(hidden=self._restart_hidden)
        except (OSError, ValueError) as e:
            self.error = f"Не удалось установить обновление: {e}"
            log.error("%s", self.error)
        await self._changed()

    def _restore_ready(self) -> None:
        try:
            info = json.loads(self._ready_file.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError) as e:
            log.warning("Не удалось прочитать данные скачанного обновления: %s", e)
            return
        if (
            isinstance(info, dict)
            and info.get("for_version") == self.current
            and is_newer(str(info.get("latest", "")), self.current)
            and self._package_complete()
        ):
            self.info = info
            self.status = "ready"
            self.done_bytes = self.total_bytes = 1

    def _package_complete(self) -> bool:
        return (self._package_dir / EXE_NAME).is_file() and (self._package_dir / "_internal").is_dir()

    def _install(self) -> None:
        shutil.rmtree(self.update_dir, ignore_errors=True)
        self.update_dir.mkdir(parents=True)
        archive = self.update_dir / "update.zip.part"
        new_dir = self.update_dir / "new"
        try:
            if not self.info.get("sha256"):
                raise ValueError("у релиза нет контрольной суммы, скачайте его вручную со страницы релиза")
            fetch_to_file(self.info["url"], archive, self)
            if file_sha256(archive) != self.info["sha256"]:
                raise ValueError("архив скачался с ошибкой (контрольная сумма не совпала), попробуйте ещё раз")
            self.status = "extracting"
            with zipfile.ZipFile(archive) as zf:
                zf.extractall(new_dir)
            if self.cancelled.is_set():
                raise DownloadCancelled
            if not self._package_complete():
                raise ValueError(f"в архиве нет {APP_FOLDER}/{EXE_NAME} или папки _internal")
            marker = self._ready_file.with_suffix(".tmp")
            marker.write_text(json.dumps(self.info, ensure_ascii=False), encoding="utf-8")
            marker.replace(self._ready_file)
        except BaseException:
            shutil.rmtree(self.update_dir, ignore_errors=True)
            raise
        finally:
            archive.unlink(missing_ok=True)

    def apply_at_startup(self, *, hidden: bool = False) -> bool:
        """Устанавливает готовый пакет перед запуском интерфейса и служб."""
        if self.status != "ready" or not self.auto_install_current:
            return False
        try:
            self.apply(hidden=hidden)
        except (OSError, ValueError) as e:
            self.error = f"Не удалось установить обновление: {e}"
            log.error("%s", self.error)
            return False
        return True

    def apply(self, *, hidden: bool = False) -> None:
        """Запускает apply.cmd; программа должна выйти сразу после этого (self.exit)."""
        if self.applied:
            return
        if self.status != "ready" or not self._package_complete():
            raise ValueError("Обновление ещё не скачано")
        script = self.update_dir / "apply.cmd"
        script.write_text(
            apply_script(os.getpid(), self._package_dir, self.install_dir, self.update_dir, hidden),
            encoding="utf-8", newline="",
        )
        log.info("Установка обновления %s, перезапуск", self.info["latest"])
        subprocess.Popen(
            ["cmd", "/c", str(script)],
            cwd=self.install_dir,
            creationflags=CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP,
            close_fds=True,
        )
        self.applied = True
        self.error = None

    def apply_and_restart(self, *, hidden: bool = False) -> None:
        if self.applied:
            return
        self.apply(hidden=hidden)
        asyncio.get_running_loop().call_later(RESTART_DELAY, self.exit)

    def exit(self) -> None:
        if self.quit is not None:
            self.quit()
        else:
            os._exit(0)
