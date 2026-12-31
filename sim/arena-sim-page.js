/**
 * The firmware simulator behind navigator.serial, for G6 Studio (?sim=1). TRIAL (LAB-399).
 * Load build/arena-sim-wasm.js first. It has the three names of js/g6-studio-sim.js that the
 * page calls, so the page needs no change; opts other than `patterns` are ignored.
 */
(function (root) {
    'use strict';
    function createController(opts) {
        const ctl = { patterns: (opts && opts.patterns) || [], m: null, onData: null };
        ctl.ready = root.createArenaSim().then((m) => {
            for (const p of ctl.patterns) {
                const at = m._malloc(p.bytes.length);
                m.HEAPU8.set(p.bytes, at);
                const name = m.stringToNewUTF8(p.name);
                m._sim_card_file(name, at, p.bytes.length);
                m._free(name);
                m._free(at);
            }
            m._sim_begin();
            const buf = m._malloc(4096);
            // Drive 2 of the 4 panel rows of this build (SET_ACTIVE_ROWS), as on the bench.
            const rows = m._malloc(3);
            m.HEAPU8.set([2, 0xd3, 2], rows);
            m._sim_write(rows, 3);
            m._sim_step(20000);
            m._sim_read(buf, 4096);
            let last = performance.now();
            // Virtual time follows real time; at most 200 ms at once after a pause.
            ctl.run = () => {
                const t = performance.now();
                m._sim_step(Math.max(100, Math.min(200, t - last) * 1000));
                last = t;
                for (let n; (n = m._sim_read(buf, 4096)) > 0; )
                    if (ctl.onData) ctl.onData(m.HEAPU8.slice(buf, buf + n));
            };
            ctl.write = (bytes) => {
                ctl.run(); // first the time that has passed: the command arrives now, not earlier
                const at = m._malloc(bytes.length);
                m.HEAPU8.set(bytes, at);
                m._sim_write(at, bytes.length);
                m._free(at);
                ctl.run();
            };
            setInterval(ctl.run, 2);
            ctl.m = m;
        });
        return ctl;
    }
    function installFakeSerial(ctl) {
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
    // The page's own test patterns come from its old simulator file.
    root.G6StudioSim = Object.assign({}, root.G6StudioSim, { createController, installFakeSerial });
})(window);
