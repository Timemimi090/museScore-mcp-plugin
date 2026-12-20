"""Automated tests for musescore-antigravity MCP server and HTTP polling bridge."""

from __future__ import annotations

import asyncio
import json
import sys
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import server  # noqa: E402


class MockMuseScoreClient:
    """Simulates MuseScore Studio's QML Timer + XMLHttpRequest polling loop."""

    def __init__(self, base_url: str, has_score: bool = True) -> None:
        self.base_url = base_url.rstrip("/")
        self.has_score = has_score
        self.received_commands: list[dict[str, Any]] = []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)

    def start(self) -> None:
        self._thread.start()
        # Wait until server marks us connected
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            health = self._get_json("/health")
            if health.get("connected"):
                return
            time.sleep(0.02)
        raise RuntimeError("MockMuseScoreClient failed to register as connected.")

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=2.0)

    def _get_json(self, path: str) -> dict[str, Any]:
        with urllib.request.urlopen(self.base_url + path, timeout=2.0) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def _post_json(self, path: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            self.base_url + path,
            data=data,
            headers={"Content-Type": "application/json; charset=utf-8"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=2.0) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    def _handle_command(self, cmd: dict[str, Any]) -> dict[str, Any]:
        self.received_commands.append(cmd)
        action = cmd["action"]
        params = cmd.get("params") or {}
        cmd_id = cmd["id"]

        if action == "ping":
            return {
                "id": cmd_id,
                "ok": True,
                "data": {
                    "pluginVersion": "0.1.0",
                    "musescoreVersion": "4.7.8",
                    "hasScore": self.has_score,
                    "scoreTitle": "เพลงทดสอบ" if self.has_score else "",
                },
            }

        if not self.has_score:
            return {
                "id": cmd_id,
                "ok": False,
                "error": "No score is currently open in MuseScore Studio.",
            }

        if action == "get_score_info":
            return {
                "id": cmd_id,
                "ok": True,
                "data": {
                    "title": "เพลงทดสอบ",
                    "subtitle": "",
                    "composer": "Test Composer",
                    "keySignature": -2,
                    "timeSignature": {"numerator": 4, "denominator": 4, "display": "4/4"},
                    "tempoBpm": 120.0,
                    "division": 480,
                    "totalMeasures": 8,
                    "hasHarmonies": True,
                    "parts": [
                        {
                            "index": 0,
                            "name": "Piano",
                            "startTrack": 0,
                            "endTrack": 8,
                            "startStaff": 0,
                            "endStaff": 2,
                            "staves": 2,
                        }
                    ],
                },
            }

        if action == "read_measures":
            return {
                "id": cmd_id,
                "ok": True,
                "data": {
                    "startMeasure": params["startMeasure"],
                    "endMeasure": params["endMeasure"],
                    "totalMeasures": 8,
                    "parts": [
                        {
                            "partIndex": 0,
                            "partName": "Piano",
                            "staves": 2,
                            "measures": [
                                {
                                    "measure": params["startMeasure"],
                                    "startTick": 0,
                                    "endTick": 1920,
                                    "timeSignature": "4/4",
                                    "keySignature": -2,
                                    "tempoBpm": 120.0,
                                    "events": [
                                        {
                                            "type": "chord",
                                            "beat": 1.0,
                                            "tick": 0,
                                            "staffOffset": 0,
                                            "voice": 0,
                                            "duration": {"numerator": 1, "denominator": 4, "text": "1/4"},
                                            "notes": [{"pitch": 70, "tpc": 12, "tpc1": 12, "tpc2": 12}],
                                        }
                                    ],
                                    "harmonies": [
                                        {"beat": 1.0, "tick": 0, "symbol": "Bbmaj7", "track": 0}
                                    ],
                                }
                            ],
                        }
                    ],
                },
            }

        if action == "add_notes":
            return {
                "id": cmd_id,
                "ok": True,
                "data": {
                    "partName": "Piano",
                    "staffOffset": params["staffOffset"],
                    "voice": params["voice"],
                    "addedCount": len(params["notes"]),
                    "details": params["notes"],
                },
                "warnings": [],
            }

        if action == "add_chord_symbols":
            return {
                "id": cmd_id,
                "ok": True,
                "data": {
                    "partName": "Piano",
                    "staffOffset": params["staffOffset"],
                    "addedCount": len(params["chords"]),
                    "details": params["chords"],
                },
                "warnings": [],
            }

        if action == "transpose_range":
            return {
                "id": cmd_id,
                "ok": True,
                "data": {
                    "startMeasure": params["startMeasure"],
                    "endMeasure": params["endMeasure"],
                    "semitones": params["semitones"],
                    "transposedNotes": 12,
                },
                "warnings": [],
            }

        return {"id": cmd_id, "ok": False, "error": f"Unknown action: {action}"}

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                _, body = self._post_json(
                    "/poll",
                    {
                        "pluginVersion": "0.1.0",
                        "musescoreVersion": "4.7.8",
                        "hasScore": self.has_score,
                        "scoreTitle": "เพลงทดสอบ" if self.has_score else "",
                    },
                )
                if body.get("has_command") and body.get("command"):
                    res = self._handle_command(body["command"])
                    self._post_json("/result", res)
                    continue
            except Exception:
                pass
            self._stop.wait(0.02)


class TestMusicTheoryHelpers(unittest.TestCase):
    def test_parse_single_pitch_names_and_midi(self) -> None:
        self.assertEqual(server.parse_single_pitch(60)["label"], "C4")
        c4 = server.parse_single_pitch("C4")
        self.assertEqual(c4["midi"], 60)
        self.assertEqual(c4["tpc"], 14)

        fsharp = server.parse_single_pitch("F♯5")
        self.assertEqual(fsharp["midi"], 78)
        self.assertEqual(fsharp["tpc"], 20)

        bflat = server.parse_single_pitch("Bb3")
        self.assertEqual(bflat["midi"], 58)
        self.assertEqual(bflat["tpc"], 12)

        with self.assertRaises(ValueError):
            server.parse_single_pitch(128)
        with self.assertRaises(ValueError):
            server.parse_single_pitch("H4")
        with self.assertRaises(ValueError):
            server.parse_single_pitch(True)

    def test_parse_duration(self) -> None:
        self.assertEqual(server.parse_duration("1/4"), {"numerator": 1, "denominator": 4})
        self.assertEqual(server.parse_duration("dotted_quarter"), {"numerator": 3, "denominator": 8})
        self.assertEqual(server.parse_duration("2/8"), {"numerator": 1, "denominator": 4})
        self.assertEqual(
            server.parse_duration({"numerator": 1, "denominator": 2}),
            {"numerator": 1, "denominator": 2},
        )
        with self.assertRaises(ValueError):
            server.parse_duration("1/3")
        with self.assertRaises(ValueError):
            server.parse_duration("0/4")


class TestBridgeAndMcpTools(unittest.TestCase):
    def setUp(self) -> None:
        self.bridge = server.MuseScoreBridge(host="127.0.0.1", port=0, connection_timeout_sec=2.0)
        self.assertTrue(self.bridge.start())
        self.old_bridge = server.set_bridge_for_testing(self.bridge)

    def tearDown(self) -> None:
        server.set_bridge_for_testing(self.old_bridge)
        self.bridge.stop()

    def test_disconnected_state_and_validation(self) -> None:
        ping = server.ping_musescore()
        self.assertFalse(ping["ok"])
        self.assertFalse(ping["connected"])

        info = server.get_score_info()
        self.assertFalse(info["ok"])
        self.assertIn("not connected", info["error"].lower())

        bad_range = server.read_measures(start_measure=5, end_measure=2)
        self.assertFalse(bad_range["ok"])

        bad_voice = server.add_notes(
            notes=[{"measure": 1, "beat": 1, "pitch": "C4", "duration": "1/4"}],
            voice=4,
        )
        self.assertFalse(bad_voice["ok"])

        bad_transpose = server.transpose_range(start_measure=1, end_measure=2, semitones=99)
        self.assertFalse(bad_transpose["ok"])

    def test_http_error_handling_and_disconnect(self) -> None:
        req = urllib.request.Request(
            f"{self.bridge.url}/result",
            data=b"{bad json",
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req, timeout=2.0)
        self.assertEqual(ctx.exception.code, 400)

        req_missing = urllib.request.Request(
            f"{self.bridge.url}/result",
            data=json.dumps({"id": "nonexistent", "ok": True}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx2:
            urllib.request.urlopen(req_missing, timeout=2.0)
        self.assertEqual(ctx2.exception.code, 404)

    def test_stale_command_is_discarded_before_delivery(self) -> None:
        # Enqueue directly with an already-expired deadline
        cmd_id = "expired-cmd-1"
        pending = server._PendingCommand(cmd_id=cmd_id, deadline=time.monotonic() - 1.0)
        with self.bridge._lock:
            self.bridge._pending[cmd_id] = pending
            self.bridge._queue.append({"id": cmd_id, "action": "add_notes", "params": {}})
        # Polling must drop the expired command safely
        self.assertIsNone(self.bridge.poll_next_command({"hasScore": True}))
        self.assertNotIn(cmd_id, self.bridge._pending)

    def test_end_to_end_all_six_tools(self) -> None:
        client = MockMuseScoreClient(self.bridge.url, has_score=True)
        client.start()
        try:
            # 1. ping_musescore
            ping = server.ping_musescore()
            self.assertTrue(ping["ok"])
            self.assertTrue(ping["connected"])
            self.assertEqual(ping["score_title"], "เพลงทดสอบ")
            self.assertEqual(ping["musescore_version"], "4.7.8")

            # 2. get_score_info
            info = server.get_score_info()
            self.assertTrue(info["ok"])
            self.assertEqual(info["data"]["keySignatureName"], "Bb major / G minor")
            self.assertEqual(info["data"]["totalMeasures"], 8)

            # 3. read_measures
            read = server.read_measures(start_measure=1, end_measure=4, part_name="piano")
            self.assertTrue(read["ok"])
            first_note = read["data"]["parts"][0]["measures"][0]["events"][0]["notes"][0]
            self.assertEqual(first_note["name"], "Bb4")

            # 4. add_notes (single note, chord, and rest)
            added = server.add_notes(
                notes=[
                    {"measure": 1, "beat": 1, "pitch": "Bb4", "duration": "quarter"},
                    {"measure": 1, "beat": 2, "pitch": ["D4", "F4", "A4"], "duration": "1/4"},
                    {"measure": 1, "beat": 3, "pitch": "rest", "duration": "1/2"},
                ],
                part_index=0,
                staff_offset=0,
                voice=0,
            )
            self.assertTrue(added["ok"])
            self.assertEqual(added["data"]["addedCount"], 3)
            sent_notes = client.received_commands[-1]["params"]["notes"]
            self.assertEqual(sent_notes[0]["pitches"][0]["midi"], 70)
            self.assertEqual(sent_notes[0]["pitches"][0]["tpc"], 12)
            self.assertEqual(len(sent_notes[1]["pitches"]), 3)
            self.assertTrue(sent_notes[2]["is_rest"])

            # 5. add_chord_symbols
            chords = server.add_chord_symbols(
                chords=[
                    {"measure": 1, "beat": 1, "symbol": "Bbmaj7"},
                    {"measure": 2, "beat": 1, "symbol": "Gm7"},
                ],
                part_index=0,
            )
            self.assertTrue(chords["ok"])
            self.assertEqual(chords["data"]["addedCount"], 2)

            # 6. transpose_range
            trans = server.transpose_range(
                start_measure=1,
                end_measure=4,
                semitones=2,
                part_name="Piano",
                prefer_flats=False,
            )
            self.assertTrue(trans["ok"])
            self.assertEqual(trans["data"]["transposedNotes"], 12)
            self.assertEqual(client.received_commands[-1]["params"]["preferFlats"], False)
        finally:
            client.stop()

    def test_no_score_open_error_propagates_cleanly(self) -> None:
        client = MockMuseScoreClient(self.bridge.url, has_score=False)
        client.start()
        try:
            ping = server.ping_musescore()
            self.assertTrue(ping["ok"])
            self.assertFalse(ping["has_score"])

            info = server.get_score_info()
            self.assertFalse(info["ok"])
            self.assertIn("No score", info["error"])
        finally:
            client.stop()

    def test_fastmcp_registers_all_six_tools(self) -> None:
        tools = asyncio.run(server.mcp.list_tools())
        names = {t.name for t in tools}
        expected = {
            "ping_musescore",
            "get_score_info",
            "read_measures",
            "add_notes",
            "add_chord_symbols",
            "transpose_range",
        }
        self.assertEqual(names, expected)
        for tool in tools:
            self.assertTrue(tool.description and len(tool.description.strip()) > 10)


if __name__ == "__main__":
    unittest.main()
