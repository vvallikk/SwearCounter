"""Статистика по сессиям: сколько слов и каких, с сохранением в stats.json.

Сессия — с запуска программы или сброса счёта. Она заводится при первом слове, поэтому
пустые запуски в историю не попадают. Слова хранятся корнями из списка, а не сказанными
формами; прибавки кнопкой «+1» и горячей клавишей идут в счёт сессии без слова.
"""

import csv
import io
import json
import logging
import os
import shutil
# DEV-BEGIN
import random
# DEV-END
import time
from collections import Counter
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Literal, Self

from pydantic import BaseModel, Field, ValidationError, model_validator


# DEV-BEGIN
class DemoChoice(BaseModel):
    count: int = Field(ge=1, le=100_000, strict=True)
    hours: Literal[1, 24, 168] = 24
# DEV-END


class WordDisplay(BaseModel):
    size: Literal[3, 5, 10] = 5
    theme: Literal["list", "podium", "ring"] = "list"
    period: Literal["day", "hour", "both"] = "day"
    interval: Literal[0, 5, 15, 30, 60] = 0
    duration: int = Field(default=10, ge=1, le=3600, strict=True)
    entrance: Literal["none", "fade", "slide", "zoom"] = "slide"
    exit: Literal["none", "fade", "slide", "zoom"] = "fade"
    previous: bool = False
    language: Literal["ru", "en"] = "ru"

    @model_validator(mode="after")
    def check_duration(self) -> Self:
        if self.interval and self.duration >= self.interval * 60:
            raise ValueError("Scheduled display duration must be shorter than its interval")
        return self

log = logging.getLogger(__name__)

MAX_SESSIONS = 500  # старые сессии отбрасываются, чтобы файл не рос бесконечно
RECENT_SESSIONS = 30  # столько последних сессий видно на странице управления
TOP_WORDS = 10


class Stats:
    def __init__(self, path: Path | None = None, clock: Callable[[], float] = time.time):
        """path=None — только в памяти (тесты)."""
        self._path = Path(path) if path is not None else None
        self._clock = clock
        self.display = WordDisplay()
        self.save_error = False
        self.recovered = False
        self._preserve_original = False
        self.sessions: list[dict] = self._load()
        self._current: dict | None = None  # текущая сессия, заводится при первом слове

    def add(self, delta: int, words: list[str] = ()) -> None:
        now = int(self._clock())
        if self._current is None:
            self._current = {"start": now, "end": now, "count": 0, "words": {}}
            self.sessions.append(self._current)
            del self.sessions[:-MAX_SESSIONS]
        session = self._current
        session["end"] = now
        session["count"] += delta
        for word in words:
            session["words"][word] = session["words"].get(word, 0) + 1
            bucket = session.setdefault("minutes", {}).setdefault(str(now // 60), {})
            bucket[word] = bucket.get(word, 0) + 1
        self._save()

    def minutes(self, start: int, end: int) -> dict[int, Counter]:
        """Unix minutes, half-open range. Legacy sessions have no time detail."""
        result = {}
        for session in self.sessions:
            for key, counts in session.get("minutes", {}).items():
                minute = int(key)
                if start <= minute < end:
                    result.setdefault(minute, Counter()).update(counts)
        return result

    def configure(self, display: WordDisplay) -> None:
        previous = self.display
        self.display = display
        if not self._save():
            self.display = previous
            raise OSError("Не удалось сохранить настройки статистики")

    def new_session(self) -> None:
        """Сброс счёта: следующие слова пойдут в новую сессию."""
        self._current = None

    def clear(self) -> None:
        previous = self.sessions
        self.sessions = []
        if not self._save():
            self.sessions = previous
            raise OSError("Не удалось очистить статистику")
        self._current = None
        self.recovered = False

    def top_words(self, limit: int = TOP_WORDS) -> list[list]:
        total: Counter[str] = Counter()
        for session in self.sessions:
            total.update(session["words"])
        return [[word, n] for word, n in total.most_common(limit)]

    def state(self) -> dict:
        recent = self.sessions[-RECENT_SESSIONS:]
        return {
            "sessions": [{k: s[k] for k in ("start", "end", "count")} for s in recent],
            "top": self.top_words(),
            "total": sum(s["count"] for s in self.sessions),
            "session_count": len(self.sessions),
            "save_error": self.save_error,
            "recovered": self.recovered,
        }

    def csv(self) -> str:
        """Таблица для Excel: разделитель «;», как ждёт русский Excel."""
        out = io.StringIO()
        writer = csv.writer(out, delimiter=";", lineterminator="\r\n")
        writer.writerow(["Начало", "Конец", "Минут", "Слов", "Какие слова"])
        for s in self.sessions:
            words = sorted(s["words"].items(), key=lambda item: (-item[1], item[0]))
            writer.writerow([
                _local_time(s["start"]),
                _local_time(s["end"]),
                round((s["end"] - s["start"]) / 60),
                s["count"],
                ", ".join(f"{word} {n}" for word, n in words),
            ])
        return out.getvalue()

    def _load(self) -> list[dict]:
        if self._path is None:
            return []
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            try:
                display = data["display"]
                if isinstance(display, dict):
                    interval, duration = display.get("interval"), display.get("duration")
                    if interval in (5, 15, 30, 60) and type(duration) is int and interval * 60 <= duration <= 3600:
                        # Older versions allowed schedules without any time between shows.
                        display = {**display, "duration": int(interval) * 60 - 1}
                self.display = WordDisplay.model_validate(display)
            except (ValidationError, KeyError):
                pass
            raw_sessions = data["sessions"]
            if not isinstance(raw_sessions, list):
                raise ValueError("sessions must be a list")
            sessions = []
            for session in raw_sessions:
                try:
                    sessions.append(_clean_session(session))
                except (ValueError, TypeError, KeyError, AttributeError, OverflowError) as e:
                    self._mark_recovery(e)
            return sessions[-MAX_SESSIONS:]
        except FileNotFoundError:
            return []
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as e:
            self._mark_recovery(e)
            return []

    def _mark_recovery(self, error: Exception) -> None:
        self.recovered = self._preserve_original = True
        log.warning("Не удалось прочитать часть статистики из %s: %s", self._path, error)

    def _save(self) -> bool:
        if self._path is None:
            return True
        # Как в counter.py: временный файл и замена, чтобы не получить битый json.
        tmp = self._path.with_suffix(".json.tmp")
        try:
            if self._preserve_original:
                backup = self._path.with_suffix(f".recovery-{time.time_ns()}.json")
                try:
                    shutil.copyfile(self._path, tmp)
                except FileNotFoundError:
                    if self._path.exists():
                        raise
                else:
                    os.replace(tmp, backup)
                self._preserve_original = False
            data = {"sessions": self.sessions, "display": self.display.model_dump()}
            tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, self._path)
        except OSError as e:
            self.save_error = True
            log.error("Не удалось сохранить статистику в %s: %s", self._path, e)
            return False
        self.save_error = False
        return True


# DEV-BEGIN
def demo_stats(choice: DemoChoice) -> Stats:
    """Generate an isolated history ending now, with one session per hour."""
    words = "блин ой упс ничего-себе эх ну ладно вообще короче невероятно действительно достопримечательность".split()
    rng = random.Random()  # noqa: S311 - synthetic word frequencies only
    rng.shuffle(words)
    now = int(time.time())
    first = now - choice.hours * 3600 + 1
    stamps = sorted(rng.randint(first, now) for _ in range(choice.count - 1))
    stamps.append(now)
    current = first
    result = Stats(clock=lambda: current)
    for stamp in stamps:
        if stamp // 3600 != current // 3600:
            result.new_session()
        current = stamp
        result.add(1, [rng.choice(words[:rng.randint(1, len(words))])])
    return result
# DEV-END


def _clean_session(s: dict) -> dict:
    """Сессия из файла; что-то не то — ValueError/TypeError, и файл не читается целиком."""
    words = {str(word): int(n) for word, n in s["words"].items()}
    session = {"start": int(s["start"]), "end": int(s["end"]), "count": int(s["count"]), "words": words}
    if "minutes" in s:
        session["minutes"] = {
            str(int(key)): {str(word): int(n) for word, n in counts.items()}
            for key, counts in s["minutes"].items()
        }
    return session


def _local_time(ts: int) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")
