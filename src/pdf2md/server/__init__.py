"""API HTTP pdf2md (`pdf2md serve`, E15) nad kolejką zadań z :mod:`pdf2md.service`.

- :mod:`pdf2md.server.results` — wykonanie zadania API w kolejce: wynik w formacie MD, EPUB,
  PDF z warstwą tekstu albo ZIP (bez FastAPI);
- :mod:`pdf2md.server.app` — aplikacja FastAPI i jej uruchomienie (dodatek ``server``).

Sam ``import pdf2md.server`` nie importuje FastAPI ani uvicorn.
"""
