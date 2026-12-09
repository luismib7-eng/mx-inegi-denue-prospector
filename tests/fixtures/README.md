Fixture provenance (verified 2026-12-09 in a browser on https://www.inegi.org.mx/servicios/api_denue.html):
- doc_*.json: the example responses published verbatim in INEGI's DENUE API developer guide
  (Buscar "camiones", Ficha 34185, BuscarEntidad "restaurantes"/14, BuscarAreaAct "oxxo").
  They are INEGI's documented shape, NOT responses captured with a token (no token was available in the build env).
- unauthorized_*.txt: real bodies returned by the live API on 2026-12-09 for a dummy token (HTTP 200, text/plain).
Paging/filter tests build extra rows in tests/test_scraper.py by cloning these documented records.
