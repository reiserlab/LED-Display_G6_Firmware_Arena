// Tests of arena-sim-page.js on the web build: node sim/test-page.js
'use strict';
const assert = require('assert');
const crypto = require('crypto');
const fs = require('fs');
const path = require('path');
const zlib = require('zlib');
const { spawnSync } = require('child_process');
const { createController, installFakeSerial, encodeFrame, frameAt } = require('./arena-sim-page.js');
const createSim = require('./build/arena-sim-wasm.js');
const PATTERN = path.join(__dirname, '../tests/data/G6_2x10_grating_rotation_20px_range6.pat');
const file = fs.readFileSync(PATTERN);
const le = (v, n) => Array.from({ length: n }, (_, i) => Math.floor(v / 256 ** i) % 256);
const text = (b) => Buffer.from(b).toString('hex');

let clock = 0; // the test's own time in ms
async function start(options) {
    const c = createController({ patterns: [{ name: 'a.pat', bytes: file }], uniform: true, cal: 'none', now: () => clock, ...options }, createSim);
    await c.ready;
    c.got = Buffer.alloc(0);
    c.onData = (b) => { c.got = Buffer.concat([c.got, b]); };
    c.wait = (ms) => { for (const end = clock + ms; clock < end; ) { clock += 5; c.run(); } };
    c.frames = () => { const all = []; for (let at = 0, f; (f = frameAt(c.got, at)); at = f.end) all.push(f); return all; };
    let number = 0;
    // One command: its reply's body (status, payload), or null.
    c.say = (cmd, ...args) => {
        c.got = Buffer.alloc(0);
        c.write(encodeFrame((number = (number % 200) + 1), cmd, args));
        c.wait(20);
        const f = c.frames();
        assert(f.length < 2 && (f.length || !c.got.length), text(c.got));
        assert((!f.length || (f[0].number === number && f[0].cmd === cmd && f[0].end === c.got.length)), text(c.got));
        return f.length ? f[0].body : null;
    };
    return c;
}
const tests = {
    async 'a pattern file is read in blocks of 4096 bytes, byte for byte'() {
        const c = await start(), bytes = [];
        while (bytes.length < file.length) {
            const r = c.say(0x8c, 1, 0, ...le(bytes.length, 4), ...le(4096, 2));
            assert(r[0] === 0 && r.length > 13);
            bytes.push(...r.subarray(13));
        }
        assert(Buffer.from(bytes).equals(file));
    },
    async 'an upload in chunks, with other commands in between'() {
        const c = await start(), crc = zlib.crc32(file);
        assert.strictEqual(c.say(0x87, 0, 0, ...le(file.length, 4), ...le(crc, 4))[0], 0);
        for (let i = 0; i < file.length; i += 4096) {
            assert.strictEqual(c.say(0x89, ...le(i, 4), ...file.subarray(i, i + 4096))[0], 0);
            assert.strictEqual(c.say(0xd2)[0], 0);
        }
        assert.deepStrictEqual([...c.say(0x8b)], [0, ...le(crc, 4)]);
    },
    async 'a refused Stop'() {
        const c = await start();
        c.state.inject.stopRefuse = 1;
        c.write([...encodeFrame(1, 0xd2, []), ...encodeFrame(2, 0x30, [])]);
        c.wait(20);
        assert.deepStrictEqual(c.frames().map((f) => [f.number, f.cmd, f.body[0]]), [[1, 0xd2, 0], [2, 0x30, 1]]);
        c.state.inject.stopSkip = 1; // one Stop passes before the refusal
        c.state.inject.stopRefuse = 1;
        assert.deepStrictEqual([0, 0, 0].map(() => c.say(0x30)[0]), [0, 1, 0]);
        assert.deepStrictEqual(c.state.log, [0xd2, 0x30, 0x30, 0x30, 0x30]);
    },
    async 'bytes that are no whole frame reach the firmware as they are'() {
        const c = await start(), stop = encodeFrame(7, 0x30, []), bad = encodeFrame(8, 0xff, [3]);
        bad[5] ^= 1;
        c.write(stop.subarray(0, 3)); c.wait(20);
        assert.strictEqual(c.got.length, 0);
        c.write(stop.subarray(3)); c.wait(20);
        assert.deepStrictEqual(c.frames().map((f) => f.number), [7]);
        c.got = Buffer.alloc(0);
        c.write([...bad, 1, 2, 3, ...stop]); c.wait(20);
        assert.deepStrictEqual(c.frames().map((f) => f.number), [7]);
        assert.strictEqual(c.state.displayActive, false);
    },
    async 'the inside of an upload is never taken for a Stop, however it is cut'() {
        const c = await start(), stop = encodeFrame(9, 0x30, []), data = [1, 2, ...stop, 3];
        const f = encodeFrame(5, 0x89, [0, 0, 0, 0, ...data]); // the Stop is bytes 11 to 18, its marker escaped
        const cuts = [[], [19]];
        for (let i = 1; i < 11; i++) cuts.push([i], [i, 19], ...Array.from({ length: 10 - i }, (_, k) => [i, i + k + 1, 19]));
        for (const cut of cuts) {
            assert.strictEqual(c.say(0x87, 0, 0, ...le(data.length, 4), ...le(zlib.crc32(Buffer.from(data)), 4))[0], 0);
            c.state.inject.stopRefuse = 1;
            c.got = Buffer.alloc(0);
            const at = [0, ...cut, ...(cut.length ? [11] : []), f.length].sort((a, b) => a - b);
            for (let i = 1; i < at.length; i++) { c.write(f.subarray(at[i - 1], at[i])); c.wait(5); }
            assert.deepStrictEqual(c.frames().map((x) => [x.number, x.cmd, x.body[0]]), [[5, 0x89, 0]], 'cut at ' + at);
            assert.strictEqual(c.say(0x8b)[0], 0, 'cut at ' + at);
            assert.strictEqual(c.say(0x30)[0], 1); // now it is Stop
        }
    },
    async 'signed bytes are escaped as well'() {
        const data = [1, 2, ...encodeFrame(9, 0x30, []), 0xf6, 3], c = await start();
        assert.deepStrictEqual(encodeFrame(5, 0x89, Int8Array.from(data)), encodeFrame(5, 0x89, data));
        assert.strictEqual(c.say(0x87, 0, 0, ...le(data.length, 4), ...le(zlib.crc32(Buffer.from(data)), 4))[0], 0);
        assert.strictEqual(c.say(0x89, 0, 0, 0, 0, ...Int8Array.from(data))[0], 0);
        assert.strictEqual(c.say(0x8b)[0], 0);
        assert(!c.state.log.includes(0x30));
    },
    async 'nor behind noise or the rest of another frame'() {
        for (const before of [[[1, 2, 0xf5, 0, 0]], [encodeFrame(4, 0x17, []).subarray(0, 4), encodeFrame(4, 0x17, []).subarray(4)]]) {
            const c = await start(), data = [1, 2, ...encodeFrame(9, 0x30, []), 3], f = encodeFrame(5, 0x89, [0, 0, 0, 0, ...data]);
            assert.strictEqual(c.say(0x87, 0, 0, ...le(data.length, 4), ...le(zlib.crc32(Buffer.from(data)), 4))[0], 0);
            c.state.inject.stopRefuse = 1;
            c.got = Buffer.alloc(0);
            if (before.length > 1) c.write(before[0]);
            c.write([...before[before.length - 1], ...f.subarray(0, 11)]);
            c.write(f.subarray(11, 19));
            c.write(f.subarray(19));
            c.wait(20);
            assert.deepStrictEqual(c.frames().map((x) => [x.cmd, x.body[0]]).pop(), [0x89, 0]);
            assert.deepStrictEqual([c.say(0x8b)[0], c.state.inject.stopRefuse, c.say(0x30)[0]], [0, 1, 1]);
        }
    },
    async 'the state and handle() stay out of the way of the line'() {
        const c = await start();
        c.write([253, 254, 255].flatMap((n) => [...encodeFrame(n, 0x17, [])]).concat(...encodeFrame(1, 0x16, [100, 0])));
        assert.deepStrictEqual([...c.handle([1, 0x17])], [4, 0, 0x17, 100, 0]); // behind what was written
        c.wait(20);
        assert.deepStrictEqual(c.frames().map((f) => [f.number, f.body[1] | f.body[2] << 8]).slice(0, 3), [[253, 400], [254, 400], [255, 400]]);
        // In the middle of an upload chunk whose data holds a whole All On.
        const data = [...encodeFrame(9, 0xff, [3]), 1, 2], f = encodeFrame(5, 0x89, [0, 0, 0, 0, ...data]);
        assert.strictEqual(c.say(0x87, 0, 0, ...le(data.length, 4), ...le(zlib.crc32(Buffer.from(data)), 4))[0], 0);
        c.write(f.subarray(0, 17));
        assert.strictEqual(c.state.displayActive, false);
        assert.strictEqual(c.handle([1, 0x17])[1], 0);
        c.write(f.subarray(17));
        c.wait(20);
        assert.strictEqual(c.say(0x8b)[0], 0);
    },
    async 'handle() meets the faults too'() {
        const c = await start();
        Object.assign(c.state.inject, { stopSkip: 1, stopRefuse: 1, windowSilent: [3] });
        assert.strictEqual(c.say(0x30, ...new Array(255).fill(0))[0], 1); // too long, no Stop: the faults wait
        assert.deepStrictEqual([c.state.inject.stopSkip, c.state.inject.stopRefuse], [1, 1]);
        assert.deepStrictEqual([0, 0, 0].map(() => c.handle([1, 0x30])[1]), [0, 1, 0]);
        assert.deepStrictEqual([c.state.inject.stopSkip, c.state.inject.stopRefuse, c.handle([2, 0xdc, 3]).length], [0, 0, 0]);
    },
    async 'commands of up to 255 bytes, by the line and by handle()'() {
        const c = await start();
        for (const points of [31, 124]) {
            const lut = [0, 100, 0, points, 0, ...new Array(points).fill([232, 3]).flat()], reply = [0, points, 0];
            assert.deepStrictEqual([...c.say(0xa2, ...lut)], reply);
            const f = c.handle([lut.length + 1, 0xa2, ...lut]);
            assert.deepStrictEqual([f[1], f[3], f[4]], reply);
        }
        assert.throws(() => c.handle([50, 0xa2, 0, 100, 0, 22, 0, ...new Array(44).fill(0)]), /short layout/);
    },
    async 'a late reply does not reach the next connection'() {
        const c = await start(), first = c.onData;
        c.state.inject.windowLate = { panel: 1, ms: 30 };
        c.write(encodeFrame(1, 0xdc, [1])); c.wait(20);
        assert.strictEqual(c.idle(), false);
        c.onData = (b) => first(b);
        await new Promise((done) => setTimeout(done, 60));
        assert.strictEqual(c.got.length, 0);
    },
    async 'after a reset the controller is silent, and idle'() {
        const c = await start();
        assert.strictEqual(c.say(0x01)[0], 0);
        clock += 1;
        assert.strictEqual(c.idle(), true);
        assert.strictEqual(c.say(0x30), null);
    },
    async 'also behind replies that were still to come'() {
        const c = await start();
        c.write([...encodeFrame(1, 0x17, []), ...encodeFrame(2, 0x17, []), ...encodeFrame(3, 0x8c, [1, 0, 0, 0, 0, 0, 0, 16]), ...encodeFrame(4, 0x01, [])]);
        c.wait(3000);
        clock += 1;
        assert.strictEqual(c.idle(), true);
    },
    async 'a frame that was cut hides no later command'() {
        const c = await start();
        c.state.inject.stopRefuse = 1;
        c.write(encodeFrame(3, 0x32, new Array(1064).fill(0)).subarray(0, 500));
        c.wait(400);
        assert.strictEqual(c.say(0x30)[0], 1);
        assert.deepStrictEqual(c.state.log, [0x30]);
    },
    async 'a request in the layout of a retired command does nothing'() {
        const c = await start();
        for (const old of [[0x85, 1, 0, 5, 0, 0, 0, 0, 0, 0, 0], [0xe0, 0x8f, 1, 0, 0, 0, 0, 0, 0], [1], [], [0x32], [0x32, 0, 0, ...new Array(1064).fill(0)], [0x32, 0x8f, 0, ...new Array(48).fill(0)], [0x85, 1, ...new Array(132).fill(0)], [0xe0, 1, ...new Array(223).fill(0)]]) assert.throws(() => c.handle(old), /short layout/);
        assert.deepStrictEqual([...c.say(0x80)], [0, 1, 0]); // the pattern is still there
    },
    async 'a Stop behind a stray marker runs at once'() {
        const c = await start();
        c.write([0xf5, ...encodeFrame(7, 0x30, [])]);
        c.wait(5);
        assert.deepStrictEqual(c.frames().map((f) => f.number), [7]);
        c.wait(20);
        clock += 1; // the controller's clock ends each run a little ahead
        assert.strictEqual(c.idle(), true);
    },
    async 'idle waits for the rest of a frame'() {
        const c = await start(), stop = encodeFrame(7, 0x30, []);
        c.write(stop.subarray(0, 4)); c.wait(2000);
        clock += 1;
        assert.deepStrictEqual([c.idle(), c.idle(true)], [false, true]);
        c.write(stop.subarray(4)); c.wait(20);
        clock += 1;
        assert.deepStrictEqual([c.frames().map((f) => f.number), c.idle()], [[7], true]);
    },
    async 'the largest reply, every byte escaped, comes in pieces and whole'() {
        const c = await start(), data = Buffer.alloc(4096, 0xf5);
        assert.strictEqual(c.say(0x87, 0, 0, ...le(4096, 4), ...le(zlib.crc32(data), 4))[0], 0);
        assert.strictEqual(c.say(0x89, 0, 0, 0, 0, ...data)[0], 0);
        assert.strictEqual(c.say(0x8b)[0], 0);
        const [, index] = c.say(0x83, 0, 0, 7, ...Buffer.from('new.pat'));
        assert(Buffer.from(c.say(0x8c, index, 0, 0, 0, 0, 0, 0, 16).slice(13)).equals(data));
        assert(c.got.length > 6144); // more than the USB buffers take at once
    },
    async 'a page that is held up for more than 1 s meets a cut reply and lost ones'() {
        for (const [ms, whole] of [[900, [1, 2, 3, 4, 5, 6, 7]], [1500, [1, 2]]]) {
            const c = await start();
            c.setting(`host-pause ${ms}`);
            c.write([...[1, 2, 3, 4, 5, 6].flatMap((n) => [...encodeFrame(n, 0x8c, [1, 0, 0, 0, 0, 0, ...le(2000, 2)])]), ...encodeFrame(7, 0x30, [])]);
            c.wait(ms - 50);
            assert.deepStrictEqual([c.got.length, c.idle()], [0, false]);
            c.wait(200);
            clock += 1;
            assert(c.idle());
            assert.deepStrictEqual(c.frames().map((f) => f.number), whole);
            const end = c.frames().at(-1).end, cut = c.got.length - end; // the start of reply 3
            assert.strictEqual(cut > 0, ms > 1000);
            c.write(encodeFrame(8, 0x17, [])); c.wait(20);
            assert.strictEqual(frameAt(c.got, end + cut).number, 8);
        }
    },
    async 'after dropped replies a fault still meets the request it is for'() {
        const c = await start();
        c.state.inject.windowSilent = [1];
        c.setting('host-pause 1010');
        for (let n = 1; n <= 6; n++) c.write(encodeFrame(n, 0x8c, [1, 0, 0, 0, 0, 0, ...le(2000, 2)]));
        // Still at work when the pause ends; the same number and opcode throughout, the last one for another panel.
        c.write([...new Array(100).fill([...encodeFrame(9, 0xdc, [1])]).flat(), ...encodeFrame(9, 0xdc, [2])]);
        c.wait(1020);
        assert(!c.idle());
        c.wait(3000);
        clock += 1;
        const at = c.got.lastIndexOf(0xf5), last = frameAt(c.got, at);
        assert.deepStrictEqual([c.idle(), !!last && last.end === c.got.length], [true, true]);
        assert.deepStrictEqual([last.number, last.cmd], [9, 0xdc]);
    },
    async 'a setting comes before what the page writes when it gets a reply'() {
        const c = await start();
        c.setting('host-pause 1');
        c.write(encodeFrame(1, 0x17, []));
        clock += 5; // the reply is ready
        const got = [];
        c.onData = (b) => { const f = frameAt(b, 0); got.push([f.number, f.body[0]]); if (f.number === 1) c.write(encodeFrame(2, 0x30, [])); };
        c.setting('stop-fault 0 1');
        c.wait(20);
        assert.deepStrictEqual(got, [[1, 0], [2, 1]]);
    },
    async 'a pause counts from now, also when the page did nothing for a while'() {
        const c = await start();
        clock += 150;
        c.setting('host-pause 100');
        c.write(encodeFrame(1, 0x17, [])); c.wait(80);
        assert.strictEqual(c.got.length, 0);
        c.wait(40);
        assert.strictEqual(c.frames().length, 1);
    },
    async 'a busy controller takes no command; handle() waits for it'() {
        const c = await start();
        c.setting('busy 300');
        c.write(encodeFrame(1, 0xd2, [])); c.wait(290);
        assert.deepStrictEqual([c.got.length, c.idle()], [0, false]);
        c.wait(20);
        assert.deepStrictEqual(c.frames().map((f) => f.number), [1]);
        c.setting('busy 300');
        c.write(encodeFrame(2, 0x30, []));
        assert.strictEqual(c.handle([1, 0x17])[1], 0);
        assert.deepStrictEqual(c.frames().map((f) => f.number), [1, 2]);
        const before = c.m._sim_us();
        c.setting('busy 3000'); c.handle([1, 0x17]);
        assert(c.m._sim_us() - before >= 3000000);
        const after = c.m._sim_us();
        c.wait(50); // and the page does not wait for those 3 s again
        assert(c.m._sim_us() - after >= 40000); // less what the two commands took
        c.setting('busy 50');
        for (let n = 1; n <= 1000; n++) c.write([0]); // 1000 writes at the same time of the page's clock
        assert.strictEqual(c.m._sim_busy(), 1);
    },
    async 'the power state and the load of a page'() {
        const c = await start();
        assert.deepStrictEqual([c.say(0x9b)[3], c.say(0xca).at(-4)], [4, 0]);
        c.setting('power off'); c.setting('load 30');
        c.wait(1100);
        const health = c.say(0xca);
        assert.deepStrictEqual([c.say(0x9b)[3], health.at(-26) | health.at(-25) << 8], [0, 300]);
    },
    async 'the settings file in the place of the options'() {
        const c = await start({ world: fs.readFileSync(path.join(__dirname, 'world.txt'), 'utf8').replace('panel 1-20 present', 'panel 1-9 present') });
        assert.deepStrictEqual([c.panels.filter((p) => p.present).length, c.say(0xd2)[1]], [9, 2]);
        await assert.rejects(start({ world: 'rows 2\npower on\n' }), /power/);
        // Nothing of the page's own defaults: no calibration with its cables and noise, and the file's own faults.
        const d = createController({ world: 'rows 2\nnoise 0\ncard x/a.pat # the option has it\nstop-fault 0 1\n', patterns: [{ name: 'a.pat', bytes: file }], now: () => clock }, createSim);
        await d.ready;
        const mv = async () => { for (const end = clock + 100; clock < end; clock += 5) d.run(); return d.handle([1, 0xa5]).slice(3).join(); };
        d.handle([3, 0xa0, ...le(0, 2)]); const low = await mv();
        d.handle([3, 0xa0, ...le(2500, 2)]);
        assert.strictEqual(await mv(), low);
        assert.deepStrictEqual([d.handle([1, 0x30])[1], d.handle([1, 0x30])[1], d.handle([3, 0x88, 1, 0])[1]], [1, 0, 0]);
        await assert.rejects(async () => start({ world: 'card b.pat' }), /b\.pat/);
    },
    async 'a port of a page: a write waits while the controller is busy, and can be aborted'() {
        const timers = [], every = global.setInterval;
        global.setInterval = (...a) => { const t = every(...a); timers.push(t); return t; };
        try {
            const c = createController({ patterns: [], uniform: true, cal: 'none' }, createSim); // the computer's clock
            const [port] = await installFakeSerial(c).getPorts();
            await port.open();
            const got = [], reader = port.readable.getReader();
            (async () => { for (let r; !(r = await reader.read()).done; ) got.push(...r.value); })();
            const until = async (what) => { for (const end = Date.now() + 5000; !what(); ) { assert(Date.now() < end, 'too late'); await new Promise((go) => setTimeout(go, 5)); } };
            const soon = (promise) => Promise.race([promise, new Promise((_, no) => setTimeout(no, 5000, new Error('too late')))]);
            const count = () => { let n = 0; for (let at = 0, f; (f = frameAt(got, at)); at = f.end) n++; return n; };
            const query = encodeFrame(7, 0xd2, []), many = (n) => Uint8Array.from(new Array(n).fill([...query]).flat());
            const timed = async (bytes, w) => { const began = Date.now(); await w.write(bytes); return Date.now() - began; };
            let w = port.writable.getWriter();
            c.setting('busy 400');
            const small = await timed(many(1), w); // USB takes it at once
            const bytes = many(1000), sent = timed(bytes, w);
            bytes.fill(0); // its turn came at once: the bytes are taken
            const large = await sent;
            assert(small < 200 && large > 200, `${small} ms, ${large} ms`);
            await until(() => count() === 1001);
            // Aborted: what USB had taken still arrives, the rest never does.
            c.setting('busy 400');
            const lost = w.write(many(1000)).then(() => 'written', (e) => e.message);
            await new Promise((go) => setTimeout(go, 50));
            await w.abort(new Error('given up'));
            assert.strictEqual(await lost, 'given up');
            await until(() => count() === 1001 + Math.floor(4096 / query.length));
            await new Promise((go) => setTimeout(go, 50));
            assert.strictEqual(count(), 1001 + Math.floor(4096 / query.length));
            // Replies that the page does not take hold up a write in the same way.
            await reader.cancel(); await port.close();
            await port.open();
            w = port.writable.getWriter();
            c.setting('host-pause 300');
            assert(await timed(many(3000), w) > 200);
            // A port that is closed ends a write that waits.
            c.setting('busy 400');
            const open = w.write(many(1000)).then(() => 'written', (e) => e.name);
            await new Promise((go) => setTimeout(go, 50));
            await port.close();
            assert.strictEqual(await open, 'NetworkError');
            // The streams of an earlier connection reach nothing in the next one.
            await new Promise((go) => setTimeout(go, 400));
            await port.open();
            const old = { w: port.writable.getWriter(), r: port.readable.getReader() };
            await assert.rejects(port.open(), { name: 'InvalidStateError' }); // it is open, and stays as it is
            await port.close(); await port.open();
            const next = port.readable.getReader();
            await assert.rejects(old.w.write(encodeFrame(1, 0x30, [])), { name: 'NetworkError' });
            assert.deepStrictEqual(await soon(old.r.read()), { value: undefined, done: true }); // and a read() ends with the port
            await old.r.cancel();
            await next.cancel(); await port.close();
            // Closed while it opens: it stays closed.
            const opening = port.open().then(() => 'open', (e) => e.name);
            await port.close();
            assert.deepStrictEqual([await opening, port.readable, port.writable], ['AbortError', null, null]);
            // A stream that still holds replies, and is given up after the next open().
            await port.open();
            const full = port.readable.getReader();
            await port.writable.getWriter().write(encodeFrame(3, 0xd2, []));
            await new Promise((go) => setTimeout(go, 50));
            await port.close(); await port.open();
            const last = port.readable.getReader();
            await full.cancel();
            await port.writable.getWriter().write(encodeFrame(2, 0xd2, []));
            assert.strictEqual(frameAt((await soon(last.read())).value, 0).number, 2);
        } finally {
            global.setInterval = every;
            timers.forEach(clearInterval);
        }
    },
    async 'the folder for web pages names its commit'() {
        const folder = path.join(__dirname, 'build/arena-sim-web'), from = JSON.parse(fs.readFileSync(path.join(folder, 'built-from.json')));
        assert.deepStrictEqual(Object.keys(from.files).concat('built-from.json').sort(), fs.readdirSync(folder).sort());
        for (const name in from.files) assert.strictEqual(crypto.createHash('sha256').update(fs.readFileSync(path.join(folder, name))).digest('hex'), from.files[name]);
        for (const [name, source] of [['arena-sim-wasm.js', 'build/arena-sim-wasm.js'], ['arena-sim-page.js', 'arena-sim-page.js'], ['world.txt', 'world.txt']])
            assert(fs.readFileSync(path.join(folder, name)).equals(fs.readFileSync(path.join(__dirname, source))), name + ': build it again');
        const version = String.fromCharCode(...(await start()).say(0xcb));
        if (process.env.GITHUB_SHA) assert.deepStrictEqual([from.commit, from.changed_since], [process.env.GITHUB_SHA, false]);
        if (from.commit !== 'unknown') assert(version.includes(from.commit.slice(0, 8)), version);
    },
    async 'handle() takes the two commands that can have 133 or 224 bytes'() {
        const c = await start();
        for (const n of [129, 220]) assert.strictEqual(c.handle([4 + n, 0xb1, 0x10, n, ...new Array(n + 1).fill(0)])[1], 2); // nobody at that address
        assert.strictEqual(c.handle([224, 0xa2, 0, 0, 0, 109, 0, ...new Array(218).fill(0)])[1], 0);
    },
    async 'a cut reply with the next ones right behind it'() {
        const c = await start();
        c.setting('host-pause 1050');
        for (let n = 1; n <= 6; n++) c.write(encodeFrame(n, 0x8c, [1, 0, 0, 0, 0, 0, ...le(2000, 2)]));
        c.write(new Array(3000).fill([...encodeFrame(9, 0x17, [])]).flat()); // still at work when the pause ends
        c.wait(1500);
        assert.deepStrictEqual(c.frames().map((f) => f.number), [1, 2]);
        const end = c.frames().at(-1).end, next = c.got.indexOf(0xf5, end + 1);
        assert.strictEqual(frameAt(c.got.subarray(end, next), 0), null); // the start of reply 3
        let n = 0;
        for (let at = next; at < c.got.length; n++) { const f = frameAt(c.got, at); assert.strictEqual(f.number, 9); at = f.end; }
        assert(n > 100 && n < 3000, String(n));
    },
    async 'handle() meets an open upload as the line does'() {
        const c = await start();
        assert.strictEqual(c.say(0x87, 0, 0, ...le(5, 4), ...le(1, 4))[0], 0);
        assert.deepStrictEqual([c.handle([2, 0xff, 3])[1], c.say(0xff, 3)[0], c.handle([1, 0x17])[1], c.handle([1, 0x8d])[1], c.handle([2, 0xff, 3])[1]], [15, 15, 0, 0, 0]);
    },
    'frames as the vectors of the spec have them (encodeFrame and frameAt alone)'() {
        const v = JSON.parse(fs.readFileSync(path.join(__dirname, '../tests/data/host_link_vectors.json'))), hex = (b) => Buffer.from(b).toString('hex');
        for (const f of v.frames) {
            assert.strictEqual(hex(encodeFrame(f.request, f.opcode, Buffer.from(f.body, 'hex'))), f.frame);
            const raw = Buffer.from(f.frame, 'hex');
            if (f.direction === 'controller to host') assert.deepStrictEqual([frameAt(raw, 0).end, hex(frameAt(raw, 0).body)], [raw.length, f.body]);
        }
        for (const s of v.replies) {
            const b = Buffer.from(s.bytes, 'hex'), got = [];
            for (let at = 0; at < b.length; ) { const f = frameAt(b, at); if (f) got.push([f.number, f.cmd, hex(f.body)]); at = f ? f.end : at + 1; }
            assert.deepStrictEqual(got, s.expect, s.name);
        }
    },
    async 'a page that writes from inside its callback loses no reply'() {
        const c = await start(), take = c.onData, data = Buffer.alloc(4096, 0xf5);
        c.say(0x87, 0, 0, ...le(4096, 4), ...le(zlib.crc32(data), 4)); c.say(0x89, 0, 0, 0, 0, ...data); c.say(0x8b);
        const [, index] = c.say(0x83, 0, 0, 7, ...Buffer.from('new.pat'));
        c.got = Buffer.alloc(0);
        let first = true;
        c.onData = (b) => { take(b); if (first) { first = false; c.write(encodeFrame(3, 0x30, [])); } };
        c.write([...encodeFrame(1, 0x17, []), ...encodeFrame(2, 0x8c, [index, 0, 0, 0, 0, 0, 0, 16])]);
        c.wait(50);
        assert.deepStrictEqual(c.frames().map((f) => f.number), [1, 2, 3]);
    },
    async 'a write from inside the callback does not overtake the one under way'() {
        const c = await start();
        c.wait(100);
        c.onData = () => { c.onData = null; c.write(encodeFrame(3, 0x30, [])); };
        c.setting('host-pause 1'); // the reply to 1 is ready when 2 is written
        c.write(encodeFrame(1, 0x17, []));
        clock += 5;
        c.write(encodeFrame(2, 0xff, [3]));
        assert.deepStrictEqual(c.state.log, [0x17, 0xff, 0x30]);
        assert.strictEqual(c.state.displayActive, false);
    },
    async 'a page that answers every reply with a command returns to its event loop'() {
        const c = await start();
        let n = 0;
        c.onData = () => { n++; c.write(encodeFrame(1, 0x17, [])); };
        c.write(encodeFrame(1, 0x17, []));
        c.wait(50);
        assert(n > 5 && n < 20, String(n));
    },
    async 'a late reply does not come in the middle of another'() {
        const c = await start(), seen = [];
        c.state.inject.windowLate = { panel: 1, ms: 5 };
        c.onData = (b) => { const { number } = frameAt(b, 0); seen.push('from ' + number); if (number === 1) c.write(encodeFrame(2, 0x17, [])); seen.push('to ' + number); };
        c.write(encodeFrame(1, 0xdc, [1]));
        c.wait(20);
        await new Promise((r) => setTimeout(r, 30));
        c.wait(5);
        assert.deepStrictEqual(seen, ['from 1', 'to 1', 'from 2', 'to 2']);
    },
    async 'a refused command is a sign of life too'() {
        for (const by of [(c) => c.handle([2, 0xff, 3])[1], (c) => c.say(0xff, 3)[0]]) {
            const c = await start();
            c.say(0xae, 1, 0);
            c.say(0x92, 1); // 1 s without a command ends the PWM
            c.say(0x92, 3, 0xf4, 1, ...le(1000, 4));
            c.say(0x87, 0, 0, ...le(5, 4), ...le(1, 4));
            c.wait(600);
            assert.strictEqual(by(c), 15);
            c.wait(600);
            assert.strictEqual(c.state.pwmDuty[0], 500);
            c.wait(600);
            assert.strictEqual(c.state.pwmDuty[0], 0);
        }
    },
    async 'number 0 meets no fault'() {
        const c = await start();
        c.state.inject.stopRefuse = 1;
        c.write(encodeFrame(0, 0x30, [])); c.wait(20);
        assert.deepStrictEqual([c.got.length, c.state.inject.stopRefuse], [0, 1]);
    },
    async 'a fault meets the request it is for'() {
        const c = await start();
        c.state.inject.windowSilent = [2];
        c.write([...encodeFrame(1, 0xdc, [1]), ...encodeFrame(2, 0xdc, [2])]);
        c.wait(20);
        assert.deepStrictEqual(c.frames().map((f) => f.number), [1]);
        c.state.inject.windowSilent = [1];
        assert(c.say(0xdc, 2) && c.say(0xdc, 1) === null);
    },
    async 'reading the state leaves no trace'() {
        const [a, b] = [await start(), await start()];
        for (const c of [a, b]) {
            const from = clock;
            c.say(0xae, 1, 0);
            c.say(0x92, 3, 0xf4, 1, ...le(1000, 4)); // PWM; it stops when the host is silent
            for (let i = 0; i < 100; i++) { if (c === b) { b.state.displayActive; b.state.aoMv; b.state.pwmDuty; } c.wait(100); }
            c.left = c.say(0x93);
            clock = from;
        }
        assert.strictEqual(text(a.left), text(b.left));
        assert(a.left[2] & 8, 'the PWM has timed out: ' + text(a.left));
    },
    async 'the state follows a request of handle() as well'() {
        const c = await start();
        c.handle([12, 0x08, 2, 1, 0, 20, 0, 0, 0, 0, 0, 0, 0]);
        assert.deepStrictEqual([c.state.pattern, c.state.rowsSkipped, c.state.displayActive], [1, 0, true]);
    },
    async 'the options are met, or the start fails'() {
        const c = await start({ pwmPeriodUs: 12345, aoStartMv: 3000 });
        assert.deepStrictEqual([c.state.pwmPeriodUs, c.state.d34Mode], [12345, 0]);
        assert(Math.abs(c.state.aoMv - 3000) <= 2);
        await assert.rejects(start({ pwmPeriodUs: 5 }));
    },
    async 'the server answers what was sent before its input ended'() {
        const web = process.env.WEB_DISPLAY_TOOLS;
        if (!web) return 'skipped: set WEB_DISPLAY_TOOLS';
        const r = spawnSync('node', [path.join(__dirname, 'old-names-server.js'), web, '{}'], { input: Buffer.from([...encodeFrame(1, 0xdd, [1, 2, 1, 1, 0xe8, 3, 0xd0, 7, 0xb8, 0xb, 0xa0, 0xf]), 0xf5, ...encodeFrame(2, 0xd2, []), 0xf5, 0xf6]), timeout: 30000 });
        assert.strictEqual(r.status, 0, String(r.stderr));
        const f = frameAt(r.stdout, 0); // a stored table takes 0.4 s
        assert.deepStrictEqual([r.status, f.cmd, frameAt(r.stdout, f.end).cmd], [0, 0xdd, 0xd2]);
    }
};
process.exitCode = 1; // also when a promise never settles and Node ends before the last test
(async () => {
    let failed = 0;
    for (const name in tests) {
        try { console.log(`${(await tests[name]()) || 'ok'}  ${name}`); } catch (e) { failed++; console.log(`FAILED  ${name}\n${e.stack}`); }
    }
    process.exit(failed ? 1 : 0);
})();
