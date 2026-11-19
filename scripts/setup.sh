#!/usr/bin/env bash
# One-time setup for the Equity Research Workbench on macOS and Linux.
#   1. Checks for uv (Python package manager); offers to install it with the official installer.
#   2. Installs Python 3.12 (if needed) and the dependencies with `uv sync`.
#   3. Creates .env from .env.example and asks for your SEC contact (name + email) and analyst name.
#
# Usage: ./scripts/setup.sh [--light] [--sec-user-agent "Jane Doe jane@example.com"] [--analyst NAME]
#                           [--non-interactive]
#   --light  skip the optional earnings-call sentiment model (torch + transformers, a multi-GB download)
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
LIGHT=0; SEC_UA=""; ANALYST=""; NONINTERACTIVE=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --light) LIGHT=1 ;;
    --sec-user-agent) SEC_UA="$2"; shift ;;
    --analyst) ANALYST="$2"; shift ;;
    --non-interactive) NONINTERACTIVE=1 ;;
    *) echo "Unknown option: $1" >&2; exit 2 ;;
  esac
  shift
done
echo "Equity Research Workbench setup in $ROOT"

ask() {  # ask "question" -> answer on stdout ("" when non-interactive)
  if [[ $NONINTERACTIVE -eq 1 ]]; then echo ""; return; fi
  local answer; read -r -p "$1 " answer; echo "${answer}"
}

# ---------------------------------------------------------------- 1. uv
if ! command -v uv >/dev/null 2>&1; then
  export PATH="$HOME/.local/bin:$PATH"
fi
if ! command -v uv >/dev/null 2>&1; then
  echo "uv (the Python package manager this project uses) is not installed."
  answer="$(ask "Install it now with the official installer from astral.sh? [y/N]")"
  if [[ "$answer" =~ ^([yY]|[yY][eE][sS])$ ]]; then
    curl -LsSf https://astral.sh/uv/install.sh | sh
    export PATH="$HOME/.local/bin:$PATH"
  fi
  if ! command -v uv >/dev/null 2>&1; then
    echo "Install uv from https://docs.astral.sh/uv/getting-started/installation/ and run setup again."
    exit 1
  fi
fi
echo "uv: $(uv --version)"

# ---------------------------------------------------------------- 2. Python + dependencies
if [[ $LIGHT -eq 1 ]]; then
  echo "Installing dependencies (light: no sentiment model)..."; uv sync --no-group sentiment
else
  echo "Installing dependencies (first run can take a few minutes)..."; uv sync
fi

# ---------------------------------------------------------------- 3. .env
if [[ ! -f .env ]]; then
  cp .env.example .env
  echo "Created .env from .env.example"
fi

get_env() { sed -n -E "s/^[[:space:]]*$1[[:space:]]*=[[:space:]]*\"?([^\"]*)\"?[[:space:]]*$/\1/p" .env | head -n1; }
set_env() {  # set_env KEY VALUE (replaces an existing or commented line, else appends)
  local key="$1" value="$2" tmp
  tmp="$(mktemp)"
  KEY="$key" VALUE="$value" awk '
    BEGIN { done = 0; line = ENVIRON["KEY"] "=\"" ENVIRON["VALUE"] "\"" }
    !done && $0 ~ "^[[:space:]]*#?[[:space:]]*" ENVIRON["KEY"] "[[:space:]]*=" { print line; done = 1; next }
    { print }
    END { if (!done) print line }
  ' .env > "$tmp" && mv "$tmp" .env
}

if [[ -z "$(get_env ERW_SEC_USER_AGENT)" ]]; then
  if [[ -z "$SEC_UA" ]]; then
    echo
    echo "SEC EDGAR asks every client for a name and contact email (it is sent to SEC with each request"
    echo "and stored only in your local .env). Without it, 10-K text cannot be downloaded."
    SEC_UA="$(ask "Your name and email, e.g. Jane Doe jane@example.com (Enter to skip):")"
  fi
  [[ -n "$SEC_UA" ]] && set_env ERW_SEC_USER_AGENT "$SEC_UA"
fi
if [[ -z "$(get_env ERW_ANALYST)" ]]; then
  [[ -z "$ANALYST" ]] && ANALYST="$(ask "Name to record on your approvals (Enter for 'analyst'):")"
  [[ -n "$ANALYST" ]] && set_env ERW_ANALYST "$ANALYST"
fi

echo
echo "Setup complete. Start the app with: ./scripts/run.sh"
