# Sourced by scripts: sets UV to a working uv executable.
if command -v uv >/dev/null 2>&1; then
  UV=uv
elif [ -n "${APPDATA:-}" ] && [ -x "$APPDATA/Python/Python312/Scripts/uv.exe" ]; then
  UV="$APPDATA/Python/Python312/Scripts/uv.exe"
else
  echo "uv not found. Install it: https://docs.astral.sh/uv/getting-started/installation/" >&2
  exit 2
fi
export UV
