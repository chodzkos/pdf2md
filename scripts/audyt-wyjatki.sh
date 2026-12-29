#!/bin/sh
# Wypisuje opcje `pip-audit` dla podatności świadomie dopuszczonych na czas określony (używa ich .github/workflows/ci.yml).
# Po terminie skrypt niczego nie wypisuje, więc audyt znów zatrzymuje CI. Wyjątek usuń wcześniej, gdy pojawi się poprawka.
#
# CVE-2026-137940 (GHSA-rr9w-vmjp-9cg9, średnia): Pillow <= 13.0.0, bez wydanej poprawki. Dzielenie INT32_MIN przez -1
# w ImageMath przerywa proces. pdf2md nie używa ImageMath.
set -eu
dzis="${AUDYT_DZIS:-$(date -u +%Y%m%d)}"   # AUDYT_DZIS: tylko do sprawdzenia terminu
if [ "$dzis" -le 20270131 ]; then
  echo "Audyt pomija CVE-2026-137940 (Pillow) do 2027-01-31." >&2
  echo "--ignore-vuln CVE-2026-137940"
fi
