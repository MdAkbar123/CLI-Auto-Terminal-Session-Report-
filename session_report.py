#!/usr/bin/env python3
"""
Terminal Session Report Generator
Cleans a `script` typescript file, sends it to a local Ollama model,
and renders the structured output as a PDF and DOCX.
"""

import sys
import re
import json
import requests
from pathlib import Path
from datetime import datetime

# ─── CONFIG ───────────────────────────────────────────────────────────────────
OLLAMA_URL   = "http://localhost:11434/api/generate"
OLLAMA_MODEL = "qwen2.5:3b"        # change to whatever model you have pulled
OUTPUT_DIR   = Path.home() / "session_reports"
# ──────────────────────────────────────────────────────────────────────────────


def strip_ansi(text: str) -> str:
    """Remove ALL terminal escape sequences including OSC and VS Code shell integration."""
    # 1. VS Code shell integration: ESC ] 633 ; ... BEL  (must come first)
    text = re.sub(r'\x1B\]633;[^\x07]*\x07', '', text)
    # 2. All other OSC sequences: ESC ] ... BEL or ESC ] ... ESC \
    text = re.sub(r'\x1B\][^\x07\x1B]*(?:\x07|\x1B\\)', '', text)
    # 3. Standard ANSI CSI sequences
    text = re.sub(r'\x1B[@-Z\\-_]|\x1B\[[0-?]*[ -/]*[@-~]', '', text)
    # 4. Carriage returns
    text = re.sub(r'\r', '', text)
    return text

def parse_session(text: str) -> list:
    """
    Detect prompt lines like 'user@host:path$ command'
    and pair each command with the output that follows it.
    Returns list of {command, output} dicts.
    """
    prompt_pattern = re.compile(
        r'^(?:\([^)]+\)\s*)?[a-zA-Z0-9_\-]+@[a-zA-Z0-9_\-]+:[~\w/ .\-]*[\$#]\s*(.+)$')
    lines = text.splitlines()
    entries = []
    i = 0
    while i < len(lines):
        m = prompt_pattern.match(lines[i])
        if m:
            cmd = m.group(1).strip()
            # collect output lines until next prompt or EOF
            output_lines = []
            i += 1
            while i < len(lines) and not prompt_pattern.match(lines[i]):
                output_lines.append(lines[i])
                i += 1
            if cmd and cmd != 'exit':
                entries.append({
                    "command": cmd,
                    "output": '\n'.join(output_lines).strip()
                })
        else:
            i += 1
    return entries

def process_line_editing(text: str) -> str:
    """
    Simulate terminal line editing:
    - \r  (carriage return) resets to line start (overwrites)
    - \x08 (backspace) removes the last character
    This reconstructs what was actually visible/committed on screen.
    """
    lines = text.split('\n')
    processed = []
    for line in lines:
        buf = []
        for ch in line:
            if ch == '\r':
                buf = []          # carriage return → wipe line buffer
            elif ch == '\x08':    # backspace → remove last char
                if buf:
                    buf.pop()
            else:
                buf.append(ch)
        processed.append(''.join(buf))
    return '\n'.join(processed)


def clean_typescript(filepath: str) -> str:
    with open(filepath, 'r', errors='replace') as f:
        raw = f.read()
        
    cleaned = strip_ansi(raw)
    cleaned = process_line_editing(cleaned)
    
    # NEW: Strip all illegal XML control characters (keeps \n, \t, \r)
    # This prevents python-docx from crashing on invisible characters.
    cleaned = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]', '', cleaned)
    
    lines = [l for l in cleaned.splitlines()
             if not l.startswith('Script started') and
                not l.startswith('Script done')]
    return '\n'.join(lines)

def query_ollama(prompt: str, retries: int = 2) -> str:
    payload = {
        "model": OLLAMA_MODEL,
        "prompt": prompt,
        "stream": False,
        "keep_alive": "1h",  # Keeps model in memory for 1 hour after last use
        "options": {"temperature": 0.2, "num_predict": 800}  # cap output tokens
    }
    for attempt in range(retries + 1):
        try:
            response = requests.post(OLLAMA_URL, json=payload, timeout=300)
            response.raise_for_status()
            return response.json()["response"]
        except requests.exceptions.ReadTimeout:
            if attempt < retries:
                print(f"⏱ Ollama timed out, retry {attempt+1}/{retries}...")
            else:
                raise


def wait_for_ollama(timeout: int = 30):
    import time
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            r = requests.get("http://localhost:11434/api/tags", timeout=3)
            if r.status_code == 200:
                return True
        except requests.exceptions.ConnectionError:
            pass
        time.sleep(2)
    raise RuntimeError("Ollama did not become ready in time")

def classify_status(command: str, output: str) -> str:
    # error_keywords = ['error', 'not found', 'no such', 'denied', 'failed',
    #                   'cannot', 'invalid', 'unrecognized', 'command not found']
    """Classify command status purely in Python — never trust LLM for this."""
    
    # 1. EARLY EXIT: Ignore errors if the user is just asking for help/manuals
    if any(flag in command for flag in ['--help', '-h']) or command.startswith('man '):
        return 'success'
    # 2. CANCELED / INTERRUPTED COMMANDS: Look for Ctrl+C
    # We check both the literal '^C' string and the raw ASCII interrupt character (\x03)
    if '^C' in output or '\x03' in output or command.endswith('^C'):
        return 'stopped'

    output_lower = output.lower()
    error_phrases = [
        'command not found',
        'no such file or directory',
        'permission denied',
        'unrecognized option',
        'invalid option',
        'syntax error',
        'is a directory',
        'no space left on device'
    ]
    if any(phrase in output_lower for phrase in error_phrases):
        return 'error'
    
    # If the output explicitly starts with "error:" or "fatal:" (common in git, gcc, etc.)
    stripped_output = output_lower.strip()
    if stripped_output.startswith('error:') or stripped_output.startswith('fatal:'):
        return 'error'
    # cd, mkdir, rm etc. produce no output on success — that's fine
    no_output_ok = ['cd', 'mkdir', 'rm', 'rmdir', 'mv', 'cp', 'chmod',
                    'chown', 'touch', 'export', 'source', 'clear']
    base_cmd = command.split()[0] if command else ''
    if not output and base_cmd in no_output_ok:
        return 'success'
    if not output:
        return 'success'   # no output = success by default
    return 'success'



def build_prompt(entries: list, errors_only: list) -> str:
    errors_text = '\n'.join(
        f"CMD: {e['command']}\nERROR: {e['output'][:200]}\n---"
        for e in errors_only[:10]          # max 10 errors
    ) or "None"

    all_cmds = '\n'.join(
        f"{e['command']}"                  # just the command, no output
        for e in entries[:60]              # max 60 commands
    )
    return f"""You are analyzing a terminal session. Respond with ONLY valid JSON — no markdown, no backticks, no explanation.
Commands run:
{all_cmds}

Errors encountered:
{errors_text}

Return this exact JSON structure:
{{
  "session_summary": "2-3 sentence summary of what the user was doing",
  "error_explanations": [
    {{
      "command": "<the failed command>",
      "error_message": "<brief error description(max 3 sentences)>",
      "explanation": "<how to fix it in 15 words or less>"
    }}
  ],
  "recommendations": [
    "<actionable tip 1>",
    "<actionable tip 2>"
  ]
}}"""
def render_pdf(report: dict, output_path: Path, session_name: str):
    """Render report dict to PDF using WeasyPrint."""
    from weasyprint import HTML

    now = datetime.now().strftime("%Y-%m-%d %H:%M")

    def rows(items):
        return ''.join(
            f'<tr><td><code>{i["command"]}</code></td>'
            f'<td class="status {i["status"]}">{i["status"].upper()}</td>'
            f'<td><pre>{i["output"][:800]}</pre></td></tr>'
            for i in items
        )

    error_section = ""
    if report.get("errors"):
        error_rows = ''.join(
            f'<div class="error-block">'
            f'<code>{e["command"]}</code>'
            f'<p class="err-msg">{e["error_message"]}</p>'
            f'<p class="explanation">💡 {e["explanation"]}</p>'
            f'</div>'
            for e in report["errors"]
        )
        error_section = f"<h2>⚠ Errors &amp; Explanations</h2>{error_rows}"

    cmd_list = ''.join(f'<li><code>{c}</code></li>' for c in report.get("commands_list", []))
    recs = ''.join(f'<li>{r}</li>' for r in report.get("recommendations", []))

    html = f"""
    <html><head><style>
      body {{ font-family: 'Segoe UI', sans-serif; margin: 40px; color: #1a1a2e; }}
      h1   {{ color: #16213e; border-bottom: 3px solid #0f3460; padding-bottom: 8px; }}
      h2   {{ color: #0f3460; margin-top: 32px; }}
      pre  {{ background: #f4f4f4; padding: 8px; border-radius: 4px; white-space: pre-wrap; word-break: break-all; font-size: 12px; }}
      code {{ background: #eef; padding: 2px 6px; border-radius: 3px; font-size: 13px; }}
      table {{ width: 100%; border-collapse: collapse; font-size: 12px; }}
      th   {{ background: #16213e; color: white; padding: 8px; text-align: left; }}
      td   {{ padding: 6px 8px; border-bottom: 1px solid #ddd; vertical-align: top; }}
      .status {{ font-weight: bold; width: 80px; }}
      .success {{ color: green; }} .error {{ color: red; }} .warning {{ color: orange; }}
      .error-block {{ background: #fff5f5; border-left: 4px solid #e53e3e; padding: 12px; margin: 12px 0; border-radius: 4px; }}
      .err-msg {{ color: #c0392b; font-family: monospace; font-size: 12px; }}
      .explanation {{ color: #2d3748; margin-top: 6px; }}
      .meta {{ color: #666; font-size: 13px; margin-bottom: 20px; }}
    </style></head><body>
      <h1>🖥 Terminal Session Report</h1>
      <p class="meta">Session: <strong>{session_name}</strong> &nbsp;|&nbsp; Generated: {now} &nbsp;|&nbsp; Model: {OLLAMA_MODEL}</p>
      <h2>📋 Summary</h2>
      <p>{report.get("session_summary", "N/A")}</p>
      <h2>🔧 Commands Used</h2>
      <ul>{cmd_list}</ul>
      <h2>📄 Commands with Output</h2>
      <table><tr><th>Command</th><th>Status</th><th>Output</th></tr>
      {rows(report.get("commands_with_output", []))}</table>
      {error_section}
      {'<h2>💡 Recommendations</h2><ul>' + recs + '</ul>' if recs else ''}
    </body></html>
    """
    HTML(string=html).write_pdf(str(output_path))


def render_docx(report: dict, output_path: Path, session_name: str):
    """Render report dict to DOCX using python-docx."""
    from docx import Document
    from docx.shared import Pt, RGBColor
    from docx.enum.text import WD_ALIGN_PARAGRAPH

    doc = Document()
    doc.add_heading(f"Terminal Session Report — {session_name}", 0)
    doc.add_paragraph(f"Generated: {datetime.now().strftime('%Y-%m-%d %H:%M')} | Model: {OLLAMA_MODEL}")

    doc.add_heading("Summary", level=1)
    doc.add_paragraph(report.get("session_summary", ""))

    doc.add_heading("Commands Used", level=1)
    for cmd in report.get("commands_list", []):
        p = doc.add_paragraph(style='List Bullet')
        run = p.add_run(cmd)
        run.font.name = 'Courier New'

    doc.add_heading("Commands with Output", level=1)
    table = doc.add_table(rows=1, cols=3)
    table.style = 'Table Grid'
    hdr = table.rows[0].cells
    hdr[0].text, hdr[1].text, hdr[2].text = 'Command', 'Status', 'Output'
    for item in report.get("commands_with_output", []):
        row = table.add_row().cells
        row[0].text = item["command"]
        row[1].text = item["status"].upper()
        row[2].text = item["output"][:500]

    if report.get("errors"):
        doc.add_heading("Errors & Explanations", level=1)
        for e in report["errors"]:
            doc.add_paragraph(f"Command: {e['command']}", style='List Bullet')
            doc.add_paragraph(f"Error: {e['error_message']}")
            p = doc.add_paragraph(f"Explanation: {e['explanation']}")
            p.runs[0].bold = True

    if report.get("recommendations"):
        doc.add_heading("Recommendations", level=1)
        for r in report["recommendations"]:
            doc.add_paragraph(r, style='List Bullet')

    doc.save(str(output_path))


def main():
    if len(sys.argv) < 2:
        print("Usage: session_report.py <typescript_file>")
        sys.exit(1)

    log_path     = sys.argv[1]
    session_name = Path(log_path).stem
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    print("🧹 Cleaning ANSI codes...")
    clean_text = clean_typescript(log_path)

    print("🔍 Parsing session...")
    entries = parse_session(clean_text)

    # Python-driven classification — never trust LLM for status/errors
    for e in entries:
        e['status'] = classify_status(e['command'], e['output'])

    errors_only = [e for e in entries if e['status'] == 'error']

    # Deduplicated unique commands (preserving order)
    seen = set()
    trivial_commands = ['ls', 'cd', 'pwd', 'clear', 'echo', 'cat', 'history']
    unique_commands = []
    for e in entries:
        if not e['command']:
            continue
        
        if e['command'] not in seen and e['command'].split()[0] not in trivial_commands and e['status'] == 'success':
            seen.add(e['command'])
            unique_commands.append(e['command'])

    print(f"   Found {len(entries)} commands ({len(unique_commands)} unique), {len(errors_only)} errors")
    print("⏳ Waiting for Ollama...")
    wait_for_ollama()
    print(f"🤖 Querying Ollama ({OLLAMA_MODEL})...")
    raw_json = query_ollama(build_prompt(entries, errors_only))
    match = re.search(r'\{.*\}', raw_json, re.DOTALL)
    if match:
        raw_json = match.group(0)

    try:
        llm = json.loads(raw_json)
    except json.JSONDecodeError:
        print("⚠ Model returned non-JSON. Raw response:")
        print(repr(raw_json[:500]))          # show first 500 chars
        fallback = OUTPUT_DIR / f"{session_name}_raw.txt"
        fallback.write_text(raw_json)
        sys.exit(1)
    # Build final report — Python owns structure, LLM owns prose
    report = {
        'session_summary':    llm.get('session_summary', 'N/A'),
        'commands_list':      unique_commands,
        'commands_with_output': [
            {
                'command': e['command'],
                'output':  (e['output'] or '(no output)')[:400],
                'status':  e['status']
            }
            for e in entries
        ],
        'errors': [
            {
                'command':       ex.get('command', ''),
                'error_message': ex.get('error_message', ''),
                'explanation':   ex.get('explanation', '')
            }
            for ex in llm.get('error_explanations', [])
        ],
        'recommendations': llm.get('recommendations', [])
    }

    pdf_path  = OUTPUT_DIR / f"{session_name}_report.pdf"
    docx_path = OUTPUT_DIR / f"{session_name}_report.docx"

    print("📄 Rendering PDF...")
    try:
        render_pdf(report, pdf_path, session_name)
        print(f"✅ PDF:  {pdf_path}")
    except ImportError:
        print("⚠ WeasyPrint not installed, skipping PDF.")

    print("📝 Rendering DOCX...")
    try:
        render_docx(report, docx_path, session_name)
        print(f"✅ DOCX: {docx_path}")
    except ImportError:
        print("⚠ python-docx not installed, skipping DOCX.")
if __name__ == "__main__":
    main()


