"""Isolate local HTML layout probes from the user's normal Edge profile."""
from pathlib import Path
import subprocess


def edge_probe_args(edge, temporary_root, width, height, html_file):
    return [str(edge), "--headless=new", "--disable-gpu", "--in-process-gpu",
            "--disable-gpu-sandbox", "--no-sandbox", "--no-first-run",
            f"--user-data-dir={Path(temporary_root) / f'edge-{width}-{height}'}",
            f"--window-size={width},{height}", "--dump-dom", html_file.as_uri()]


def run_edge_probe(edge, temporary_root, width, height, html_file):
    return subprocess.run(edge_probe_args(edge, temporary_root, width, height, html_file),
                          capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
