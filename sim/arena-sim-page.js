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
 * MADE FOR ONE PURPOSE: to run the older simulator's tests on the firmware and see what
 * fails (gap-list-2026-12-31.md). Do not build on it. Bytes pass through unchanged, but the
 * faults and the request log come from a second, hand-written reading of the serial
 * framing. It can be wrong when transfers overlap, after a dropped half command, or when
 * the port is closed with a reply under way. Faults belong into arena_sim.cpp, where the
 * firmware has parsed the command, and the state into sim_state().
 *
 * `ctl.state`, `ctl.panels` and `ctl.supplyLevelMa()` are read from the firmware (by its own
 * queries) and from the panel model when they are asked for; nothing is kept twice.
 * `state.inject` makes faults: at the panels where the panel model has them, else on the
 * line between controller and page (WIRE below).
 */
(function (root) {
    'use strict';
    const le16 = (b, i) => b[i] | (b[i + 1] << 8);
    const le32 = (b, i) => (le16(b, i) | (le16(b, i + 2) << 16)) >>> 0;
    const bytes16 = (v) => [v & 255, (v >> 8) & 255];
    const HEAD_START_MS = 15000; // past the panel checks after a start (3.5 s and about 9 s)

    /** The options of the older simulator (and of the bring-up's sim_server.js) as settings. */
    function settingsOf(o) {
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
        const ctl = { patterns: o.patterns || [], untranslated: set.untranslated, m: null, onData: null };
        let m, buf, start, from = 0; // real ms and virtual us at which the two clocks were set equal
        let rx = new Uint8Array(0); // bytes of the controller not yet passed on
        let raw = 0; // bytes still to come after the reply to 0x84 or 0x8A: a file, not frames
        let pending = []; // requests with no reply yet: {cmd, req, silent, frame}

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
        }
        const commandOf = (b) => ([0x32, 0x83, 0x85, 0xe0].includes(b[0]) ? b[0] : b[1]);
        const send = (bytes) => { if (bytes.length && ctl.onData) ctl.onData(bytes); };
        // Pass on what the controller sent. Only the reply to a known request is looked at;
        // everything else goes through as it is.
        function take() {
            for (let n; (n = m._sim_read(buf, 4096)) > 0; ) {
                if (raw >= n && !rx.length) { raw -= n; send(m.HEAPU8.slice(buf, buf + n)); continue; }
                const all = new Uint8Array(rx.length + n);
                all.set(rx);
                all.set(m.HEAPU8.subarray(buf, buf + n), rx.length);
                rx = all;
            }
            const made = () => { while (!raw && pending.length && pending[0].made) send(pending.shift().made); };
            made(); // a refusal of this adapter keeps its place among the replies
            for (; rx.length; made()) {
                const file = raw > 0;
                const text = !file && rx[0] === 0xff && !pending.some((p) => p.cmd === rx[2]); // a line of text
                let n = file ? Math.min(raw, rx.length) : text ? rx.indexOf(10) + 1 : rx[0] + 1;
                if (!file && !pending.length) n = rx.length;
                if (!n || rx.length < n) return;
                const part = rx.slice(0, n);
                rx = rx.slice(n);
                if (file) raw -= n;
                const at = file || text ? -1 : pending.findIndex((p) => p.cmd === part[2]);
                if (at < 0) { send(part); continue; }
                const before = pending.splice(0, at + 1), request = before.pop(); // the ones before it got no reply
                for (const p of before) if (p.made) send(p.made);
                if ((part[2] === 0x85 || part[2] === 0xe0) && part[1] !== 0) upload = 0; // the firmware has taken or dropped it
                if ((part[2] === 0x84 || part[2] === 0x8a) && part[1] === 0 && n === 11) raw = le32(part, 3);
                wireOut(part, request);
            }
        }
        // Virtual time follows real time; at most 200 ms at once after a pause.
        function run() {
            let behind = now() - start - (m._sim_us() - from) / 1000;
            if (behind > 200) { start += behind - 200; behind = 200; }
            if (behind > 0) step(behind * 1000);
            take();
        }
        function write(bytes) {
            const at = put(bytes);
            m._sim_write(at, bytes.length);
            m._free(at);
        }
        /** One request, answered now: virtual time runs ahead until the reply is there. */
        function handle(request) {
            const b = Uint8Array.from(request);
            run();
            return answer(b) || new Uint8Array(0);
        }
        function answer(b, silent) {
            const request = { cmd: commandOf(b), req: b, kept: true, silent, frame: null };
            pending.push(request);
            write(b);
            for (let i = 0; i < 20000 && !request.frame; i++) { step(100); take(); }
            pending = pending.filter((p) => p !== request);
            return request.frame;
        }
        /** The controller's answer to a query, without a trace: its memory is put back after it,
         *  so the query is no sign of life of the host and takes no time. */
        function ask(...b) {
            const before = m.HEAPU8.slice(), kept = [rx, raw, pending, ctl.onData];
            [rx, raw, pending, ctl.onData] = [new Uint8Array(0), 0, [], null];
            try {
                while (m._sim_read(buf, 4096) > 0); // a reply under way is read again later
                const frame = answer(Uint8Array.from(b), true);
                if (!frame) throw new Error('the controller answers no query now (a file is under way, or it is not running)');
                return frame[1] === 0 ? frame.slice(3) : new Uint8Array(0);
            } finally {
                m.HEAPU8.set(before);
                [rx, raw, pending, ctl.onData] = kept;
            }
        }

        // ---- WIRE: what the page sends and gets, with the injected faults ----
        const inject = {
            late: 0, stopSkip: 0, stopRefuse: 0, windowSilent: [], windowLate: null, windowSetSilent: false,
            set windowRead(list) { setting('fault all none'); for (const p of list) setting(`fault ${p} no-table`); },
            set windowSet(of) { setting('fault all none'); for (const p in of) setting(`fault ${p} ${of[p] === 1 ? 'no-table 1' : 'keeps-table'}`); }
        };
        const seen = { log: [], unknown: 0, streamed: 0, lastStream: null, pattern: 0, modeVersion: null, lateBase: 0 };
        function wireOut(frame, request) {
            const cmd = frame[2], ok = frame[1] === 0, req = request.req;
            let delay = 0;
            if (!request.silent) {
                if (cmd === 0x08 && ok) seen.pattern = le16(req, 3);
                if (cmd === 0x03 && ok) seen.pattern = le16(req, 2);
                if (cmd === 0x32 && ok) { seen.streamed++; seen.lastStream = req.slice(3); }
                if (!ok && String.fromCharCode(...frame.slice(3)) === 'Unknown command') seen.unknown++;
                if (cmd === 0xdc && inject.windowSilent.includes(req[2])) return;
                if (cmd === 0xdd && inject.windowSetSilent) return;
                if (cmd === 0xdc && inject.windowLate && inject.windowLate.panel === req[2]) delay = inject.windowLate.ms;
                if (cmd === 0x1e && ok && seen.modeVersion !== null) frame[3] = seen.modeVersion;
                if (cmd === 0x94 && ok && req[2] & 1) seen.lateBase = inject.late;
                if ((cmd === 0x94 || cmd === 0x95) && ok) {
                    const late = le32(frame, 3 + 16) + inject.late - seen.lateBase;
                    frame.set([...bytes16(late), ...bytes16(late >>> 16)], 3 + 16);
                }
            }
            if (request.kept) { request.frame = frame; return; }
            const to = ctl.onData; // the connection that asked
            if (delay) setTimeout(() => to && to === ctl.onData && to(frame), delay);
            else if (to) to(frame);
        }
        // Follows the bytes of the host as SerialManager.cpp does, to know the requests in
        // them: a request can come in several writes, and the bytes of a file are none.
        let part = [], sent = 0; // the start of a request, and how much of it the controller has
        let upload = 0, heard = 0; // bytes of a file still to come; when the last bytes came
        function lengthOf(b) { // of the request that starts here; 0: not known yet, -1: no request
            if (b[0] === 0x32) return b.length < 3 ? 0 : 3 + le16(b, 1);
            if (b[0] < 0x32) return b[0] ? 1 + b[0] : -1;
            if (b[0] === 0x83) return b.length < 4 ? 0 : 4 + b[3];
            return b[0] === 0x85 ? 11 : b[0] === 0xe0 ? 9 : -1;
        }
        ctl.write = (data) => {
            run(); // first the time that has passed: the command arrives now, not earlier
            const us = m._sim_us();
            if (us - heard > 250000) { part = []; sent = 0; } // the firmware dropped it too
            if (us - heard > 30e6) upload = 0;
            heard = us;
            const armed = inject.stopSkip > 0 || inject.stopRefuse > 0;
            const out = [];
            for (let i = 0; i < data.length; ) {
                if (upload) {
                    const n = Math.min(upload, data.length - i);
                    for (const end = i + n; i < end; i++) out.push(data[i]);
                    upload -= n;
                    continue;
                }
                part.push(data[i++]);
                const n = lengthOf(part);
                if (n < 0) { out.push(...part.slice(sent), ...data.subarray(i)); part = []; sent = 0; break; }
                if (!n || part.length < n) continue;
                const req = Uint8Array.from(part), cmd = commandOf(req), from = sent;
                part = []; sent = 0;
                if (cmd === 0x85) upload = le32(req, 3);
                if (cmd === 0xe0) upload = le32(req, 1);
                seen.log.push(cmd);
                if (cmd === 0x30 && inject.stopSkip > 0) inject.stopSkip--;
                else if (cmd === 0x30 && inject.stopRefuse > 0) {
                    inject.stopRefuse--;
                    pending.push({ cmd: -1, made: Uint8Array.from([9, 1, 0x30, 114, 101, 102, 117, 115, 101, 100]) }); // "refused"
                    continue;
                }
                pending.push({ cmd, req });
                for (const b of req.subarray(from)) out.push(b);
            }
            if (!armed) { for (const b of part.slice(sent)) out.push(b); sent = part.length; }
            write(out);
            step(100);
            take();
        };
        /** True when every request has its reply and the two clocks agree. */
        ctl.idle = () => !pending.length && !part.length && !upload && !raw && !rx.length && now() - start >= (m._sim_us() - from) / 1000;

        // ---- the older simulator's view of the controller ----
        const world = () => JSON.parse(m.UTF8ToString(m._sim_state()));
        const view = {
            inject: () => inject,
            log: () => seen.log,
            unknown: () => seen.unknown,
            streamed: () => seen.streamed,
            lastStream: () => seen.lastStream,
            pattern: () => seen.pattern,
            selected: () => ask(1, 0x1e)[2],
            panelDisplay: () => ask(1, 0x1e)[3],
            refreshHz: () => le16(ask(1, 0x1e), 4),
            displayActive: () => !!(ask(1, 0x1e)[7] & 1),
            allOnRange: () => ask(1, 0x1e)[13],
            range: () => (world().panels.find((p) => p.present) || {}).range,
            frameIndex: () => le16(ask(1, 0x72), 0),
            rowsSkipped: () => { const p = ask(3, 0x88, ...bytes16(seen.pattern)); return p.length ? p[3] - (o.rows || 2) : 0; },
            aoMv: () => le16(ask(1, 0xa1), 0),
            dioRole: () => { const r = ask(1, 0xad); return [r[0], r[2]]; },
            dioLevel: () => { const r = ask(1, 0xad); return [r[1], r[3]]; },
            d34Mode: () => ask(1, 0xaf)[1],
            d34Level: () => { const r = ask(1, 0xaf); return [r[3], r[4]]; },
            pwmDuty: () => { const r = ask(1, 0x93); return [le16(r, 2), le16(r, 4)]; },
            pwmPeriodUs: () => le32(ask(1, 0x93), 6)
        };
        ctl.state = {};
        for (const k in view) Object.defineProperty(ctl.state, k, { get: view[k], enumerable: true });
        Object.defineProperty(ctl.state, 'modeVersion', { get: () => seen.modeVersion === null ? ask(1, 0x1e)[0] : seen.modeVersion, set: (v) => { seen.modeVersion = v; } });
        Object.defineProperty(ctl, 'panels', { get: () => world().panels });
        ctl.supplyLevelMa = () => world().supply_ma;
        ctl.handle = handle;
        ctl.run = run;
        ctl.setting = setting;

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
            buf = m._malloc(4096);
            for (const line of set.lines) setting(line);
            for (const p of ctl.patterns) {
                const at = put(p.bytes);
                const name = m.stringToNewUTF8(p.name);
                m._sim_card_file(name, at, p.bytes.length);
                m._free(name);
                m._free(at);
            }
            m._sim_begin();
            m._sim_step(HEAD_START_MS * 1000);
            start = now();
            from = m._sim_us();
            take();
            for (const c of set.commands) if (c === 'calibrate') calibrate(); else must(c);
            start = now();
            from = m._sim_us();
        });
        return ctl;
    }

    function installFakeSerial(ctl) {
        ctl.ready.then(() => setInterval(ctl.run, 2));
        const port = {
            readable: null,
            writable: null,
            getInfo: () => ({ usbVendorId: 0x16c0, usbProductId: 0x0483 }),
            async open() {
                await ctl.ready;
                port.readable = new ReadableStream({
                    start(c) { ctl.onData = (b) => c.enqueue(b); },
                    cancel() { ctl.onData = null; }
                });
                port.writable = new WritableStream({ write: (b) => ctl.write(new Uint8Array(b)) });
            },
            async close() { ctl.onData = null; port.readable = port.writable = null; }
        };
        const serial = { simulated: true, requestPort: async () => port, getPorts: async () => [port], addEventListener() {}, removeEventListener() {} };
        Object.defineProperty(navigator, 'serial', { value: serial, configurable: true });
        return serial;
    }
    if (typeof module !== 'undefined' && module.exports) module.exports = { createController, installFakeSerial };
    // The page's own test patterns come from its older simulator file.
    else root.G6StudioSim = Object.assign({}, root.G6StudioSim, { createController, installFakeSerial });
})(typeof window !== 'undefined' ? window : globalThis);
