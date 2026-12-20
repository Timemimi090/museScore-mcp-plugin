---
name: musescore-arranger
description: >-
  Read, analyze, arrange, harmonize, transpose, and edit musical scores live in
  MuseScore Studio 4.x using the musescore-antigravity MCP tools. Use this skill
  whenever the user asks to inspect an open MuseScore score, analyze melodies or
  chord progressions, add notes/rests/chords, insert chord symbols (Harmony), or
  transpose measures in MuseScore Studio.
---

# MuseScore Arranger Workflow

Follow this procedure whenever interacting with a live MuseScore Studio score via the `musescore-antigravity` MCP server.

## Mandatory Rules

1. **Always inspect first**: Before reading measures or editing anything, call `ping_musescore` and then `get_score_info` to confirm the bridge is connected, verify a score is open, and learn the title, key signature, time signature, tempo (BPM), total measures, and instrument/part list.
   - If `ping_musescore` reports `connected: false`, stop and ask the user to open MuseScore Studio -> **Plugins** -> **Antigravity Bridge** and ensure **Stop Polling** is shown (polling is active).
   - If `has_score` is `false`, ask the user to open or create a score before calling editing tools.

2. **Present an edit plan before changing more than 4 measures**: Whenever a requested edit spans **more than 4 measures** (e.g. adding notes across 8 bars, harmonizing a full verse/chorus, or transposing 5+ measures), summarize a concise plan first — target part(s), measure range, key/chord/pitch changes, and undo impact — and wait for user confirmation before mutating the score.

3. **Check instrument ranges and music theory before writing notes**:
   - Confirm every written pitch fits comfortably inside the target instrument's playable range (see reference table below) and matches the current key signature and chord harmony.
   - Respect beat capacity of the measure's time signature (e.g., 4/4 holds 4 quarter-note beats, 3/4 holds 3 quarter-note beats, 6/8 holds 6 eighth-note beats).
   - When adding chords or bass lines, check voice leading, avoid unintended clashes with melody notes, and use enharmonic spelling consistent with the score's key signature (sharps vs flats).

4. **Edit one musical section at a time**:
   - Break large arrangements into small sections (typically 2–4 measures per tool call), such as Intro, Phrase A, Phrase B, or Cadence.
   - Each call to `add_notes`, `add_chord_symbols`, or `transpose_range` is wrapped in a single MuseScore `startCmd()` / `endCmd()` undo step, so section-by-section editing makes review and `Ctrl+Z` rollback easy and safe.
   - After editing a section, check any `warnings` in the tool response and optionally call `read_measures` on that range to verify the result.

## Tool Quick Reference

| Tool | Purpose | Key Indexing Notes |
| --- | --- | --- |
| `ping_musescore` | Verify QML plugin connection and open score state | Call first |
| `get_score_info` | Read title, key signature, time signature, tempo BPM, measures, parts | Returns 0-based `parts[i].index` |
| `read_measures` | Read notes, chords, optional rests, and chord symbols | `start_measure` / `end_measure` are **1-based** inclusive |
| `add_notes` | Add notes, chords (list of pitches), or rests (`null`/`"rest"`) | `measure` & `beat` are **1-based**; `part_index`, `staff_offset`, `voice` are **0-based** |
| `add_chord_symbols` | Add `Element.HARMONY` chord symbols (`"Cmaj7"`, `"Dm7"`, `"G7"`) | Requires an existing notation segment at that exact beat |
| `transpose_range` | Shift notes by `semitones` (`-48` to `+48`) with TPC spelling preserved | `start_measure` / `end_measure` are **1-based**; omit part args to transpose all parts |

### Common Gotchas
- **Chord symbols on blank measures**: MuseScore anchors `Element.HARMONY` to an existing segment (note or rest). If `add_chord_symbols` returns a warning about no notation segment at e.g. beat 3 of a measure containing only a whole rest, add notes or rests first (via `add_notes`) so the beat segment exists, then add the chord symbol.
- **Grand staff (Piano)**: `staff_offset: 0` is typically the treble/right-hand staff, and `staff_offset: 1` is the bass/left-hand staff. Check `parts[i].staves` from `get_score_info`.
- **Voices**: `voice: 0` = Voice 1 (primary), `voice: 1` = Voice 2, etc. (range `0..3`).
- **Transposing instruments**: When reading or writing pitches, be aware MuseScore QML `note.pitch` is concert MIDI pitch while `tpc1` is concert and `tpc2` is written pitch.

## Standard Concert Instrument Ranges (Reference)

| Instrument | Comfortable MIDI / Pitch Range | Extreme Range |
| --- | --- | --- |
| Piano | A0 (21) – C8 (108) | A0 – C8 |
| Acoustic Guitar (sounding) | E2 (40) – E5 (76) | E2 – B5 (83) |
| Electric Bass (sounding) | E1 (28) – G3 (55) | E1 – C4 (60) |
| Violin | G3 (55) – E7 (100) | G3 – A7 (105) |
| Viola | C3 (48) – E6 (88) | C3 – A6 (93) |
| Cello | C2 (36) – A4 (69) | C2 – E5 (76) |
| Flute | C4 (60) – C7 (96) | B3 (59) – D7 (98) |
| Bb Clarinet (concert) | D3 (50) – D6 (86) | D3 – Bb6 (94) |
| Alto Sax (concert) | Db3 (49) – Ab5 (80) | Db3 – Ab5 |
| Bb Trumpet (concert) | E3 (52) – Bb5 (82) | E3 – D6 (86) |
| Trombone | E2 (40) – Bb4 (70) | E2 – F5 (77) |
| Soprano Voice | C4 (60) – G5 (79) | C4 – C6 (84) |
| Alto Voice | G3 (55) – D5 (74) | F3 (53) – F5 (77) |
| Tenor Voice | C3 (48) – G4 (67) | C3 – A4 (69) |
| Bass Voice | E2 (40) – D4 (62) | E2 – E4 (64) |
