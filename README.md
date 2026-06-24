# 🖥️ Terminal Session Recorder & Report Generator

Automatically records every terminal session using the `script` command, pipes the cleaned log through a local LLM (Ollama), and produces a structured **PDF** and **DOCX** report — all on-device, no cloud required.

---

## 📌 Table of Contents

- [Overview](#overview)
- [How It Works](#how-it-works)
- [Project Structure](#project-structure)
- [Prerequisites](#prerequisites)
- [Installation](#installation)
  - [1. Python Dependencies](#1-python-dependencies)
  - [2. Install Ollama](#2-install-ollama)
  - [3. Pull the qwen2.5:3b Model](#3-pull-the-qwen253b-model)
  - [4. Place the Processor Script](#4-place-the-processor-script)
  - [5. Configure ~/.bashrc](#5-configure-bashrc)
- [Usage](#usage)
  - [Recording Starts Automatically](#recording-starts-automatically)
  - [Opt Out of Recording](#opt-out-of-recording)
  - [Name a Session](#name-a-session)
- [Report Contents](#report-contents)
- [Configuration](#configuration)
- [Architecture & Design Decisions](#architecture--design-decisions)
- [Troubleshooting](#troubleshooting)

---

## Overview

Every time you open a terminal, a session log is silently captured. When you exit, the log is cleaned (ANSI codes stripped, line edits resolved), fed to a local LLM for prose analysis, and the results are assembled into a polished report — automatically, in the background, with a desktop notification when done.

**Key properties:**
- Fully local — no data leaves your machine
- CPU-safe — designed around a 2 GB VRAM constraint (MX450), runs on RAM via Ollama
- VS Code terminal compatible
- Trivial sessions (< 200 bytes) are silently discarded

---

## How It Works

```
Terminal opens
     │
     ▼
~/.bashrc wrapper
  └─ exec script -q -f ~/session_logs/session_TIMESTAMP.log
         │
         ▼  (you work normally)
         │
Terminal exits  ──► EXIT trap fires
                       │
                       ▼
               session_report.py
                 ├─ strip_ansi()          — remove escape codes & VS Code markers
                 ├─ process_line_editing() — resolve backspaces/carriage returns
                 ├─ parse_session()        — extract commands + outputs via regex
                 ├─ classify_status()      — Python-only: success / error / stopped / warning
                 ├─ build_prompt()         — send only commands + errors to LLM
                 ├─ query_ollama()         — local qwen2.5:3b via REST API
                 └─ render_pdf() / render_docx()
                       │
                       ▼
               ~/session_reports/
                 ├─ SESSION_report.pdf
                 └─ SESSION_report.docx
                       │
                       ▼
              🔔 Desktop notification
```

---

## Project Structure

```
~/
├── bin/
│   └── session_report.py       # Main processor script
├── session_logs/               # Raw typescript logs (auto-created)
│   └── session_YYYYMMDD_HHMMSS.log
├── session_reports/            # Final PDF + DOCX reports (auto-created)
│   ├── session_YYYYMMDD_HHMMSS_report.pdf
│   └── session_YYYYMMDD_HHMMSS_report.docx
└── ~/.bashrc                   # Shell wrapper, trap, and helper functions
```

---

## Prerequisites

| Requirement | Version / Notes |
|---|---|
| Ubuntu | 24.04 |
| Python | 3.x |
| Ollama | Latest (see below) |
| `script` command | Pre-installed on Ubuntu (part of `util-linux`) |
| `notify-send` | Pre-installed on Ubuntu desktop |

---

## Installation

### 1. Python Dependencies

```bash
pip install weasyprint python-docx requests --break-system-packages
```

> **WeasyPrint** renders the PDF. **python-docx** builds the DOCX. **requests** talks to the local Ollama API. The `--break-system-packages` flag is required on Ubuntu 24.04.

---

### 2. Install Ollama

Ollama runs the LLM locally via a REST API on `http://localhost:11434`.

```bash
curl -fsSL https://ollama.com/install.sh | sh
```

Verify it installed correctly:

```bash
ollama --version
```

Start the Ollama server (the `.bashrc` config below handles this automatically on login, but you can start it manually):

```bash
ollama serve
```

---

### 3. Pull the qwen2.5:3b Model

This project uses **qwen2.5:3b** — chosen for its low memory footprint (~2 GB RAM on CPU).

```bash
ollama pull qwen2.5:3b
```

Verify the model is available:

```bash
ollama list
```

You should see `qwen2.5:3b` in the output. To swap to a different model, update `OLLAMA_MODEL` in `session_report.py`.

> **Model size guide:**
> | Model | RAM needed | Notes |
> |---|---|---|
> | `qwen2.5:3b` | ~2 GB | ✅ Recommended for low-VRAM / CPU |
> | `mistral:7b` | ~5 GB | Better quality, needs more RAM |
> | `llama3:8b` | ~6 GB | Higher quality, slower on CPU |

---

### 4. Place the Processor Script

```bash
mkdir -p ~/bin
cp session_report.py ~/bin/session_report.py
chmod +x ~/bin/session_report.py
```

Make sure `~/bin` is on your PATH. Add this to `~/.bashrc` if it isn't already:

```bash
export PATH="$PATH:$HOME/bin"
```

---

### 5. Configure ~/.bashrc

Add the following block to the **end** of your `~/.bashrc`. This is the complete shell integration layer — it handles auto-recording, background processing, opt-out, and naming.

```bash
# ─── AUTO TERMINAL RECORDING ──────────────────────────────────────────────────
# Starts a `script` session automatically for every interactive terminal.
# INSIDE_SCRIPT guards against re-entry (script spawns a child shell).
# VSCODE_SHELL_INTEGRATION=0 suppresses VS Code's OSC 633 prompt markers,
# which would otherwise pollute the typescript log.
if [[ $- == *i* ]] && [[ -z "$INSIDE_SCRIPT" ]]; then
    export INSIDE_SCRIPT=1
    export TLOG_SESSION_FILE="${HOME}/session_logs/session_$(date +%Y%m%d_%H%M%S).log"
    mkdir -p "${HOME}/session_logs"
    VSCODE_SHELL_INTEGRATION=0 exec script -q -f "$TLOG_SESSION_FILE"
fi

# ─── BACKGROUND PROCESSOR ─────────────────────────────────────────────────────
# Runs session_report.py in the background after terminal exit.
# Sends a desktop notification when the report is ready (or failed).
function _tlog_process() {
    local outfile="$1"
    local logfile="${outfile%.log}_process.log"

    python3 "${HOME}/bin/session_report.py" "$outfile" > "$logfile" 2>&1

    if [ $? -eq 0 ]; then
        local pdf=$(grep  "✅ PDF:"  "$logfile" | sed 's/.*PDF:  //')
        local docx=$(grep "✅ DOCX:" "$logfile" | sed 's/.*DOCX: //')
        notify-send --icon=document --urgency=normal \
            "📋 Session Report Ready" "PDF: $pdf\nDOCX: $docx"
    else
        local error=$(tail -5 "$logfile")
        notify-send --icon=dialog-error --urgency=critical \
            "❌ Session Report Failed" "$error"
    fi
}

# ─── TLOG COMMANDS ────────────────────────────────────────────────────────────

# Opt out — no report generated for this session
function nolog() {
    export TLOG_MARKED=0
    echo "🚫 Session opted out — no report will be generated."
}

# Set a custom name for the output report files
function logname() {
    if [[ -z "$1" ]]; then
        echo "Usage: logname <name>   e.g: logname docker-setup"
        return 1
    fi
    export TLOG_CUSTOM_NAME="$1"
    echo "📋 Report will be saved as: $1_report.pdf / $1_report.docx"
}

# ─── EXIT TRAP ────────────────────────────────────────────────────────────────
function _on_terminal_exit() {
    # Skip if opted out
    if [[ "$TLOG_MARKED" == "0" ]] || [[ -z "$TLOG_SESSION_FILE" ]]; then
        return
    fi

    # Skip trivial sessions (< 200 bytes) — likely empty or accidental opens
    local filesize=$(stat -c%s "$TLOG_SESSION_FILE" 2>/dev/null || echo 0)
    if [ "$filesize" -lt 200 ]; then
        rm -f "$TLOG_SESSION_FILE"
        return
    fi

    # Use custom name if set, otherwise keep the timestamp name
    local final_log="$TLOG_SESSION_FILE"
    if [[ -n "$TLOG_CUSTOM_NAME" ]]; then
        local dir="${HOME}/session_logs"
        local renamed="${dir}/${TLOG_CUSTOM_NAME}.log"
        cp "$TLOG_SESSION_FILE" "$renamed"
        final_log="$renamed"
    fi

    _tlog_process "$final_log" &
    disown 2>/dev/null
}
trap '_on_terminal_exit' EXIT SIGHUP SIGTERM

# ─── AUTO-START OLLAMA ────────────────────────────────────────────────────────
# Starts the Ollama server in the background if it's not already running.
pgrep -x ollama > /dev/null || ollama serve > /dev/null 2>&1 &
```

After editing, reload your shell config:

```bash
source ~/.bashrc
```

---

## Usage

### Recording Starts Automatically

Just open a terminal and work normally. When you close it, the report is generated in the background. A desktop notification will appear when it's ready.

Reports are saved to:
```
~/session_reports/<session_name>_report.pdf
~/session_reports/<session_name>_report.docx
```

---

### Opt Out of Recording

If you don't want a report generated for the current session, run:

```bash
nolog
```

The session log will still be captured by `script`, but the processor will skip it on exit.

---

### Name a Session

To give a session a meaningful report filename instead of the default timestamp:

```bash
logname docker-setup
```

The report will be saved as `docker-setup_report.pdf` and `docker-setup_report.docx`.

---

### Process a Log Manually

You can run the processor on any existing typescript log directly:

```bash
python3 ~/bin/session_report.py ~/session_logs/session_20250601_143022.log
```

---

## Report Contents

Each report includes:

| Section | Source | Description |
|---|---|---|
| **Summary** | LLM (qwen2.5:3b) | 2–3 sentence description of what the session accomplished |
| **Commands Used** | Python parser | Deduplicated list of non-trivial successful commands |
| **Commands with Output** | Python parser | Full table: command → status → truncated output |
| **Errors & Explanations** | LLM (qwen2.5:3b) | Per-error: what went wrong + how to fix it |
| **Recommendations** | LLM (qwen2.5:3b) | Actionable tips based on the session |

> **Design principle:** Python owns structure, the LLM owns prose. Command extraction, status classification, and deduplication are all done with regex and keyword matching — never delegated to the LLM. The LLM only writes natural language.

---

## Configuration

All config is at the top of `~/bin/session_report.py`:

```python
OLLAMA_URL   = "http://localhost:11434/api/generate"
OLLAMA_MODEL = "qwen2.5:3b"     # swap to any model you have pulled
OUTPUT_DIR   = Path.home() / "session_reports"
```

Other tunable values inside the script:

| Variable | Location | Default | Purpose |
|---|---|---|---|
| `num_predict` | `query_ollama()` | `800` | Max tokens in LLM response — caps inference time |
| `timeout` | `query_ollama()` | `300s` | Per-request timeout before retry |
| `retries` | `query_ollama()` | `2` | Retry attempts on timeout |
| Max errors sent to LLM | `build_prompt()` | `10` | Keeps prompt size bounded |
| Max commands sent to LLM | `build_prompt()` | `60` | Keeps prompt size bounded |
| Output truncation | `render_*()` | `400–800 chars` | Per-command output length in reports |
| Min session size | `_on_terminal_exit` in `.bashrc` | `200 bytes` | Skip trivial sessions |

---

## Architecture & Design Decisions

**Why `script` instead of a custom PTY?**  
`script` is a battle-tested POSIX utility that captures the full terminal byte stream including timing. It requires zero Python dependencies for capture and works with any shell.

**Why `qwen2.5:3b` instead of a larger model?**  
The target hardware has 2 GB VRAM (NVIDIA MX450), making GPU inference impractical for 7B+ models. `qwen2.5:3b` fits comfortably in RAM and produces coherent prose for the narrow summarisation task required.

**Why not delegate command extraction to the LLM?**  
Early iterations that asked the LLM to identify commands and errors resulted in hallucinated entries and inconsistent JSON. The regex prompt-line parser is deterministic and fast.

**Why `keep_alive: 1h` in the Ollama payload?**  
Ollama unloads the model from memory after 5 minutes by default. Since reports are often generated in bursts (multiple terminal exits close together), keeping the model warm avoids repeated cold-load latency.

**Why `VSCODE_SHELL_INTEGRATION=0`?**  
VS Code injects `OSC 633` escape sequences into the prompt for its shell integration features. These sequences corrupt command boundary detection in the parser. Disabling integration for the `script` subprocess removes them at source, which is cleaner than stripping them all in post-processing (though the stripper still handles any that slip through).

---

## Troubleshooting

**No report generated after closing terminal**
- Check `~/session_logs/<session>_process.log` for the error output
- Ensure Ollama is running: `curl http://localhost:11434/api/tags`
- Ensure the model is pulled: `ollama list`

**"Model returned non-JSON" error in process log**
- The LLM response overflowed or timed out mid-token. Try lowering `num_predict` or reducing `Max commands sent to LLM` in `build_prompt()`.
- A raw fallback file is saved to `~/session_reports/<session>_raw.txt` — inspect it with `cat` to see what Ollama actually returned.

**Report shows no commands**
- The prompt pattern expects the format `user@host:path$ command`. If your PS1 is heavily customised, the regex in `parse_session()` may not match. Print a few lines of a cleaned log to verify: `python3 -c "import session_report; print(session_report.clean_typescript('yourfile.log')[:2000])"`.

**Ollama times out on long sessions**
- Reduce the number of commands and errors sent to the LLM by lowering the slice limits in `build_prompt()` (`[:60]` and `[:10]`).
- Reduce `num_predict` further (e.g. `400`).

**PDF renders with garbled characters**
- Ensure WeasyPrint is installed: `pip show weasyprint`
- The `clean_typescript()` function strips illegal XML control characters, which prevents python-docx crashes. If you're seeing issues, check that the ANSI stripper patterns cover your terminal's specific escape sequences.

**`nolog` or `logname` commands not found**
- These functions are defined in `~/.bashrc`. Make sure you've sourced it: `source ~/.bashrc`
- Confirm you're in an interactive shell inside the `script` session (the functions must be defined after the `exec script` line).