//=============================================================================
//  Antigravity Bridge Plugin for MuseScore Studio 4.x
//
//  Connects MuseScore Studio to the Google Antigravity local MCP server via
//  HTTP polling (Timer + XMLHttpRequest) on http://127.0.0.1:8765.
//  All score mutations are wrapped in curScore.startCmd() / curScore.endCmd()
//  so every batch edit can be safely undone with Ctrl+Z / Cmd+Z.
//=============================================================================

import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import MuseScore 3.0

MuseScore {
    id: root

    title: "Antigravity Bridge"
    description: "Real-time HTTP bridge between Google Antigravity MCP Server and MuseScore Studio 4.x"
    version: "0.1.0"
    pluginType: "dialog"
    categoryCode: "composing-arranging-tools"
    requiresScore: false

    width: 390
    height: 310

    // --- Bridge configuration & runtime state ---
    property string bridgeUrl: "http://127.0.0.1:8765"
    property int pollIntervalMs: 500
    property bool pollingActive: false
    property bool connected: false
    property bool requestInFlight: false
    property double requestStartedMs: 0
    property int executedCount: 0
    property string lastStatusText: "Stopped"
    property string lastCommandText: "-"
    property string lastErrorText: ""
    property string currentScoreLabel: "No score open"

    // -------------------------------------------------------------------------
    // Lifecycle
    // -------------------------------------------------------------------------

    onRun: {
        updateScoreLabel();
        startPolling();
    }

    Component.onDestruction: {
        stopPolling(true);
    }

    // -------------------------------------------------------------------------
    // Polling control & HTTP transport
    // -------------------------------------------------------------------------

    function normalizedBaseUrl() {
        var u = (urlInput.text || bridgeUrl || "http://127.0.0.1:8765").trim();
        while (u.length > 0 && u.charAt(u.length - 1) === "/") {
            u = u.substring(0, u.length - 1);
        }
        return u;
    }

    function startPolling() {
        bridgeUrl = normalizedBaseUrl();
        pollingActive = true;
        requestInFlight = false;
        lastErrorText = "";
        lastStatusText = "Connecting to " + bridgeUrl + " ...";
        pollTimer.start();
        pollOnce();
    }

    function stopPolling(silent) {
        pollingActive = false;
        pollTimer.stop();
        if (connected) {
            sendDisconnect();
        }
        connected = false;
        requestInFlight = false;
        if (!silent) {
            lastStatusText = "Stopped";
        }
    }

    function sendDisconnect() {
        try {
            var xhr = new XMLHttpRequest();
            xhr.open("POST", normalizedBaseUrl() + "/disconnect");
            xhr.setRequestHeader("Content-Type", "application/json; charset=utf-8");
            xhr.send("{}");
        } catch (e) {
            // Best-effort disconnect notification
        }
    }

    function updateScoreLabel() {
        if (curScore) {
            var t = (curScore.title && curScore.title.length > 0)
                    ? curScore.title
                    : (curScore.scoreName || "Untitled");
            var m = (typeof curScore.nmeasures === "number") ? curScore.nmeasures : 0;
            currentScoreLabel = t + " (" + m + " measures)";
        } else {
            currentScoreLabel = "No score open";
        }
    }

    function pollOnce() {
        if (!pollingActive) {
            return;
        }
        updateScoreLabel();

        var now = Date.now();
        if (requestInFlight) {
            // Safety guard in case a previous XHR never invoked its callback
            if (now - requestStartedMs > 5000) {
                requestInFlight = false;
            } else {
                return;
            }
        }

        requestInFlight = true;
        requestStartedMs = now;

        var xhr = new XMLHttpRequest();
        xhr.onreadystatechange = function() {
            if (xhr.readyState !== XMLHttpRequest.DONE) {
                return;
            }
            requestInFlight = false;

            if (!pollingActive) {
                return;
            }

            if (xhr.status === 200) {
                connected = true;
                lastErrorText = "";
                lastStatusText = "Connected to " + normalizedBaseUrl();

                var payload = null;
                try {
                    payload = JSON.parse(xhr.responseText);
                } catch (parseErr) {
                    lastErrorText = "Invalid JSON from server: " + parseErr;
                    return;
                }

                if (payload && payload.has_command && payload.command) {
                    handleIncomingCommand(payload.command);
                }
            } else {
                connected = false;
                lastStatusText = "Disconnected (waiting for MCP server)";
                if (xhr.status > 0) {
                    lastErrorText = "HTTP " + xhr.status;
                }
            }
        };

        try {
            var meta = {
                pluginVersion: root.version,
                musescoreVersion: getMuseScoreVersion(),
                hasScore: Boolean(curScore),
                scoreTitle: curScore ? (curScore.title || curScore.scoreName || "Untitled") : ""
            };
            xhr.open("POST", normalizedBaseUrl() + "/poll");
            xhr.setRequestHeader("Content-Type", "application/json; charset=utf-8");
            xhr.send(JSON.stringify(meta));
        } catch (err) {
            requestInFlight = false;
            connected = false;
            lastErrorText = String(err);
            lastStatusText = "Disconnected";
        }
    }

    function postResult(cmdId, ok, data, errorMsg, warnings) {
        var body = {
            id: cmdId,
            ok: Boolean(ok)
        };
        if (data !== undefined) {
            body.data = data;
        }
        if (errorMsg) {
            body.error = String(errorMsg);
        }
        if (warnings && warnings.length > 0) {
            body.warnings = warnings;
        }

        try {
            var xhr = new XMLHttpRequest();
            xhr.open("POST", normalizedBaseUrl() + "/result");
            xhr.setRequestHeader("Content-Type", "application/json; charset=utf-8");
            xhr.onreadystatechange = function() {
                if (xhr.readyState === XMLHttpRequest.DONE && xhr.status !== 200) {
                    lastErrorText = "Result POST failed (HTTP " + xhr.status + ")";
                }
            };
            xhr.send(JSON.stringify(body));
        } catch (err) {
            lastErrorText = "Result POST error: " + err;
        }
    }

    function handleIncomingCommand(command) {
        var cmdId = command.id || "";
        var action = command.action || "";
        var params = command.params || {};

        executedCount += 1;
        lastCommandText = action;

        var result;
        try {
            result = dispatchCommand(action, params);
        } catch (err) {
            result = {
                ok: false,
                error: "Unhandled QML error in '" + action + "': " + String(err)
            };
        }

        if (!result.ok && result.error) {
            lastErrorText = result.error;
        }
        postResult(cmdId, result.ok, result.data, result.error, result.warnings);
    }

    function dispatchCommand(action, params) {
        if (action === "ping") {
            return cmdPing();
        }
        if (!curScore) {
            return {
                ok: false,
                error: "No score is currently open in MuseScore Studio."
            };
        }
        if (action === "get_score_info") {
            return cmdGetScoreInfo();
        }
        if (action === "read_measures") {
            return cmdReadMeasures(params);
        }
        if (action === "add_notes") {
            return cmdAddNotes(params);
        }
        if (action === "add_chord_symbols") {
            return cmdAddChordSymbols(params);
        }
        if (action === "transpose_range") {
            return cmdTransposeRange(params);
        }
        return {
            ok: false,
            error: "Unknown command action: " + action
        };
    }

    // -------------------------------------------------------------------------
    // Safe MuseScore 4.x helpers
    // -------------------------------------------------------------------------

    function getMuseScoreVersion() {
        try {
            if (typeof musescoreVersion !== "undefined" && musescoreVersion) {
                return String(musescoreVersion);
            }
            if (typeof mscoreVersion !== "undefined" && mscoreVersion) {
                return String(mscoreVersion);
            }
        } catch (e) {
            // ignore
        }
        return "4.x";
    }

    function getDivision() {
        try {
            if (typeof division === "number" && division > 0) {
                return division;
            }
            if (curScore && typeof curScore.division === "number" && curScore.division > 0) {
                return curScore.division;
            }
        } catch (e) {
            // ignore
        }
        return 480;
    }

    function toTick(val) {
        if (val === null || val === undefined) {
            return 0;
        }
        if (typeof val === "number") {
            return Math.round(val);
        }
        if (typeof val.ticks === "number") {
            return Math.round(val.ticks);
        }
        var n = Number(val);
        return isNaN(n) ? 0 : Math.round(n);
    }

    function safeStr(val) {
        return (val === null || val === undefined) ? "" : String(val);
    }

    function measureStartTick(m) {
        if (!m) {
            return 0;
        }
        try {
            if (m.firstSegment) {
                return toTick(m.firstSegment.tick);
            }
        } catch (e) {
            // fall through
        }
        return toTick(m.tick);
    }

    function measureTimeSig(m) {
        var num = 4;
        var den = 4;
        try {
            var ts = m.timesigActual || m.timesigNominal;
            if (ts && ts.numerator > 0 && ts.denominator > 0) {
                num = ts.numerator;
                den = ts.denominator;
            }
        } catch (e) {
            // keep 4/4 default
        }
        return { numerator: num, denominator: den };
    }

    function collectMeasures() {
        var list = [];
        var m = curScore.firstMeasure;
        var idx = 1;
        var div = getDivision();
        while (m) {
            var startTick = measureStartTick(m);
            var ts = measureTimeSig(m);
            var expectedLen = Math.round(div * 4.0 * ts.numerator / ts.denominator);
            var endTick = startTick + expectedLen;
            if (m.nextMeasure) {
                var nextTick = measureStartTick(m.nextMeasure);
                if (nextTick > startTick) {
                    endTick = nextTick;
                }
            }
            var beatTicks = div * (4.0 / ts.denominator);
            list.push({
                number: idx,
                measure: m,
                startTick: startTick,
                endTick: endTick,
                tsNum: ts.numerator,
                tsDen: ts.denominator,
                beatTicks: beatTicks
            });
            m = m.nextMeasure;
            idx += 1;
        }
        return list;
    }

    function getPartsList() {
        var result = [];
        if (!curScore || !curScore.parts) {
            return result;
        }
        for (var i = 0; i < curScore.parts.length; i++) {
            var p = curScore.parts[i];
            var startTrack = (typeof p.startTrack === "number") ? p.startTrack : (i * 4);
            var endTrack = (typeof p.endTrack === "number") ? p.endTrack : (startTrack + 4);
            var startStaff = Math.floor(startTrack / 4);
            var endStaff = Math.floor(endTrack / 4);
            var name = safeStr(p.partName || p.longName || p.shortName || ("Part " + (i + 1)));
            result.push({
                index: i,
                name: name,
                longName: safeStr(p.longName),
                shortName: safeStr(p.shortName),
                instrumentId: safeStr(p.instrumentId),
                startTrack: startTrack,
                endTrack: endTrack,
                startStaff: startStaff,
                endStaff: endStaff,
                staves: Math.max(1, endStaff - startStaff)
            });
        }
        return result;
    }

    function resolveParts(partIndex, partName, allowAll) {
        var allParts = getPartsList();
        if (allParts.length === 0) {
            return { ok: false, error: "Score has no parts/instruments." };
        }
        if (partIndex !== null && partIndex !== undefined) {
            var idx = Number(partIndex);
            if (isNaN(idx) || idx < 0 || idx >= allParts.length) {
                return {
                    ok: false,
                    error: "partIndex " + partIndex + " is out of range (0.." + (allParts.length - 1) + ")."
                };
            }
            return { ok: true, parts: [allParts[idx]] };
        }
        if (partName && String(partName).trim().length > 0) {
            var needle = String(partName).trim().toLowerCase();
            var matched = [];
            for (var i = 0; i < allParts.length; i++) {
                var p = allParts[i];
                var hay = (p.name + " " + p.longName + " " + p.shortName + " " + p.instrumentId).toLowerCase();
                if (hay.indexOf(needle) !== -1) {
                    matched.push(p);
                }
            }
            if (matched.length === 0) {
                return { ok: false, error: "No part matched name '" + partName + "'." };
            }
            return { ok: true, parts: matched };
        }
        if (allowAll) {
            return { ok: true, parts: allParts };
        }
        return { ok: true, parts: [allParts[0]] };
    }

    function readTempoBpmAtTick(tick) {
        try {
            var c = curScore.newCursor();
            c.rewindToTick(tick);
            if (typeof c.tempo === "number" && c.tempo > 0) {
                return Math.round(c.tempo * 60.0 * 100.0) / 100.0;
            }
        } catch (e) {
            // ignore
        }
        return 120.0;
    }

    function readKeySigAtTick(tick, staffIdx) {
        try {
            var c = curScore.newCursor();
            c.track = staffIdx * 4;
            c.rewindToTick(tick);
            if (typeof c.keySignature === "number") {
                return c.keySignature;
            }
        } catch (e) {
            // ignore
        }
        return (typeof curScore.keysig === "number") ? curScore.keysig : 0;
    }

    function formatDurationObj(durFraction) {
        if (!durFraction) {
            return { numerator: 1, denominator: 4, text: "1/4" };
        }
        var num = (typeof durFraction.numerator === "number") ? durFraction.numerator : 1;
        var den = (typeof durFraction.denominator === "number") ? durFraction.denominator : 4;
        return { numerator: num, denominator: den, text: num + "/" + den };
    }

    function beatFromTick(tick, mInfo) {
        var raw = 1.0 + (tick - mInfo.startTick) / mInfo.beatTicks;
        return Math.round(raw * 1000.0) / 1000.0;
    }

    function rollbackEndCmd() {
        try {
            curScore.endCmd(true);
        } catch (e) {
            try {
                curScore.endCmd();
            } catch (e2) {
                // ignore
            }
        }
    }

    // Advance cursor from an earlier rest to targetTick by inserting power-of-2 rests.
    // Returns true if cursor ends exactly on targetTick.
    function seekOrSplitRest(cursor, track, targetTick) {
        cursor.track = track;
        cursor.rewindToTick(targetTick);
        if (cursor.segment && toTick(cursor.tick) === targetTick) {
            return { ok: true };
        }

        // Rewind from start of score and locate the segment enclosing targetTick
        cursor.track = track;
        cursor.rewind(0);
        var safety = 0;
        while (cursor.segment && safety < 20000) {
            safety += 1;
            var curTick = toTick(cursor.tick);
            if (curTick === targetTick) {
                return { ok: true };
            }
            var el = cursor.element;
            if (el && el.duration) {
                var div = getDivision();
                var elTicks = Math.round(div * 4.0 * el.duration.numerator / el.duration.denominator);
                if (curTick < targetTick && curTick + elTicks > targetTick) {
                    if (el.type !== Element.REST) {
                        return {
                            ok: false,
                            error: "Beat lands inside an existing note/chord at tick " + curTick + "; cannot overwrite automatically."
                        };
                    }
                    // Split rest into leading gap rests until reaching targetTick
                    var remaining = targetTick - curTick;
                    var denoms = [1, 2, 4, 8, 16, 32, 64];
                    var guard = 0;
                    while (remaining > 0 && guard < 32) {
                        guard += 1;
                        var placed = false;
                        for (var di = 0; di < denoms.length; di++) {
                            var d = denoms[di];
                            var unit = Math.round(div * 4.0 / d);
                            if (unit <= remaining && unit > 0) {
                                cursor.setDuration(1, d);
                                cursor.addRest();
                                remaining -= unit;
                                placed = true;
                                break;
                            }
                        }
                        if (!placed) {
                            break;
                        }
                    }
                    cursor.rewindToTick(targetTick);
                    return { ok: Boolean(cursor.segment && toTick(cursor.tick) === targetTick) };
                }
            }
            if (curTick > targetTick) {
                break;
            }
            if (!cursor.next()) {
                break;
            }
        }
        return {
            ok: false,
            error: "Could not position cursor at tick " + targetTick + "."
        };
    }

    function applyTpcToChordNote(cursor, targetTick, midiPitch, tpcValue) {
        if (tpcValue === null || tpcValue === undefined) {
            return;
        }
        var tpcNum = Number(tpcValue);
        if (isNaN(tpcNum) || tpcNum < -1 || tpcNum > 33) {
            return;
        }
        cursor.rewindToTick(targetTick);
        var el = cursor.element;
        if (!el || el.type !== Element.CHORD || !el.notes) {
            return;
        }
        for (var ni = el.notes.length - 1; ni >= 0; ni--) {
            var n = el.notes[ni];
            if (n.pitch === midiPitch) {
                n.tpc1 = tpcNum;
                n.tpc2 = tpcNum;
                break;
            }
        }
    }

    function deltaTpcForSemitones(semitones, preferFlats) {
        var mod12 = ((semitones % 12) + 12) % 12;
        var sharpMap = [0, 7, 2, -3, 4, -1, 6, 1, -4, 3, -2, 5];
        var flatMap  = [0, -5, 2, -3, 4, -1, -6, 1, -4, 3, -2, 5];
        return preferFlats ? flatMap[mod12] : sharpMap[mod12];
    }

    function wrapTpc(tpc) {
        var v = tpc;
        while (v > 33) {
            v -= 12;
        }
        while (v < -1) {
            v += 12;
        }
        return v;
    }

    // -------------------------------------------------------------------------
    // MCP Command Handlers
    // -------------------------------------------------------------------------

    function cmdPing() {
        return {
            ok: true,
            data: {
                pluginVersion: root.version,
                musescoreVersion: getMuseScoreVersion(),
                hasScore: Boolean(curScore),
                scoreTitle: curScore ? safeStr(curScore.title || curScore.scoreName || "Untitled") : ""
            }
        };
    }

    function cmdGetScoreInfo() {
        var measures = collectMeasures();
        var firstTs = measures.length > 0
                ? { numerator: measures[0].tsNum, denominator: measures[0].tsDen }
                : { numerator: 4, denominator: 4 };
        var startTick = measures.length > 0 ? measures[0].startTick : 0;

        return {
            ok: true,
            data: {
                title: safeStr(curScore.title || curScore.scoreName || "Untitled"),
                subtitle: safeStr(curScore.subtitle),
                composer: safeStr(curScore.composer),
                lyricist: safeStr(curScore.lyricist),
                fileName: safeStr(curScore.scoreName),
                keySignature: (typeof curScore.keysig === "number") ? curScore.keysig : 0,
                timeSignature: {
                    numerator: firstTs.numerator,
                    denominator: firstTs.denominator,
                    display: firstTs.numerator + "/" + firstTs.denominator
                },
                tempoBpm: readTempoBpmAtTick(startTick),
                division: getDivision(),
                totalMeasures: (typeof curScore.nmeasures === "number") ? curScore.nmeasures : measures.length,
                hasHarmonies: Boolean(curScore.hasHarmonies),
                parts: getPartsList()
            }
        };
    }

    function cmdReadMeasures(params) {
        var startMeasure = Number(params.startMeasure || 1);
        var endMeasure = Number(params.endMeasure || startMeasure);
        var includeRests = Boolean(params.includeRests);
        var includeHarmonies = (params.includeHarmonies === undefined) ? true : Boolean(params.includeHarmonies);

        var resolved = resolveParts(params.partIndex, params.partName, true);
        if (!resolved.ok) {
            return resolved;
        }

        var measures = collectMeasures();
        if (measures.length === 0) {
            return { ok: false, error: "Score contains no measures." };
        }
        if (startMeasure > measures.length) {
            return {
                ok: false,
                error: "startMeasure " + startMeasure + " exceeds total measures (" + measures.length + ")."
            };
        }
        var clampedEnd = Math.min(endMeasure, measures.length);
        var warnings = [];
        if (endMeasure > measures.length) {
            warnings.push("endMeasure clamped from " + endMeasure + " to " + clampedEnd + " (end of score).");
        }

        var outParts = [];
        for (var pi = 0; pi < resolved.parts.length; pi++) {
            var part = resolved.parts[pi];
            var outMeasures = [];

            for (var mi = startMeasure - 1; mi < clampedEnd; mi++) {
                var mInfo = measures[mi];
                var events = [];
                var harmonies = [];

                var seg = mInfo.measure.firstSegment;
                while (seg) {
                    var segTick = toTick(seg.tick);
                    var beat = beatFromTick(segTick, mInfo);

                    if (includeHarmonies && seg.annotations) {
                        for (var ai = 0; ai < seg.annotations.length; ai++) {
                            var ann = seg.annotations[ai];
                            if (ann && ann.type === Element.HARMONY) {
                                var annTrack = (typeof ann.track === "number") ? ann.track : -1;
                                if (annTrack < 0 || (annTrack >= part.startTrack && annTrack < part.endTrack)) {
                                    harmonies.push({
                                        beat: beat,
                                        tick: segTick,
                                        symbol: safeStr(ann.text),
                                        track: annTrack
                                    });
                                }
                            }
                        }
                    }

                    for (var track = part.startTrack; track < part.endTrack; track++) {
                        var el = seg.elementAt(track);
                        if (!el) {
                            continue;
                        }
                        var staffOffset = Math.floor((track - part.startTrack) / 4);
                        var voice = track % 4;

                        if (el.type === Element.CHORD && el.notes) {
                            var noteList = [];
                            for (var ni = 0; ni < el.notes.length; ni++) {
                                var n = el.notes[ni];
                                noteList.push({
                                    pitch: n.pitch,
                                    tpc: n.tpc,
                                    tpc1: n.tpc1,
                                    tpc2: n.tpc2,
                                    tieForward: Boolean(n.tieFor),
                                    tieBack: Boolean(n.tieBack)
                                });
                            }
                            events.push({
                                type: "chord",
                                beat: beat,
                                tick: segTick,
                                staffOffset: staffOffset,
                                voice: voice,
                                duration: formatDurationObj(el.duration),
                                notes: noteList
                            });
                        } else if (includeRests && el.type === Element.REST) {
                            events.push({
                                type: "rest",
                                beat: beat,
                                tick: segTick,
                                staffOffset: staffOffset,
                                voice: voice,
                                duration: formatDurationObj(el.duration)
                            });
                        }
                    }

                    seg = seg.nextInMeasure;
                }

                outMeasures.push({
                    measure: mInfo.number,
                    startTick: mInfo.startTick,
                    endTick: mInfo.endTick,
                    timeSignature: mInfo.tsNum + "/" + mInfo.tsDen,
                    keySignature: readKeySigAtTick(mInfo.startTick, part.startStaff),
                    tempoBpm: readTempoBpmAtTick(mInfo.startTick),
                    events: events,
                    harmonies: harmonies
                });
            }

            outParts.push({
                partIndex: part.index,
                partName: part.name,
                staves: part.staves,
                measures: outMeasures
            });
        }

        return {
            ok: true,
            data: {
                startMeasure: startMeasure,
                endMeasure: clampedEnd,
                totalMeasures: measures.length,
                parts: outParts
            },
            warnings: warnings
        };
    }

    function cmdAddNotes(params) {
        var notes = params.notes;
        if (!notes || notes.length === 0) {
            return { ok: false, error: "No notes supplied." };
        }
        var resolved = resolveParts(params.partIndex, params.partName, false);
        if (!resolved.ok) {
            return resolved;
        }
        var part = resolved.parts[0];
        var staffOffset = Number(params.staffOffset || 0);
        if (staffOffset < 0 || staffOffset >= part.staves) {
            return {
                ok: false,
                error: "staffOffset " + staffOffset + " is out of range for part '" + part.name + "' (0.." + (part.staves - 1) + ")."
            };
        }
        var voice = Number(params.voice || 0);
        if (voice < 0 || voice > 3) {
            return { ok: false, error: "voice must be 0..3." };
        }

        var measures = collectMeasures();
        if (measures.length === 0) {
            return { ok: false, error: "Score has no measures." };
        }

        var sorted = notes.slice().sort(function(a, b) {
            if (a.measure !== b.measure) {
                return a.measure - b.measure;
            }
            return a.beat - b.beat;
        });

        var track = (part.startStaff + staffOffset) * 4 + voice;
        var cursor = curScore.newCursor();
        var added = 0;
        var warnings = [];
        var details = [];

        curScore.startCmd("Antigravity: Add notes");
        try {
            for (var i = 0; i < sorted.length; i++) {
                var item = sorted[i];
                if (item.measure < 1 || item.measure > measures.length) {
                    warnings.push("Skipped item at measure " + item.measure + " (score has " + measures.length + " measures).");
                    continue;
                }
                var mInfo = measures[item.measure - 1];
                var targetTick = mInfo.startTick + Math.round((item.beat - 1.0) * mInfo.beatTicks);
                if (targetTick < mInfo.startTick || targetTick >= mInfo.endTick) {
                    warnings.push("Skipped item at measure " + item.measure + " beat " + item.beat + " (outside measure bounds).");
                    continue;
                }

                var pos = seekOrSplitRest(cursor, track, targetTick);
                if (!pos.ok) {
                    warnings.push("Measure " + item.measure + " beat " + item.beat + ": " + pos.error);
                    continue;
                }

                cursor.setDuration(item.duration.numerator, item.duration.denominator);
                if (item.is_rest) {
                    cursor.addRest();
                    added += 1;
                    details.push({
                        measure: item.measure,
                        beat: item.beat,
                        type: "rest",
                        duration: item.duration.numerator + "/" + item.duration.denominator
                    });
                } else {
                    var pitches = item.pitches;
                    var labels = [];
                    for (var pi = 0; pi < pitches.length; pi++) {
                        var pObj = pitches[pi];
                        if (pi > 0) {
                            cursor.rewindToTick(targetTick);
                            cursor.setDuration(item.duration.numerator, item.duration.denominator);
                        }
                        cursor.addNote(pObj.midi, pi > 0);
                        applyTpcToChordNote(cursor, targetTick, pObj.midi, pObj.tpc);
                        labels.push(pObj.label || String(pObj.midi));
                    }
                    added += 1;
                    details.push({
                        measure: item.measure,
                        beat: item.beat,
                        type: pitches.length > 1 ? "chord" : "note",
                        pitches: labels,
                        duration: item.duration.numerator + "/" + item.duration.denominator
                    });
                }
            }
            curScore.endCmd();
        } catch (err) {
            rollbackEndCmd();
            return { ok: false, error: "Failed while adding notes (rolled back): " + String(err) };
        }

        return {
            ok: true,
            data: {
                partName: part.name,
                staffOffset: staffOffset,
                voice: voice,
                addedCount: added,
                details: details
            },
            warnings: warnings
        };
    }

    function cmdAddChordSymbols(params) {
        var chords = params.chords;
        if (!chords || chords.length === 0) {
            return { ok: false, error: "No chord symbols supplied." };
        }
        var resolved = resolveParts(params.partIndex, params.partName, false);
        if (!resolved.ok) {
            return resolved;
        }
        var part = resolved.parts[0];
        var staffOffset = Number(params.staffOffset || 0);
        if (staffOffset < 0 || staffOffset >= part.staves) {
            return {
                ok: false,
                error: "staffOffset " + staffOffset + " is out of range for part '" + part.name + "' (0.." + (part.staves - 1) + ")."
            };
        }
        var measures = collectMeasures();
        if (measures.length === 0) {
            return { ok: false, error: "Score has no measures." };
        }

        var track = (part.startStaff + staffOffset) * 4;
        var cursor = curScore.newCursor();
        var added = 0;
        var warnings = [];
        var details = [];

        curScore.startCmd("Antigravity: Add chord symbols");
        try {
            for (var i = 0; i < chords.length; i++) {
                var item = chords[i];
                if (item.measure < 1 || item.measure > measures.length) {
                    warnings.push("Skipped '" + item.symbol + "' at measure " + item.measure + " (out of range).");
                    continue;
                }
                var mInfo = measures[item.measure - 1];
                var targetTick = mInfo.startTick + Math.round((item.beat - 1.0) * mInfo.beatTicks);
                cursor.track = track;
                cursor.rewindToTick(targetTick);

                if (!cursor.segment || toTick(cursor.tick) !== targetTick) {
                    warnings.push(
                        "No notation segment at measure " + item.measure + " beat " + item.beat
                        + " for chord '" + item.symbol + "'. Add notes or rests at that beat first."
                    );
                    continue;
                }

                var harmony = newElement(Element.HARMONY);
                harmony.text = item.symbol;
                cursor.add(harmony);
                added += 1;
                details.push({
                    measure: item.measure,
                    beat: item.beat,
                    symbol: item.symbol
                });
            }
            curScore.endCmd();
        } catch (err) {
            rollbackEndCmd();
            return { ok: false, error: "Failed while adding chord symbols (rolled back): " + String(err) };
        }

        return {
            ok: true,
            data: {
                partName: part.name,
                staffOffset: staffOffset,
                addedCount: added,
                details: details
            },
            warnings: warnings
        };
    }

    function cmdTransposeRange(params) {
        var startMeasure = Number(params.startMeasure || 1);
        var endMeasure = Number(params.endMeasure || startMeasure);
        var semitones = Number(params.semitones || 0);
        var preferFlatsParam = params.preferFlats;

        var resolved = resolveParts(params.partIndex, params.partName, true);
        if (!resolved.ok) {
            return resolved;
        }
        var measures = collectMeasures();
        if (measures.length === 0) {
            return { ok: false, error: "Score has no measures." };
        }
        if (startMeasure > measures.length) {
            return {
                ok: false,
                error: "startMeasure " + startMeasure + " exceeds total measures (" + measures.length + ")."
            };
        }
        var clampedEnd = Math.min(endMeasure, measures.length);
        var keySig = (typeof curScore.keysig === "number") ? curScore.keysig : 0;
        var useFlats = (preferFlatsParam === null || preferFlatsParam === undefined)
                ? (keySig < 0)
                : Boolean(preferFlatsParam);
        var deltaTpc = deltaTpcForSemitones(semitones, useFlats);

        var transposedCount = 0;
        var warnings = [];
        if (endMeasure > measures.length) {
            warnings.push("endMeasure clamped from " + endMeasure + " to " + clampedEnd + ".");
        }

        curScore.startCmd("Antigravity: Transpose");
        try {
            for (var pi = 0; pi < resolved.parts.length; pi++) {
                var part = resolved.parts[pi];
                for (var mi = startMeasure - 1; mi < clampedEnd; mi++) {
                    var mInfo = measures[mi];
                    var seg = mInfo.measure.firstSegment;
                    while (seg) {
                        for (var track = part.startTrack; track < part.endTrack; track++) {
                            var el = seg.elementAt(track);
                            if (!el || el.type !== Element.CHORD || !el.notes) {
                                continue;
                            }
                            for (var ni = 0; ni < el.notes.length; ni++) {
                                var note = el.notes[ni];
                                var newPitch = note.pitch + semitones;
                                if (newPitch < 0 || newPitch > 127) {
                                    warnings.push(
                                        "Skipped note out of MIDI range (0-127) at measure "
                                        + mInfo.number + " (" + note.pitch + " -> " + newPitch + ")."
                                    );
                                    continue;
                                }
                                var newTpc1 = wrapTpc(note.tpc1 + deltaTpc);
                                var newTpc2 = wrapTpc(note.tpc2 + deltaTpc);
                                note.pitch = newPitch;
                                note.tpc1 = newTpc1;
                                note.tpc2 = newTpc2;
                                transposedCount += 1;
                            }
                        }
                        seg = seg.nextInMeasure;
                    }
                }
            }
            curScore.endCmd();
        } catch (err) {
            rollbackEndCmd();
            return { ok: false, error: "Failed while transposing (rolled back): " + String(err) };
        }

        var partNames = [];
        for (var k = 0; k < resolved.parts.length; k++) {
            partNames.push(resolved.parts[k].name);
        }

        return {
            ok: true,
            data: {
                startMeasure: startMeasure,
                endMeasure: clampedEnd,
                semitones: semitones,
                deltaTpc: deltaTpc,
                preferFlats: useFlats,
                parts: partNames,
                transposedNotes: transposedCount
            },
            warnings: warnings
        };
    }

    // -------------------------------------------------------------------------
    // Timer & Minimal Dialog UI
    // -------------------------------------------------------------------------

    Timer {
        id: pollTimer
        interval: root.pollIntervalMs
        repeat: true
        running: false
        onTriggered: root.pollOnce()
    }

    Rectangle {
        anchors.fill: parent
        color: "#1e1f26"

        ColumnLayout {
            anchors.fill: parent
            anchors.margins: 16
            spacing: 12

            // Header + connection badge
            RowLayout {
                Layout.fillWidth: true
                spacing: 10

                Rectangle {
                    width: 12
                    height: 12
                    radius: 6
                    color: root.connected ? "#2ecc71" : (root.pollingActive ? "#f39c12" : "#e74c3c")
                }

                Text {
                    text: root.connected ? "Connected" : "Disconnected"
                    color: root.connected ? "#2ecc71" : "#f5f6fa"
                    font.pixelSize: 16
                    font.bold: true
                }

                Item {
                    Layout.fillWidth: true
                }

                Text {
                    text: "v" + root.version
                    color: "#9aa0a6"
                    font.pixelSize: 11
                }
            }

            // Status card
            Rectangle {
                Layout.fillWidth: true
                color: "#282a36"
                radius: 6
                border.color: "#3b3e4f"
                border.width: 1
                implicitHeight: infoCol.implicitHeight + 18

                ColumnLayout {
                    id: infoCol
                    anchors.fill: parent
                    anchors.margins: 9
                    spacing: 4

                    Text {
                        Layout.fillWidth: true
                        text: root.lastStatusText
                        color: "#e8eaed"
                        font.pixelSize: 12
                        elide: Text.ElideRight
                    }
                    Text {
                        Layout.fillWidth: true
                        text: "Score: " + root.currentScoreLabel
                        color: "#b4b9c6"
                        font.pixelSize: 12
                        elide: Text.ElideRight
                    }
                    Text {
                        Layout.fillWidth: true
                        text: "Last command: " + root.lastCommandText + "  (Total: " + root.executedCount + ")"
                        color: "#9aa0a6"
                        font.pixelSize: 11
                        elide: Text.ElideRight
                    }
                    Text {
                        Layout.fillWidth: true
                        visible: root.lastErrorText.length > 0
                        text: "Error: " + root.lastErrorText
                        color: "#ff6b6b"
                        font.pixelSize: 11
                        wrapMode: Text.Wrap
                        maximumLineCount: 2
                        elide: Text.ElideRight
                    }
                }
            }

            // Bridge URL input
            RowLayout {
                Layout.fillWidth: true
                spacing: 8

                Text {
                    text: "Bridge URL:"
                    color: "#c9cdd6"
                    font.pixelSize: 12
                }

                TextField {
                    id: urlInput
                    Layout.fillWidth: true
                    text: root.bridgeUrl
                    enabled: !root.pollingActive
                    color: "#ffffff"
                    placeholderText: "http://127.0.0.1:8765"
                    background: Rectangle {
                        color: root.pollingActive ? "#232530" : "#14151a"
                        border.color: "#3b3e4f"
                        border.width: 1
                        radius: 4
                    }
                }
            }

            // Spacer
            Item {
                Layout.fillHeight: true
            }

            // Buttons
            RowLayout {
                Layout.fillWidth: true
                spacing: 10

                Button {
                    text: root.pollingActive ? "Stop Polling" : "Start Polling"
                    Layout.fillWidth: true
                    onClicked: {
                        if (root.pollingActive) {
                            root.stopPolling(false);
                        } else {
                            root.startPolling();
                        }
                    }
                }

                Button {
                    text: "Close"
                    onClicked: {
                        root.stopPolling(true);
                        quit();
                    }
                }
            }

            Text {
                Layout.fillWidth: true
                text: "Keep this dialog open while Antigravity edits your score. All edits support Ctrl+Z."
                color: "#7f8694"
                font.pixelSize: 10
                wrapMode: Text.Wrap
            }
        }
    }
}
