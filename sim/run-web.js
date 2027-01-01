// The command-line program of arena_sim.cpp, run on the WebAssembly build (Node).
// Same input, same output: node sim/run-web.js [--world FILE] [pattern files] < commands
const fs = require('fs');
const path = require('path');
const { restarter } = require('./arena-sim-page.js');
require('./build/arena-sim-wasm.js')().then((m) => {
    const restart = restarter(m);
    const put = (bytes) => {
        const p = m._malloc(bytes.length || 1);
        m.HEAPU8.set(bytes, p);
        return p;
    };
    const setting = (line) => {
        const p = m.stringToNewUTF8(line);
        const err = m.UTF8ToString(m._sim_setting(p));
        m._free(p);
        return err;
    };
    const card = (f) => {
        const b = fs.readFileSync(f);
        const p = put(b);
        const n = m.stringToNewUTF8(path.basename(f));
        m._sim_card_file(n, p, b.length);
        m._free(p);
        m._free(n);
    };
    const args = process.argv.slice(2);
    while (args.length) {
        const f = args.shift();
        if (f !== '--world') { card(f); continue; }
        const world = args.shift();
        for (const line of fs.readFileSync(world, 'utf8').split('\n')) {
            const [word, file] = line.split('#')[0].trim().split(/\s+/);
            const err = word === 'card' && file && file !== 'none' ? (card(path.resolve(path.dirname(world), file)), '') : setting(line);
            if (err) { console.error(`${world}: ${err}`); process.exit(1); }
        }
    }
    m._sim_begin();
    const lines = fs.readFileSync(0, 'utf8').split('\n').reverse();
    while (lines.length) {
        const p = m.stringToNewUTF8(lines.pop());
        const out = m.UTF8ToString(m._sim_line(p));
        m._free(p);
        if (out.startsWith('error:')) { console.error(out); process.exitCode = 1; return; }
        if (out) console.log(out);
        if (m._sim_restart_due()) { restart(); lines.push('+'); } // goes on with a step that was interrupted
    }
});
