#!/usr/bin/env bash
set -euo pipefail

main() {
  root=/opt/privat/belegerfassung
  code="$root/code"
  state="$root/zustand"
  env_file=/root/.env
  decision_files=(src/belegerfassung/prompts.py src/belegerfassung/rules.py src/belegerfassung/systems.py src/belegerfassung/parsing.py src/belegerfassung/workflow.py data/quality.jsonl results/quality_baseline.json)

  mkdir -p "$state"
  cd "$code"
  git fetch --quiet origin main
  target=$(git rev-parse origin/main)
  live=$(cat "$state/live" 2>/dev/null || echo none)
  tried=$(cat "$state/tried" 2>/dev/null || echo none)
  [[ "$target" == "$live" || "$target" == "$tried" ]] && exit 0

  echo "$target" > "$state/tried"
  git -c advice.detachedHead=false checkout --quiet --force "$target"
  trap 'uv run --quiet belegerfassung status failed "$target"' ERR

  uv sync --locked --quiet
  uv run ruff check src tests
  uv run ruff format --check src tests
  uv run mypy
  uv run pytest
  if [[ "$live" == none ]] || ! git diff --quiet "$live" "$target" -- "${decision_files[@]}"; then
    uv run belegerfassung quality --env-file "$env_file"
  fi
  uv run belegerfassung deploy --code "$code" --env-file "$env_file"
  uv run belegerfassung status passed "$target"
  echo "$target" > "$state/live"
}

main "$@"
