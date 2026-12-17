"""Dostawca LLM ``local``: własny serwer zgodny z API OpenAI (llama.cpp, llama-swap, vLLM…).

Klient HTTP na bibliotece standardowej — bez SDK ``openai`` i bez kluczy chmury:

* dostępność = odpowiedź ``GET {adres}/models`` (adres kończy się na ``/v1``);
* korekta i post-processing = ``POST {adres}/chat/completions`` (``stream: false``).

Zasady bezpieczeństwa i lokalności:

* pusty ``local_llm_url`` = dostawca wyłączony: żadnego połączenia, ``is_available() == False``;
* dostawca jest używany tylko wskazany wprost (``--llm local``, profil) — nigdy jako zapasowy
  i nigdy wybierany automatycznie (``auto_select = False``);
* opcjonalny klucz (``local_llm_api_key``) jest osobny — nie jest brany z ``openai_api_key``;
  trafia wyłącznie do nagłówka ``Authorization`` i nigdy do komunikatów ani ``--json``;
* bez przekierowań (klucz nie może trafić pod inny adres) i bez serwera proxy ze zmiennych
  środowiskowych (treść idzie wprost pod skonfigurowany adres).
"""

from __future__ import annotations

import ipaddress
import json
import urllib.error
import urllib.request
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from loguru import logger

from pdf2md.core.config import get_settings
from pdf2md.core.prompts import POST_PROCESSING_PROMPT
from pdf2md.llm.base import LLMProvider, LLMResult
from pdf2md.llm.base_mixin import PostprocessMixin

PROVIDER_KEY = "local"

_ALLOWED_SCHEMES = frozenset({"http", "https"})
#: Limit czasu sondy dostępności (``GET /models``) — krótszy niż limit odpowiedzi modelu.
PROBE_TIMEOUT_S = 5.0
#: Górny limit odczytu odpowiedzi (bajty) — ochrona pamięci przed ogromną odpowiedzią.
MAX_RESPONSE_BYTES = 16_000_000
#: Ile znaków treści błędu HTTP pokazujemy w komunikacie.
_ERROR_DETAIL_CHARS = 300
_INVALID_URL = "(niepoprawny adres)"


class LocalLLMError(RuntimeError):
    """Błąd serwera ``local``: brak odpowiedzi, błąd HTTP, limit czasu albo pusta odpowiedź."""


def normalize_base_url(url: str) -> str:
    """Adres bazowy API: bez końcowego ``/``, zakończony ``/v1`` (dopisywany, gdy go brak)."""
    base = url.strip().rstrip("/")
    if not base:
        return ""
    return base if base.endswith("/v1") else f"{base}/v1"


def public_url(url: str) -> str:
    """Adres do komunikatów i ``--json``: bez danych logowania, parametrów i fragmentu."""
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        port = parts.port
    except ValueError:
        return _INVALID_URL
    if not parts.scheme or not host:
        return _INVALID_URL
    if ":" in host:  # IPv6
        host = f"[{host}]"
    netloc = f"{host}:{port}" if port else host
    return urlunsplit((parts.scheme, netloc, parts.path, "", ""))


def is_loopback_url(url: str) -> bool:
    """Czy adres wskazuje na ten komputer (``localhost``/``127.0.0.0/8``/``::1``) — bez DNS.

    Służy do decyzji, czy wolno sondować serwer domyślnie (``doctor``, ``list-llm``).
    Nazwa hosta inna niż ``localhost`` NIE jest rozwiązywana — liczy się zapis w configu.
    """
    try:
        host = (urlsplit(url).hostname or "").lower()
    except ValueError:
        return False
    if not host:
        return False
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class _RefuseRedirect(urllib.request.HTTPRedirectHandler):
    """Przekierowanie = błąd HTTP (3xx), a nie ponowienie żądania z kluczem pod innym adresem."""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        return None


def _build_opener() -> urllib.request.OpenerDirector:
    """Opener bez proxy ze zmiennych środowiskowych i bez podążania za przekierowaniami."""
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), _RefuseRedirect())


class LocalOpenAIProvider(PostprocessMixin, LLMProvider):
    """Dostawca LLM korzystający z własnego serwera zgodnego z OpenAI (``/v1``)."""

    key = PROVIDER_KEY
    name = "Lokalny endpoint (API zgodne z OpenAI)"
    description = (
        "Własny serwer /v1/chat/completions (llama.cpp, llama-swap, vLLM) — adres, model "
        "i opcjonalny klucz z configu [local_llm]; tylko wskazany wprost."
    )
    requires_api_key = False
    #: Brak wbudowanego modelu: nie zgadujemy, co jest na serwerze (``local_llm_model``
    #: albo ``--llm-model``/``llm_cleanup.model``).
    default_model = ""
    #: Nigdy nie wybierany automatycznie („pierwszy dostępny”), wyłącznie wskazany wprost.
    auto_select = False

    # ── konfiguracja ────────────────────────────────────────────────────────

    def _settings_model(self) -> str | None:
        return get_settings().local_llm_model

    def _base_url(self) -> str:
        return normalize_base_url(get_settings().local_llm_url)

    def _timeout(self) -> float:
        return float(get_settings().local_llm_timeout)

    def _api_key(self) -> str:
        return get_settings().local_llm_api_key.strip()

    def _public_endpoint(self) -> str | None:
        """Adres serwera do ``doctor``/komunikatów — bez parametrów; ``None`` = brak adresu."""
        base = self._base_url()
        return public_url(base) if base else None

    def configured(self) -> bool:
        """Czy podano adres serwera (bez połączenia)."""
        return bool(self._base_url())

    def config_problem(self, *, require_model: bool = True) -> str | None:
        """Powód, dla którego dostawca nie zadziała, wykryty BEZ połączenia; ``None`` = OK."""
        base = self._base_url()
        if not base:
            return "nie skonfigurowano adresu (ustaw local_llm_url, np. http://localhost:8080/v1)"
        if urlsplit(base).scheme.lower() not in _ALLOWED_SCHEMES:
            return f"niedozwolony schemat adresu {public_url(base)} (tylko http/https)"
        if require_model and not self._resolve_model():
            return "nie wskazano modelu (ustaw local_llm_model albo podaj --llm-model)"
        return None

    # ── HTTP ────────────────────────────────────────────────────────────────

    def _request(
        self, method: str, path: str, payload: dict[str, Any] | None, timeout: float
    ) -> Any:
        """Jedno żądanie JSON do serwera; każdy problem → ``LocalLLMError`` bez sekretów."""
        url = f"{self._base_url()}{path}"
        shown = public_url(url)
        headers = {"Accept": "application/json"}
        data: bytes | None = None
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        api_key = self._api_key()
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        timeout_message = f"serwer {shown} nie odpowiedział w limicie czasu {timeout:g} s"
        try:
            with _build_opener().open(request, timeout=timeout) as response:
                body = response.read(MAX_RESPONSE_BYTES + 1)
        except urllib.error.HTTPError as exc:
            detail = self._scrub(self._error_body(exc))[:_ERROR_DETAIL_CHARS].strip()
            suffix = f": {detail}" if detail else ""
            raise LocalLLMError(f"serwer {shown} zwrócił HTTP {exc.code}{suffix}") from None
        except TimeoutError:
            raise LocalLLMError(timeout_message) from None
        except urllib.error.URLError as exc:
            if isinstance(exc.reason, TimeoutError):
                raise LocalLLMError(timeout_message) from None
            reason = self._scrub(str(exc.reason))
            raise LocalLLMError(f"serwer {shown} jest nieosiągalny: {reason}") from None
        except OSError as exc:
            reason = self._scrub(str(exc))
            raise LocalLLMError(f"serwer {shown}: błąd połączenia: {reason}") from None
        if len(body) > MAX_RESPONSE_BYTES:
            raise LocalLLMError(f"serwer {shown}: odpowiedź przekracza {MAX_RESPONSE_BYTES} B")
        try:
            return json.loads(body.decode("utf-8"))
        except ValueError:  # także UnicodeDecodeError
            raise LocalLLMError(f"serwer {shown}: odpowiedź nie jest poprawnym JSON") from None

    @staticmethod
    def _error_body(exc: urllib.error.HTTPError) -> str:
        """Początek treści odpowiedzi z błędem HTTP; nieczytelna treść → pusty tekst."""
        try:
            return str(exc.read(_ERROR_DETAIL_CHARS * 4).decode("utf-8", errors="replace"))
        except Exception:
            return ""

    def _scrub(self, text: str) -> str:
        """Usuwa klucz z tekstu pochodzącego od serwera (gdyby go odesłał)."""
        api_key = self._api_key()
        return text.replace(api_key, "***") if api_key else text

    # ── dostępność ──────────────────────────────────────────────────────────

    def list_models(self) -> list[str]:
        """Identyfikatory modeli z ``GET /models``; rzuca ``LocalLLMError`` przy błędzie.

        Bez adresu nie otwiera połączenia. Model nie musi być ustawiony (``doctor``).
        """
        problem = self.config_problem(require_model=False)
        if problem is not None:
            raise LocalLLMError(problem)
        data = self._request("GET", "/models", None, min(PROBE_TIMEOUT_S, self._timeout()))
        if not isinstance(data, dict):
            raise LocalLLMError("serwer zwrócił /models w nieznanym formacie (oczekiwano obiektu)")
        entries = data.get("data")
        if not isinstance(entries, list):
            raise LocalLLMError("serwer zwrócił /models bez listy „data” (to nie API OpenAI?)")
        models: list[str] = []
        for entry in entries:
            ident = entry.get("id") if isinstance(entry, dict) else None
            if isinstance(ident, str) and ident:
                models.append(ident)
        return models

    def availability_error(self) -> str | None:
        """``None`` = dostawca gotowy; inaczej czytelny powód (bez sekretów).

        Bez adresu albo modelu nie otwiera żadnego połączenia. Z adresem i modelem wykonuje
        jedno ``GET /models``. Model nieobecny na liście NIE blokuje (llama.cpp ignoruje nazwę
        modelu i podaje własny alias) — tę różnicę pokazuje ``doctor``.
        """
        problem = self.config_problem()
        if problem is not None:
            return problem
        try:
            self.list_models()
        except LocalLLMError as exc:
            return str(exc)
        return None

    def is_available(self) -> bool:
        """True, gdy adres i model są ustawione, a serwer odpowiada na ``GET /models``."""
        return self.availability_error() is None

    def probe_allowed_by_default(self) -> bool:
        """Czy diagnostyka (``doctor``, ``list-llm``) może sama sondować serwer.

        Tylko adres pętli zwrotnej. Adres w sieci sondujemy wyłącznie na wyraźne żądanie
        (``doctor --probe-remote``) albo przy faktycznym użyciu (``--llm local``).
        """
        return is_loopback_url(self._base_url())

    def report(self, *, probe: bool) -> dict[str, Any]:
        """Stan dostawcy dla ``doctor`` — bez sekretów; ``probe=False`` = żadnego połączenia.

        Klucze: ``configured``, ``endpoint``, ``model``, ``api_key`` (bool), ``checked``,
        ``available`` (bool | None), ``models`` (lista), ``model_present`` (bool | None),
        ``error`` (str | None).
        """
        model = self._resolve_model() or None
        data: dict[str, Any] = {
            "configured": self.configured(),
            "endpoint": self._public_endpoint(),
            "model": model,
            "api_key": bool(self._api_key()),
            "checked": False,
            "available": None,
            "models": [],
            "model_present": None,
            "error": None,
        }
        problem = self.config_problem(require_model=False)
        if problem is not None:
            data["available"] = False
            data["error"] = problem
            return data
        if not probe:
            return data
        data["checked"] = True
        try:
            models = sorted(self.list_models())
        except LocalLLMError as exc:
            data["available"] = False
            data["error"] = str(exc)
            return data
        data["available"] = True
        data["models"] = models
        if model is not None:
            data["model_present"] = model in models
        return data

    # ── wywołania modelu ────────────────────────────────────────────────────

    def _chat(self, messages: list[dict[str, str]], temperature: float | None) -> str:
        problem = self.config_problem()
        if problem is not None:
            raise LocalLLMError(problem)
        model = self._resolve_model()
        payload: dict[str, Any] = {"model": model, "messages": messages, "stream": False}
        if temperature is not None:
            payload["temperature"] = temperature
        data = self._request("POST", "/chat/completions", payload, self._timeout())
        return self._content(data, model)

    @staticmethod
    def _content(data: Any, model: str) -> str:
        """Treść pierwszej odpowiedzi; każda niepewna odpowiedź → ``LocalLLMError``.

        Odrzucane są: odpowiedź ucięta limitem tokenów (``finish_reason: length``) albo
        przerwana filtrem treści (``finish_reason: content_filter``), część
        tekstowa bez napisu (``text: null``, liczba, brak pola, część niebędąca obiektem) oraz
        odpowiedź bez użytecznego tekstu. Błąd sprawia, że plik jest nieudany, a istniejący
        wynik konwersji nie zostaje nadpisany częściowym, zniekształconym ani pustym tekstem.
        """
        choices = data.get("choices") if isinstance(data, dict) else None
        first = choices[0] if isinstance(choices, list) and choices else None
        if isinstance(first, dict) and first.get("finish_reason") == "length":
            raise LocalLLMError(
                f"odpowiedź modelu {model} ucięta limitem tokenów "
                "(odrzucona — zwiększ limit odpowiedzi serwera)"
            )
        if isinstance(first, dict) and first.get("finish_reason") == "content_filter":
            raise LocalLLMError(
                f"odpowiedź modelu {model} przerwana filtrem treści "
                "(finish_reason: content_filter, odrzucona)"
            )
        message = first.get("message") if isinstance(first, dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if isinstance(content, list):  # treść jako lista części {"type": "text", "text": …}
            content = LocalOpenAIProvider._join_text_parts(content, model)
        if not isinstance(content, str) or not content.strip():
            raise LocalLLMError(f"model {model} zwrócił pustą odpowiedź (odrzucona)")
        return content

    @staticmethod
    def _join_text_parts(parts: list[Any], model: str) -> str:
        """Skleja części ``{"type": "text", "text": "…"}``; nietekstowe (np. obraz) pomija.

        Część tekstowa (``type`` równe ``text`` albo brak ``type``) musi mieć ``text`` typu
        ``str`` — inaczej cała odpowiedź jest odrzucana (nigdy ``str(None)`` w wyniku).
        """
        texts: list[str] = []
        for part in parts:
            if not isinstance(part, dict):
                raise LocalLLMError(f"model {model} zwrócił niepoprawną część treści (odrzucona)")
            if part.get("type", "text") != "text":
                continue
            text = part.get("text")
            if not isinstance(text, str):
                raise LocalLLMError(f"model {model} zwrócił niepoprawną część treści (odrzucona)")
            texts.append(text)
        return "".join(texts)

    def _call_llm(self, text: str, instructions: str) -> str:
        user_content = f"{instructions}\n\n{text}" if instructions else text
        return self._chat(
            [
                {"role": "system", "content": POST_PROCESSING_PROMPT},
                {"role": "user", "content": user_content},
            ],
            temperature=None,
        )

    def postprocess(
        self,
        markdown: str,
        mode: str = "whole_document",
        instructions: str = "",
    ) -> LLMResult:
        model = self._resolve_model()
        logger.info(f"Lokalny LLM post-processing: model={model}, mode={mode}")
        processed = self._postprocess_chunks(markdown, mode, instructions)
        return LLMResult(text=processed, provider_used=self.name)

    def correct(self, text: str, *, system_prompt: str, temperature: float = 0.0) -> str:
        """Korekta: system=system_prompt, user=text, bez POST_PROCESSING_PROMPT."""
        return self._chat(
            [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": text},
            ],
            temperature=temperature,
        )
