// The command-line program of arena_sim.cpp, run on the WebAssembly build (Node).
// Same input, same output: node sim/run-web.js [--world FILE] [pattern files] < commands
const fs = require('fs');
const path = require('path');
require('./build/arena-sim-wasm.js')().then((m) => {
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
    const buf = m._malloc(4096);
    const hex = (v, w) => (v >>> 0).toString(16).padStart(w, '0');
    const out = [];
    for (const line of fs.readFileSync(0, 'utf8').split('\n')) {
        const w = line.split('#')[0].trim().split(/\s+/).filter(Boolean);
        if (!w.length) continue;
        if (w[0] === 'spi') {
            out.push(`spi ${m._sim_spi_kib()} KiB ${hex(m._sim_spi_hash(), 8)} at ${m._sim_millis()} ms`);
            continue;
        }
        if (w[0] === 'set') { out.push(setting(line.trim().slice(3)) || 'ok'); continue; }
        if (w[0] === 'state') { out.push(m.UTF8ToString(m._sim_state())); continue; }
        if (w[0] === 'step') m._sim_step(Number(w[1]) * 1000);
        else {
            const p = put(Uint8Array.from(w, (x) => parseInt(x, 16)));
            m._sim_write(p, w.length);
            m._free(p);
            for (let ms = 0; ms < 20 && !m._sim_pending(); ms++) m._sim_step(1000);
        }
        let s = '<';
        for (let n; (n = m._sim_read(buf, 4096)) > 0; )
            for (let i = 0; i < n; i++) s += ' ' + hex(m.HEAPU8[buf + i], 2);
        out.push(s);
    }
    console.log(out.join('\n'));
});
