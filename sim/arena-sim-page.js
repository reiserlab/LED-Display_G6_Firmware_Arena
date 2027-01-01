/**
 * The firmware simulator under the names of the older JavaScript simulator
 * (js/g6-studio-sim.js of webDisplayTools): createController(), installFakeSerial(). TRIAL
 * (LAB-399). For G6 Studio (?sim=1) and for the bring-up (old-names-server.js).
 * In a page, load build/arena-sim-wasm.js first, and this file after the older simulator.
 *
 * The replies are the firmware's. The options become lines of the settings file
 * (world.txt). `ctl.untranslated` lists the options that ask for something this simulator
 * cannot be: other firmware, or another board.
 *
 * The line speaks the command frame, version 2 of 2026-12-31 (F5, length, request number, opcode,
 * body, CRC-16; behind the marker F5 is sent as F6 01 and F6 as F6 02). What the page writes goes to the firmware as it is. The log of the requests and the
 * refused Stop come from behind the firmware's own parser (sim_log(), `stop-fault`); the faults of
 * a reply are made here, on the reply.
 * A page that does not read never stops this controller: the page's stream takes every reply.
 * `ctl.setting('host-pause 1500')` stops the taking for 1500 ms; after 1 s the controller drops replies, and the
 * page gets the start of a cut one, as over USB.
 * As over USB, a reply that is still to come goes to whoever is connected then.
 * `handle()` takes and gives one request and reply in the layout before the frame
 * ([length, opcode, arguments] and [length, status, opcode, payload]), as the older
 * simulator does; a reply longer than 255 bytes has only the low byte of its length there.
 * A first byte that is not the length is refused: the retired commands 85 and E0 began with the
 * opcode, and their arguments must not be taken for one.
 *
 * `ctl.state`, `ctl.panels` and `ctl.supplyLevelMa()` are read from the firmware (by its own
 * queries) and from the panel model when they are asked for; nothing is kept twice.
 * A reset (the command 0x01, `ctl.setting('power-cycle')`, or `busy` for more than 2 s, which brings the watchdog)
 * restarts the controller as on the board: nothing is answered until its start-up is over, about 4 s later. The port of
 * a page is lost, as over USB, and is back after 0.3 s (installFakeSerial). `ctl.onUsb(there)` tells it to others.
 * The option `coldStart` hands the controller out at power-on, at the moment when its USB port appears.
 *
 * `state.inject` makes faults: at the panels where the panel model has them, else at the
 * Stop behind the parser, or on the reply (WIRE below).
 */
(function (root) {
    'use strict';
    const le16 = (b, i) => b[i] | (b[i + 1] << 8);
    const le32 = (b, i) => (le16(b, i) | (le16(b, i + 2) << 16)) >>> 0;
    const bytes16 = (v) => [v & 255, (v >> 8) & 255];
    const MARKER = 0xf5, ESCAPE = 0xf6;
    const SPACE = 16384; // of the buffer between the two sides: more than the longest reply, every byte escaped
    const HEAD_START_MS = 15000; // past the panel checks after a start (3.5 s and about 9 s)

    function crc16(b, from, to) { // CRC-16/CCITT-FALSE
        let crc = 0xffff;
        for (let i = from; i < to; i++) {
            crc ^= b[i] << 8;
            for (let k = 0; k < 8; k++) crc = (crc & 0x8000 ? (crc << 1) ^ 0x1021 : crc << 1) & 0xffff;
        }
        return crc;
    }
    /** One frame. The body of a reply starts with its status. */
    function encodeFrame(number, cmd, body) {
        const core = Uint8Array.from([...bytes16(body.length + 1), number, cmd, ...body]); // bytes first: -11 is F5 too
        const out = [MARKER];
        for (const b of [...core, ...bytes16(crc16(core, 0, core.length))]) {
            if (b === MARKER || b === ESCAPE) out.push(ESCAPE, b - MARKER + 1); else out.push(b);
        }
        return Uint8Array.from(out);
    }
    const LARGEST_REPLY = 4110; // status and payload, and the opcode
    /** The controller's frame that starts at byte `at`: {number, cmd, body, end}. null: its end is not there yet; false: it is none. */
    function frameAt(b, at) {
        if (at >= b.length) return null;
        if (b[at] !== MARKER) return false;
        const core = [];
        let end = at + 1;
        while (core.length < 2 || core.length < le16(core, 0) + 5) {
            if (end >= b.length) return null;
            let v = b[end++];
            if (v === MARKER) return false;
            if (v === ESCAPE) {
                if (end >= b.length) return null;
                v = b[end++];
                if (v !== 1 && v !== 2) return false;
                v += MARKER - 1;
            }
            core.push(v);
            if (core.length === 2 && (le16(core, 0) < 1 || le16(core, 0) > LARGEST_REPLY)) return false;
        }
        const n = core.length - 2;
        if (crc16(core, 0, n) !== le16(core, n)) return false;
        return { number: core[2], cmd: core[3], body: Uint8Array.from(core.slice(4, n)), end };
    }
    // The layout before the frame, for handle().
    function fromOld(b) {
        // 32 and 83 are always taken for the opcode. A command of just that length (an Analog Out table
        // of 22 points, an I2C write of 127 bytes) is refused here: write it as a frame. 85 and E0 are a
        // length only in front of the two commands that can be so long: B1 (I2C) and A2 (the table).
        if (b[0] === 0x32) {
            if (b.length > 3 && le16(b, 1) === b.length - 3) return { cmd: b[0], body: b.slice(3) };
        } else if (b[0] === 0x83) {
            if (b.length > 4 && b[3] === b.length - 4) return { cmd: b[0], body: b.slice(1) };
        } else if (b.length > 1 && b[0] === b.length - 1 && ((b[0] !== 0x85 && b[0] !== 0xe0) || b[1] === 0xb1 || b[1] === 0xa2)) return { cmd: b[1], body: b.slice(2) };
        throw new Error('not one command in the short layout (length, opcode, arguments): ' + Array.from(b.slice(0, 12), (x) => x.toString(16)).join(' '));
    }

    /**
     * For a restart of the simulator `m`, made before anything is set in it: the function that is returned starts the
     * program again from the memory as it is now, with what a reset keeps (keep() in arena_sim.cpp).
     */
    function restarter(m) {
        const first = m.HEAPU8.slice();
        return () => {
            const size = m._sim_leave(), from = m._sim_leave_bytes(), kept = m.HEAPU8.slice(from, from + size);
            m.HEAPU8.set(first);
            m.HEAPU8.fill(0, first.length); // the memory may have grown, and stays so
            const at = m._malloc(size);
            m.HEAPU8.set(kept, at);
            m._sim_resume(at, size);
            m._free(at);
        };
    }

    /** The options of the older simulator (and of the bring-up's sim_server.js) as settings. */
    function settingsOf(o) {
        // `world`: the text of a settings file (world.txt). It alone says what is connected, and nothing is calibrated;
        // of the other options only `patterns`, `now` and the faults count. All of `patterns` are on the card
        // (if there is one); a line `card FILE` only makes sure that a pattern of that name is among them.
        if (o.world !== undefined) {
            const names = (o.patterns || []).map((p) => p.name), file = (l) => (/^\s*card\s+([^\s#]+)/.exec(l) || [0, 'none'])[1];
            const lines = o.world.split(/\r?\n/), missing = lines.map(file).find((f) => f !== 'none' && !names.includes(f.split('/').pop()));
            if (missing) throw new Error(`simulator setting: card ${missing}: not in the option patterns`);
            return { lines: lines.filter((l) => file(l) === 'none'), commands: [], untranslated: [] };
        }
        const lines = [], commands = [], untranslated = [];
        const rows = o.rows || 2, n = rows * (o.cols || 10);
        lines.push(`rows ${rows}`, `panel 1-${n} present`, 'reference 0b0b0005', `supply 180 60 ${4200 / n}`, 'led 2', 'noise 3');
        if (!o.uniform) lines.push(`panel ${n / 2 + 1}-${n} firmware 0a11ce04 windows 3200,4500,10200,29900`);
        for (let p = 1; p <= n; p++) lines.push(`panel ${p} temp ${31 + (p % 7) * 0.6}`);
        for (const p of o.absent || []) if (p <= n) lines.push(`panel ${p} absent`);
        const kit = o.kit === 'plain', calibrated = o.calibrated === undefined ? o.cal !== 'none' : o.calibrated;
        let [offset, gain] = o.aiScale || (o.tee && !o.kit ? [150, 1.046] : [0, 1]);
        // The option names what the controller reports. Without a calibration the firmware takes
        // 20 V for the full scale of the inputs, and the board has 19.8 V.
        if (o.aiScale && !calibrated) [offset, gain] = [(offset + 10000) * 0.99 - 10000, gain * 0.99];
        lines.push(kit && o.noCable === 'ao' ? 'input ai1 40' : `cable ao ai1 ${offset} ${gain}`);
        lines.push(o.tee && o.noCable !== 'ao' ? `cable ao ai2 ${offset} ${gain}` : `input ai2 ${kit ? 40 : 2500}`);
        if (kit || o.dioLoop) {
            for (const [a, b] of o.swap ? [[1, 4], [2, 3]] : [[1, 3], [2, 4]])
                if (o.noCable !== 'd' + a && ![a, b].includes(o.aoOn)) lines.push(`cable dio${a} dio${b}`); // a connector takes one cable
        }
        if (o.join) lines.push('cable dio1 dio2');
        if (o.aoOn) lines.push(`cable ao dio${o.aoOn}`);
        if (o.dioHighMv) lines.push(`dio-high ${o.dioHighMv}`);
        // Stored calibration: the page's simulator had one unless `cal` says otherwise; the
        // bring-up's server says so itself (`calibrated`).
        if (calibrated) commands.push('calibrate');
        if (o.aoStartMv) commands.push([3, 0xa0, ...bytes16(o.aoStartMv)]);
        if (o.aoMode) commands.push([2, 0xa3, 1]);
        if (o.pwmPeriodUs) commands.push([3, 0xae, 1, 0], [8, 0x92, 3, 0, 0, ...bytes16(o.pwmPeriodUs), ...bytes16(o.pwmPeriodUs >>> 16)], [3, 0xae, 0, 0]);
        for (const k of ['features', 'crash', 'calFlags']) if (o[k] !== undefined && o[k] !== false) untranslated.push(k);
        if (o.boardId !== undefined && o.boardId !== 2) untranslated.push('boardId');
        if (o.buildRows && o.buildRows !== 4) untranslated.push('buildRows');
        if (o.sdCard === false) untranslated.push('sdCard');
        if (o.allOnRange !== undefined) untranslated.push('allOnRange');
        if (o.cal && !['both', String(o.calFlags)].includes(o.cal)) untranslated.push('cal');
        return { lines, commands, untranslated };
    }

    function createController(opts, createSim) {
        const o = opts || {};
        const now = o.now || (() => performance.now());
        const set = settingsOf(o);
        // Analog Out and the PWM are off after a start with power-on; the calibration is stored.
        if (o.coldStart) {
            set.commands = set.commands.filter((c) => c === 'calibrate');
            for (const k of ['aoStartMv', 'aoMode', 'pwmPeriodUs']) if (o[k]) set.untranslated.push(k);
        }
        const ctl = { patterns: o.patterns || [], untranslated: set.untranslated, m: null, onData: null, onUsb: null };
        let m, buf, start, from = 0; // real ms and virtual us at which the two clocks were set equal
        let pending = []; // commands the firmware accepted, with no reply yet: {number, cmd, body}
        let part = new Uint8Array(0); // the start of a reply: a large one leaves the controller in pieces

        function put(bytes) {
            const at = m._malloc(bytes.length || 1);
            m.HEAPU8.set(bytes, at);
            return at;
        }
        function setting(line) {
            const at = m.stringToNewUTF8(line);
            const err = m.UTF8ToString(m._sim_setting(at));
            m._free(at);
            if (err) throw new Error('simulator setting: ' + err);
        }
        function step(us) {
            m._sim_step(us); // a pass of the main loop may end a little later
            if (m._sim_restart_due()) restarted();
        }
        const pageUs = () => from + (now() - start) * 1000; // the page's clock, as the controller counts
        let restart, readyAt = 0; // until then the start-up runs: nothing is answered
        let usb = true, restarts = 0;
        const starting = () => pageUs() < readyAt;
        function restarted() {
            collect(); // what it sent before the reset
            send(part);
            part = new Uint8Array(0);
            pending = [];
            restart();
            restarts++;
            buf = m._malloc(SPACE);
            readyAt = m._sim_us(); // the start-up ran at once: now the page's clock has to get there
            if (pageUs() < m._sim_boot_us()) start = now() - (m._sim_boot_us() - from) / 1000; // it was reset while it started
            late = 0;
            seen.pattern = 0;
            if (!usb) return; // it was gone already
            usb = false;
            tellUsb(false);
        }
        function checkUsb() {
            if (usb || pageUs() < m._sim_usb_us()) return;
            usb = true;
            tellUsb(true);
        }
        let told = true; // what the page knows: it changes with the event, so the two never contradict each other
        const tellUsb = (there) => outbox.push(() => { told = there; if (ctl.onUsb) ctl.onUsb(there); });
        ctl.usb = () => told;
        // The page may write from inside its onData: the replies go out in their order, after the
        // bookkeeping of all of them. What such a write brings comes with the next run(), so that a
        // page that answers every reply with a command does not hold up its own event loop.
        const outbox = []; // bytes, and functions that tell what happened between them
        let sending = false;
        const send = (bytes) => { if (bytes.length) outbox.push(bytes); };
        function deliver() {
            if (sending) return;
            sending = true;
            try { for (let n = outbox.length; n > 0; n--) { const b = outbox.shift(); if (typeof b === 'function') b(); else if (ctl.onData) ctl.onData(b); } } finally { sending = false; }
        }
        function read(from) {
            const parts = [];
            for (let n; (n = from(buf, SPACE)) > 0; ) parts.push(m.HEAPU8.slice(buf, buf + n));
            const all = new Uint8Array(parts.reduce((sum, p) => sum + p.length, 0));
            parts.reduce((at, p) => { all.set(p, at); return at + p.length; }, 0);
            return all;
        }
        // The commands the firmware accepted, then what it sent: one reply at a time, in the order of
        // the commands, whole or (dropped after 1 s) cut.
        function collect() {
            const log = read(m._sim_log), out = Uint8Array.from([...part, ...read(m._sim_read)]);
            part = new Uint8Array(0);
            for (let at = 0; at < log.length; at += 4 + le16(log, at + 2)) {
                if (!log[at]) { pending.pop(); continue; } // the reply to the command before was dropped
                const c = { number: log[at], cmd: log[at + 1], body: log.slice(at + 4, at + 4 + le16(log, at + 2)) };
                seen.log.push(c.cmd);
                pending.push(c);
            }
            for (let at = 0, f; at < out.length; at = f.end) {
                f = frameAt(out, at);
                if (f === false) {
                    const next = out.indexOf(MARKER, at + 1); // a dropped reply ends where the next one starts
                    if (next < 0 || frameAt(out.subarray(at, next), 0) !== null) throw new Error('the controller sent bytes that are no frame');
                    send(out.slice(at, next));
                    f = { end: next };
                    continue;
                }
                if (!f) { part = out.slice(at); break; }
                const i = pending.findIndex((c) => c.number === f.number && c.cmd === f.cmd);
                if (i < 0) { send(out.slice(at, f.end)); continue; }
                const [request] = pending.splice(0, i + 1).slice(-1); // the ones before it got no reply
                wireOut(f, request);
            }
            const quiet = m._sim_quiet();
            if (quiet) { send(part); part = new Uint8Array(0); } // no rest comes: the reply was dropped
        }
        function take() { collect(); deliver(); }
        // Virtual time follows real time; at most 200 ms at once after a pause.
        function catchUp() {
            let behind = now() - start - (m._sim_us() - from) / 1000;
            if (behind > 200) { start += behind - 200; behind = 200; }
            if (behind > 0) step(behind * 1000);
            collect();
            checkUsb();
        }
        function run() { catchUp(); deliver(); }
        function write(bytes) {
            const at = put(bytes);
            m._sim_write(at, bytes.length);
            m._free(at);
        }
        /** One request, answered now, past the serial line: straight to the firmware's handlers. */
        function handle(request) {
            const { cmd, body } = fromOld(Uint8Array.from(request));
            run();
            const began = m._sim_us();
            while (m._sim_busy() && !starting()) { step(100); take(); } // longer than 2 s: the watchdog restarts it
            if (!starting()) from += m._sim_us() - began; // the page's clock did not move: it must not wait for this time later
            for (let i = 0; i < 20000 && !m._sim_quiet() && !starting(); i++) { step(100); take(); } // the whole frames that the page wrote come first
            if (starting()) return new Uint8Array(0); // also when one of those was a reset
            if (!m._sim_quiet()) throw new Error('handle(): the commands written before are not done');
            const reply = command(cmd, body);
            if (m._sim_restart_due()) { restarted(); deliver(); }
            if (!reply.length || onReply(cmd, body, reply) === null) return new Uint8Array(0);
            return Uint8Array.from([(reply.length + 1) & 255, reply[0], cmd, ...reply.subarray(1)]);
        }
        /** Status and payload of the reply; empty without one. */
        function command(cmd, body) {
            const at = put([cmd, ...body]), n = m._sim_command(at, body.length + 1, buf, SPACE);
            m._free(at);
            return m.HEAPU8.slice(buf, buf + n);
        }
        /** The controller's answer to a query, without a trace: its memory is put back after it,
         *  so the query is no sign of life of the host and takes no time. */
        function ask(cmd, ...args) {
            const before = m.HEAPU8.slice();
            try {
                m._sim_hold_watchdog();
                const reply = command(cmd, args);
                if (!reply.length) throw new Error('the controller answers no query');
                return reply[0] === 0 ? reply.slice(1) : new Uint8Array(0);
            } finally { m.HEAPU8.set(before); }
        }

        // ---- WIRE: what the page sends and gets, with the injected faults ----
        let before = [0, 0]; // set before the start: Stops to let pass, then Stops to refuse
        const stops = () => m ? [m._sim_stop_left(0), m._sim_stop_left(1)] : before;
        const setStops = (skip, refuse) => { if (m) setting(`stop-fault ${skip} ${refuse}`); else before = [skip, refuse]; };
        const inject = {
            late: 0,
            get stopSkip() { return stops()[0]; }, set stopSkip(n) { setStops(n, stops()[1]); },
            get stopRefuse() { return stops()[1]; }, set stopRefuse(n) { setStops(stops()[0], n); },
            windowSilent: [], windowLate: null, windowSetSilent: false,
            set windowRead(list) { setting('fault all none'); for (const p of list) setting(`fault ${p} no-table`); },
            set windowSet(of) { setting('fault all none'); for (const p in of) setting(`fault ${p} ${of[p] === 1 ? 'no-table 1' : 'keeps-table'}`); }
        };
        // What passed the serial line, and what handle() did (all but `log`). Taken from the replies: a command
        // whose reply was dropped is only in `log`.
        const seen = { log: [], unknown: 0, streamed: 0, lastStream: null, pattern: 0, modeVersion: null, lateBase: 0 };
        // Notes what the page can see of a reply (status, payload) and changes it as the faults say.
        // Returns the ms it is late, or null when it is to be lost.
        function onReply(cmd, args, reply) {
            const ok = reply[0] === 0, p = reply.subarray(1);
            if (cmd === 0x08 && ok) seen.pattern = le16(args, 1);
            if (cmd === 0x03 && ok) seen.pattern = le16(args, 0);
            if (cmd === 0x32 && ok) { seen.streamed++; seen.lastStream = args; }
            if (!ok && String.fromCharCode(...p) === 'Unknown command') seen.unknown++;
            if (cmd === 0xdc && inject.windowSilent.includes(args[0])) return null;
            if (cmd === 0xdd && inject.windowSetSilent) return null;
            if (cmd === 0x1e && ok && seen.modeVersion !== null) p[0] = seen.modeVersion;
            if (cmd === 0x94 && ok && args[0] & 1) seen.lateBase = inject.late;
            if ((cmd === 0x94 || cmd === 0x95) && ok) {
                const late = le32(p, 16) + inject.late - seen.lateBase;
                p.set([...bytes16(late), ...bytes16(late >>> 16)], 16);
            }
            return cmd === 0xdc && inject.windowLate && inject.windowLate.panel === args[0] ? inject.windowLate.ms : 0;
        }
        function wireOut(f, request) {
            const delay = onReply(f.cmd, request.body, f.body);
            if (delay === null) return;
            const out = encodeFrame(f.number, f.cmd, f.body); // the same bytes when nothing was changed
            if (!delay) { send(out); return; }
            const to = ctl.onData, run_ = restarts; // a connection opened in between does not get it
            late++;
            setTimeout(() => { if (run_ !== restarts) return; late--; if (to && to === ctl.onData) { send(out); deliver(); } }, delay);
        }
        let late = 0; // replies that a fault holds back
        ctl.write = (data) => {
            catchUp(); // first the time that has passed: the command arrives now, not earlier; the page gets no reply
                       // before its command is in, else a write from its onData would overtake this one
            const there = usb;
            if (there) write(Uint8Array.from(data));
            if (!m._sim_busy() && !starting()) step(100); // many small writes must not end the setting `busy` sooner
            take();
            return there; // false: there was no port, and the bytes are lost
        };
        /** True when every command has its reply, no unfinished input waits, and the two clocks agree.
         *  `ended`: no more input comes, so the start of a frame does not count. */
        ctl.idle = (ended) => !pending.length && !late && !part.length && !outbox.length && m._sim_quiet() >= (ended ? 1 : 2) && now() - start >= (m._sim_us() - from) / 1000;

        // ---- the older simulator's view of the controller ----
        const world = () => JSON.parse(m.UTF8ToString(m._sim_state()));
        const view = {
            inject: () => inject,
            log: () => seen.log,
            unknown: () => seen.unknown,
            streamed: () => seen.streamed,
            lastStream: () => seen.lastStream,
            pattern: () => seen.pattern,
            selected: () => ask(0x1e)[2],
            panelDisplay: () => ask(0x1e)[3],
            refreshHz: () => le16(ask(0x1e), 4),
            displayActive: () => !!(ask(0x1e)[7] & 1),
            allOnRange: () => ask(0x1e)[13],
            range: () => (world().panels.find((p) => p.present) || {}).range,
            frameIndex: () => le16(ask(0x72), 0),
            rowsSkipped: () => { const p = ask(0x88, ...bytes16(seen.pattern)); return p.length ? p[3] - ask(0xd2)[0] : 0; },
            aoMv: () => le16(ask(0xa1), 0),
            dioRole: () => { const r = ask(0xad); return [r[0], r[2]]; },
            dioLevel: () => { const r = ask(0xad); return [r[1], r[3]]; },
            d34Mode: () => ask(0xaf)[1],
            d34Level: () => { const r = ask(0xaf); return [r[3], r[4]]; },
            pwmDuty: () => { const r = ask(0x93); return [le16(r, 2), le16(r, 4)]; },
            pwmPeriodUs: () => le32(ask(0x93), 6)
        };
        ctl.state = {};
        for (const k in view) Object.defineProperty(ctl.state, k, { get: view[k], enumerable: true });
        Object.defineProperty(ctl.state, 'modeVersion', { get: () => seen.modeVersion === null ? ask(0x1e)[0] : seen.modeVersion, set: (v) => { seen.modeVersion = v; } });
        Object.defineProperty(ctl, 'panels', { get: () => world().panels });
        ctl.supplyLevelMa = () => world().supply_ma;
        ctl.handle = handle;
        ctl.run = run;
        ctl.room = () => { run(); return m._sim_room(); }; // bytes that it takes now
        ctl.setting = (line) => { catchUp(); setting(line); if (m._sim_restart_due()) restarted(); deliver(); }; // from now on, and before the page can write again

        // A command of the start-up: the options are not met when the firmware refuses it.
        function must(request) {
            const f = handle(request);
            if (f[1] !== 0) throw new Error(`start-up command 0x${request[1].toString(16)}: ` + (f.length ? String.fromCharCode(...f.slice(3)) : 'no reply'));
        }
        // Both analog inputs calibrated against Analog Out, by the firmware's own commands.
        function calibrate() {
            const cables = set.lines.filter((l) => /^(cable ao|input ai)/.test(l));
            setting('cable ao ai1'); setting('cable ao ai2'); setting('noise 0');
            for (const [action, mv] of [[0, 0], [1, 5000]]) {
                must([3, 0xa0, ...bytes16(mv)]);
                for (const ch of [1, 2]) must([5, 0xa6, ch, action, ...bytes16(mv)]);
            }
            for (const ch of [1, 2]) must([8, 0xa6, ch, 3, 0, 0, 0, 0, 3]);
            must([3, 0xa0, 0, 0]);
            for (const l of [...cables, 'noise 3']) setting(l);
        }
        ctl.ready = (createSim || root.createArenaSim)().then((module) => {
            m = ctl.m = module;
            restart = restarter(m);
            buf = m._malloc(SPACE);
            for (const line of set.lines) setting(line);
            for (const p of ctl.patterns) {
                const at = put(p.bytes);
                const name = m.stringToNewUTF8(p.name);
                m._sim_card_file(name, at, p.bytes.length);
                m._free(name);
                m._free(at);
            }
            m._sim_begin();
            if (before.some((n) => n)) setStops(...before);
            if (o.coldStart && !set.commands.length) { coldFrom(0); return; }
            m._sim_step(HEAD_START_MS * 1000);
            start = now();
            from = m._sim_us();
            take();
            for (const c of set.commands) if (c === 'calibrate') calibrate(); else must(c);
            seen.log.length = 0; // the options are no requests of the page
            start = now();
            from = m._sim_us();
            if (!o.coldStart) return;
            setting('power-cycle'); // it had to run before, to store the calibration
            restarted();
            outbox.length = 0; // nobody saw that
            usb = true;
            coldFrom(from);
        });
        // The page's clock begins when the USB port appears; the start-up, which ran at once, ends later.
        function coldFrom(us) {
            from = us;
            start = now() - (m._sim_usb_us() - us) / 1000;
            readyAt = m._sim_us();
            take(); // starts the log
        }
        return ctl;
    }

    function installFakeSerial(ctl) {
        ctl.ready.then(() => setInterval(ctl.run, 2), () => {}); // open() gives the error
        let isOpen = false;
        let opened = 0; // each open() has its number: streams of an earlier one reach nothing
        let end = () => {}; // ends the stream of replies, and with it a read() that waits
        // The USB buffers take 4096 bytes while the controller reads none (the setting `busy`, or replies
        // that the page does not take). The rest of a write waits, and its promise with it. Aborting
        // the write drops that rest, so the controller may have got the start of a frame.
        async function usbWrite(b, mine, signal) {
            for (let at = 0; at < b.length; ) {
                if (signal && signal.aborted) throw signal.reason;
                if (mine !== opened) throw gone();
                const n = Math.min(ctl.room(), b.length - at);
                if (n) { if (!ctl.write(b.subarray(at, at + n))) throw new DOMException(LOST, 'NetworkError'); at += n; continue; }
                await new Promise((go) => setTimeout(go, 2));
            }
        }
        // As Chrome: after a reset the page reads what came before it, then read() and write() fail, and the port is closed.
        // `disconnect` and `connect` go to who listens at the port and at navigator.serial.
        const LOST = 'The device has been lost.';
        const lostStreams = new WeakSet();
        let lost = false, source = null, sink = null; // the two streams of the open port
        const gone = () => new DOMException(lost ? LOST : 'the port was closed', 'NetworkError');
        const listeners = () => {
            const all = { connect: new Set(), disconnect: new Set() };
            return {
                addEventListener(type, f) { if (all[type]) all[type].add(f); },
                removeEventListener(type, f) { if (all[type]) all[type].delete(f); },
                tell(event) {
                    for (const f of [this['on' + event.type], ...all[event.type]]) {
                        // A listener that fails keeps the others and the controller going.
                        try { if (f) (f.handleEvent || f).call(f.handleEvent ? f : this, event); } catch (e) { setTimeout(() => { throw e; }); }
                    }
                }
            };
        };
        ctl.onUsb = (there) => {
            lost = !there;
            if (lost && isOpen) {
                isOpen = false;
                opened++;
                ctl.onData = null;
                end = () => {};
                if (source && source.desiredSize > 0) source.error(gone()); else if (source) lostStreams.add(source); // after the last read: pull()
                if (sink) sink.error(gone());
                port.readable = port.writable = null;
            }
            const event = { type: there ? 'connect' : 'disconnect', target: port };
            port.tell(event);
            serial.tell(event);
        };
        const port = {
            ...listeners(),
            get connected() { return ctl.usb(); },
            readable: null,
            writable: null,
            getInfo: () => ({ usbVendorId: 0x16c0, usbProductId: 0x0483 }),
            async open() {
                if (isOpen) throw new DOMException('The port is already open.', 'InvalidStateError'); // or an open() is under way
                isOpen = true;
                source = sink = null;
                const mine = ++opened;
                try { await ctl.ready; } catch (e) { isOpen = false; throw e; }
                if (mine === opened && !ctl.usb()) isOpen = false;
                if (!ctl.usb()) throw new DOMException('Failed to open serial port.', 'NetworkError');
                if (mine !== opened) throw new DOMException('the port was closed', 'AbortError');
                port.readable = new ReadableStream({
                    start(c) { source = c; ctl.onData = (b) => c.enqueue(b); end = () => c.close(); },
                    pull(c) { if (lostStreams.has(c)) c.error(new DOMException(LOST, 'NetworkError')); },
                    cancel() { if (mine === opened) { ctl.onData = null; end = () => {}; } } // replies that were not read keep an old stream alive
                });
                // The bytes are taken when the write has its turn, as in Chrome: until then the page leaves its buffer alone.
                port.writable = new WritableStream({ start(c) { sink = c; }, write: (b, c) => usbWrite(ArrayBuffer.isView(b) ? new Uint8Array(b.buffer, b.byteOffset, b.byteLength).slice() : new Uint8Array(b).slice(), mine, c.signal) });
            },
            async close() { isOpen = false; opened++; ctl.onData = null; end(); end = () => {}; port.readable = port.writable = null; }
        };
        const serial = {
            ...listeners(),
            simulated: true,
            async requestPort() {
                if (!ctl.usb()) throw new DOMException('No port selected by the user.', 'NotFoundError');
                return port;
            },
            getPorts: async () => (ctl.usb() ? [port] : [])
        };
        Object.defineProperty(navigator, 'serial', { value: serial, configurable: true });
        return serial;
    }
    if (typeof module !== 'undefined' && module.exports) module.exports = { createController, installFakeSerial, encodeFrame, frameAt, restarter };
    // The page's own test patterns come from its older simulator file.
    else root.G6StudioSim = Object.assign({}, root.G6StudioSim, { createController, installFakeSerial });
})(typeof window !== 'undefined' ? window : globalThis);
