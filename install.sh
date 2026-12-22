#!/bin/sh
# Prépare l'environnement Python du projet, dans .venv. Peut être relancé sans risque.
# N'installe rien en dehors de ce dossier, ne demande ni mot de passe ni droits d'administrateur.
set -eu
cd "$(dirname "$0")"

if [ "$(uname)" != "Darwin" ]; then
  echo "Ce projet fonctionne uniquement sur macOS." >&2
  exit 1
fi

if command -v uv >/dev/null 2>&1; then
  [ -x .venv/bin/python ] || uv venv --quiet --python ">=3.11" .venv
  uv pip sync --quiet --only-binary :all: --require-hashes --python .venv/bin/python requirements.lock
else
  if [ ! -x .venv/bin/python ]; then
    python=""
    for candidate in python3.14 python3.13 python3.12 python3.11 python3 \
      /opt/homebrew/bin/python3 /usr/local/bin/python3; do
      if command -v "$candidate" >/dev/null 2>&1 &&
        "$candidate" -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then
        python="$candidate"
        break
      fi
    done
    if [ -z "$python" ]; then
      echo "Python 3.11 ou plus récent est nécessaire, et ce Mac n'en a pas." >&2
      echo "Installez uv (https://docs.astral.sh/uv/getting-started/installation/), qui s'en charge," >&2
      echo "ou Python (https://www.python.org/downloads/macos/), puis relancez ./install.sh" >&2
      exit 1
    fi
    "$python" -m venv .venv
  fi
  .venv/bin/python -m pip install --quiet --disable-pip-version-check \
    --only-binary :all: --require-hashes -r requirements.lock
fi

echo "Installation terminée. Étape suivante :"
echo '  ./granola-exporter setup --destination "~/Documents/Granola" --interval 60'
