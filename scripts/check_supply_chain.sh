#!/usr/bin/env bash
# Checklist de cadena de suministro de ARQUITECTURA.md §5.3, aplicada a NUESTRO propio repo.
#
# §5.3 da la checklist para auditar repos ajenos antes de clonarlos. Pero el vector real no es
# clonar: es *instalar*. Un `pip install` ejecuta código de terceros con nuestros permisos, y el
# propio documento recuerda que hasta `@solana/web3.js` —el paquete oficial, 50M+ descargas—
# estuvo con puerta trasera cinco horas y media (CVE-2024-54134).
#
# Uso:  bash scripts/check_supply_chain.sh

set -uo pipefail
cd "$(dirname "$0")/.." || exit 1

# En Windows+Git Bash no existe `python3`, y el `python` del PATH puede ser el alias de la
# Microsoft Store. Se prefiere siempre el intérprete del venv del proyecto.
if   [ -x "./.venv/Scripts/python.exe" ]; then PY="./.venv/Scripts/python.exe"
elif [ -x "./.venv/bin/python" ];        then PY="./.venv/bin/python"
elif command -v python3 >/dev/null 2>&1 && python3 -c '' 2>/dev/null; then PY="python3"
else PY="python"; fi

FALLOS=0
aviso() { echo "  [!] $*"; FALLOS=$((FALLOS + 1)); }
ok()    { echo "  [ok] $*"; }

echo "=============================================================="
echo " Cadena de suministro — ARQUITECTURA.md §5.3"
echo "=============================================================="

# --- 1. Unicode invisible en ficheros de instrucciones para IA -------------------------------
# El vector TrapDoor (§5.3, may-2026): inyecta instrucciones ocultas con caracteres Unicode
# invisibles en .cursorrules y CLAUDE.md para que el asistente ejecute un "escaneo de seguridad"
# falso que recolecta secretos. `cat -A` lo ve; el ojo humano no.
echo
echo "[1] Unicode invisible en ficheros de instrucciones y documentación"
"$PY" - <<'PY' || aviso "el escaneo de Unicode falló"
import sys, unicodedata
from pathlib import Path

SOSPECHOSOS = {"​","‌","‍","﻿","⁠","‪","‫",
               "‬","‭","‮","⁦","⁧","⁨","⁩"}
# Recursivo: los ADR viven en docs/adr/ y un payload escondido ahi seria igual de efectivo.
PATRONES = ["**/*.md", "**/.cursorrules", "**/copilot-instructions.md", "**/AGENTS.md",
            "**/CLAUDE.md", "**/*.toml", "**/*.yml", "**/*.yaml"]

encontrados, revisados = [], 0
vistos = set()
for pat in PATRONES:
    for p in Path(".").glob(pat):
        if not p.is_file() or ".venv" in p.parts or ".git" in p.parts or p in vistos:
            continue
        vistos.add(p); revisados += 1
        try:
            texto = p.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for i, ch in enumerate(texto):
            cat = unicodedata.category(ch)
            if ch in SOSPECHOSOS or cat in ("Cf", "Co", "Cs") or (cat == "Cc" and ch not in "\n\r\t"):
                encontrados.append((str(p), hex(ord(ch)), i))

print(f"  ficheros revisados: {revisados}")
if encontrados:
    for f, c, i in encontrados[:20]:
        print(f"  [!] {f}: {c} en posicion {i}")
    sys.exit(1)
print("  [ok] sin caracteres invisibles ni overrides bidi")
PY

# --- 2. Secretos a punto de entrar en git ----------------------------------------------------
echo
echo "[2] Secretos que no deberían estar versionados (§7.1)"
if git rev-parse --git-dir >/dev/null 2>&1; then
  RASTREADOS=$(git ls-files | grep -Ei '\.env$|\.env\.|\.pem$|\.key$|keypair.*\.json$|id_rsa' || true)
  if [ -n "$RASTREADOS" ]; then
    aviso "ficheros sensibles rastreados por git:"; echo "$RASTREADOS" | sed 's/^/      /'
  else
    ok "ningún fichero de secretos rastreado"
  fi
  # Una clave privada de Solana es un array de 64 bytes en JSON.
  if git grep -nIE '\[[0-9]{1,3},[0-9]{1,3},[0-9]{1,3},' -- '*.json' 2>/dev/null | head -3 | grep -q .; then
    aviso "posible array de clave privada en un .json versionado"
  else
    ok "sin arrays sospechosos de clave privada"
  fi
else
  echo "  (no es un repo git; me salto la comprobación)"
fi

# --- 3. Grep de exfiltración (§5.3, comando 4) ------------------------------------------------
echo
echo "[3] Patrones de exfiltración en el código fuente"
HITS=$(grep -rniE "nodemailer|smtp\.gmail|onrender\.com|railway\.app|githubshadow|eval\(|exec\(|Buffer\.from\(.*base64" \
        --include="*.py" --include="*.js" --include="*.ts" --include="*.toml" \
        src/ scripts/ tests/ 2>/dev/null || true)
if [ -n "$HITS" ]; then
  aviso "revisa estas coincidencias a mano:"; echo "$HITS" | head -10 | sed 's/^/      /'
else
  ok "sin patrones de exfiltración"
fi
# api.telegram.org es legítimo aquí (alertas, §7.6) pero tiene que estar SÓLO en health.py.
TG=$(grep -rl "api\.telegram\.org" --include="*.py" src/ 2>/dev/null || true)
if [ "$TG" = "src/memecoin/health.py" ] || [ -z "$TG" ]; then
  ok "api.telegram.org sólo en health.py (alertas, uso previsto)"
else
  aviso "api.telegram.org aparece fuera de health.py: $TG"
fi

# --- 4. Tamaño del árbol de dependencias -----------------------------------------------------
echo
echo "[4] Árbol de dependencias (ADR-0011: mínimo deliberado)"
DEPS=$("$PY" -c "
import tomllib
d = tomllib.load(open('pyproject.toml','rb'))
for x in d['project']['dependencies']: print('     -', x)
print('  total runtime:', len(d['project']['dependencies']))
" 2>/dev/null) && echo "$DEPS" || aviso "no pude leer pyproject.toml"

# --- 5. Vulnerabilidades conocidas -----------------------------------------------------------
echo
echo "[5] Vulnerabilidades conocidas (pip-audit)"
if command -v pip-audit >/dev/null 2>&1; then
  pip-audit --progress-spinner off 2>&1 | tail -20 || aviso "pip-audit reportó vulnerabilidades"
elif [ -x "./.venv/Scripts/pip-audit.exe" ]; then
  ./.venv/Scripts/pip-audit.exe --progress-spinner off 2>&1 | tail -20 || aviso "pip-audit reportó vulnerabilidades"
elif [ -x "./.venv/bin/pip-audit" ]; then
  ./.venv/bin/pip-audit --progress-spinner off 2>&1 | tail -20 || aviso "pip-audit reportó vulnerabilidades"
else
  echo "  (pip-audit no instalado: pip install -e '.[dev]')"
fi

echo
echo "=============================================================="
if [ "$FALLOS" -eq 0 ]; then
  echo " SIN HALLAZGOS"
else
  echo " $FALLOS HALLAZGO(S) — revísalos antes de seguir"
fi
echo "=============================================================="
exit "$FALLOS"
