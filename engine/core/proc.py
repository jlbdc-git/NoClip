"""Subprocess helpers. All external tools run through here.

Rules enforced:
- Never use shell=True; arguments are always lists.
- Every call has a timeout.
- stderr/stdout are captured and truncated before being surfaced.
"""
from __future__ import annotations

import subprocess
from typing import List, Optional, Tuple

from core.errors import ExternalToolError

MAX_CAPTURE_CHARS = 8000


def _tail(text: str, limit: int = MAX_CAPTURE_CHARS) -> str:
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    return "…" + text[-limit:]


def run_command(
    cmd: List[str],
    *,
    timeout: float = 20.0,
    cwd: Optional[str] = None,
    tool_name: Optional[str] = None,
    max_capture_chars: int = MAX_CAPTURE_CHARS,
) -> Tuple[int, str, str]:
    """Run a command and return (returncode, stdout, stderr).

    Raises ExternalToolError when the executable cannot be started or times out.
    Non-zero exit codes are returned to the caller (they are often meaningful).
    """
    cmd = [str(part) for part in cmd]
    try:
        completed = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            cwd=cwd,
            shell=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except FileNotFoundError as exc:
        raise ExternalToolError(
            f"Executable not found: {cmd[0]}",
            details={"tool": tool_name or cmd[0], "reason": "not_found"},
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise ExternalToolError(
            f"Command timed out after {timeout}s: {cmd[0]}",
            details={"tool": tool_name or cmd[0], "reason": "timeout"},
        ) from exc
    except OSError as exc:
        raise ExternalToolError(
            f"Failed to start {cmd[0]}: {exc}",
            details={"tool": tool_name or cmd[0], "reason": "os_error"},
        ) from exc
    return (completed.returncode,
            _tail(completed.stdout or "", max_capture_chars),
            _tail(completed.stderr or "", max_capture_chars))
