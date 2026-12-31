"""Serwer MCP pdf2md (`pdf2md mcp`, E17): cienki klient API HTTP z :mod:`pdf2md.server`.

- :mod:`pdf2md.mcp_server.detect` — lokalne rozpoznanie typu PDF w osobnym procesie
  (PyMuPDF, a bez niego pypdf); nie importuje httpx ani SDK MCP;
- :mod:`pdf2md.mcp_server.client` — klient API: limit czasu całego wywołania, kontrola
  lokalnego pliku, tokenu i identyfikatora, zapis wyniku (wymaga httpx);
- :mod:`pdf2md.mcp_server.app` — rejestracja narzędzi w FastMCP i start na stdio
  (dodatek ``mcp``).

Sam ``import pdf2md.mcp_server`` nie importuje httpx ani SDK MCP.
"""
