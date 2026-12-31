// Tests of arena-sim-page.js on the web build: node sim/test-page.js
'use strict';
const assert = require('assert');
const fs = require('fs');
const path = require('path');
const { spawnSync } = require('child_process');
const { createController } = require('./arena-sim-page.js');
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
    c.say = (...b) => { c.got = Buffer.alloc(0); c.write(b); c.wait(20); return c.got; };
    return c;
}
const tests = {
    async 'a pattern file comes through byte for byte, and the next reply too'() {
        const c = await start();
        const r = c.say(3, 0x84, 1, 0);
        c.wait(500);
        assert.strictEqual(r.length > 0, true);
        assert.strictEqual(c.got.length, 11 + file.length);
        assert(c.got.subarray(11).equals(file));
        assert.strictEqual(c.say(1, 0xd2)[2], 0xd2);
    },
    async 'an upload in pieces is answered, and the next command too'() {
        const c = await start();
        c.write([0x85, 0, 0, ...le(file.length, 8), 1, 2].slice(0, 11));
        for (let i = 0; i < file.length; i += 1000) { c.write(file.subarray(i, i + 1000)); c.wait(5); }
        c.wait(200);
        assert.deepStrictEqual([...c.got.subarray(1, 3)], [0, 0x85], text(c.got.subarray(0, 60)));
        assert.strictEqual(c.say(1, 0xd2)[2], 0xd2);
    },
    async 'the bytes of a file are never taken for a command, however they are cut'() {
        const c = await start(), bytes = Uint8Array.from({ length: 64 }, (_, i) => [1, 0x30][i % 2]);
        c.state.inject.stopRefuse = 1;
        c.write([0x85, 0, 0, 64]); c.write([0, 0, 0, 0, 0, 0, 0]);
        for (let i = 0; i < 64; i += 2) c.write(bytes.subarray(i, i + 2));
        c.wait(100);
        assert.strictEqual(c.got[2], 0x85);
        assert.strictEqual(c.state.inject.stopRefuse, 1);
        assert.strictEqual(c.say(1, 0xd2)[2], 0xd2);
        assert.strictEqual(c.say(1, 0x30)[1], 1); // now it is Stop
    },
    async 'a refused Stop waits for its turn'() {
        const c = await start();
        c.state.inject.stopRefuse = 2;
        assert.deepStrictEqual([...c.say(1, 0xd2, 1, 0x30)].filter((_, i, a) => i === 2 || i === a[0] + 3), [0xd2, 0x30]);
        c.got = Buffer.alloc(0);
        c.write([3, 0x84, 1, 0]); c.write([1, 0x30]); // during a download
        c.wait(500);
        assert(c.got.subarray(11, 11 + file.length).equals(file));
        assert.deepStrictEqual([...c.got.subarray(11 + file.length)].slice(0, 3), [9, 1, 0x30]);
    },
    async 'a command in two writes meets its fault'() {
        const c = await start();
        c.state.inject.windowSilent = [2];
        c.write([2, 0xdc]);
        assert.strictEqual(c.say(2).length, 0);
        c.state.inject.stopRefuse = 1;
        c.write([1]);
        assert.strictEqual(c.say(0x30)[1], 1);
        assert.strictEqual(c.say(1, 0x30)[1], 0);
    },
    async 'the state is not made up while a file is under way'() {
        const c = await start();
        c.write([0x85, 0, 0, ...le(100, 8), 1]);
        assert.throws(() => c.state.aoMv);
    },
    async 'half a command is dropped by the firmware, and the next one is answered'() {
        const c = await start();
        c.say(3, 0xa0);
        c.wait(500);
        assert.strictEqual(c.say(1, 0xd2)[2], 0xd2);
    },
    async 'a fault meets the request it is for'() {
        const c = await start();
        c.state.inject.windowSilent = [2];
        const r = c.say(2, 0xdc, 1, 2, 0xdc, 2);
        assert.strictEqual(r.length, r[0] + 1);
        c.state.inject.windowSilent = [1];
        c.wait(500);
        assert(c.say(2, 0xdc, 2).length > 3 && c.say(2, 0xdc, 1).length === 0);
    },
    async 'reading the state leaves no trace'() {
        const [a, b] = [await start(), await start()];
        for (const c of [a, b]) {
            const from = clock;
            c.say(3, 0xae, 1, 0);
            c.say(8, 0x92, 3, 0xf4, 1, ...le(1000, 4)); // PWM; it stops when the host is silent
            for (let i = 0; i < 100; i++) { if (c === b) { b.state.displayActive; b.state.aoMv; b.state.pwmDuty; } c.wait(100); }
            c.left = c.say(1, 0x93);
            clock = from;
        }
        assert.strictEqual(text(a.left), text(b.left));
        assert(a.left[4] & 8, 'the PWM has timed out: ' + text(a.left));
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
        const r = spawnSync('node', [path.join(__dirname, 'old-names-server.js'), web, '{}'], { input: Buffer.from([13, 0xdd, 1, 2, 1, 1, 0xe8, 3, 0xd0, 7, 0xb8, 0xb, 0xa0, 0xf, 1, 0xd2]), timeout: 30000 });
        assert.deepStrictEqual([r.status, r.stdout[2], r.stdout[r.stdout[0] + 3]], [0, 0xdd, 0xd2]); // a stored table takes 0.4 s
    }
};
(async () => {
    let failed = 0;
    for (const name in tests) {
        try { console.log(`${(await tests[name]()) || 'ok'}  ${name}`); } catch (e) { failed++; console.log(`FAILED  ${name}\n${e.stack}`); }
    }
    process.exit(failed ? 1 : 0);
})();
