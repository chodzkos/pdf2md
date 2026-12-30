# E16 — odczyt skanu przez API w trybie `auto`

Sprawdzony commit: `8a9098ecc9f4dae8a66dde212cdcd7c7ed7a28e9`.
Środowisko obu prób: Linux, CPU, Python 3.12.16, RapidOCR 3.10.1, ONNX Runtime 1.26.0,
PyMuPDF i PyMuPDF4LLM 2.2.

[Test `test_auto_reads_scan_whatever_its_footer`](../../tests/integration/test_pymupdf4llm.py)
wysyła syntetyczny skan przez `POST /api/jobs?engine=auto` i sprawdza Markdown pobrany
przez `GET /api/jobs/{id}/result`. Zalicza wiersz, gdy znajdzie co najmniej trzy wyrazy
występujące tylko w tym wierszu wzorca. Wymaga wszystkich sześciu wierszy.

Pierwsza próba (Claude Code, odizolowane środowisko): `3 passed, 4 deselected in 8.00s`.
W każdym wariancie test zaliczył 6/6 wierszy. Powtórzenie lokalne z pakietami z pamięci
podręcznej uv dało ten sam wynik, bez pominięć:

```console
$ PDF2MD_EXPECT_OCR_LITE=1 python -m pytest -q -rs -v -s -m integration tests/integration/test_pymupdf4llm.py -k auto_reads_scan
rapidocr_api using backend: rapidocr
OCR skanu (bez-stopki): 6/6 wierszy
OCR skanu (widoczna): 6/6 wierszy
OCR skanu (niewidoczna): 6/6 wierszy
3 passed, 4 deselected in 3.21s
```

Próby nie mierzą dokładności OCR na rzeczywistych skanach ani nie obejmują macOS i Windows.
