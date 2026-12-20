"""MuseScore Studio 4.x MCP Server (stdio) + Local HTTP Polling Bridge.

Runs a FastMCP server over stdio for Google Antigravity while hosting a
lightweight loopback-only HTTP server (default: http://127.0.0.1:8765) in a
background thread. The MuseScore QML bridge plugin polls `/poll` and posts
command results back to `/result` using Timer + XMLHttpRequest.

IMPORTANT: Never print to stdout in this process, as stdout carries MCP
JSON-RPC frames. All diagnostic logging goes to stderr.
"""

from __future__ import annotations

import collections
import json
import logging
import os
import re
import sys
import threading
import time
import urllib.parse
import uuid
from fractions import Fraction
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from mcp.server.fastmcp import FastMCP

# ---------------------------------------------------------------------------
# Logging (stderr ONLY — stdout is reserved for MCP stdio transport)
# ---------------------------------------------------------------------------

logging.basicConfig(
    level=os.environ.get("MUSESCORE_MCP_LOG_LEVEL", "INFO").upper(),
    format="[musescore-mcp] %(levelname)s: %(message)s",
    stream=sys.stderr,
)
logger = logging.getLogger("musescore_mcp")

DEFAULT_HOST = os.environ.get("MUSESCORE_BRIDGE_HOST", "127.0.0.1")
DEFAULT_PORT = int(os.environ.get("MUSESCORE_BRIDGE_PORT", "8765"))
MAX_BODY_BYTES = 5 * 1024 * 1024  # 5 MiB safety cap
CONNECTION_TIMEOUT_SEC = 5.0
DEFAULT_COMMAND_TIMEOUT_SEC = 15.0

# ---------------------------------------------------------------------------
# Music theory helpers
# ---------------------------------------------------------------------------

_NOTE_NAME_RE = re.compile(
    r"^\s*([A-Ga-g])\s*(#{1,2}|b{1,2}|♯{1,2}|♭{1,2}|x)?\s*(-?\d+)\s*$"
)
_LETTER_TO_SEMITONE = {
    "C": 0,
    "D": 2,
    "E": 4,
    "F": 5,
    "G": 7,
    "A": 9,
    "B": 11,
}
_LETTER_TO_TPC = {
    "F": 13,
    "C": 14,
    "G": 15,
    "D": 16,
    "A": 17,
    "E": 18,
    "B": 19,
}
_ACCIDENTAL_TO_DELTA = {
    "": 0,
    "#": 1,
    "♯": 1,
    "##": 2,
    "♯♯": 2,
    "x": 2,
    "b": -1,
    "♭": -1,
    "bb": -2,
    "♭♭": -2,
}
_NAMED_DURATIONS: dict[str, tuple[int, int]] = {
    "whole": (1, 1),
    "semibreve": (1, 1),
    "half": (1, 2),
    "minim": (1, 2),
    "quarter": (1, 4),
    "crotchet": (1, 4),
    "eighth": (1, 8),
    "quaver": (1, 8),
    "16th": (1, 16),
    "sixteenth": (1, 16),
    "semiquaver": (1, 16),
    "32nd": (1, 32),
    "thirty-second": (1, 32),
    "64th": (1, 64),
    "dotted_whole": (3, 2),
    "dotted_half": (3, 4),
    "dotted_quarter": (3, 8),
    "dotted_eighth": (3, 16),
    "dotted_16th": (3, 32),
}
_KEYSIG_TO_NAMES: dict[int, str] = {
    -7: "Cb major / Ab minor",
    -6: "Gb major / Eb minor",
    -5: "Db major / Bb minor",
    -4: "Ab major / F minor",
    -3: "Eb major / C minor",
    -2: "Bb major / G minor",
    -1: "F major / D minor",
    0: "C major / A minor",
    1: "G major / E minor",
    2: "D major / B minor",
    3: "A major / F# minor",
    4: "E major / C# minor",
    5: "B major / G# minor",
    6: "F# major / D# minor",
    7: "C# major / A# minor",
}
_TPC_TO_NAME: dict[int, str] = {
    -1: "Fbb", 0: "Cbb", 1: "Gbb", 2: "Dbb", 3: "Abb", 4: "Ebb", 5: "Bbb",
    6: "Fb", 7: "Cb", 8: "Gb", 9: "Db", 10: "Ab", 11: "Eb", 12: "Bb",
    13: "F", 14: "C", 15: "G", 16: "D", 17: "A", 18: "E", 19: "B",
    20: "F#", 21: "C#", 22: "G#", 23: "D#", 24: "A#", 25: "E#", 26: "B#",
    27: "F##", 28: "C##", 29: "G##", 30: "D##", 31: "A##", 32: "E##", 33: "B##",
}
_SEMITONE_TO_SHARP_NAME = [
    "C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"
]


def key_signature_label(fifths: int) -> str:
    """Return a human-readable major/minor label for a MuseScore key signature."""
    return _KEYSIG_TO_NAMES.get(int(fifths), f"fifths={fifths}")


def midi_to_note_name(midi: int, tpc: int | None = None) -> str:
    """Convert a MIDI pitch (and optional MuseScore TPC) to scientific pitch name."""
    if tpc is not None and tpc in _TPC_TO_NAME:
        base_name = _TPC_TO_NAME[tpc]
        letter = base_name[0]
        acc_str = base_name[1:]
        acc = _ACCIDENTAL_TO_DELTA.get(acc_str, 0)
        pc_natural = _LETTER_TO_SEMITONE[letter]
        octave = (midi - acc - pc_natural) // 12 - 1
        return f"{base_name}{octave}"
    octave = (midi // 12) - 1
    return f"{_SEMITONE_TO_SHARP_NAME[midi % 12]}{octave}"


def parse_single_pitch(value: int | str) -> dict[str, Any]:
    """Parse a MIDI pitch integer or scientific note name into {midi, tpc, label}.

    Raises ValueError on invalid input.
    """
    if isinstance(value, bool):
        raise ValueError("Pitch cannot be a boolean.")
    if isinstance(value, int):
        if not (0 <= value <= 127):
            raise ValueError(f"MIDI pitch {value} is out of range (0-127).")
        return {"midi": value, "tpc": None, "label": midi_to_note_name(value)}
    if isinstance(value, str):
        match = _NOTE_NAME_RE.match(value)
        if not match:
            raise ValueError(
                f"Invalid pitch '{value}'. Use a MIDI int (0-127) or note name like 'C4', 'F#5', 'Bb3'."
            )
        letter = match.group(1).upper()
        acc_raw = match.group(2) or ""
        octave = int(match.group(3))
        acc = _ACCIDENTAL_TO_DELTA[acc_raw]
        midi = (octave + 1) * 12 + _LETTER_TO_SEMITONE[letter] + acc
        if not (0 <= midi <= 127):
            raise ValueError(f"Note '{value}' maps to MIDI {midi}, out of range (0-127).")
        tpc = _LETTER_TO_TPC[letter] + acc * 7
        if not (-1 <= tpc <= 33):
            tpc = None
        return {"midi": midi, "tpc": tpc, "label": midi_to_note_name(midi, tpc)}
    raise ValueError(f"Unsupported pitch type: {type(value).__name__}")


def parse_duration(value: str | dict[str, Any]) -> dict[str, int]:
    """Parse a duration specification into {'numerator': int, 'denominator': int}.

    Accepts fraction strings ('1/4', '3/8', '1/16'), named durations
    ('quarter', 'eighth', 'dotted_quarter'), or dicts {'numerator': 1, 'denominator': 4}.
    """
    if isinstance(value, dict):
        if "numerator" not in value or "denominator" not in value:
            raise ValueError(
                "Duration dict must include 'numerator' and 'denominator'."
            )
        num = int(value["numerator"])
        den = int(value["denominator"])
    elif isinstance(value, str):
        cleaned = value.strip().lower().replace(" ", "_")
        if cleaned in _NAMED_DURATIONS:
            num, den = _NAMED_DURATIONS[cleaned]
        elif "/" in cleaned:
            parts = cleaned.split("/", 1)
            if len(parts) != 2:
                raise ValueError(f"Invalid duration fraction '{value}'.")
            num = int(parts[0])
            den = int(parts[1])
        elif cleaned.isdigit():
            # e.g. "4" -> whole note, "1" -> whole note? Keep strict to avoid ambiguity.
            raise ValueError(
                f"Ambiguous duration '{value}'. Use a fraction like '1/4' or name like 'quarter'."
            )
        else:
            raise ValueError(
                f"Unknown duration '{value}'. Use fractions like '1/4', '3/8' or names like 'quarter', 'dotted_quarter'."
            )
    else:
        raise ValueError(f"Unsupported duration type: {type(value).__name__}")

    if num <= 0 or den <= 0:
        raise ValueError(f"Duration must be positive, got {num}/{den}.")
    frac = Fraction(num, den)
    num, den = frac.numerator, frac.denominator
    # Standard MuseScore cursor.setDuration uses power-of-2 denominators (1..64)
    if den > 128 or (den & (den - 1)) != 0:
        raise ValueError(
            f"Duration denominator must be a power of 2 up to 128 (e.g. 1, 2, 4, 8, 16, 32, 64), got {num}/{den}."
        )
    if num > 15:
        raise ValueError(
            f"Duration numerator {num}/{den} is too large for a single note; split across multiple notes or ties."
        )
    return {"numerator": num, "denominator": den}


def normalize_note_entry(entry: dict[str, Any], index: int) -> dict[str, Any]:
    """Validate and normalize a single entry for add_notes."""
    if not isinstance(entry, dict):
        raise ValueError(f"notes[{index}] must be a dict.")
    if "measure" not in entry or "beat" not in entry or "duration" not in entry:
        raise ValueError(
            f"notes[{index}] must include 'measure', 'beat', and 'duration'."
        )
    measure = int(entry["measure"])
    if measure < 1:
        raise ValueError(f"notes[{index}].measure must be >= 1, got {measure}.")
    beat = float(entry["beat"])
    if beat < 1.0:
        raise ValueError(f"notes[{index}].beat must be >= 1.0, got {beat}.")
    duration = parse_duration(entry["duration"])

    raw_pitch = entry.get("pitch", None)
    if raw_pitch is None or (
        isinstance(raw_pitch, str) and raw_pitch.strip().lower() in ("rest", "r", "")
    ):
        return {
            "measure": measure,
            "beat": beat,
            "is_rest": True,
            "pitches": [],
            "duration": duration,
        }

    if isinstance(raw_pitch, list):
        if not raw_pitch:
            raise ValueError(
                f"notes[{index}].pitch list cannot be empty (use null or 'rest' for a rest)."
            )
        pitches = [parse_single_pitch(p) for p in raw_pitch]
    else:
        pitches = [parse_single_pitch(raw_pitch)]

    return {
        "measure": measure,
        "beat": beat,
        "is_rest": False,
        "pitches": pitches,
        "duration": duration,
    }


def normalize_chord_entry(entry: dict[str, Any], index: int) -> dict[str, Any]:
    """Validate and normalize a single entry for add_chord_symbols."""
    if not isinstance(entry, dict):
        raise ValueError(f"chords[{index}] must be a dict.")
    if "measure" not in entry or "beat" not in entry:
        raise ValueError(f"chords[{index}] must include 'measure' and 'beat'.")
    symbol = entry.get("symbol")
    if symbol is None:
        symbol = entry.get("chord") or entry.get("text")
    if not isinstance(symbol, str) or not symbol.strip():
        raise ValueError(
            f"chords[{index}].symbol must be a non-empty string (e.g. 'Cmaj7', 'Am', 'G7')."
        )
    measure = int(entry["measure"])
    if measure < 1:
        raise ValueError(f"chords[{index}].measure must be >= 1, got {measure}.")
    beat = float(entry["beat"])
    if beat < 1.0:
        raise ValueError(f"chords[{index}].beat must be >= 1.0, got {beat}.")
    return {
        "measure": measure,
        "beat": beat,
        "symbol": symbol.strip(),
    }


def _enrich_score_info(data: Any) -> Any:
    """Add human-readable labels to score info returned from QML."""
    if not isinstance(data, dict):
        return data
    enriched = dict(data)
    if "keySignature" in enriched and "keySignatureName" not in enriched:
        try:
            enriched["keySignatureName"] = key_signature_label(
                int(enriched["keySignature"])
            )
        except (TypeError, ValueError):
            pass
    return enriched


def _enrich_measures(data: Any) -> Any:
    """Ensure note entries in read_measures include readable note names."""
    if not isinstance(data, dict):
        return data
    parts = data.get("parts")
    if isinstance(parts, list):
        for part in parts:
            measures = part.get("measures") if isinstance(part, dict) else None
            if not isinstance(measures, list):
                continue
            for m in measures:
                if not isinstance(m, dict):
                    continue
                if "keySignature" in m and "keySignatureName" not in m:
                    try:
                        m["keySignatureName"] = key_signature_label(
                            int(m["keySignature"])
                        )
                    except (TypeError, ValueError):
                        pass
                events = m.get("events")
                if not isinstance(events, list):
                    continue
                for ev in events:
                    notes = ev.get("notes") if isinstance(ev, dict) else None
                    if not isinstance(notes, list):
                        continue
                    for n in notes:
                        if isinstance(n, dict) and "pitch" in n and "name" not in n:
                            tpc = n.get("tpc") if isinstance(n.get("tpc"), int) else None
                            try:
                                n["name"] = midi_to_note_name(int(n["pitch"]), tpc)
                            except (TypeError, ValueError):
                                pass
    return data


# ---------------------------------------------------------------------------
# Thread-safe command queue + Local HTTP Polling Bridge
# ---------------------------------------------------------------------------


class _PendingCommand:
    __slots__ = ("cmd_id", "deadline", "event", "response")

    def __init__(self, cmd_id: str, deadline: float) -> None:
        self.cmd_id = cmd_id
        self.deadline = deadline
        self.event = threading.Event()
        self.response: dict[str, Any] | None = None


class MuseScoreBridge:
    """Thread-safe queue and loopback HTTP server bridging MCP <-> MuseScore QML."""

    def __init__(
        self,
        host: str = DEFAULT_HOST,
        port: int = DEFAULT_PORT,
        connection_timeout_sec: float = CONNECTION_TIMEOUT_SEC,
    ) -> None:
        self.host = host
        self.requested_port = port
        self.port = port
        self.connection_timeout_sec = connection_timeout_sec

        self._lock = threading.Lock()
        self._queue: collections.deque[dict[str, Any]] = collections.deque()
        self._pending: dict[str, _PendingCommand] = {}
        self._last_poll_mono: float | None = None
        self._client_info: dict[str, Any] = {}

        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._start_error: str | None = None
        self._running = False

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}"

    @property
    def start_error(self) -> str | None:
        with self._lock:
            return self._start_error

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._running

    def start(self) -> bool:
        """Start the loopback HTTP server in a daemon thread. Idempotent."""
        with self._lock:
            if self._running:
                return True
            self._start_error = None

        bridge = self

        class BridgeHandler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:
                # Suppress default HTTP access logs so stderr stays clean.
                logger.debug("HTTP %s", format % args)

            def _send_json(self, status: int, payload: dict[str, Any]) -> None:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(body)

            def _read_json_body(self) -> dict[str, Any]:
                length_raw = self.headers.get("Content-Length", "0")
                try:
                    length = int(length_raw)
                except ValueError as exc:
                    raise ValueError("Invalid Content-Length header.") from exc
                if length < 0 or length > MAX_BODY_BYTES:
                    raise ValueError(f"Request body too large (max {MAX_BODY_BYTES} bytes).")
                if length == 0:
                    return {}
                raw = self.rfile.read(length)
                data = json.loads(raw.decode("utf-8"))
                if not isinstance(data, dict):
                    raise ValueError("JSON body must be an object.")
                return data

            def do_GET(self) -> None:
                parsed = urllib.parse.urlparse(self.path)
                if parsed.path == "/health":
                    self._send_json(200, bridge.status_snapshot())
                    return
                if parsed.path == "/poll":
                    qs = urllib.parse.parse_qs(parsed.query)
                    meta = {k: v[0] for k, v in qs.items() if v}
                    if "has_score" in meta:
                        meta["has_score"] = meta["has_score"].lower() in (
                            "1",
                            "true",
                            "yes",
                        )
                    cmd = bridge.poll_next_command(meta or None)
                    if cmd is None:
                        self._send_json(200, {"has_command": False})
                    else:
                        self._send_json(200, {"has_command": True, "command": cmd})
                    return
                self._send_json(404, {"ok": False, "error": f"Unknown path: {parsed.path}"})

            def do_POST(self) -> None:
                parsed = urllib.parse.urlparse(self.path)
                try:
                    body = self._read_json_body()
                except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                    self._send_json(400, {"ok": False, "error": f"Invalid JSON: {exc}"})
                    return

                if parsed.path == "/poll":
                    cmd = bridge.poll_next_command(body or None)
                    if cmd is None:
                        self._send_json(200, {"has_command": False})
                    else:
                        self._send_json(200, {"has_command": True, "command": cmd})
                    return

                if parsed.path == "/result":
                    cmd_id = body.get("id")
                    if not isinstance(cmd_id, str) or not cmd_id:
                        self._send_json(
                            400, {"ok": False, "error": "Missing or invalid 'id'."}
                        )
                        return
                    accepted = bridge.submit_result(cmd_id, body)
                    if not accepted:
                        self._send_json(
                            404,
                            {
                                "ok": False,
                                "error": f"Unknown or expired command id: {cmd_id}",
                            },
                        )
                        return
                    self._send_json(200, {"ok": True})
                    return

                if parsed.path == "/disconnect":
                    bridge.mark_disconnected()
                    self._send_json(200, {"ok": True})
                    return

                self._send_json(404, {"ok": False, "error": f"Unknown path: {parsed.path}"})

        try:
            httpd = ThreadingHTTPServer((self.host, self.requested_port), BridgeHandler)
            httpd.daemon_threads = True
            actual_port = httpd.server_address[1]
        except OSError as exc:
            err = (
                f"Failed to bind local bridge at http://{self.host}:{self.requested_port}: {exc}. "
                "Check if another instance of musescore-antigravity-mcp is already running "
                "or set MUSESCORE_BRIDGE_PORT to a free port."
            )
            logger.error("%s", err)
            with self._lock:
                self._start_error = err
                self._running = False
            return False

        thread = threading.Thread(
            target=httpd.serve_forever,
            name="musescore-http-bridge",
            daemon=True,
        )
        with self._lock:
            self._httpd = httpd
            self._port = actual_port
            self.port = actual_port
            self._thread = thread
            self._running = True
        thread.start()
        logger.info("HTTP bridge listening on http://%s:%s", self.host, self.port)
        return True

    def stop(self) -> None:
        """Shut down the background HTTP server cleanly."""
        with self._lock:
            httpd = self._httpd
            thread = self._thread
            self._httpd = None
            self._thread = None
            self._running = False
            pending = list(self._pending.values())
            self._pending.clear()
            self._queue.clear()

        for item in pending:
            item.response = {
                "ok": False,
                "error": "Bridge server stopped before command completed.",
            }
            item.event.set()

        if httpd is not None:
            httpd.shutdown()
            httpd.server_close()
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)

    def _is_connected_locked(self, now: float) -> bool:
        if self._last_poll_mono is None:
            return False
        return (now - self._last_poll_mono) <= self.connection_timeout_sec

    def is_connected(self) -> bool:
        now = time.monotonic()
        with self._lock:
            return self._is_connected_locked(now)

    def mark_disconnected(self) -> None:
        with self._lock:
            self._last_poll_mono = None
            self._client_info = {}

    def status_snapshot(self) -> dict[str, Any]:
        now = time.monotonic()
        with self._lock:
            connected = self._is_connected_locked(now)
            last_poll_age = (
                round(now - self._last_poll_mono, 3)
                if self._last_poll_mono is not None
                else None
            )
            return {
                "ok": self._running and self._start_error is None,
                "running": self._running,
                "bridge_url": self.url,
                "connected": connected,
                "last_poll_age_sec": last_poll_age,
                "queue_size": len(self._queue),
                "pending_count": len(self._pending),
                "client_info": dict(self._client_info) if connected else {},
                "error": self._start_error,
            }

    def poll_next_command(
        self, client_info: dict[str, Any] | None = None
    ) -> dict[str, Any] | None:
        """Record a MuseScore heartbeat and pop the oldest non-expired command."""
        now = time.monotonic()
        with self._lock:
            self._last_poll_mono = now
            if client_info:
                self._client_info.update(client_info)
            while self._queue:
                cmd = self._queue.popleft()
                cmd_id = cmd["id"]
                pending = self._pending.get(cmd_id)
                if pending is None or now > pending.deadline:
                    # Caller already timed out; discard stale command safely.
                    self._pending.pop(cmd_id, None)
                    continue
                return cmd
            return None

    def submit_result(self, cmd_id: str, payload: dict[str, Any]) -> bool:
        """Deliver a command response from MuseScore to its waiting MCP caller."""
        now = time.monotonic()
        with self._lock:
            self._last_poll_mono = now
            pending = self._pending.pop(cmd_id, None)
            if pending is None:
                return False
            pending.response = payload
            pending.event.set()
            return True

    def send_command(
        self,
        action: str,
        params: dict[str, Any] | None = None,
        timeout_sec: float = DEFAULT_COMMAND_TIMEOUT_SEC,
        require_connected: bool = True,
    ) -> dict[str, Any]:
        """Enqueue a JSON command for MuseScore and wait for its response."""
        if not self.is_running:
            if not self.start():
                return {
                    "ok": False,
                    "error": self.start_error or "HTTP bridge server is not running.",
                }

        if require_connected and not self.is_connected():
            return {
                "ok": False,
                "error": (
                    "MuseScore Studio bridge plugin is not connected. "
                    f"Open MuseScore Studio, launch 'Antigravity Bridge', and ensure polling is active at {self.url}."
                ),
            }

        cmd_id = uuid.uuid4().hex
        deadline = time.monotonic() + timeout_sec
        pending = _PendingCommand(cmd_id=cmd_id, deadline=deadline)
        command = {
            "id": cmd_id,
            "action": action,
            "params": params or {},
        }

        with self._lock:
            self._pending[cmd_id] = pending
            self._queue.append(command)

        completed = pending.event.wait(timeout=timeout_sec)
        if not completed:
            with self._lock:
                self._pending.pop(cmd_id, None)
            return {
                "ok": False,
                "error": (
                    f"Timed out after {timeout_sec:.1f}s waiting for MuseScore to execute '{action}'. "
                    "Make sure the 'Antigravity Bridge' dialog in MuseScore is open and polling."
                ),
            }

        response = pending.response or {"ok": False, "error": "Empty response from MuseScore."}
        result: dict[str, Any] = {
            "ok": bool(response.get("ok", False)),
        }
        if "data" in response:
            result["data"] = response["data"]
        if response.get("error"):
            result["error"] = response["error"]
        if response.get("warnings"):
            result["warnings"] = response["warnings"]
        return result


# ---------------------------------------------------------------------------
# FastMCP Server & Tool Definitions
# ---------------------------------------------------------------------------

mcp = FastMCP("musescore-antigravity")
_bridge = MuseScoreBridge(host=DEFAULT_HOST, port=DEFAULT_PORT)


def get_bridge() -> MuseScoreBridge:
    """Return the active module-level bridge instance (starting if needed)."""
    if not _bridge.is_running and _bridge.start_error is None:
        _bridge.start()
    return _bridge


def set_bridge_for_testing(bridge: MuseScoreBridge) -> MuseScoreBridge:
    """Swap the module-level bridge (used by automated tests)."""
    global _bridge
    old = _bridge
    _bridge = bridge
    return old


@mcp.tool()
def ping_musescore() -> dict[str, Any]:
    """Check whether the MuseScore Studio QML bridge plugin is open and connected.

    Call this first before analyzing or editing a score. Returns bridge server
    status, connection state, MuseScore version/open-score metadata, and
    round-trip latency when connected.
    """
    bridge = get_bridge()
    status = bridge.status_snapshot()
    if not status["ok"]:
        return {
            "ok": False,
            "connected": False,
            "bridge_url": bridge.url,
            "error": status.get("error") or "Local HTTP bridge is not running.",
        }
    if not status["connected"]:
        return {
            "ok": False,
            "connected": False,
            "bridge_url": bridge.url,
            "last_poll_age_sec": status["last_poll_age_sec"],
            "message": (
                "MuseScore Studio bridge plugin is not currently connected. "
                "Open MuseScore Studio -> Plugins -> Antigravity Bridge and click 'Start'."
            ),
        }

    t0 = time.monotonic()
    resp = bridge.send_command("ping", {}, timeout_sec=3.0, require_connected=False)
    elapsed_ms = round((time.monotonic() - t0) * 1000.0, 1)
    if not resp["ok"]:
        return {
            "ok": False,
            "connected": False,
            "bridge_url": bridge.url,
            "roundtrip_ms": elapsed_ms,
            "error": resp.get("error", "Ping failed."),
        }

    data = resp.get("data") if isinstance(resp.get("data"), dict) else {}
    return {
        "ok": True,
        "connected": True,
        "bridge_url": bridge.url,
        "roundtrip_ms": elapsed_ms,
        "plugin_version": data.get("pluginVersion"),
        "musescore_version": data.get("musescoreVersion"),
        "has_score": data.get("hasScore"),
        "score_title": data.get("scoreTitle"),
        "client_info": status.get("client_info", {}),
    }


@mcp.tool()
def get_score_info() -> dict[str, Any]:
    """Read overview metadata from the currently open score in MuseScore Studio.

    Returns the score title, subtitle, composer, key signature (fifths integer
    and readable name), initial time signature, initial tempo in BPM, division
    (ticks per quarter note), total measure count, chord-symbol presence, and
    the list of instruments/parts with staff and track ranges.
    """
    resp = get_bridge().send_command("get_score_info", {})
    if resp["ok"] and "data" in resp:
        resp["data"] = _enrich_score_info(resp["data"])
    return resp


@mcp.tool()
def read_measures(
    start_measure: int = 1,
    end_measure: int = 8,
    part_index: int | None = None,
    part_name: str | None = None,
    include_rests: bool = False,
    include_harmonies: bool = True,
) -> dict[str, Any]:
    """Read notes, chords, optional rests, and chord symbols in a measure range.

    Args:
        start_measure: 1-based starting measure number (inclusive).
        end_measure: 1-based ending measure number (inclusive).
        part_index: Optional 0-based part index from get_score_info.
            If both part_index and part_name are omitted, all parts are read.
        part_name: Optional case-insensitive substring matching a part name
            (e.g. "Piano", "Violin"). Ignored if part_index is provided.
        include_rests: When True, include rest events alongside notes/chords.
        include_harmonies: When True, include chord symbols (Element.HARMONY).
    """
    if start_measure < 1:
        return {"ok": False, "error": "start_measure must be >= 1."}
    if end_measure < start_measure:
        return {"ok": False, "error": "end_measure must be >= start_measure."}
    if part_index is not None and part_index < 0:
        return {"ok": False, "error": "part_index must be >= 0."}

    params: dict[str, Any] = {
        "startMeasure": int(start_measure),
        "endMeasure": int(end_measure),
        "partIndex": int(part_index) if part_index is not None else None,
        "partName": part_name.strip() if isinstance(part_name, str) and part_name.strip() else None,
        "includeRests": bool(include_rests),
        "includeHarmonies": bool(include_harmonies),
    }
    resp = get_bridge().send_command("read_measures", params)
    if resp["ok"] and "data" in resp:
        resp["data"] = _enrich_measures(resp["data"])
    return resp


@mcp.tool()
def add_notes(
    notes: list[dict[str, Any]],
    part_index: int = 0,
    part_name: str | None = None,
    staff_offset: int = 0,
    voice: int = 0,
) -> dict[str, Any]:
    """Add notes, chords, or rests to a specific part and voice in one undo step.

    All edits are wrapped in curScore.startCmd() / curScore.endCmd() inside
    MuseScore Studio so the user can undo the entire batch with Ctrl+Z.

    Args:
        notes: Non-empty list of note dicts. Each dict requires:
            - measure (int): 1-based measure number.
            - beat (float): 1-based beat position inside the measure (e.g. 1, 1.5, 2).
            - pitch: MIDI int (0-127), note name string ("C4", "F#5", "Bb3"),
              list of pitches for a chord (["C4", "E4", "G4"]), or null/"rest".
            - duration: Fraction string ("1/4", "1/8", "3/8", "1/2", "1/1"),
              name ("quarter", "eighth", "dotted_quarter"), or
              {"numerator": 1, "denominator": 4}.
        part_index: 0-based part index (default 0). Used when part_name is omitted.
        part_name: Optional case-insensitive substring matching a part name.
        staff_offset: 0-based staff index within the part (e.g. 0=treble, 1=bass for Piano).
        voice: 0-based voice index (0-3, corresponding to MuseScore Voices 1-4).
    """
    if not isinstance(notes, list) or not notes:
        return {"ok": False, "error": "notes must be a non-empty list."}
    if part_index < 0:
        return {"ok": False, "error": "part_index must be >= 0."}
    if staff_offset < 0:
        return {"ok": False, "error": "staff_offset must be >= 0."}
    if not (0 <= voice <= 3):
        return {"ok": False, "error": "voice must be between 0 and 3 (Voices 1-4)."}

    try:
        normalized = [normalize_note_entry(entry, i) for i, entry in enumerate(notes)]
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}

    params: dict[str, Any] = {
        "partIndex": int(part_index) if not part_name else None,
        "partName": part_name.strip() if isinstance(part_name, str) and part_name.strip() else None,
        "staffOffset": int(staff_offset),
        "voice": int(voice),
        "notes": normalized,
    }
    return get_bridge().send_command("add_notes", params)


@mcp.tool()
def add_chord_symbols(
    chords: list[dict[str, Any]],
    part_index: int = 0,
    part_name: str | None = None,
    staff_offset: int = 0,
) -> dict[str, Any]:
    """Insert chord symbols (Element.HARMONY) at specified measures and beats.

    All chord symbols are inserted inside one curScore.startCmd() / endCmd()
    undo transaction.

    Args:
        chords: Non-empty list of dicts, each containing:
            - measure (int): 1-based measure number.
            - beat (float): 1-based beat position inside the measure (e.g. 1, 3).
            - symbol (str): Chord symbol text (e.g. "Cmaj7", "Dm7", "G7", "Am/E").
        part_index: 0-based part index to attach symbols to (default 0).
        part_name: Optional case-insensitive substring matching a part name.
        staff_offset: 0-based staff index within the target part (default 0).
    """
    if not isinstance(chords, list) or not chords:
        return {"ok": False, "error": "chords must be a non-empty list."}
    if part_index < 0:
        return {"ok": False, "error": "part_index must be >= 0."}
    if staff_offset < 0:
        return {"ok": False, "error": "staff_offset must be >= 0."}

    try:
        normalized = [normalize_chord_entry(entry, i) for i, entry in enumerate(chords)]
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}

    params: dict[str, Any] = {
        "partIndex": int(part_index) if not part_name else None,
        "partName": part_name.strip() if isinstance(part_name, str) and part_name.strip() else None,
        "staffOffset": int(staff_offset),
        "chords": normalized,
    }
    return get_bridge().send_command("add_chord_symbols", params)


@mcp.tool()
def transpose_range(
    start_measure: int,
    end_measure: int,
    semitones: int,
    part_index: int | None = None,
    part_name: str | None = None,
    prefer_flats: bool | None = None,
) -> dict[str, Any]:
    """Transpose existing notes in a measure range by a given number of semitones.

    Preserves clean enharmonic spelling by updating MuseScore's Tonal Pitch Class
    (tpc1 and tpc2) alongside MIDI pitch inside one undo transaction.

    Args:
        start_measure: 1-based starting measure number (inclusive).
        end_measure: 1-based ending measure number (inclusive).
        semitones: Number of semitones to shift (positive=up, negative=down,
            allowed range -48 to +48).
        part_index: Optional 0-based part index. If both part_index and part_name
            are omitted, all parts in the range are transposed.
        part_name: Optional case-insensitive substring matching a part name.
        prefer_flats: Optional enharmonic preference for tritone / minor-second
            shifts. When omitted, MuseScore's current key signature decides.
    """
    if start_measure < 1:
        return {"ok": False, "error": "start_measure must be >= 1."}
    if end_measure < start_measure:
        return {"ok": False, "error": "end_measure must be >= start_measure."}
    if not (-48 <= int(semitones) <= 48):
        return {"ok": False, "error": "semitones must be between -48 and +48."}
    if part_index is not None and part_index < 0:
        return {"ok": False, "error": "part_index must be >= 0."}

    params: dict[str, Any] = {
        "startMeasure": int(start_measure),
        "endMeasure": int(end_measure),
        "semitones": int(semitones),
        "partIndex": int(part_index) if part_index is not None else None,
        "partName": part_name.strip() if isinstance(part_name, str) and part_name.strip() else None,
        "preferFlats": bool(prefer_flats) if prefer_flats is not None else None,
    }
    return get_bridge().send_command("transpose_range", params)


def main() -> None:
    """Entry point: start HTTP polling bridge thread and run FastMCP over stdio."""
    _bridge.start()
    try:
        mcp.run(transport="stdio")
    finally:
        _bridge.stop()


if __name__ == "__main__":
    main()
