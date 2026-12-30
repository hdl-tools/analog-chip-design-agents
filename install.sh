#!/usr/bin/env bash
# install.sh — installs analog-chip-design-agents plugins
#
# Usage:
#   bash install.sh                         # auto-detect installed agents + confirm
#   bash install.sh --yes                   # auto-detect, no confirmation prompt
#   bash install.sh --ide claude            # Claude Code (explicit)
#   bash install.sh --ide copilot           # GitHub Copilot (.github/ in cwd)
#   bash install.sh --ide gemini            # Gemini Code Assist (GEMINI.md in cwd)
#   bash install.sh --ide gemini --global   # Gemini global (~/GEMINI.md)
#   bash install.sh --ide opencode          # OpenCode (opencode.json in cwd)
#   bash install.sh --ide opencode --global # OpenCode global (~/.config/opencode/opencode.json)
#   bash install.sh --ide codex             # OpenAI Codex CLI (AGENTS.md in cwd)
#   bash install.sh --ide codex --global    # OpenAI Codex CLI global (${CODEX_HOME:-~/.codex}/AGENTS.md)
#   bash install.sh --ide chipagents        # ChipAgents (chipagents plugin marketplace add + install)
#   bash install.sh --ide all               # every target above (Claude is skipped if ~/.claude is absent)
#
# With no --ide flag the script detects which of the five supported agents
# (claude, codex, opencode, gemini, copilot) are present and installs to them
# after a confirmation prompt. Passing --ide bypasses detection. In auto-detect mode,
# project-scoped targets (copilot, and gemini/opencode/codex without --global) are skipped
# when the current directory is $HOME or this checkout: cd into your project first.
# A target file the installer did not generate is backed up (<file>.bak-<timestamp>)
# before it is replaced; JSON configs are merged and backed up to <file>.bak.
#
# Works on macOS (stock bash 3.2), Linux, and Git Bash / MSYS2 on Windows.
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MARKETPLACE="analog-chip-design-agents"
# Each plugin's cache version is read from its own .claude-plugin/plugin.json
# below, so plugins at different versions land in the correct path.

# ── Parse flags ───────────────────────────────────────────────────────────────
IDE=""
GLOBAL="false"
YES="false"
while [[ $# -gt 0 ]]; do
  case $1 in
    --ide)
      # Guard against a trailing `--ide` so `set -u` doesn't abort on $2 before
      # the user sees a usage message.
      if [[ $# -lt 2 ]]; then
        echo "ERROR: --ide requires a value: claude|copilot|gemini|opencode|codex|chipagents|all|auto"
        exit 1
      fi
      IDE="$2"; shift 2
      ;;
    --global)
      GLOBAL="true"; shift
      ;;
    --yes|-y)
      YES="true"; shift
      ;;
    -h|--help)
      echo "Usage: bash install.sh [--ide claude|copilot|gemini|opencode|codex|chipagents|all] [--global] [--yes]"
      echo "  With no --ide, detects installed agents and installs to them after confirmation."
      exit 0
      ;;
    *)
      echo "Unknown argument: $1"
      echo "Usage: bash install.sh [--ide claude|copilot|gemini|opencode|codex|chipagents|all] [--global] [--yes]"
      exit 1
      ;;
  esac
done

if [[ -n "$IDE" && "$IDE" != "auto" ]]; then
  case "$IDE" in
    claude|copilot|gemini|opencode|codex|chipagents|all) ;;
    *)
      echo "ERROR: --ide must be one of: claude, copilot, gemini, opencode, codex, chipagents, all, auto"
      exit 1
      ;;
  esac
fi

# ── Shared sanity check ───────────────────────────────────────────────────────
if [[ ! -f "$REPO_DIR/.claude-plugin/marketplace.json" ]]; then
  echo "ERROR: Cannot locate repo root. Ensure install.sh is inside the cloned repo."
  exit 1
fi

# ── Detection (read-only) ─────────────────────────────────────────────────────
# A target counts as installed if its CLI is on PATH or its config dir exists.
# Mirrors bin/detect.mjs. Copilot is project-scoped, so it is detected only via
# the gh / copilot CLI.
is_installed() {
  case "$1" in
    claude)   command -v claude   >/dev/null 2>&1 || [[ -d "${CLAUDE_CONFIG_DIR:-$HOME/.claude}" ]] ;;
    codex)    command -v codex    >/dev/null 2>&1 || [[ -d "$HOME/.codex" ]] ;;
    opencode) command -v opencode >/dev/null 2>&1 || [[ -d "$HOME/.config/opencode" ]] ;;
    gemini)   command -v gemini   >/dev/null 2>&1 || [[ -d "$HOME/.gemini" ]] ;;
    copilot)  command -v copilot  >/dev/null 2>&1 || command -v gh >/dev/null 2>&1 ;;
    chipagents) command -v chipagents >/dev/null 2>&1 ;;
  esac
}

# Where each target writes, so the confirmation shows repo vs $HOME vs config dir.
# Mirrors the destinations in bin/detect.mjs and the per-IDE install blocks below.
destination_for() {
  case "$1" in
    claude)   echo "${CLAUDE_CONFIG_DIR:-$HOME/.claude} (global plugin cache)" ;;
    codex)    [[ "$GLOBAL" == "true" ]] && echo "${CODEX_HOME:-$HOME/.codex}/AGENTS.md" || echo "$PWD/AGENTS.md" ;;
    opencode) [[ "$GLOBAL" == "true" ]] && echo "$HOME/.config/opencode/opencode.json" || echo "$PWD/opencode.json" ;;
    gemini)   [[ "$GLOBAL" == "true" ]] && echo "$HOME/GEMINI.md" || echo "$PWD/GEMINI.md" ;;
    copilot)  echo "$PWD/.github" ;;
    chipagents) echo "chipagents user plugin store (marketplace: analog-chip-design-agents)" ;;
  esac
}

# ── Plugin list ───────────────────────────────────────────────────────────────
PLUGINS=(
  "analog-design-architecture"
  "analog-design-modeling"
  "analog-design-circuit"
  "analog-design-simulation"
  "analog-design-ams-verification"
  "analog-design-layout"
  "analog-design-physical-verification"
  "analog-design-extraction"
  "analog-design-post-layout"
  "analog-design-reliability"
  "analog-design-characterization"
  "analog-design-rf"
  "analog-design-em"
  "analog-design-ams-integration"
  "analog-design-infrastructure"
  "analog-design-meta"
)

# Plugin name -> source directory: plugins/<name without the analog-design- prefix>.
# (A function, not an associative array: macOS ships bash 3.2, which has no declare -A.)
plugin_dir() { echo "${1#analog-design-}"; }

# ── Build the selection set ───────────────────────────────────────────────────
SELECTED=" "
select_target() { [[ "$SELECTED" == *" $1 "* ]] || SELECTED="$SELECTED$1 "; }
is_selected() { [[ "$SELECTED" == *" $1 "* ]]; }
ALL_TARGETS=(claude codex opencode gemini copilot chipagents)

if [[ -z "$IDE" || "$IDE" == "auto" ]]; then
  echo "Detecting installed AI coding agents..."
  echo ""
  detected=()
  for t in "${ALL_TARGETS[@]}"; do
    if is_installed "$t"; then
      detected+=("$t"); echo "  [found] $t -> $(destination_for "$t")"
    else
      echo "  [  -  ] $t"
    fi
  done
  if [[ ${#detected[@]} -eq 0 ]]; then
    echo ""
    echo "No supported agents detected. Install one explicitly with:"
    echo "  bash install.sh --ide claude   (or copilot|gemini|opencode|codex|chipagents|all)"
    exit 0
  fi
  if [[ "$YES" != "true" && -t 0 ]]; then
    echo ""
    read -r -p 'Install to all detected targets? [Y/n] (or list a subset, e.g. "claude,codex"): ' ans
    ans="$(echo "$ans" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')"
    case "$ans" in
      ""|y|yes) for t in "${detected[@]}"; do select_target "$t"; done ;;
      n|no)     echo "Aborted."; exit 0 ;;
      *)
        IFS=',' read -ra picks <<< "$ans"
        for p in "${picks[@]}"; do
          for t in "${detected[@]}"; do [[ "$p" == "$t" ]] && select_target "$t"; done
        done
        ;;
    esac
  else
    for t in "${detected[@]}"; do select_target "$t"; done
    echo ""
    echo "Installing to all detected targets."
  fi
elif [[ "$IDE" == "all" ]]; then
  for t in "${ALL_TARGETS[@]}"; do select_target "$t"; done
else
  select_target "$IDE"
fi

# Auto-detect never writes project files into $HOME or into this checkout.
if [[ -z "$IDE" || "$IDE" == "auto" ]]; then
  here="$(pwd -P)"
  if [[ "$here" == "$(cd "$HOME" && pwd -P)" || "$here" == "$(cd "$REPO_DIR" && pwd -P)" ]]; then
    for t in copilot gemini opencode codex; do
      if is_selected "$t" && { [[ "$t" == copilot ]] || [[ "$GLOBAL" != "true" ]]; }; then
        SELECTED="${SELECTED/ $t / }"
        echo "  [skip] $t: the current directory is \$HOME or this checkout; cd into your project (or pass --ide $t / --global)."
      fi
    done
  fi
fi

if [[ -z "${SELECTED// /}" ]]; then
  echo "Nothing selected. Aborted."
  exit 0
fi

# ── python3 is required for every target in the shell installer ───────────────
# (Even the Claude block reads plugin versions and merges settings.json via
# python3.) The Python-free path is the npm installer: npx analog-chip-design-agents.
if ! command -v python3 &>/dev/null; then
  echo "ERROR: python3 is required by install.sh but was not found in PATH."
  echo "  For a Python-free install, use: npx analog-chip-design-agents"
  exit 1
fi

# ═══════════════════════════════════════════════════════════════════════════════
# Claude Code install
# ═══════════════════════════════════════════════════════════════════════════════
if is_selected claude; then

  # Locate Claude config dir
  if [[ -n "${CLAUDE_CONFIG_DIR:-}" ]]; then
    CLAUDE_DIR="$CLAUDE_CONFIG_DIR"
  elif [[ "$OSTYPE" == msys* || "$OSTYPE" == cygwin* || "$OSTYPE" == win32* ]]; then
    CLAUDE_DIR="${USERPROFILE}/.claude"
  else
    CLAUDE_DIR="${HOME}/.claude"
  fi

  CACHE_DIR="$CLAUDE_DIR/plugins/cache/$MARKETPLACE"
  SETTINGS="$CLAUDE_DIR/settings.json"

  echo "Claude config : $CLAUDE_DIR"
  echo "Plugin cache  : $CACHE_DIR"
  echo ""

  if [[ ! -d "$CLAUDE_DIR" ]]; then
    echo "Claude config directory not found at $CLAUDE_DIR"
    echo "  Make sure Claude Code is installed and has been run at least once."
    # Only an explicit --ide claude is fatal; `all`/auto-detect go on with the other targets.
    [[ "$IDE" == "claude" ]] && exit 1
    echo "  [skip] claude"
  else

  echo "Installing Claude Code plugin cache..."
  for plugin in "${PLUGINS[@]}"; do
    subdir="$(plugin_dir "$plugin")"
    src="$REPO_DIR/plugins/$subdir"
    version="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["version"])' "$src/.claude-plugin/plugin.json")"
    dest="$CACHE_DIR/$plugin/$version"
    rm -rf "$dest"
    mkdir -p "$dest"
    cp -r "$src/agents"         "$dest/"
    cp -r "$src/skills"         "$dest/"
    cp -r "$src/.claude-plugin" "$dest/"
    [[ -f "$REPO_DIR/README.md" ]] && cp "$REPO_DIR/README.md" "$dest/"
    [[ -f "$REPO_DIR/LICENSE" ]]   && cp "$REPO_DIR/LICENSE"   "$dest/"
    echo "  [OK] $plugin"
  done

  echo ""
  echo "Updating $SETTINGS ..."

  python3 "$REPO_DIR/ides/install_targets.py" claude-settings "$SETTINGS" "$MARKETPLACE" "$REPO_DIR"

  # Seed the central memory root from the in-repo memory/ seed (idempotent;
  # copies knowledge.md only if absent, migrates any repo-local runtime data).
  echo ""
  echo "Seeding central memory root..."
  python3 "$REPO_DIR/plugins/infrastructure/skills/analog-memory-keeper/memory_root.py" --init || \
    echo "  [skip] could not seed memory root; run memory_root.py --init manually."

  echo ""
  echo "Done! Restart Claude Code to activate all 16 plugins."

  fi  # end ~/.claude present
fi  # end Claude Code block

# ═══════════════════════════════════════════════════════════════════════════════
# GitHub Copilot install
# ═══════════════════════════════════════════════════════════════════════════════
if is_selected copilot; then

  echo ""
  echo "Installing GitHub Copilot instructions..."

  python3 "$REPO_DIR/ides/install_targets.py" copilot "$REPO_DIR" "$PWD"

fi  # end Copilot block

# ═══════════════════════════════════════════════════════════════════════════════
# Gemini Code Assist install
# ═══════════════════════════════════════════════════════════════════════════════
if is_selected gemini; then

  echo ""
  echo "Installing Gemini Code Assist context file..."

  if [[ "$GLOBAL" == "true" ]]; then
    GEMINI_TARGET="${HOME}/GEMINI.md"
  else
    GEMINI_TARGET="$PWD/GEMINI.md"
  fi

  python3 "$REPO_DIR/ides/install_targets.py" gemini "$REPO_DIR" "$GEMINI_TARGET"

fi  # end Gemini block

# ═══════════════════════════════════════════════════════════════════════════════
# OpenCode install
# ═══════════════════════════════════════════════════════════════════════════════
if is_selected opencode; then

  echo ""
  echo "Installing OpenCode config..."

  if [[ "$GLOBAL" == "true" ]]; then
    OPENCODE_TARGET="${HOME}/.config/opencode/opencode.json"
  else
    OPENCODE_TARGET="$PWD/opencode.json"
  fi

  python3 "$REPO_DIR/ides/install_targets.py" opencode "$REPO_DIR" "$OPENCODE_TARGET"

fi  # end OpenCode block

# ═══════════════════════════════════════════════════════════════════════════════
# OpenAI Codex CLI install
# ═══════════════════════════════════════════════════════════════════════════════
if is_selected codex; then

  echo ""
  echo "Installing OpenAI Codex CLI context file..."

  if [[ "$GLOBAL" == "true" ]]; then
    CODEX_TARGET="${CODEX_HOME:-$HOME/.codex}/AGENTS.md"
  else
    CODEX_TARGET="$PWD/AGENTS.md"
  fi

  python3 "$REPO_DIR/ides/install_targets.py" codex "$REPO_DIR" "$CODEX_TARGET"

fi  # end Codex block

# ═══════════════════════════════════════════════════════════════════════════════
# ChipAgents install (delegates to the ChipAgents plugin CLI; Claude-format marketplace)
# ═══════════════════════════════════════════════════════════════════════════════
if is_selected chipagents; then
  echo ""
  echo "Installing to ChipAgents..."
  if ! command -v chipagents >/dev/null 2>&1; then
    echo "  [skip] chipagents not on PATH"
  else
    chipagents plugin marketplace add "$REPO_DIR" --type claude || \
      chipagents plugin marketplace update analog-chip-design-agents || true
    for plugin in "${PLUGINS[@]}"; do
      chipagents plugin install "$plugin@analog-chip-design-agents" && \
        chipagents plugin update "$plugin@analog-chip-design-agents" >/dev/null 2>&1 || true
    done
    # ChipAgents rejects Claude model aliases in agent profiles (it takes small|medium|large).
    CA_STORE="${CHIPAGENTS_HOME:-$HOME/.chipagents}/plugins/plugins/analog-chip-design-agents"
    python3 "$REPO_DIR/ides/install_targets.py" chipagents-models "$CA_STORE" || \
      echo "  [warn] could not normalise agent model names under $CA_STORE"
    python3 "$REPO_DIR/plugins/infrastructure/skills/analog-memory-keeper/memory_root.py" --init || \
      echo "  [skip] could not seed memory root; run memory_root.py --init manually."
    echo "  Done. Run /reload in an open ChipAgents session."
  fi
fi  # end ChipAgents block

# ── Generic EDA wrapper on PATH (every target; agents call `wrap-tool`) ─────────
WRAP_BIN="${ANALOG_AGENTS_BIN:-$HOME/.local/bin}"
mkdir -p "$WRAP_BIN"
echo ""
for pair in wrap-tool:wrap-tool.py stage-done:stage-done.py; do
  name="${pair%%:*}"; target="$REPO_DIR/plugins/infrastructure/tools/${pair#*:}"
  link="$WRAP_BIN/$name"
  if [[ "$OSTYPE" == msys* || "$OSTYPE" == cygwin* ]]; then
    # Git Bash copies instead of linking; a shim keeps tool-profiles.json next to the script.
    printf '#!/usr/bin/env bash\nexec python3 "%s" "$@"\n' "$target" > "$link"
    chmod +x "$link"
  else
    # Pin the interpreter: a tool env (e.g. Calibre's) that prepends its own python3 to PATH
    # must not run these scripts.
    py="${ANALOG_AGENTS_PYTHON:-$(command -v python3)}"
    rm -f "$link"
    printf '#!/bin/sh\nexec "%s" "%s" "$@"\n' "$py" "$target" > "$link"
    chmod +x "$link"
  fi
  echo "  [OK] $link -> $target"
done
case ":$PATH:" in
  *":$WRAP_BIN:"*) ;;
  *) echo "  [WARN] $WRAP_BIN is not on PATH; add it so agents can run wrap-tool." ;;
esac
