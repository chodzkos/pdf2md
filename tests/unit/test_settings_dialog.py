"""Testy dialogu ustawień GUI: dropdown modeli Ollamy i utrwalanie wyboru.

Uruchamiane na platformie Qt 'offscreen'. Jeśli Qt nie da się zainicjować (brak bibliotek
systemowych), testy są pomijane — nie wywalają CI.
"""

from __future__ import annotations

import json
import os
import tomllib
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)

from PySide6.QtWidgets import QApplication

from pdf2md.core import config
from pdf2md.gui import settings_dialog as sd
from pdf2md.gui.settings_dialog import SettingsDialog

pytestmark = pytest.mark.gui


@pytest.fixture(scope="module")
def qapp() -> QApplication:
    try:
        app = QApplication.instance() or QApplication([])
    except Exception as exc:  # pragma: no cover - środowisko bez Qt
        pytest.skip(f"Qt niedostępne: {exc}")
    return app


@pytest.fixture()
def isolated_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    config_dir = tmp_path / "config"
    config_file = config_dir / "config.toml"
    monkeypatch.setattr(config, "_CONFIG_DIR", config_dir)
    monkeypatch.setattr(config, "_CONFIG_FILE", config_file)
    monkeypatch.setattr(config, "_settings_cache", None)
    return config_file


def _mock_ollama_tags(monkeypatch: pytest.MonkeyPatch, models: list[str]) -> None:
    body = json.dumps({"models": [{"name": m} for m in models]}).encode()

    class _Resp:
        def __enter__(self) -> _Resp:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def read(self) -> bytes:
            return body

    monkeypatch.setattr(sd.urllib.request, "urlopen", lambda url, timeout=None: _Resp())


def test_construction_does_not_fetch_models_over_http(
    qapp: QApplication, isolated_config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Konstrukcja dialogu NIE robi requestu HTTP — dropdown ma tylko bieżący model z configu."""

    def forbidden(url: object, timeout: object = None) -> object:
        raise AssertionError("brak requestu HTTP oczekiwany przy konstrukcji dialogu")

    monkeypatch.setattr(sd.urllib.request, "urlopen", forbidden)

    dialog = SettingsDialog()
    try:
        items = [dialog._ollama_model.itemText(i) for i in range(dialog._ollama_model.count())]
        # tylko model z configu (qwen3:14b) — bez listy pobieranej z serwera
        assert items == ["qwen3:14b"]
        assert dialog._ollama_model.currentText() == "qwen3:14b"
    finally:
        dialog.deleteLater()


def test_detect_populates_models_and_reselects_current(
    qapp: QApplication, isolated_config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Slot po wątku „Wykryj modele" wypełnia listę i re-zaznacza model z configu; przycisk wraca."""
    _mock_ollama_tags(monkeypatch, ["modelA", "qwen3:14b", "modelB"])

    dialog = SettingsDialog()
    try:
        # Symulujemy zakończenie wątku pobierania — wynik _fetch_ollama_models trafia do slotu.
        dialog._on_models_fetched(sd._fetch_ollama_models(dialog._ollama_url.text()))

        items = [dialog._ollama_model.itemText(i) for i in range(dialog._ollama_model.count())]
        assert "modelA" in items
        assert "modelB" in items
        assert dialog._ollama_model.currentText() == "qwen3:14b"
        assert dialog._detect_button.isEnabled() is True
    finally:
        dialog.deleteLater()


def test_model_choice_saved_and_survives_reload(
    qapp: QApplication, isolated_config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Wybór modelu zapisuje config.ollama_model i przetrwa przeładowanie configu z dysku."""
    _mock_ollama_tags(monkeypatch, ["qwen2.5:14b", "llama3:8b"])

    dialog = SettingsDialog()
    try:
        dialog._select_ollama_model("llama3:8b")
        dialog._on_ok()  # _settings_from_fields + save_settings
    finally:
        dialog.deleteLater()

    assert isolated_config.exists()
    # przeładuj config z dysku (wyczyść cache)
    monkeypatch.setattr(config, "_settings_cache", None)
    reloaded = config.get_settings()
    assert reloaded.ollama_model == "llama3:8b"


# --- #158: okno Ustawień nie utrwala pól wypełnionych ze środowiska -------------------------

_FAKE_ENV_KEY = "TEST-srodowisko-0000"
_FAKE_FILE_KEY = "TEST-plik-1111"
_FAKE_NEW_KEY = "TEST-zmiana-2222"


@pytest.fixture()
def env_overrides(isolated_config: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Plik ze starym kluczem i silnikiem; środowisko przesłania klucze, silnik i urządzenie."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PDF2MD_DEV", raising=False)
    monkeypatch.delenv("OLLAMA_MODEL", raising=False)
    monkeypatch.delenv("DEFAULT_LANGUAGE", raising=False)
    monkeypatch.setattr(SettingsDialog, "_cuda_available", lambda self: False)
    isolated_config.parent.mkdir(parents=True)
    isolated_config.write_text(
        f'[conversion]\ndefault_engine = "marker"\n'
        f'[api_keys]\nopenai_api_key = "{_FAKE_FILE_KEY}"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("OPENAI_API_KEY", f"  {_FAKE_ENV_KEY}  ")  # dialog przycina spacje
    monkeypatch.setenv("GEMINI_API_KEY", _FAKE_ENV_KEY)
    monkeypatch.setenv("DEFAULT_ENGINE", "silnik-spoza-listy")  # combo pokaże inną pozycję
    monkeypatch.setenv("DOCLING_DEVICE", "cpu")
    monkeypatch.setenv("OLLAMA_URL", "http://localhost:11999")
    return isolated_config


def _saved(path: Path) -> dict[str, dict[str, object]]:
    return tomllib.loads(path.read_text(encoding="utf-8"))


def test_ok_does_not_persist_unedited_env_fields(qapp: QApplication, env_overrides: Path) -> None:
    dialog = SettingsDialog()
    try:
        dialog._select_ollama_model("llama3:8b")  # jedyna jawna zmiana
        dialog._on_ok()
    finally:
        dialog.deleteLater()

    saved = _saved(env_overrides)
    assert saved["llm"]["ollama_model"] == "llama3:8b"
    assert saved["llm"]["ollama_url"] == "http://localhost:11434"
    assert saved["api_keys"]["openai_api_key"] == _FAKE_FILE_KEY
    assert saved["api_keys"]["gemini_api_key"] == ""
    assert saved["conversion"]["default_engine"] == "marker"
    assert saved["docling"]["docling_device"] == "auto"
    assert _FAKE_ENV_KEY not in env_overrides.read_text(encoding="utf-8")


def test_explicit_edits_are_saved_despite_env(qapp: QApplication, env_overrides: Path) -> None:
    dialog = SettingsDialog()
    try:
        dialog._openai_key.setText(f" {_FAKE_NEW_KEY} ")
        dialog._set_combo_value(dialog._docling_device, "cuda")
        dialog._default_language.setText("eng")
        dialog._on_ok()
        # Drugi zapis bez zmian niczego nie cofa i niczego nie dokłada.
        assert dialog._commit_settings() is True
    finally:
        dialog.deleteLater()

    saved = _saved(env_overrides)
    assert saved["api_keys"]["openai_api_key"] == _FAKE_NEW_KEY
    assert saved["api_keys"]["gemini_api_key"] == ""
    assert saved["docling"]["docling_device"] == "cuda"
    assert saved["conversion"]["default_language"] == "eng"
    assert saved["conversion"]["default_engine"] == "marker"
    assert _FAKE_ENV_KEY not in env_overrides.read_text(encoding="utf-8")


def test_empty_model_after_apply_keeps_saved_model(
    qapp: QApplication, env_overrides: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Puste pole modelu po „Zastosuj" nie cofa zapisanego wyboru do wartości ze środowiska."""
    monkeypatch.setenv("OLLAMA_MODEL", "model-ze-srodowiska:1b")

    dialog = SettingsDialog()
    try:
        dialog._select_ollama_model("llama3:8b")
        assert dialog._commit_settings() is True  # „Zastosuj" bez modalnego komunikatu
        assert _saved(env_overrides)["llm"]["ollama_model"] == "llama3:8b"

        dialog._ollama_model.setEditText("")
        dialog._on_ok()
    finally:
        dialog.deleteLater()

    assert _saved(env_overrides)["llm"]["ollama_model"] == "llama3:8b"


@pytest.mark.parametrize(
    ("clear_before_detect", "expected_text"),
    [(False, "llama3:8b"), (True, "")],
    ids=["wybrany-model", "wyczyszczone-pole"],
)
def test_detect_after_apply_keeps_saved_model(
    qapp: QApplication,
    env_overrides: Path,
    monkeypatch: pytest.MonkeyPatch,
    clear_before_detect: bool,
    expected_text: str,
) -> None:
    """„Wykryj modele" po „Zastosuj" nie podmienia zapisanego wyboru na model ze środowiska."""
    env_model = "model-ze-srodowiska:1b"
    monkeypatch.setenv("OLLAMA_MODEL", env_model)

    dialog = SettingsDialog()
    try:
        assert dialog._ollama_model.currentText() == env_model  # stan początkowy: środowisko

        dialog._ollama_model.setEditText("llama3:8b")
        assert dialog._commit_settings() is True  # „Zastosuj" bez modalnego komunikatu
        assert _saved(env_overrides)["llm"]["ollama_model"] == "llama3:8b"

        if clear_before_detect:
            dialog._ollama_model.setEditText("")
        # Udane wykrycie: wybrany model nie jest pierwszy, modelu ze środowiska nie ma na liście.
        dialog._on_models_fetched(["modelA", "llama3:8b", "modelB"])
        text_after_detect = dialog._ollama_model.currentText()

        dialog._on_ok()  # bez żadnego wyboru w combo
    finally:
        dialog.deleteLater()

    assert _saved(env_overrides)["llm"]["ollama_model"] == "llama3:8b"
    assert text_after_detect == expected_text
