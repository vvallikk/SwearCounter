"""HTTP API и WebSocket (без /api/sound: звук переписывается отдельно)."""

import asyncio
import re
import time
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.counter import Counter
from app import server
from app.events import EVENT_PRESETS
from app.server import Hub, create_app
from app.settings import Settings
from app.sound import Sound
from app.stt import CATALOG, find_model
from conftest import GREETING, HYPERX, REALTEK, STEAM, skip_greeting

ROOT = Path(__file__).resolve().parent.parent
SMALL = "vosk-model-small-ru-0.22"
LARGE = "vosk-model-ru-0.42"


class FakeRecognizer:
    """Те же поля и методы, что использует сервер у MicRecognizer."""

    def __init__(self, model_path: Path):
        self.model_path = model_path
        self.status = "listening"
        self.load_progress = 0.0
        self.mic_name = REALTEK
        self.mic_error = None
        self.mic_pending = False
        self.monitor = False
        self.monitor_error = None
        self.calls: list[tuple] = []

    async def start(self):
        self.calls.append(("start",))

    async def stop(self):
        self.calls.append(("stop",))

    async def set_model(self, model_path: Path):
        self.calls.append(("set_model", model_path))
        self.model_path = Path(model_path)
        self.status = "loading"

    def cloud_provider(self):
        model = find_model(self.model_path.name)
        return model.provider if model is not None and model.cloud else None

    def set_device(self, device):
        self.calls.append(("set_device", device))
        self.mic_pending = True

    def set_monitor(self, enabled):
        self.calls.append(("set_monitor", enabled))


@pytest.fixture
def recognizer(models_dir):
    (models_dir / SMALL).mkdir()
    return FakeRecognizer(models_dir / SMALL)


@pytest.fixture
def sound(settings, tmp_path):
    return Sound(settings, tmp_path / "sounds")


@pytest.fixture
def hub(counter):
    return Hub(counter)


@pytest.fixture
def client(hub, recognizer, settings, sound, fake_sd):
    app = create_app(hub, recognizer, settings, sound)
    with TestClient(app, base_url="http://localhost") as client:
        yield client


# --- счётчик ---


def test_recognizer_started_and_stopped_with_app(hub, recognizer, settings, sound, fake_sd):
    app = create_app(hub, recognizer, settings, sound)
    with TestClient(app, base_url="http://localhost"):
        assert recognizer.calls == [("start",)]
    assert recognizer.calls == [("start",), ("stop",)]


def test_state_returns_saved_count(counter_path, recognizer, settings, sound, fake_sd):
    counter_path.write_text('{"count": 7}', encoding="utf-8")
    app = create_app(Hub(Counter(counter_path)), recognizer, settings, sound)
    with TestClient(app, base_url="http://localhost") as client:
        assert client.get("/api/state").json() == {"count": 7}


def test_increment_and_reset_persist(client, counter_path):
    assert client.post("/api/increment").json() == {"count": 1}
    assert client.post("/api/increment").json() == {"count": 2}
    assert client.get("/api/state").json() == {"count": 2}
    assert Counter(counter_path).value == 2

    assert client.post("/api/reset").json() == {"count": 0}
    assert Counter(counter_path).value == 0


def test_root_redirects_to_control_page(client):
    response = client.get("/", follow_redirects=False)
    assert response.status_code in (302, 307)
    assert response.headers["location"] == "/control/"


# --- распознавание ---


def test_speech_state(client, recognizer):
    recognizer.mic_error = None
    data = client.get("/api/speech").json()

    assert data["model"] == SMALL
    assert data["status"] == "listening"
    assert data["progress"] == 0.0
    assert data["mic"] == REALTEK
    assert data["mic_error"] is None
    assert data["mic_pending"] is False
    models = {m["id"]: m["installed"] for m in data["models"]}
    assert models == {m.id: m.id == SMALL for m in CATALOG}


def test_switch_model_unknown(client, recognizer):
    response = client.post("/api/speech/model", json={"model": "нет-такой"})
    assert response.status_code == 404
    assert recognizer.calls == [("start",)]


def test_mic_state_tracks_disconnect(client, recognizer):
    assert client.get("/api/speech/mic").json()["mic"] == REALTEK
    recognizer.status = "mic_error"
    recognizer.mic_name = None
    recognizer.mic_error = "Микрофон отключён"

    state = client.get("/api/speech/mic").json()
    assert state["status"] == "mic_error"
    assert state["mic"] is None
    assert state["mic_error"] == "Микрофон отключён"


class FakeDownloader:
    """Вместо настоящего скачивания: запоминает, что просили, и даёт «закончить» вручную."""

    instances: list["FakeDownloader"] = []

    def __init__(self, on_done):
        self.on_done = on_done
        self.started: list[str] = []
        self.cancelled: list[str] = []
        self.states: dict[str, dict] = {}
        FakeDownloader.instances.append(self)

    def state(self, model_id):
        return self.states.get(model_id)

    def start(self, model):
        self.started.append(model.id)
        self.states[model.id] = {"status": "downloading", "progress": 0.0}

    def cancel(self, model_id):
        if model_id not in self.states:
            return False
        self.cancelled.append(model_id)
        del self.states[model_id]
        return True

    async def stop(self):
        pass


@pytest.fixture
def downloader(monkeypatch):
    from app import server

    FakeDownloader.instances.clear()
    monkeypatch.setattr(server, "ModelDownloader", FakeDownloader)
    return FakeDownloader.instances


def finish_download(client, downloader, models_dir, model_id):
    """Имитирует конец скачивания: папка модели появилась, сервер узнал об этом."""
    (models_dir / model_id).mkdir()
    downloader[0].states.pop(model_id, None)
    model = next(m for m in CATALOG if m.id == model_id)
    client.portal.call(downloader[0].on_done, model)


def test_switch_model_not_installed_starts_download(downloader, client, recognizer, settings):
    response = client.post("/api/speech/model", json={"model": LARGE})

    assert response.status_code == 200
    assert downloader[0].started == [LARGE]
    large = next(m for m in response.json()["models"] if m["id"] == LARGE)
    assert large["download"]["status"] == "downloading"
    assert response.json()["wanted"] == LARGE
    assert recognizer.calls == [("start",)]  # модель переключится только после скачивания
    assert settings.get("model") is None


def test_downloaded_model_is_switched_on(downloader, client, recognizer, models_dir, settings_path):
    client.post("/api/speech/model", json={"model": LARGE})

    finish_download(client, downloader, models_dir, LARGE)

    assert recognizer.calls[-1] == ("set_model", models_dir / LARGE)
    assert Settings(settings_path).get("model") == LARGE


def test_downloaded_model_not_switched_if_other_chosen(downloader, client, recognizer, models_dir):
    client.post("/api/speech/model", json={"model": LARGE})
    data = client.post("/api/speech/model", json={"model": SMALL}).json()  # передумали, пока качалось
    assert data["wanted"] is None

    finish_download(client, downloader, models_dir, LARGE)

    assert recognizer.calls == [("start",)]


def test_cancel_download(downloader, client, recognizer, models_dir):
    client.post("/api/speech/model", json={"model": LARGE})

    response = client.delete(f"/api/speech/download/{LARGE}")

    assert response.status_code == 200
    assert downloader[0].cancelled == [LARGE]
    assert all(m["download"] is None for m in response.json()["models"])
    assert client.delete(f"/api/speech/download/{LARGE}").status_code == 404


def test_model_without_files_starts_after_download(downloader, client, recognizer, models_dir):
    recognizer.status = "no_model"  # первый запуск: ни одной модели не скачано
    client.post("/api/speech/model", json={"model": SMALL})
    assert recognizer.calls[-1] == ("set_model", models_dir / SMALL)


def test_switch_model_saves_choice(client, recognizer, models_dir, settings_path):
    (models_dir / LARGE).mkdir()

    response = client.post("/api/speech/model", json={"model": LARGE})

    assert response.status_code == 200
    assert response.json()["model"] == LARGE
    assert response.json()["status"] == "loading"
    assert recognizer.calls[-1] == ("set_model", models_dir / LARGE)
    assert Settings(settings_path).get("model") == LARGE


def test_switch_to_current_model_does_nothing(client, recognizer, settings):
    response = client.post("/api/speech/model", json={"model": SMALL})
    assert response.status_code == 200
    assert recognizer.calls == [("start",)]


def test_switch_model_requires_model_field(client):
    assert client.post("/api/speech/model", json={}).status_code == 422


def test_download_button_only_downloads(downloader, client, recognizer, models_dir):
    response = client.post(f"/api/speech/download/{LARGE}")

    assert response.status_code == 200
    assert downloader[0].started == [LARGE]
    assert response.json()["wanted"] is None
    finish_download(client, downloader, models_dir, LARGE)
    assert recognizer.calls == [("start",)]  # включают кликом по модели


def test_first_downloaded_model_is_switched_on_without_choice(downloader, client, recognizer, models_dir):
    recognizer.status = "no_model"
    client.post(f"/api/speech/download/{LARGE}")
    finish_download(client, downloader, models_dir, LARGE)
    assert recognizer.calls[-1] == ("set_model", models_dir / LARGE)


def test_download_unknown_or_installed_model(downloader, client):
    assert client.post("/api/speech/download/нет-такой").status_code == 404
    assert client.post(f"/api/speech/download/{SMALL}").status_code == 200
    assert downloader[0].started == []


def test_delete_model(client, recognizer, models_dir):
    (models_dir / LARGE / "am").mkdir(parents=True)
    (models_dir / LARGE / "am" / "final.mdl").write_bytes(b"model")

    response = client.delete(f"/api/speech/model/{LARGE}")

    assert response.status_code == 200
    assert not (models_dir / LARGE).exists()
    assert list(models_dir.iterdir()) == [models_dir / SMALL]  # временной папки не осталось
    large = next(m for m in response.json()["models"] if m["id"] == LARGE)
    assert large["installed"] is False


def test_delete_current_model_refused(client, recognizer, models_dir):
    response = client.delete(f"/api/speech/model/{SMALL}")
    assert response.status_code == 409
    assert (models_dir / SMALL).is_dir()


def test_delete_model_errors(downloader, client, models_dir):
    assert client.delete("/api/speech/model/нет-такой").status_code == 404
    assert client.delete(f"/api/speech/model/{LARGE}").status_code == 404  # не скачана
    client.post(f"/api/speech/download/{LARGE}")
    assert client.delete(f"/api/speech/model/{LARGE}").status_code == 409  # скачивается


# --- микрофоны ---


def test_devices(client, settings, fake_sd):
    settings.set("device", HYPERX)

    data = client.get("/api/devices").json()

    assert data == {"devices": [REALTEK, HYPERX, STEAM], "default": REALTEK, "selected": HYPERX}
    assert fake_sd.refreshes == 1  # список перечитан: микрофон могли подключить


def test_select_device_saves_and_switches(client, recognizer, settings_path):
    response = client.post("/api/speech/device", json={"device": HYPERX})

    assert response.status_code == 200
    assert response.json()["mic_pending"] is True
    assert recognizer.calls[-1] == ("set_device", HYPERX)
    assert Settings(settings_path).get("device") == HYPERX


def test_select_default_device(client, recognizer, settings, settings_path):
    settings.set("device", HYPERX)

    response = client.post("/api/speech/device", json={"device": None})

    assert response.status_code == 200
    assert recognizer.calls[-1] == ("set_device", None)
    assert Settings(settings_path).get("device") is None


def test_select_unknown_device(client, recognizer, settings):
    settings.set("device", HYPERX)

    response = client.post("/api/speech/device", json={"device": "USB микрофон"})

    assert response.status_code == 404
    assert settings.get("device") == HYPERX
    assert ("set_device", "USB микрофон") not in recognizer.calls


def test_select_device_requires_exact_name(client):
    # Часть имени подходит для --device, но не для выбора на странице.
    assert client.post("/api/speech/device", json={"device": "steam"}).status_code == 404


# --- пауза распознавания ---


def test_pause_is_off_by_default(client):
    assert client.get("/api/pause").json() == {"paused": False}


def test_pause_stops_only_speech(client, hub):
    import asyncio

    assert client.post("/api/pause", json={"paused": True}).json() == {"paused": True}
    assert asyncio.run(hub.increment(2, speech=True)) == 0
    # Кнопка «+1» и горячие клавиши на паузе работают.
    assert client.post("/api/increment").json() == {"count": 1}
    assert client.post("/api/pause", json={"paused": False}).json() == {"paused": False}
    assert asyncio.run(hub.increment(2, speech=True)) == 3


def test_pause_is_broadcast(client):
    with client.websocket_connect("ws://localhost/ws") as ws:
        greeting = skip_greeting(ws)
        assert greeting[1] == {"type": "pause", "paused": False}
        client.post("/api/pause", json={"paused": True})
        assert ws.receive_json() == {"type": "pause", "paused": True}
        assert ws.receive_json()["running"] is False  # таймер «без мата» встал
        client.post("/api/pause", json={"paused": True})  # уже на паузе: рассылать нечего
        client.post("/api/pause", json={"paused": False})
        assert ws.receive_json() == {"type": "pause", "paused": False}
        assert ws.receive_json()["running"] is True


# --- WebSocket ---


def receive_until(ws, kind: str, limit: int = 10) -> dict:
    """Пропускает прочие сообщения (например, о звуке) до сообщения типа kind."""
    for _ in range(limit):
        message = ws.receive_json()
        if message["type"] == kind:
            return message
    raise AssertionError(f"нет сообщения {kind}")


def test_ws_greets_with_state_first(client):
    client.post("/api/increment")
    with client.websocket_connect("ws://localhost/ws") as ws:
        assert ws.receive_json() == {"type": "state", "count": 1}


def test_ws_broadcasts_increment_and_reset(client):
    with client.websocket_connect("ws://localhost/ws") as first, client.websocket_connect("ws://localhost/ws") as second:
        for ws in (first, second):
            assert ws.receive_json()["type"] == "state"

        client.post("/api/increment")
        client.post("/api/reset")

        for ws in (first, second):
            assert receive_until(ws, "increment") == {"type": "increment", "count": 1, "delta": 1}
            assert receive_until(ws, "state") == {"type": "state", "count": 0}


def test_ws_disconnect_removes_client(client, hub):
    with client.websocket_connect("ws://localhost/ws") as ws:
        ws.receive_json()
        client.get("/api/state")  # даём серверу закончить подключение
        assert len(hub.clients) == 1
    # После закрытия рассылка не падает и клиент забыт.
    assert client.post("/api/increment").json() == {"count": 1}
    assert len(hub.clients) == 0


def test_slow_ws_does_not_delay_other_clients(hub, monkeypatch):
    monkeypatch.setattr(server, "WS_QUEUE_SIZE", 4)

    async def exercise():
        sending = asyncio.Event()

        class SlowClient:
            async def send_json(self, message):
                sending.set()
                await asyncio.Event().wait()

        slow = SlowClient()
        fast = object()
        outbox = await hub.connect(slow, events_only=True)
        sender = asyncio.create_task(hub.send_messages(slow, outbox))
        try:
            await asyncio.wait_for(sending.wait(), 0.5)
            fast_queue = await hub.connect(fast, events_only=True)
            assert fast_queue.get_nowait()["type"] == "state"
            for count in range(1, 7):
                assert await asyncio.wait_for(hub.increment(), 0.2) == count
                assert fast_queue.get_nowait()["count"] == count
            assert slow not in hub.event_clients
            assert fast in hub.event_clients
        finally:
            sender.cancel()
            await asyncio.gather(sender, return_exceptions=True)

    asyncio.run(exercise())


# --- прослушивание микрофона ---


def test_monitor_toggles_on_recognizer(client, recognizer):
    data = client.post("/api/speech/monitor", json={"enabled": True}).json()
    assert ("set_monitor", True) in recognizer.calls
    assert data["monitor"] is False  # включится, когда воркер подтвердит
    recognizer.monitor = True
    assert client.get("/api/speech").json()["monitor"] is True


def test_reselecting_failed_model_restarts_it(client, recognizer):
    recognizer.status = "error"
    client.post("/api/speech/model", json={"model": SMALL})
    assert ("set_model", recognizer.model_path) in recognizer.calls


# --- звуки оповещения ---

WAV = b"RIFF fake wav"


def upload(client, name="дзынь.wav", data=WAV, content_type="audio/wav"):
    from urllib.parse import quote

    return client.put(
        "/api/sound/file",
        content=data,
        headers={"Content-Type": content_type, "X-Filename": quote(name)},
    )


def test_upload_select_and_delete_sound(client):
    state = upload(client).json()
    sound_id = state["active"]
    assert state["sounds"] == [{"id": sound_id, "name": "дзынь.wav"}]
    assert client.get(f"/api/sound/file/{sound_id}").content == WAV

    assert client.post("/api/sound/active", json={"id": None}).json()["active"] is None
    assert client.post("/api/sound/active", json={"id": sound_id}).json()["active"] == sound_id

    state = client.delete(f"/api/sound/file/{sound_id}").json()
    assert state["sounds"] == [] and state["active"] is None
    assert client.get(f"/api/sound/file/{sound_id}").status_code == 404


def test_upload_rejects_wrong_type(client):
    response = upload(client, data=b"text", content_type="text/plain")
    assert response.status_code == 400
    assert "MP3" in response.json()["detail"]


def test_unknown_sound_is_404(client):
    assert client.post("/api/sound/active", json={"id": "nope"}).status_code == 404
    assert client.delete("/api/sound/file/nope").status_code == 404


def test_volume(client):
    assert client.post("/api/sound/volume", json={"volume": 30}).json()["volume"] == 30
    assert client.get("/api/sound").json()["volume"] == 30


def test_sound_changes_reach_overlays(client):
    with client.websocket_connect("ws://localhost/ws") as ws:
        skip_greeting(ws)
        client.post("/api/sound/volume", json={"volume": 55})
        message = ws.receive_json()
        assert message["type"] == "sound" and message["volume"] == 55


# --- оформление оверлея ---


def test_ws_greeting_includes_sound_and_style(client):
    with client.websocket_connect("ws://localhost/ws") as ws:
        types_ = [ws.receive_json()["type"] for _ in GREETING]
    assert types_ == ["state", "pause", "timer", "goals", "events", "sound", "style", "counters"]


def test_preset_is_saved_and_broadcast(client, settings_path):
    with client.websocket_connect("ws://localhost/ws") as ws:
        skip_greeting(ws)
        assert client.post("/api/overlay/preset", json={"preset": "neon"}).json()["preset"] == "neon"
        assert ws.receive_json() == {
            "type": "style", "preset": "neon", "label": "", "label_position": "left", "timer_label": "", "scale": 100, "timer_enabled": True, "goal_enabled": False,
            "timer_scale": 100, "goal_scale": 100, "compact_labels": False,
            "transition": "roll", "entrance": "fade", "autohide": 0,
        }
    assert client.get("/api/overlay").json()["preset"] == "neon"
    assert Settings(settings_path).get("overlay_preset") == "neon"


def test_default_overlay_style(client):
    assert client.get("/api/overlay").json() == {
        "preset": "swearcounter", "label": "", "label_position": "left", "timer_label": "", "scale": 100, "timer_enabled": True, "goal_enabled": False, "timer_scale": 100, "goal_scale": 100,
        "transition": "roll", "entrance": "fade", "autohide": 0, "compact_labels": False,
    }


@pytest.mark.parametrize("saved", ["classic", "neon", "explosion", "my-custom-pack"])
def test_saved_overlay_style_survives_default_change(settings_path, counter_path, recognizer, sound, fake_sd, saved):
    """Миграция: тот, кто выбрал оформление раньше (в том числе «Классику» или личное), его сохраняет."""
    settings_path.write_text(f'{{"overlay_preset": "{saved}"}}', encoding="utf-8")
    app = create_app(Hub(Counter(counter_path)), recognizer, Settings(settings_path), sound)
    with TestClient(app, base_url="http://localhost") as client:
        assert client.get("/api/overlay").json()["preset"] == saved
    assert Settings(settings_path).get("overlay_preset") == saved


def test_default_style_is_not_written_to_settings(client, settings_path):
    """Оформление по умолчанию не записывается в файл: смена умолчания затронет только тех, кто ничего не выбирал."""
    client.get("/api/overlay")
    assert Settings(settings_path).get("overlay_preset") is None


PRESET_IDS = re.findall(r'id: "([^"]+)"', (ROOT / "overlay" / "presets.js").read_text(encoding="utf-8"))


@pytest.mark.parametrize("preset", [p for p in PRESET_IDS if p not in EVENT_PRESETS])
def test_every_overlay_preset_is_accepted(client, preset):
    assert client.post("/api/overlay/preset", json={"preset": preset}).json()["preset"] == preset


def test_personal_ferret_preset_is_not_builtin():
    assert "ferret" not in PRESET_IDS


@pytest.mark.parametrize("preset", ["", "Neon", "../etc", "a" * 33])
def test_invalid_preset_rejected(client, preset):
    assert client.post("/api/overlay/preset", json={"preset": preset}).status_code == 400


def test_label_is_saved_and_broadcast(client, settings_path):
    with client.websocket_connect("ws://localhost/ws") as ws:
        skip_greeting(ws)
        response = client.post("/api/overlay/label", json={"text": "  Маты:\n ", "position": "top"})
        expected = {"preset": "swearcounter", "label": "Маты:", "label_position": "top", "timer_label": "", "scale": 100, "timer_enabled": True, "goal_enabled": False, "timer_scale": 100, "goal_scale": 100,
                    "transition": "roll", "entrance": "fade", "autohide": 0, "compact_labels": False}
        assert response.json() == expected
        assert ws.receive_json() == {"type": "style", **expected}
    assert Settings(settings_path).get("overlay_label") == "Маты:"
    assert Settings(settings_path).get("overlay_label_position") == "top"


def test_label_whitespace_is_collapsed(client):
    response = client.post("/api/overlay/label", json={"text": "Маты\tза\n\nстрим", "position": "left"})
    assert response.json()["label"] == "Маты за стрим"


def test_empty_label_is_allowed(client):
    client.post("/api/overlay/label", json={"text": "Маты:", "position": "left"})
    assert client.post("/api/overlay/label", json={"text": "", "position": "left"}).json()["label"] == ""


def test_timer_label_is_saved_and_broadcast(client, settings_path):
    with client.websocket_connect("ws://localhost/ws") as ws:
        skip_greeting(ws)
        response = client.post("/api/overlay/timer-label", json={"text": "  Без\tмата:\n "})
        assert response.json()["timer_label"] == "Без мата:"
        assert ws.receive_json()["timer_label"] == "Без мата:"
    assert Settings(settings_path).get("overlay_timer_label") == "Без мата:"
    assert client.post("/api/overlay/timer-label", json={"text": ""}).json()["timer_label"] == ""


def test_compact_labels_toggle_is_saved_and_broadcast(client, settings_path):
    assert Settings(settings_path).get("overlay_compact_labels") is None
    with client.websocket_connect("ws://localhost/ws") as connected:
        skip_greeting(connected)
        assert client.get("/api/overlay").json()["compact_labels"] is False
        for enabled in (True, False):
            response = client.post("/api/overlay/compact-labels", json={"enabled": enabled})
            assert response.json()["compact_labels"] is enabled
            assert connected.receive_json() == {"type": "style", **response.json()}
            assert Settings(settings_path).get("overlay_compact_labels") is enabled

    assert client.post("/api/overlay/compact-labels", json={"enabled": "true"}).status_code == 422


def test_scale_is_saved_and_broadcast(client, settings_path):
    with client.websocket_connect("ws://localhost/ws") as ws:
        skip_greeting(ws)
        response = client.post("/api/overlay/scale", json={"source": "counter", "scale": 150})
        assert response.json()["scale"] == 150
        message = ws.receive_json()
        assert (message["scale"], message["timer_scale"], message["goal_scale"]) == (150, 100, 100)
    assert Settings(settings_path).get("overlay_number_scale") == 150


def test_sources_default_and_toggle(client, settings_path):
    state = client.get("/api/overlay").json()
    assert (state["timer_enabled"], state["goal_enabled"]) == (True, False)
    state = client.post("/api/overlay/sources", json={"timer": False, "goal": True}).json()
    assert (state["timer_enabled"], state["goal_enabled"]) == (False, True)
    assert Settings(settings_path).get("overlay_goal_enabled") is True


def test_timer_and_goal_have_their_own_scale(client, settings_path):
    assert client.post("/api/overlay/scale", json={"source": "timer", "scale": 70}).json()["timer_scale"] == 70
    state = client.post("/api/overlay/scale", json={"source": "goal", "scale": 130}).json()
    assert (state["scale"], state["timer_scale"], state["goal_scale"]) == (100, 70, 130)
    assert Settings(settings_path).get("overlay_timer_scale") == 70
    assert Settings(settings_path).get("overlay_goal_scale") == 130


@pytest.mark.parametrize("body", [
    {"source": "counter", "scale": 24},
    {"source": "counter", "scale": 201},
    {"source": "nope", "scale": 100},
])
def test_scale_out_of_range_rejected(client, settings_path, body):
    assert client.post("/api/overlay/scale", json=body).status_code == 400
    assert Settings(settings_path).get("overlay_number_scale") is None


def test_motion_defaults_in_overlay_state(client):
    state = client.get("/api/overlay").json()
    assert (state["transition"], state["entrance"], state["autohide"]) == ("roll", "fade", 0)


def test_motion_is_saved_and_broadcast(client, settings_path):
    with client.websocket_connect("ws://localhost/ws") as ws:
        skip_greeting(ws)
        response = client.post("/api/overlay/motion", json={"transition": "flip", "entrance": "pop", "autohide": 10})
        assert response.json()["transition"] == "flip"
        message = ws.receive_json()
        assert (message["type"], message["entrance"], message["autohide"]) == ("style", "pop", 10)
    saved = Settings(settings_path)
    assert (saved.get("overlay_transition"), saved.get("overlay_entrance"), saved.get("overlay_autohide")) == ("flip", "pop", 10)


@pytest.mark.parametrize(
    "body",
    [
        {"transition": "Roll!", "entrance": "fade", "autohide": 0},
        {"transition": "roll", "entrance": "../x", "autohide": 0},
        {"transition": "roll", "entrance": "fade", "autohide": -1},
        {"transition": "roll", "entrance": "fade", "autohide": 301},
    ],
)
def test_bad_motion_rejected(client, settings_path, body):
    assert client.post("/api/overlay/motion", json=body).status_code == 400
    assert Settings(settings_path).get("overlay_transition") is None


def test_motion_ids_match_overlay():
    """Значения по умолчанию на сервере есть в списках оверлея."""
    script = (ROOT / "overlay" / "motion.js").read_text(encoding="utf-8")
    assert re.search(r'const DEFAULT_TRANSITION = "roll"', script)
    assert re.search(r'const DEFAULT_ENTRANCE = "fade"', script)
    assert '{ id: "roll"' in script and '{ id: "fade"' in script


def test_long_timer_label_rejected(client, settings_path):
    assert client.post("/api/overlay/timer-label", json={"text": "а" * 41}).status_code == 400
    assert Settings(settings_path).get("overlay_timer_label") is None


@pytest.mark.parametrize(
    "body",
    [
        {"text": "а" * 41, "position": "left"},
        {"text": "Маты:", "position": "center"},
        {"text": "Маты:"},
    ],
)
def test_invalid_label_rejected(client, settings_path, body):
    assert client.post("/api/overlay/label", json=body).status_code in (400, 422)
    assert Settings(settings_path).get("overlay_label") is None


def test_version(client):
    from app import SUPPORT_LINKS, __version__

    assert client.get("/api/version").json() == {
        "version": __version__, "support": SUPPORT_LINKS,
    }


def test_support_links_are_valid(client):
    from app import SUPPORT_LINKS

    for link in SUPPORT_LINKS:
        assert link["name"] and link["url"].startswith("https://")
        # QR-код отдаётся вместе со страницей управления.
        res = client.get(f"/control/{link['qr']}")
        assert res.status_code == 200 and res.content.startswith(b"\x89PNG")


# --- обновления ---


@pytest.fixture
def update_client(hub, recognizer, settings, sound, fake_sd, tmp_path, monkeypatch):
    from app import updater as updater_module

    release = {
        "tag_name": "v9.0.0",
        "html_url": "https://github.com/vvallikk/SwearCounter/releases/tag/v9.0.0",
        "body": "",
        "assets": [{"name": "SwearCounter-v9.0.0-windows.zip", "browser_download_url": "https://x/z.zip", "size": 1}],
    }
    monkeypatch.setattr(updater_module, "fetch_releases", lambda: [release])
    updater = updater_module.Updater(settings, install_dir=tmp_path, frozen=False)
    app = create_app(hub, recognizer, settings, sound, updater=updater)
    with TestClient(app, base_url="http://localhost") as client:
        yield client, updater


def test_update_state(client):
    state = client.get("/api/update").json()
    assert state["status"] == "idle" and state["auto"] is True and state["can_install"] is False


def test_update_check_is_broadcast(update_client):
    client, _ = update_client
    with client.websocket_connect("ws://localhost/ws") as ws:
        skip_greeting(ws)
        assert client.post("/api/update/check").json()["latest"] == "9.0.0"
        assert ws.receive_json()["status"] == "checking"
        message = ws.receive_json()
    assert message["type"] == "update" and message["status"] == "available"


def test_update_auto_setting(client, settings_path):
    assert client.post("/api/update/auto", json={"enabled": False}).json()["auto"] is False
    assert Settings(settings_path).get("update_auto") is False


def test_update_install_choice(client, settings_path):
    state = client.post("/api/update/install", json={"enabled": False}).json()
    assert state["auto_install"] is False
    assert Settings(settings_path).get("update_install") is False


def test_update_install_choice_for_release(update_client):
    client, _ = update_client
    client.post("/api/update/check")
    state = client.post("/api/update/install", json={"enabled": False, "version": "9.0.0"}).json()
    assert state["auto_install"] is True and state["auto_install_current"] is False
    stale = client.post("/api/update/install", json={"enabled": True, "version": "8.0.0"})
    assert stale.status_code == 400


def test_update_restart_choice_uses_separate_defaults_and_release_settings(update_client):
    client, _ = update_client
    assert client.get("/api/update").json()["restart_immediately"] is True
    assert client.post("/api/update/restart", json={"enabled": False}).json()["restart_immediately"] is False
    client.post("/api/update/check")
    state = client.post("/api/update/restart", json={"enabled": True, "version": "9.0.0"}).json()
    assert state["restart_immediately"] is False and state["restart_immediately_current"] is True
    assert state["auto_install"] is True
    stale = client.post("/api/update/restart", json={"enabled": True, "version": "8.0.0"})
    assert stale.status_code == 400


def test_update_whatsnew_and_dismiss(update_client, settings_path):
    client, _ = update_client
    assert client.get("/api/update").json()["announce"] is None
    client.post("/api/update/check")
    assert client.get("/api/update").json()["announce"] == "available"
    data = client.get("/api/update/whatsnew").json()
    assert data["new"]["version"] == "9.0.0" and data["history"][0]["version"] == "9.0.0"
    assert client.post("/api/update/dismiss", json={"version": "9.0.0"}).json()["announce"] is None
    assert Settings(settings_path).get("update_announced") == "9.0.0"


def test_update_download_needs_exe(update_client):
    client, _ = update_client
    client.post("/api/update/check")
    resp = client.post("/api/update/download")
    assert resp.status_code == 400 and "exe" in resp.json()["detail"]


def test_update_cancel_and_apply_without_download(client):
    assert client.delete("/api/update/download").status_code == 404
    assert client.post("/api/update/apply").status_code == 400


def test_update_apply_restarts(update_client, monkeypatch):
    client, updater = update_client
    calls = []
    monkeypatch.setattr(updater, "apply", lambda **kwargs: calls.append("apply"))
    updater.quit = lambda: calls.append("quit")
    assert client.post("/api/update/apply").status_code == 200
    assert calls == ["apply"]  # выход — чуть позже, после ответа
    deadline = time.monotonic() + 5
    while len(calls) < 2 and time.monotonic() < deadline:
        time.sleep(0.05)
    assert calls == ["apply", "quit"]


@pytest.mark.parametrize(
    "headers",
    [{"Origin": "https://evil.example"}, {"Origin": "http://localhost.evil.example:8765"}, {"Origin": "null"},
     {"Origin": "http://localhost:3000", "Host": "localhost:8765"},
     {"Sec-Fetch-Site": "cross-site"}, {"Sec-Fetch-Site": "same-site"}],
)
def test_foreign_origin_cannot_change_state(client, headers):
    client.post("/api/increment")
    for url in ("/api/reset", "/api/increment", "/api/update/apply"):
        assert client.post(url, headers=headers).status_code == 403
    assert client.get("/api/state", headers=headers).json() == {"count": 1}


@pytest.mark.parametrize(
    "headers",
    [{"Origin": "http://127.0.0.1:8765", "Host": "127.0.0.1:8765"},
     {"Origin": "http://localhost:8766", "Host": "localhost:8766"},
     {"Origin": "http://[::1]:8765", "Host": "[::1]:8765"},
     {"Sec-Fetch-Site": "same-origin"}, {}],
)
def test_own_pages_can_change_state(client, headers):
    assert client.post("/api/increment", headers=headers).status_code == 200
    assert client.get("/api/state").json() == {"count": 1}


# --- списки слов ---


@pytest.fixture
def word_lists(settings, tmp_path, monkeypatch):
    from app import profanity
    from app.wordlists import WordLists

    monkeypatch.setattr(profanity, "_roots", ())
    monkeypatch.setattr(profanity, "_source", None)
    bundled = tmp_path / "bundled"
    bundled.mkdir()
    (bundled / "swears.txt").write_text("# Название: Маты (18+)\nбля\n", encoding="utf-8")
    (bundled / "parasites.txt").write_text("# Название: Слова-паразиты\nкороче\nтипа\n", encoding="utf-8")
    lists = WordLists(settings, tmp_path / "wordlists", bundled)
    lists.prepare()
    return lists


@pytest.fixture
def words_client(hub, recognizer, settings, sound, fake_sd, word_lists):
    app = create_app(hub, recognizer, settings, sound, word_lists=word_lists)
    with TestClient(app, base_url="http://localhost") as client:
        yield client


def test_words_state(words_client):
    assert words_client.get("/api/words").json() == {
        "lists": [
            {"id": "parasites.txt", "name": "Слова-паразиты", "words": 2},
            {"id": "swears.txt", "name": "Маты (18+)", "words": 1},
        ],
        "active": "swears.txt",
    }


def test_select_word_list(words_client, settings_path):
    from app.profanity import count_profanity

    r = words_client.post("/api/words/active", json={"id": "parasites.txt"})
    assert r.status_code == 200
    assert r.json()["active"] == "parasites.txt"
    assert Settings(settings_path).get("word_list") == "parasites.txt"
    assert count_profanity("короче бля") == 1


@pytest.mark.parametrize("bad", ["нет.txt", "../settings.json"])
def test_select_unknown_word_list(words_client, bad):
    assert words_client.post("/api/words/active", json={"id": bad}).status_code == 404
    assert words_client.get("/api/words").json()["active"] == "swears.txt"


def test_open_word_list_and_folder(words_client, word_lists, monkeypatch):
    opened = []
    monkeypatch.setattr("os.startfile", opened.append, raising=False)
    assert words_client.post("/api/words/open", json={"id": "swears.txt"}).status_code == 200
    assert words_client.post("/api/words/open", json={}).status_code == 200
    assert opened == [word_lists.directory / "swears.txt", word_lists.directory]


def test_open_unknown_word_list(words_client, monkeypatch):
    opened = []
    monkeypatch.setattr("os.startfile", opened.append, raising=False)
    assert words_client.post("/api/words/open", json={"id": "../counter.json"}).status_code == 404
    assert opened == []


def test_open_word_list_error(words_client, monkeypatch):
    def fail(path):
        raise OSError("нет редактора")

    monkeypatch.setattr("os.startfile", fail, raising=False)
    assert words_client.post("/api/words/open", json={}).status_code == 500


def test_words_api_absent_without_word_lists(client):
    assert client.get("/api/words").status_code == 404


def test_foreign_origin_cannot_switch_word_list(words_client):
    r = words_client.post("/api/words/active", json={"id": "parasites.txt"}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403
    assert words_client.get("/api/words").json()["active"] == "swears.txt"


@pytest.mark.parametrize("url", ["/control/", "/control/control.js", "/overlay/", "/overlay/presets.js"])
def test_pages_revalidated_not_cached(client, url):
    # После обновления программы браузер не должен брать старые скрипты из кеша.
    r = client.get(url)
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-cache"
    assert client.get(url, headers={"If-None-Match": r.headers["etag"]}).status_code == 304


# --- обязательное обновление ---


@pytest.fixture
def locked_client(hub, recognizer, settings, sound, fake_sd, tmp_path):
    from app import updater as updater_module

    updater = updater_module.Updater(settings, install_dir=tmp_path, frozen=True, current="0.2.0")
    updater.info = {"latest": "9.0.0", "url": "https://x/z.zip", "size": 1, "notes": "", "html_url": "", "force": True}
    updater.status = "available"
    app = create_app(hub, recognizer, settings, sound, updater=updater)
    with TestClient(app, base_url="http://localhost") as client:
        yield client, updater


def test_forced_update_blocks_counting_and_changes(locked_client, hub):
    client, _ = locked_client
    assert client.get("/api/update").json()["locked"] is True
    before = hub.counter.value
    resp = client.post("/api/increment")
    assert resp.status_code == 423 and "обязательное" in resp.json()["detail"]
    assert client.post("/api/reset").status_code == 423
    assert client.post("/api/overlay/preset", json={"preset": "neon"}).status_code == 423
    assert client.portal.call(hub.increment, 3) == before  # распознанные слова тоже не считаются
    assert hub.counter.value == before
    # Читать можно, оверлей работает.
    assert client.get("/api/state").status_code == 200
    assert client.get("/overlay/").status_code == 200


def test_forced_update_leaves_update_api_open(locked_client, monkeypatch):
    from app import updater as updater_module

    client, _ = locked_client
    assert client.post("/api/update/auto", json={"enabled": False}).status_code == 200
    assert client.delete("/api/update/download").status_code == 404
    # Обязательный релиз сняли (или пометку убрали) — проверка снимает блокировку.
    monkeypatch.setattr(updater_module, "fetch_releases", lambda: [])
    assert client.post("/api/update/check").json()["locked"] is False
    assert client.post("/api/increment").status_code == 200


def test_unlocked_after_forced_info_cleared(locked_client, hub):
    client, updater = locked_client
    updater.info = None
    assert client.post("/api/increment").status_code == 200


# --- предпросмотр оверлея ---


def test_open_overlay_in_browser(client, monkeypatch):
    from app import server

    opened = []
    monkeypatch.setattr(server.webbrowser, "open", opened.append)
    r = client.post("/api/overlay/open")
    assert r.status_code == 200
    assert opened == ["http://localhost/overlay/"] and r.json() == {"url": opened[0]}


@pytest.mark.parametrize(
    ("show", "expected"),
    [("timer", "http://localhost/overlay/?show=timer"), ("goal", "http://localhost/overlay/?show=goal"),
     ("words", "http://localhost/overlay/?show=words"),
     ("x&evil=1", "http://localhost/overlay/")],
)
def test_open_overlay_separate_source(client, monkeypatch, show, expected):
    """Таймер и цель открываются отдельным источником; произвольное значение show игнорируется."""
    from app import server

    opened = []
    monkeypatch.setattr(server.webbrowser, "open", opened.append)
    assert client.post("/api/overlay/open", params={"show": show}).status_code == 200
    assert opened == [expected]


@pytest.mark.parametrize("host", ["evil.example", "evil.example:8765", "localhost.evil.example", ""])
def test_foreign_host_is_rejected(client, host):
    """DNS rebinding: чужой сайт указывает свой домен на 127.0.0.1, но Host у запроса — его."""
    for method, url in (("get", "/api/state"), ("post", "/api/increment"), ("get", "/control/")):
        res = client.request(method, url, headers={"Host": host})
        assert res.status_code == 400
    assert client.get("/api/state").json() == {"count": 0}


@pytest.mark.parametrize("host", ["localhost:8765", "127.0.0.1:8765", "[::1]:8765", "LOCALHOST"])
def test_local_host_is_allowed(client, host):
    assert client.get("/api/state", headers={"Host": host}).status_code == 200


@pytest.mark.parametrize(
    "headers",
    [{"Origin": "https://evil.example"}, {"Origin": "null"}, {"Host": "evil.example"}],
)
def test_ws_rejects_foreign_pages(client, headers):
    from starlette.websockets import WebSocketDisconnect

    with pytest.raises(WebSocketDisconnect) as e, client.websocket_connect("ws://localhost/ws", headers=headers) as ws:
        ws.receive_json()
    assert e.value.code == 1008


@pytest.mark.parametrize("headers", [{}, {"Origin": "http://localhost:8765"}, {"Origin": "http://127.0.0.1:8765"}])
def test_ws_accepts_own_pages_and_obs(client, headers):
    with client.websocket_connect("ws://localhost/ws", headers=headers) as ws:
        assert ws.receive_json()["type"] == "state"


# --- автозапуск ---


def test_autostart_defaults(client):
    data = client.get("/api/autostart").json()
    assert (data["windows"], data["obs"], data["stream"], data["obs_port"]) == (False, "off", "off", 4455)


def test_autostart_saves_settings_and_registry(client, settings_path, run_key):
    resp = client.post(
        "/api/autostart",
        json={"windows": False, "obs": "launch", "stream": "notify", "obs_port": 4456, "obs_password": "secret"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["obs"] == "launch" and data["stream"] == "notify" and data["obs_port"] == 4456
    assert data["has_password"] and "secret" not in resp.text
    assert run_key.value.endswith("--watch")
    saved = Settings(settings_path)
    assert saved.get("obs_ws_password") == "secret"

    # Без пароля в запросе сохранённый остаётся.
    client.post("/api/autostart", json={"windows": True, "obs": "off", "stream": "off", "obs_port": 4456})
    assert Settings(settings_path).get("obs_ws_password") == "secret"
    assert run_key.value.endswith("--autostart")


@pytest.mark.parametrize(
    "body",
    [
        {"windows": False, "obs": "maybe", "stream": "off", "obs_port": 4455},
        {"windows": False, "obs": "off", "stream": "off", "obs_port": 70000},
    ],
)
def test_autostart_rejects_bad_values(client, body, run_key):
    assert client.post("/api/autostart", json=body).status_code == 400
    assert run_key.value is None


def test_autostart_registry_error_restores_settings(client, settings, run_key):
    run_key.fail = PermissionError("Отказано в доступе")
    resp = client.post("/api/autostart", json={"windows": True, "obs": "off", "stream": "off", "obs_port": 4455})
    assert resp.status_code == 500
    assert "реестр" in resp.json()["detail"]
    assert client.get("/api/autostart").json()["windows"] is False


def test_obs_check_uses_saved_password(client, settings, monkeypatch):
    calls = []

    def fake_check(port, password):
        calls.append((port, password))
        return True

    monkeypatch.setattr(server.obs, "check", fake_check)
    settings.set("obs_ws_password", "saved")
    assert client.post("/api/autostart/obs-check", json={"obs_port": 4455}).json() == {"streaming": True}
    client.post("/api/autostart/obs-check", json={"obs_port": 4460, "obs_password": "typed"})
    assert calls == [(4455, "saved"), (4460, "typed")]


def test_obs_check_error(client, monkeypatch):
    def fake_check(port, password):
        raise server.obs.ObsError("OBS не отвечает")

    monkeypatch.setattr(server.obs, "check", fake_check)
    resp = client.post("/api/autostart/obs-check", json={"obs_port": 4455})
    assert resp.status_code == 400
    assert resp.json()["detail"] == "OBS не отвечает"


# --- таймер «без мата» ---

def test_api_timer(client):
    state = client.get("/api/timer").json()
    assert set(state) == {"elapsed", "record", "running"}
    assert state["running"] is True


def test_timer_broadcast_after_increment_and_reset(client):
    with client.websocket_connect("ws://localhost/ws") as ws:
        greeting = skip_greeting(ws)
        assert greeting[2]["type"] == "timer"
        client.post("/api/increment")
        assert ws.receive_json()["type"] == "increment"
        message = ws.receive_json()
        assert (message["type"], message["elapsed"], message["running"]) == ("timer", 0.0, True)
        client.post("/api/reset")
        assert ws.receive_json()["type"] == "state"
        assert ws.receive_json() == {"type": "timer", "elapsed": 0.0, "record": 0.0, "running": True}


# --- язык интерфейса ---


def test_ui_language(client, settings, monkeypatch):
    from app import i18n

    monkeypatch.setattr(i18n, "system_language", lambda: i18n.EN)
    assert client.get("/api/ui-language").json() == {"language": "en"}
    calls = []
    client.app.state.on_ui_language = lambda: calls.append(i18n.language(settings))
    assert client.post("/api/ui-language", json={"language": "ru"}).json() == {"language": "ru"}
    assert settings.get(i18n.SETTING) == "ru"
    assert calls == ["ru"]  # трей и заголовок окна переводятся сразу
    assert client.get("/api/ui-language").json() == {"language": "ru"}
    assert client.post("/api/ui-language", json={"language": "de"}).status_code == 400


def test_ui_language_open_during_forced_update(locked_client):
    client, _ = locked_client
    assert client.post("/api/ui-language", json={"language": "en"}).status_code == 200


# --- облачные модели: API-ключи ---

CLOUD = "cloud-deepgram-nova-2-ru"


def test_speech_lists_cloud_models_without_keys(client):
    data = client.get("/api/speech").json()
    model = next(m for m in data["models"] if m["id"] == CLOUD)
    assert model["cloud"] is True
    assert model["has_key"] is False
    assert data["providers"]["deepgram"]["has_key"] is False
    assert {"openai", "groq", "deepgram", "elevenlabs"} <= set(data["providers"])


def test_cloud_key_is_saved_and_never_returned(client, settings):
    response = client.put("/api/speech/cloud-key", json={"provider": "deepgram", "key": "  secret-key-123  "})
    assert response.status_code == 200
    assert settings.get("cloud_keys") == {"deepgram": "secret-key-123"}
    assert response.json()["providers"]["deepgram"]["has_key"] is True
    assert "secret-key-123" not in response.text
    assert "secret-key-123" not in client.get("/api/speech").text
    model = next(m for m in response.json()["models"] if m["id"] == CLOUD)
    assert model["has_key"] is True


@pytest.mark.parametrize("key", ["", "   ", "два слова", "ключ-по-русски", "a\nb", "x" * 600])
def test_bad_cloud_key_is_rejected(client, settings, key):
    response = client.put("/api/speech/cloud-key", json={"provider": "deepgram", "key": key})
    assert response.status_code == 400
    assert settings.get("cloud_keys") is None


def test_unknown_provider_key(client):
    assert client.put("/api/speech/cloud-key", json={"provider": "нет", "key": "abc"}).status_code == 404
    assert client.delete("/api/speech/cloud-key/нет").status_code == 404


def test_cloud_key_delete(client, settings):
    client.put("/api/speech/cloud-key", json={"provider": "openai", "key": "k1"})
    client.put("/api/speech/cloud-key", json={"provider": "groq", "key": "k2"})
    response = client.delete("/api/speech/cloud-key/openai")
    assert response.json()["providers"]["openai"]["has_key"] is False
    assert settings.get("cloud_keys") == {"groq": "k2"}


def test_key_change_restarts_the_selected_cloud_model(client, recognizer, models_dir):
    (models_dir / CLOUD).mkdir()
    recognizer.model_path = models_dir / CLOUD
    client.put("/api/speech/cloud-key", json={"provider": "deepgram", "key": "k"})
    assert ("set_model", models_dir / CLOUD) in recognizer.calls
    recognizer.calls.clear()
    client.delete("/api/speech/cloud-key/deepgram")
    assert ("set_model", models_dir / CLOUD) in recognizer.calls


def test_key_of_other_provider_keeps_the_model_running(client, recognizer):
    client.put("/api/speech/cloud-key", json={"provider": "openai", "key": "k"})
    assert not any(call[0] == "set_model" for call in recognizer.calls)


def test_foreign_site_cannot_set_cloud_key(client, settings):
    response = client.put(
        "/api/speech/cloud-key",
        json={"provider": "openai", "key": "k"},
        headers={"Origin": "https://evil.example"},
    )
    assert response.status_code == 403
    assert settings.get("cloud_keys") is None

def test_scene_effects_per_theme(client, settings_path):
    url = "/api/overlay/scene"
    with client.websocket_connect("ws://localhost/ws") as ws:
        skip_greeting(ws)
        assert client.post(url, json={"preset": "classic", "effect": "none"}).is_success
        assert ws.receive_json()["scenes"] == {"classic": "none"}
    state = client.post(url, json={"preset": "neon", "effect": "sparks"}).json()
    assert state["scenes"] == {"classic": "none", "neon": "sparks"}
    assert state["transition"] == "roll"
    assert Settings(settings_path).get("overlay_scenes") == state["scenes"]
    reset = client.post(url, json={"preset": "neon", "effect": "default"})
    assert reset.json()["scenes"] == {"classic": "none"}
    for preset, effect in [("../bad", "none"), ("classic", "invalid")]:
        assert client.post(url, json={"preset": preset, "effect": effect}).status_code == 400
    assert client.get("/api/overlay").json()["scenes"] == {"classic": "none"}


def test_scene_winter_window(client, event_day):
    url = "/api/overlay/scene"
    for effect in ("snowburst", "aurora", "festive"):
        body = {"preset": "classic", "effect": effect}
        event_day(date(2027, 1, 14))
        assert client.post(url, json=body).json()["scenes"]["classic"] == effect
        event_day(date(2027, 1, 15))
        assert "scenes" not in client.get("/api/overlay").json()
        assert client.post(url, json=body).status_code == 400
        event_day(date(2027, 12, 14))
        assert client.get("/api/overlay").json()["scenes"]["classic"] == effect
