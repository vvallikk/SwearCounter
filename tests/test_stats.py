"""Статистика по сессиям: подсчёт, сохранение, сброс, CSV и API."""

import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from app import server, stats
from app.server import Hub, create_app
from app.stats import Stats
from test_server import SMALL, FakeRecognizer


class Clock:
    def __init__(self):
        self.now = 1_700_000_000.0

    def __call__(self):
        return self.now


def test_session_starts_on_first_word():
    clock = Clock()
    s = Stats(clock=clock)
    assert s.sessions == []
    clock.now += 5
    s.add(2, ["бля", "хрен"])
    clock.now += 60
    s.add(1, ["бля"])
    assert s.sessions == [
        {"start": 1_700_000_005, "end": 1_700_000_065, "count": 3, "words": {"бля": 2, "хрен": 1},
         "minutes": {"28333333": {"бля": 1, "хрен": 1}, "28333334": {"бля": 1}}},
    ]


def test_manual_add_counts_without_words():
    s = Stats(clock=Clock())
    s.add(1)
    assert s.sessions[0]["count"] == 1 and s.sessions[0]["words"] == {}


def test_new_session_after_reset_and_empty_one_not_saved():
    s = Stats(clock=Clock())
    s.add(1, ["бля"])
    s.new_session()
    s.new_session()  # сброс без слов — пустой сессии нет
    s.add(1, ["хрен"])
    assert [x["words"] for x in s.sessions] == [{"бля": 1}, {"хрен": 1}]


def test_saved_and_restart_starts_new_session(tmp_path):
    path = tmp_path / "stats.json"
    s = Stats(path, clock=Clock())
    s.add(1, ["бля"])
    again = Stats(path, clock=Clock())
    assert again.sessions == s.sessions
    again.add(1, ["бля"])
    assert len(again.sessions) == 2
    assert len(json.loads(path.read_text(encoding="utf-8"))["sessions"]) == 2


@pytest.mark.parametrize("content", ["не json", '{"sessions": [{"start": "x"}]}', "[]", '{"sessions": 5}'])
def test_broken_file_starts_over(tmp_path, content):
    path = tmp_path / "stats.json"
    path.write_text(content, encoding="utf-8")
    assert Stats(path).sessions == []


def test_damaged_session_keeps_readable_history_and_original(tmp_path):
    path = tmp_path / "stats.json"
    original = json.dumps({"sessions": [
        {"start": 60, "end": 60, "count": 3, "words": {"one": 3}},
        {"start": 120, "end": 120, "count": 1, "words": None},
    ]})
    path.write_text(original, encoding="utf-8")
    history = Stats(path, clock=Clock())
    assert history.state()["recovered"]
    assert history.state()["total"] == 3

    history.add(1, ["one"])
    assert Stats(path).state()["total"] == 4
    backup, = tmp_path.glob("stats.recovery-*.json")
    assert backup.read_text(encoding="utf-8") == original


def test_failed_clear_keeps_history_and_reports_error(tmp_path, monkeypatch):
    path = tmp_path / "stats.json"
    history = Stats(path, clock=Clock())
    history.add(1, ["one"])

    def deny_replace(*args):
        raise PermissionError("locked")

    monkeypatch.setattr(stats.os, "replace", deny_replace)
    with pytest.raises(OSError, match="Не удалось очистить"):
        history.clear()
    assert history.state()["save_error"]
    assert history.state()["total"] == Stats(path).state()["total"] == 1


def test_old_sessions_dropped(monkeypatch):
    monkeypatch.setattr(stats, "MAX_SESSIONS", 3)
    s = Stats(clock=Clock())
    for i in range(5):
        s.add(i + 1)
        s.new_session()
    assert [x["count"] for x in s.sessions] == [3, 4, 5]


def test_state_has_recent_sessions_top_and_totals(monkeypatch):
    monkeypatch.setattr(stats, "RECENT_SESSIONS", 2)
    s = Stats(clock=Clock())
    s.add(2, ["хрен", "бля"])
    s.new_session()
    s.add(1, ["бля"])
    s.new_session()
    s.add(1)
    state = s.state()
    assert [x["count"] for x in state["sessions"]] == [1, 1]
    assert "words" not in state["sessions"][0]
    assert state["top"] == [["бля", 2], ["хрен", 1]]
    assert (state["total"], state["session_count"]) == (4, 3)


def test_clear(tmp_path):
    path = tmp_path / "stats.json"
    s = Stats(path, clock=Clock())
    s.add(1, ["бля"])
    s.clear()
    assert Stats(path).sessions == []


def test_csv():
    clock = Clock()
    s = Stats(clock=clock)
    s.add(1, ["хрен"])
    clock.now += 600
    s.add(2, ["бля", "бля"])
    lines = s.csv().split("\r\n")
    assert lines[0] == "Начало;Конец;Минут;Слов;Какие слова"
    cells = lines[1].split(";")
    assert cells[2:] == ["10", "3", "бля 2, хрен 1"]
    assert lines[2] == ""


# --- в связке с сервером ---


def test_hub_feeds_stats(counter):
    hub = Hub(counter)
    asyncio.run(hub.increment(2, speech=True, words=["бля", "хрен"]))
    asyncio.run(hub.increment(1))
    asyncio.run(hub.reset())
    asyncio.run(hub.increment(1, speech=True, words=["бля"]))
    assert [(x["count"], x["words"]) for x in hub.stats.sessions] == [(3, {"бля": 1, "хрен": 1}), (1, {"бля": 1})]


def test_ignored_increments_not_in_stats(counter):
    hub = Hub(counter)
    asyncio.run(hub.set_paused(True))
    asyncio.run(hub.increment(1, speech=True, words=["бля"]))
    hub.locked = lambda: True
    asyncio.run(hub.increment(1))
    assert hub.stats.sessions == []


@pytest.fixture
def client(counter, models_dir, settings, tmp_path, fake_sd):
    from app.sound import Sound

    (models_dir / SMALL).mkdir()
    hub = Hub(counter)
    hub.stats = Stats(tmp_path / "stats.json")
    hub.stats.add(2, ["бля", "бля"])
    app = create_app(hub, FakeRecognizer(models_dir / SMALL), settings, Sound(settings, tmp_path / "s"))
    with TestClient(app, base_url="http://localhost") as c:
        yield c


def test_api_get_and_clear(client):
    state = client.get("/api/stats").json()
    assert state["top"] == [["бля", 2]] and state["total"] == 2
    assert client.delete("/api/stats").json()["session_count"] == 0
    assert client.get("/api/stats").json()["sessions"] == []


def test_minutes_persist_merge_and_clear(tmp_path):
    clock = Clock()
    clock.now = 3599.9
    path = tmp_path / "stats.json"
    s = Stats(path, clock)
    s.add(2, ["a", "a"])
    s.new_session()
    s.add(1, ["b"])
    clock.now = 3600
    s.add(1, ["c"])
    s.add(1)
    s.configure(stats.WordDisplay(period="both", previous=True, interval=60))
    restored = Stats(path)
    assert restored.minutes(59, 60) == {59: {"a": 2, "b": 1}}
    assert restored.minutes(60, 61) == {60: {"c": 1}}
    assert restored.display == s.display
    restored.clear()
    assert Stats(path).minutes(0, 61) == {}
    assert Stats(path).display == s.display


def test_legacy_duration_keeps_other_settings_and_history(tmp_path):
    path = tmp_path / "stats.json"
    original = Stats(path)
    original.add(1, ["слово"])
    data = json.loads(path.read_text(encoding="utf-8"))
    data["display"].update(interval=5, duration=600, theme="ring", size=10)
    path.write_text(json.dumps(data), encoding="utf-8")

    restored = Stats(path)
    assert restored.display == stats.WordDisplay(interval=5, duration=299, theme="ring", size=10)
    assert restored.sessions == original.sessions


@pytest.mark.parametrize(("interval", "duration", "status"), [
    (5, 299, 200),
    (5, 300, 422),
    (5, 600, 422),
    (60, 3599, 200),
    (60, 3600, 422),
    (0, 3600, 200),
])
def test_word_display_duration(client, interval, duration, status):
    response = client.post("/api/stats/display", json={"interval": interval, "duration": duration})
    assert response.status_code == status
    expected = duration if status == 200 else 10
    assert client.get("/api/stats/words?start=0&end=1").json()["display"]["duration"] == expected


def test_word_api(client):
    assert client.get("/api/stats/words?start=0&end=1501").status_code == 400
    assert client.post("/api/stats/display", json={"size": 6}).status_code == 422
    assert client.post("/api/stats/display", json={"theme": "ring", "size": 10}).status_code == 200
    data = client.get("/api/stats/words?start=0&end=60").json()
    assert data["display"]["theme"] == "ring"
    assert data["display"]["size"] == 10
    assert client.get("/overlay/words.html").url.query == b"show=words"
    for path in ("?show=words", "words.js", "words-source.js", "words.css"):
        assert client.get("/overlay/" + path).status_code == 200


def test_demo_isolated(client, tmp_path):
    before = (tmp_path / "stats.json").read_bytes()
    url = "/api/stats/demo"
    assert client.post(url, json={"count": 100001}).status_code == 422
    for size in (50, 1000, 100000):
        state = client.post(url, json={"count": size, "hours": 168}).json()
        assert state["total"] == size
        assert client.get("/api/stats").json() == state
    assert client.delete("/api/stats").status_code == 409
    assert client.post("/api/stats/display", json={"size": 3}).status_code == 200
    assert (tmp_path / "stats.json").read_bytes() == before
    assert client.post("/api/increment").status_code == 200
    assert client.get("/api/stats").json()["total"] == 100000
    assert client.delete(url).json()["total"] == 3
    assert client.get("/api/stats/words?start=0&end=1").json()["display"]["size"] == 5


def test_demo_disabled_in_exe(monkeypatch, request):
    monkeypatch.setattr(server, "FROZEN", True)
    client = request.getfixturevalue("client")
    assert client.post("/api/stats/demo", json={"count": 50}).status_code == 404
    assert client.delete("/api/stats/demo").status_code == 404
    assert "demo" not in client.get("/api/stats/words?start=0&end=1").json()


def test_api_export_saves_to_downloads(client, monkeypatch, tmp_path):
    revealed = []
    monkeypatch.setattr(server, "downloads_dir", lambda: tmp_path)
    monkeypatch.setattr(server, "reveal", revealed.append)
    r = client.post("/api/stats/export")
    path = tmp_path / "swearcounter-stats.csv"
    assert r.json() == {"path": str(path)} and revealed == [path]
    data = path.read_bytes()
    assert data.startswith("﻿".encode())  # BOM для Excel
    assert "бля 2" in data.decode("utf-8-sig")
