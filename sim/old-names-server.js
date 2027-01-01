#!/usr/bin/env node
/**
 * The firmware simulator in the place of rig/bringup/sim_server.js (webDisplayTools, LAB-391):
 * request frames on standard input, replies on standard output, the options as one JSON
 * object. TRIAL (LAB-399).
 *
 *   node sim/old-names-server.js WEB_DISPLAY_TOOLS '{"uniform":true,"absent":[7]}'
 *
 * WEB_DISPLAY_TOOLS is the folder with js/ and rig/bringup/: the test patterns come from it.
 * Options that this simulator cannot follow (another firmware or board) are named on
 * standard error.
 */
'use strict';
const fs = require('fs');
const path = require('path');
const { createController } = require('./arena-sim-page.js');
const web = path.resolve(process.argv[2]);
const o = JSON.parse(process.argv[3] || '{}');

const patterns = [];
if (o.patterns !== false) {
    const Old = require(path.join(web, 'js', 'g6-studio-sim.js'));
    patterns.push(...Old.defaultPatterns(require(path.join(web, 'js', 'pat-encoder.js')), o.rows || 2, o.cols || 10));
}
if (o.testPatterns !== false) {
    const dir = path.join(web, 'rig', 'bringup', 'patterns', typeof o.testPatterns === 'string' ? o.testPatterns : '10-10');
    if (!fs.existsSync(path.join(dir, 'set.json'))) {
        process.stderr.write('sim_server: no test pattern set ' + o.testPatterns + '\n');
        process.exit(2);
    }
    for (const f of JSON.parse(fs.readFileSync(path.join(dir, 'set.json'), 'utf8')).files)
        patterns.push({ name: f.name, bytes: Uint8Array.from(fs.readFileSync(path.join(dir, 'card', f.name))) });
}
const ctl = createController({ ...o, patterns, calibrated: !!o.cal }, require('./build/arena-sim-wasm.js'));
if (ctl.untranslated.length) process.stderr.write('not simulated: ' + ctl.untranslated.join(', ') + '\n');
const early = [];
process.stdin.on('data', (b) => (ctl.m && ctl.onData ? ctl.write(b) : early.push(b)));
let last = Date.now(), ending = false; // last: of the last bytes in or out
process.stdin.on('end', () => {
    const ended = Date.now(); // the replies under way come first
    setInterval(() => {
        const quiet = Date.now() - Math.max(last, ended);
        const idle = !!(ctl.m && ctl.onData && ctl.idle(true));
        if (ending || !(idle ? quiet > 50 : quiet > 15000)) return; // 15 s: a start-up after a reset, and its scan
        ending = true;
        process.stdout.end(() => process.exit(idle ? 0 : 1));
    }, 20);
});
ctl.ready.then(() => {
    ctl.onData = (b) => { last = Date.now(); process.stdout.write(Buffer.from(b)); };
    for (const b of early) ctl.write(b);
    setInterval(ctl.run, 1);
});
