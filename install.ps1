# install.ps1 - installs analog-chip-design-agents plugins
#
# Usage:
#   .\install.ps1                           # auto-detect installed agents + confirm
#   .\install.ps1 -Yes                      # auto-detect, no confirmation prompt
#   .\install.ps1 -IDE claude               # Claude Code (explicit)
#   .\install.ps1 -IDE copilot              # GitHub Copilot (.github\ in cwd)
#   .\install.ps1 -IDE gemini               # Gemini Code Assist (GEMINI.md in cwd)
#   .\install.ps1 -IDE gemini -Global       # Gemini global (~\GEMINI.md)
#   .\install.ps1 -IDE opencode             # OpenCode (opencode.json in cwd)
#   .\install.ps1 -IDE opencode -Global     # OpenCode global (~\.config\opencode\opencode.json)
#   .\install.ps1 -IDE codex                # OpenAI Codex CLI (AGENTS.md in cwd)
#   .\install.ps1 -IDE codex -Global        # Codex global ($env:CODEX_HOME or ~\.codex\AGENTS.md)
#   .\install.ps1 -IDE all                  # every target above (Claude skipped if ~\.claude is absent)
#
# With no -IDE the script detects which of the five supported agents
# (claude, codex, opencode, gemini, copilot) are present and installs to them
# after a confirmation prompt. Passing -IDE bypasses detection. In auto-detect
# mode, project-scoped targets are skipped when the current directory is your
# home directory or this checkout. A target file the installer did not generate
# is backed up (<file>.bak-<timestamp>) before it is replaced; JSON configs are
# merged and backed up.
#
# Python 3 is required: the per-target generators (ides\install_targets.py,
# shared with install.sh), the wrap-tool / stage-done helpers and memory seeding
# are Python. wrap-tool.cmd / stage-done.cmd shims are written to
# $env:ANALOG_AGENTS_BIN (default ~\.local\bin).
#
#Requires -Version 5.1
[CmdletBinding()]
param(
    [ValidateSet("","auto","claude","copilot","gemini","opencode","codex","all")]
    [string]$IDE = "",
    [switch]$Global,
    [switch]$Yes
)
Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$RepoDir     = $PSScriptRoot
$Marketplace = "analog-chip-design-agents"
$Targets     = Join-Path $RepoDir "ides\install_targets.py"
$Tools       = Join-Path $RepoDir "plugins\infrastructure\tools"
$Python      = "python3"
$CodexHome   = if ($env:CODEX_HOME) { $env:CODEX_HOME } else { Join-Path $env:USERPROFILE ".codex" }

# ── Shared sanity checks ──────────────────────────────────────────────────────
if (-not (Test-Path (Join-Path $RepoDir ".claude-plugin\marketplace.json"))) {
    Write-Error "Cannot locate repo root. Ensure install.ps1 is inside the cloned repo."
    exit 1
}

# ── Plugin list (source dir = plugin name without the analog-design- prefix) ──
$Plugins = @(
    "analog-design-architecture",          "analog-design-modeling",
    "analog-design-circuit",               "analog-design-simulation",
    "analog-design-ams-verification",      "analog-design-layout",
    "analog-design-physical-verification", "analog-design-extraction",
    "analog-design-post-layout",           "analog-design-reliability",
    "analog-design-characterization",      "analog-design-rf",
    "analog-design-em",                    "analog-design-ams-integration",
    "analog-design-infrastructure",        "analog-design-meta"
)

# Helper: run ides\install_targets.py <command> <args...>
function Invoke-Target {
    param([string[]]$TargetArgs)
    & $Python $Targets @TargetArgs
    if ($LASTEXITCODE -ne 0) { throw "install_targets.py $($TargetArgs[0]) failed (exit $LASTEXITCODE)" }
}

# ── Detection (read-only) ─────────────────────────────────────────────────────
# A target counts as installed if its CLI is on PATH or its config dir exists.
# Mirrors bin\detect.mjs. Copilot is project-scoped, so it is detected only via
# the gh / copilot CLI.
function Get-ClaudeDir {
    if ($env:CLAUDE_CONFIG_DIR) { return $env:CLAUDE_CONFIG_DIR }
    return (Join-Path $env:USERPROFILE ".claude")
}

function Test-AgentInstalled {
    param([string]$Id)
    switch ($Id) {
        "claude"   { return [bool](Get-Command claude -ErrorAction SilentlyContinue) -or (Test-Path (Get-ClaudeDir)) }
        "codex"    { return [bool](Get-Command codex -ErrorAction SilentlyContinue) -or (Test-Path $CodexHome) }
        "opencode" { return [bool](Get-Command opencode -ErrorAction SilentlyContinue) -or (Test-Path (Join-Path $env:USERPROFILE ".config\opencode")) }
        "gemini"   { return [bool](Get-Command gemini -ErrorAction SilentlyContinue) -or (Test-Path (Join-Path $env:USERPROFILE ".gemini")) }
        "copilot"  { return [bool](Get-Command copilot -ErrorAction SilentlyContinue) -or [bool](Get-Command gh -ErrorAction SilentlyContinue) }
    }
    return $false
}

# Where each target writes, so the confirmation shows repo vs $HOME vs config dir.
function Get-AgentDestination {
    param([string]$Id)
    $here = (Get-Location).Path
    switch ($Id) {
        "claude"   { return "$(Get-ClaudeDir) (global plugin cache)" }
        "codex"    { if ($Global) { return (Join-Path $CodexHome "AGENTS.md") } else { return (Join-Path $here "AGENTS.md") } }
        "opencode" { if ($Global) { return (Join-Path $env:USERPROFILE ".config\opencode\opencode.json") } else { return (Join-Path $here "opencode.json") } }
        "gemini"   { if ($Global) { return (Join-Path $env:USERPROFILE "GEMINI.md") } else { return (Join-Path $here "GEMINI.md") } }
        "copilot"  { return (Join-Path $here ".github") }
    }
    return ""
}

# ── Build the selection set ───────────────────────────────────────────────────
$AllTargets = @("claude","codex","opencode","gemini","copilot")
$Sel = @{}
$AutoMode = [string]::IsNullOrEmpty($IDE) -or $IDE -eq "auto"

if ($AutoMode) {
    Write-Host "Detecting installed AI coding agents..."
    Write-Host ""
    $detected = @()
    foreach ($t in $AllTargets) {
        if (Test-AgentInstalled $t) { $detected += $t; Write-Host "  [found] $t -> $(Get-AgentDestination $t)" }
        else { Write-Host "  [  -  ] $t" }
    }
    if ($detected.Count -eq 0) {
        Write-Host ""
        Write-Host "No supported agents detected. Install one explicitly with:"
        Write-Host "  .\install.ps1 -IDE claude   (or copilot|gemini|opencode|codex|all)"
        exit 0
    }
    $doPrompt = (-not $Yes) -and (-not [Console]::IsInputRedirected)
    if ($doPrompt) {
        Write-Host ""
        $ans = (Read-Host 'Install to all detected targets? [Y/n] (or list a subset, e.g. "claude,codex")').Trim().ToLower()
        if ($ans -eq "" -or $ans -eq "y" -or $ans -eq "yes") {
            foreach ($t in $detected) { $Sel[$t] = $true }
        } elseif ($ans -eq "n" -or $ans -eq "no") {
            Write-Host "Aborted."; exit 0
        } else {
            foreach ($p in ($ans -split ",")) {
                $p = $p.Trim()
                if ($detected -contains $p) { $Sel[$p] = $true }
            }
        }
    } else {
        foreach ($t in $detected) { $Sel[$t] = $true }
        Write-Host ""
        Write-Host "Installing to all detected targets."
    }

    # Auto-detect never writes project files into the home directory or this checkout.
    $here    = (Get-Location).Path.TrimEnd('\','/')
    $homeDir = $env:USERPROFILE.TrimEnd('\','/')
    $repo    = $RepoDir.TrimEnd('\','/')
    if ($here -ieq $homeDir -or $here -ieq $repo) {
        foreach ($t in @("copilot","gemini","opencode","codex")) {
            $projectScoped = ($t -eq "copilot") -or (-not $Global)
            if ($Sel.ContainsKey($t) -and $projectScoped) {
                $Sel.Remove($t)
                Write-Host "  [skip] ${t}: the current directory is your home directory or this checkout; cd into your project (or pass -IDE $t / -Global)."
            }
        }
    }
} elseif ($IDE -eq "all") {
    foreach ($t in $AllTargets) { $Sel[$t] = $true }
} else {
    $Sel[$IDE] = $true
}

if ($Sel.Count -eq 0) { Write-Host "Nothing selected. Aborted."; exit 0 }

# ── Python is required (generators, wrapper, memory seeding) ──────────────────
# The Python-free install path for the prompt files is: npx analog-chip-design-agents
if (-not (Get-Command python3 -ErrorAction SilentlyContinue)) {
    if (Get-Command python -ErrorAction SilentlyContinue) {
        $Python = "python"
    } else {
        Write-Error "python3 (or python) is required by install.ps1 but was not found in PATH."
        exit 1
    }
}

# ═══════════════════════════════════════════════════════════════════════════════
# Claude Code install
# ═══════════════════════════════════════════════════════════════════════════════
if ($Sel.ContainsKey("claude")) {

    $ClaudeDir = Get-ClaudeDir
    $CacheDir  = Join-Path $ClaudeDir "plugins\cache\$Marketplace"
    $Settings  = Join-Path $ClaudeDir "settings.json"

    Write-Host "Claude config : $ClaudeDir"
    Write-Host "Plugin cache  : $CacheDir"
    Write-Host ""

    if (-not (Test-Path $ClaudeDir)) {
        $msg = "Claude config directory not found at '$ClaudeDir'. Make sure Claude Code is installed and has been run at least once."
        # Only an explicit -IDE claude is fatal; -IDE all / auto-detect go on with the other targets.
        if ($IDE -eq "claude") { Write-Error $msg; exit 1 }
        Write-Host "  [skip] $msg"
    } else {
        Write-Host "Installing Claude Code plugin cache..."
        foreach ($Plugin in $Plugins) {
            $Subdir     = $Plugin -replace '^analog-design-', ''
            $Src        = Join-Path $RepoDir "plugins\$Subdir"
            $PluginJson = Join-Path $Src ".claude-plugin\plugin.json"
            # Each plugin's cache version comes from its own plugin.json.
            $Version    = (Get-Content $PluginJson -Raw -Encoding UTF8 | ConvertFrom-Json).version
            $Dest       = Join-Path $CacheDir "$Plugin\$Version"

            if (Test-Path $Dest) { Remove-Item $Dest -Recurse -Force }
            New-Item -ItemType Directory -Path $Dest -Force | Out-Null

            Copy-Item (Join-Path $Src "agents")         $Dest -Recurse -Force
            Copy-Item (Join-Path $Src "skills")         $Dest -Recurse -Force
            Copy-Item (Join-Path $Src ".claude-plugin") $Dest -Recurse -Force

            $Readme  = Join-Path $RepoDir "README.md"
            if (Test-Path $Readme)  { Copy-Item $Readme  $Dest -Force }
            $License = Join-Path $RepoDir "LICENSE"
            if (Test-Path $License) { Copy-Item $License $Dest -Force }

            Write-Host "  [OK] $Plugin"
        }

        Write-Host ""
        Write-Host "Updating $Settings ..."
        Invoke-Target @("claude-settings", $Settings, $Marketplace, $RepoDir)

        Write-Host ""
        Write-Host "Done! Restart Claude Code to activate all 16 plugins."
    }
}

# ═══════════════════════════════════════════════════════════════════════════════
# GitHub Copilot / Gemini / OpenCode / Codex (generators shared with install.sh)
# ═══════════════════════════════════════════════════════════════════════════════
$Here = (Get-Location).Path

if ($Sel.ContainsKey("copilot")) {
    Write-Host ""
    Write-Host "Installing GitHub Copilot instructions..."
    Invoke-Target @("copilot", $RepoDir, $Here)
}

if ($Sel.ContainsKey("gemini")) {
    Write-Host ""
    Write-Host "Installing Gemini Code Assist context file..."
    $GeminiTarget = if ($Global) { Join-Path $env:USERPROFILE "GEMINI.md" } else { Join-Path $Here "GEMINI.md" }
    Invoke-Target @("gemini", $RepoDir, $GeminiTarget)
}

if ($Sel.ContainsKey("opencode")) {
    Write-Host ""
    Write-Host "Installing OpenCode config..."
    $OpenCodeTarget = if ($Global) { Join-Path $env:USERPROFILE ".config\opencode\opencode.json" } else { Join-Path $Here "opencode.json" }
    Invoke-Target @("opencode", $RepoDir, $OpenCodeTarget)
}

if ($Sel.ContainsKey("codex")) {
    Write-Host ""
    Write-Host "Installing OpenAI Codex CLI context file..."
    $CodexTarget = if ($Global) { Join-Path $CodexHome "AGENTS.md" } else { Join-Path $Here "AGENTS.md" }
    Invoke-Target @("codex", $RepoDir, $CodexTarget)
}

# ── Seed the central memory root (idempotent) ─────────────────────────────────
Write-Host ""
Write-Host "Seeding central memory root..."
& $Python (Join-Path $RepoDir "plugins\infrastructure\skills\analog-memory-keeper\memory_root.py") --init
if ($LASTEXITCODE -ne 0) { Write-Host "  [skip] could not seed memory root; run memory_root.py --init manually." }

# ── wrap-tool / stage-done on PATH (every target; the agents call them) ───────
# Windows cannot run an extension-less Python script from cmd/PowerShell,
# so write .cmd shims.
$WrapBin = if ($env:ANALOG_AGENTS_BIN) { $env:ANALOG_AGENTS_BIN } else { Join-Path $env:USERPROFILE ".local\bin" }
New-Item -ItemType Directory -Path $WrapBin -Force | Out-Null
Write-Host ""
foreach ($pair in @(@("wrap-tool","wrap-tool.py"), @("stage-done","stage-done.py"))) {
    $shim   = Join-Path $WrapBin "$($pair[0]).cmd"
    $target = Join-Path $Tools $pair[1]
    Set-Content -Path $shim -Value "@echo off`r`n$Python `"$target`" %*" -Encoding ASCII
    Write-Host "  [OK] $shim -> $target"
}
$onPath = @($env:PATH -split [IO.Path]::PathSeparator | Where-Object { $_.TrimEnd('\') -ieq $WrapBin.TrimEnd('\') })
if ($onPath.Count -eq 0) { Write-Host "  [WARN] $WrapBin is not on PATH; add it so agents can run wrap-tool and stage-done." }
