#!/opt/homebrew/bin/python3.14
"""AD3 as trigger source (W1) and scope (channel 1 = trigger line, channel 2 = photodetector) in one program.

Started by pd_scan.py; reads one JSON command per line on stdin and answers one JSON line on stdout:

  {"cmd": "trig", "hz": 8000, "duty": 25}                 W1 square 0..5 V, duty = percent HIGH
  {"cmd": "level", "v": 0}                                W1 steady level (0 or 5)
  {"cmd": "off"}                                          W1 off
  {"cmd": "capture", "file": ..., "rate": 125e6, "n": 8192, "pre": 256, "records": 2000,
   "src": "line" | "pd", "edge": "fall" | "rise", "level": 2.5, "pd_range": 5.0, "pd_offset": 0.0, "timeout": 2.0,
   "edges": true, "meta": {...}}
        single acquisitions, the scope triggered on channel 1 (the trigger line) or on channel 2 (the detector);
        every record kept. With "edges": W1 is a steady level and this program makes ONE edge per record, only when
        the scope is armed, so edges sent = records taken and the panel's rows come in turn (20 rows, each
        records / 20 times). File keys: trig, det (int16 [records, samples]), trig_scale, trig_offset, det_scale,
        det_offset (volts = counts x scale + offset), fs_hz, pre_s, t_host, meta (JSON)
  {"cmd": "stream", "file": ..., "rate": 2e6, "seconds": 7, "pd_range": .., "pd_offset": ..,
   "schedule": [[1.5, "low"], [3.5, "high"], [5.5, 8000, 25]]}
        one continuous record while W1 is changed at the given times
  {"cmd": "quit"}

WaveForms must be closed. Needs the homebrew Python on macOS (the SDK does not load in others).
"""
import ctypes
import json
import os
import sys
import time

import numpy as np

dwf = ctypes.cdll.LoadLibrary("/Library/Frameworks/dwf.framework/dwf")
c_int, c_double, byref = ctypes.c_int, ctypes.c_double, ctypes.byref
hdwf = c_int()
W1, NODE = c_int(0), c_int(0)


def err():
    e = ctypes.create_string_buffer(512)
    dwf.FDwfGetLastErrorMsg(e)
    return e.value.decode().strip()


def must(ok, what):
    if not ok:
        raise RuntimeError(f"{what}: {err()}")


def w1(kind, a=0.0, duty=50.0):
    """kind: 'off', 'level' (a = volts), 'square' (a = Hz, duty = percent HIGH). Returns what was set."""
    if kind == "off":
        must(dwf.FDwfAnalogOutConfigure(hdwf, W1, c_int(0)), "AnalogOutConfigure")
        return {"w1": "off"}
    must(dwf.FDwfAnalogOutNodeEnableSet(hdwf, W1, NODE, c_int(1)), "NodeEnableSet")
    if kind == "level":
        must(dwf.FDwfAnalogOutNodeFunctionSet(hdwf, W1, NODE, ctypes.c_ubyte(0)), "FunctionSet")      # DC
        must(dwf.FDwfAnalogOutNodeOffsetSet(hdwf, W1, NODE, c_double(a)), "OffsetSet")
        must(dwf.FDwfAnalogOutConfigure(hdwf, W1, c_int(1)), "AnalogOutConfigure")
        return {"w1": f"DC {a:g} V"}
    must(dwf.FDwfAnalogOutNodeFunctionSet(hdwf, W1, NODE, ctypes.c_ubyte(2)), "FunctionSet")          # square
    must(dwf.FDwfAnalogOutNodeFrequencySet(hdwf, W1, NODE, c_double(a)), "FrequencySet")
    must(dwf.FDwfAnalogOutNodeAmplitudeSet(hdwf, W1, NODE, c_double(2.5)), "AmplitudeSet")
    must(dwf.FDwfAnalogOutNodeOffsetSet(hdwf, W1, NODE, c_double(2.5)), "OffsetSet")
    must(dwf.FDwfAnalogOutNodeSymmetrySet(hdwf, W1, NODE, c_double(duty)), "SymmetrySet")
    must(dwf.FDwfAnalogOutConfigure(hdwf, W1, c_int(1)), "AnalogOutConfigure")
    got = c_double()
    must(dwf.FDwfAnalogOutNodeFrequencyGet(hdwf, W1, NODE, byref(got)), "FrequencyGet")
    return {"w1": f"{got.value:.3f} Hz square, {duty:g} % HIGH, 0 to 5 V", "hz": got.value}


# Measured 2026-12-21 (dbg records): the scope's "W1" trigger instant is not the generator start but the middle
# of the custom wave's first period (2.0 ms into a 250 Hz wave, the same in every record to one sample).
# So the one-shot edge is placed 0.400 ms after the middle; TRIG_LAG_S trims what is left.
TRIG_LAG_S = 0.0


def w1_custom(points, hz, run_s, repeat):
    """W1 from a list of +1 / -1 points (5 V / 0 V), one period = 1 / hz; idle = the first point's level.
    Configured, not started: start with FDwfAnalogOutConfigure(hdwf, W1, 1)."""
    must(dwf.FDwfAnalogOutConfigure(hdwf, W1, c_int(0)), "AnalogOutConfigure")
    must(dwf.FDwfAnalogOutNodeEnableSet(hdwf, W1, NODE, c_int(1)), "NodeEnableSet")
    must(dwf.FDwfAnalogOutNodeFunctionSet(hdwf, W1, NODE, ctypes.c_ubyte(30)), "FunctionSet")         # custom
    buf = (c_double * len(points))(*points)
    must(dwf.FDwfAnalogOutNodeDataSet(hdwf, W1, NODE, buf, c_int(len(points))), "NodeDataSet")
    must(dwf.FDwfAnalogOutNodeFrequencySet(hdwf, W1, NODE, c_double(hz)), "FrequencySet")
    must(dwf.FDwfAnalogOutNodeAmplitudeSet(hdwf, W1, NODE, c_double(2.5)), "AmplitudeSet")
    must(dwf.FDwfAnalogOutNodeOffsetSet(hdwf, W1, NODE, c_double(2.5)), "OffsetSet")
    must(dwf.FDwfAnalogOutRunSet(hdwf, W1, c_double(run_s)), "RunSet")                               # 0 = until stopped
    must(dwf.FDwfAnalogOutWaitSet(hdwf, W1, c_double(0.0)), "WaitSet")
    must(dwf.FDwfAnalogOutRepeatSet(hdwf, W1, c_int(repeat)), "RepeatSet")
    must(dwf.FDwfAnalogOutIdleSet(hdwf, W1, c_int(2)), "IdleSet")                                    # idle = initial value
    got = c_double()
    must(dwf.FDwfAnalogOutNodeFrequencyGet(hdwf, W1, NODE, byref(got)), "FrequencyGet")
    return got.value


def save(path, **arrays):
    """Written under another name and renamed when complete."""
    tmp = path + ".part.npz"
    np.savez_compressed(tmp, **arrays)
    os.replace(tmp, path)


DET = 1          # scope channel index of the detector (0 = channel 1, 1 = channel 2); the trigger line is on the other


def scope_channels(pd_range, pd_offset):
    """Returns {0: (range, offset) of the trigger-line channel, 1: (range, offset) of the detector channel}."""
    out = {}
    for key, ch, rng, off in ((0, 1 - DET, 10.0, 2.5), (1, DET, pd_range, pd_offset)):     # the trigger line is 0..5 V
        must(dwf.FDwfAnalogInChannelEnableSet(hdwf, c_int(ch), c_int(1)), "ChannelEnableSet")
        must(dwf.FDwfAnalogInChannelRangeSet(hdwf, c_int(ch), c_double(rng)), "ChannelRangeSet")
        must(dwf.FDwfAnalogInChannelOffsetSet(hdwf, c_int(ch), c_double(off)), "ChannelOffsetSet")
        r, o = c_double(), c_double()
        must(dwf.FDwfAnalogInChannelRangeGet(hdwf, c_int(ch), byref(r)), "ChannelRangeGet")
        must(dwf.FDwfAnalogInChannelOffsetGet(hdwf, c_int(ch), byref(o)), "ChannelOffsetGet")
        out[key] = (r.value, o.value)
    return out


def capture(c):
    n, pre, records, rate = int(c["n"]), int(c.get("pre", 256)), int(c["records"]), float(c["rate"])
    sc = scope_channels(float(c.get("pd_range", 5.0)), float(c.get("pd_offset", 0.0)))
    must(dwf.FDwfAnalogInAcquisitionModeSet(hdwf, c_int(0)), "AcquisitionModeSet")                    # single
    must(dwf.FDwfAnalogInFrequencySet(hdwf, c_double(rate)), "FrequencySet")
    got_rate = c_double()
    must(dwf.FDwfAnalogInFrequencyGet(hdwf, byref(got_rate)), "FrequencyGet")
    must(dwf.FDwfAnalogInBufferSizeSet(hdwf, c_int(n)), "BufferSizeSet")
    got_n = c_int()
    must(dwf.FDwfAnalogInBufferSizeGet(hdwf, byref(got_n)), "BufferSizeGet")
    n = got_n.value
    src = c.get("src", "line")
    internal = src == "w1"          # no trigger line on the scope: the scope starts with the W1 generator (internal trigger)
    must(dwf.FDwfAnalogInTriggerSourceSet(hdwf, ctypes.c_ubyte(7 if internal else 2)), "TriggerSourceSet")   # 7 = W1 start, 2 = scope channel
    must(dwf.FDwfAnalogInTriggerTypeSet(hdwf, c_int(0)), "TriggerTypeSet")                            # edge
    must(dwf.FDwfAnalogInTriggerChannelSet(hdwf, c_int(1 - DET if src == "line" else DET)), "TriggerChannelSet")
    must(dwf.FDwfAnalogInTriggerLevelSet(hdwf, c_double(float(c.get("level", 2.5)))), "TriggerLevelSet")
    # with the W1 generator as the source the condition picks WHERE in the generator period the scope triggers:
    # fall = the middle of the period (what TRIG_LAG_S and the edge positions assume), rise = its start. The runs
    # of 2026-12-21 used rise for the rising-edge sets, which put their computed edges half a period off.
    must(dwf.FDwfAnalogInTriggerConditionSet(hdwf, c_int(1 if internal or c.get("edge", "fall") == "fall" else 0)), "TriggerConditionSet")
    must(dwf.FDwfAnalogInTriggerAutoTimeoutSet(hdwf, c_double(0.05 if c.get("auto") else 0.0)), "TriggerAutoTimeoutSet")  # "auto": free-run (alignment only)
    # position = time of the buffer's middle against the trigger: the trigger sits `pre` samples after the start
    lead_s, w1_hz, edge_info = 0.0, None, {}
    fall_cfg = c.get("edge", "fall") == "fall"
    if internal and c.get("edges"):               # one edge per record: W1 holds the idle level 10 % of 4 ms, then the edge
        pts = [1.0 if fall_cfg else -1.0] * (2048 + 410) + [-1.0 if fall_cfg else 1.0] * (2048 - 410)
        w1_hz = w1_custom(pts, 250.0, float(c.get("dbg_run", 1.0 / 250.0)), 1)
        lead_s = 410 / 4096 / w1_hz + float(c.get("trig_lag", TRIG_LAG_S))
        edge_info = dict(edge_sample=pre, edge_note="the configured edge is at sample `pre`, computed from the scope's W1 trigger "
                         "(middle of the 4 ms wave, edge 0.400 ms later); fixed generator-to-scope delay not measured")
    elif internal:                                # a train from a standstill: 25 % HIGH first, the line HIGH before the start
        hz = float(c["hz"])
        w1_hz = w1_custom([1.0] * 1024 + [-1.0] * 3072, hz, 0.0, 0)
        per = got_rate.value / w1_hz
        # the scope trigger is the middle of the first period: the start is half a period earlier. Keep the start
        # at sample `pre` when the buffer allows it, else as early as the buffer reaches (start_sample < 0: the
        # record begins inside the train).
        lead_s = -min(0.5 / w1_hz, (n - pre - 64) / got_rate.value)
        start = pre + (-lead_s - 0.5 / w1_hz) * got_rate.value
        edge_info = dict(start_sample=start, first_falling_sample=start + 0.25 * per, first_rising_sample=start + per,
                         period_samples=per, w1_hz=w1_hz,
                         edge_note="W1 starts at start_sample from a steady HIGH: falling edges at start_sample + (0.25 + k) x period, "
                                   "rising edges at start_sample + (1 + k) x period, k = 0, 1, ...; positions computed from the scope's "
                                   "W1 trigger (middle of the first period, measured 2026-12-21), a fixed delay of a few samples not "
                                   "measured; the generator is stopped (line HIGH) between records")
    pos = float(c["pos"]) if "pos" in c else (n / 2 - pre) / got_rate.value + lead_s
    must(dwf.FDwfAnalogInTriggerPositionSet(hdwf, c_double(pos)), "TriggerPositionSet")
    stepped = bool(c.get("edges"))
    fall = c.get("edge", "fall") == "fall"
    idle_v, active_v = (5.0, 0.0) if fall else (0.0, 5.0)
    edges_sent = 0

    def dc(v):                                    # W1 is already a steady level: change it only
        must(dwf.FDwfAnalogOutNodeOffsetSet(hdwf, W1, NODE, c_double(v)), "OffsetSet")
        must(dwf.FDwfAnalogOutConfigure(hdwf, W1, c_int(1)), "AnalogOutConfigure")

    if stepped and not internal:
        w1("level", idle_v)
        time.sleep(0.05)
    ch1 = np.zeros((records, n), dtype=np.int16)
    ch2 = np.zeros((records, n), dtype=np.int16)
    t_done = np.zeros(records)
    b1, b2 = (ctypes.c_short * n)(), (ctypes.c_short * n)()
    sts, timeout, got, timeouts = ctypes.c_ubyte(), float(c.get("timeout", 2.0)), 0, 0
    t_start = time.monotonic()
    for i in range(records):
        if internal and not stepped:
            # stop the train of the record before and let the line rest HIGH BEFORE the scope is armed: armed first
            # (as in the runs of 2026-12-21) the scope could start on the old train, and such a record goes dark
            # after its first part (found by the panel session in 1071 timing records)
            must(dwf.FDwfAnalogOutConfigure(hdwf, W1, c_int(0)), "AnalogOutConfigure")
            time.sleep(0.003)
        must(dwf.FDwfAnalogInConfigure(hdwf, c_int(0 if i else 1), c_int(1)), "AnalogInConfigure")
        t0 = time.monotonic()
        started = False
        edge_done = not stepped
        while True:
            must(dwf.FDwfAnalogInStatus(hdwf, c_int(1), byref(sts)), "AnalogInStatus")
            if sts.value == 2:
                break
            if internal and not started and sts.value == 1:      # armed: start W1 (the scope starts with it)
                must(dwf.FDwfAnalogOutConfigure(hdwf, W1, c_int(1)), "AnalogOutConfigure")
                started = True
                edges_sent += 1 if stepped else 0
            elif not internal and not edge_done and sts.value == 1:  # armed: now the one edge of this record
                dc(active_v)
                edges_sent, edge_done = edges_sent + 1, True
            if time.monotonic() - t0 > timeout:
                break
        if stepped and not internal:
            dc(idle_v)                            # the other edge: the panel does not act on it
            time.sleep(0.002)
        elif stepped:
            time.sleep(0.005)                     # the 4 ms one-shot ends, the line is back at idle
        if sts.value != 2:
            timeouts += 1
            if timeouts >= 3:                     # no trigger: stop, keep what there is
                break
            continue
        must(dwf.FDwfAnalogInStatusData16(hdwf, c_int(1 - DET), b1, c_int(0), c_int(n)), "StatusData16")
        must(dwf.FDwfAnalogInStatusData16(hdwf, c_int(DET), b2, c_int(0), c_int(n)), "StatusData16")
        ch1[got], ch2[got], t_done[got] = np.frombuffer(b1, dtype=np.int16), np.frombuffer(b2, dtype=np.int16), time.time()
        got += 1
    el = time.monotonic() - t_start
    # one record also as volts from the SDK, to check the int16 scale
    fb = (c_double * n)()
    must(dwf.FDwfAnalogInStatusData(hdwf, c_int(DET), fb, c_int(n)), "StatusData")
    check = np.frombuffer(fb, dtype=np.float64).astype(np.float32)
    meta = dict(rate=got_rate.value, n=n, pre=pre, records_asked=records, records=got, timeouts=timeouts, seconds=el, src=src,
                edge=c.get("edge", "fall"), trig_level_v=float(c.get("level", 2.5)), ch1_range=sc[0][0], ch1_offset=sc[0][1],
                ch2_range=sc[1][0], ch2_offset=sc[1][1], edges_sent=edges_sent if stepped else None,
                trigger=("one edge per record" if stepped else "W1 train restarted for every record" if internal else "free-running W1")
                + ("; scope started by the W1 generator, `trig` is an open input" if internal else ""),
                note="volts = counts x scale + offset; trig = trigger line, det = detector")
    if internal and not stepped:
        dwf.FDwfAnalogOutConfigure(hdwf, W1, c_int(0))
    # trigger_convention 2 (from 2026-12-21 13:10): with the internal trigger the scope triggers at the MIDDLE of the generator
    # period for both edge settings. Files without the key: rising-edge sets triggered at the period START (edges half a period early).
    full = {**c.get("meta", {}), **meta, "records_got": got, "det_range_v": sc[1][0], "trigger_line_recorded": not internal, **edge_info,
            **({"trigger_convention": 2} if internal else {})}
    if stepped:
        full["edges_sent"] = edges_sent
    save(c["file"], trig=ch1[:got], det=ch2[:got], trig_scale=sc[0][0] / 65536, trig_offset=sc[0][1],
         det_scale=sc[1][0] / 65536, det_offset=sc[1][1], fs_hz=got_rate.value, pre_s=pre / got_rate.value,
         t_host=t_done[:got], det_last_volts=check, meta=json.dumps(full))
    if got:
        v2 = ch2[:got].astype(np.float64) * sc[1][0] / 65536 + sc[1][1]
        meta.update(ch2_min=float(v2.min()), ch2_max=float(v2.max()), ch2_mean=float(v2.mean()),
                    ch2_clip=bool(ch2[:got].max() >= 32760 or ch2[:got].min() <= -32760),
                    scale_check=float(np.abs(v2[got - 1] - check).max()))
    return meta


def stream(c):
    rate, seconds = float(c["rate"]), float(c["seconds"])
    sc = scope_channels(float(c.get("pd_range", 5.0)), float(c.get("pd_offset", 0.0)))
    must(dwf.FDwfAnalogInAcquisitionModeSet(hdwf, c_int(3)), "AcquisitionModeSet")                    # record
    must(dwf.FDwfAnalogInFrequencySet(hdwf, c_double(rate)), "FrequencySet")
    got_rate = c_double()
    must(dwf.FDwfAnalogInFrequencyGet(hdwf, byref(got_rate)), "FrequencyGet")
    must(dwf.FDwfAnalogInRecordLengthSet(hdwf, c_double(seconds)), "RecordLengthSet")
    must(dwf.FDwfAnalogInTriggerSourceSet(hdwf, ctypes.c_ubyte(0)), "TriggerSourceSet")               # none: starts at once
    total = int(seconds * got_rate.value)
    ch1, ch2 = np.zeros(total, dtype=np.int16), np.zeros(total, dtype=np.int16)
    b1, b2 = (ctypes.c_short * 65536)(), (ctypes.c_short * 65536)()
    avail, lost, corr, sts = c_int(), c_int(), c_int(), ctypes.c_ubyte()
    n_lost = n_corr = got = 0
    schedule, events = sorted(c.get("schedule", [])), []
    must(dwf.FDwfAnalogInConfigure(hdwf, c_int(1), c_int(1)), "AnalogInConfigure")
    t0 = time.monotonic()
    while got < total:
        now = time.monotonic() - t0
        while schedule and now >= schedule[0][0]:
            ev = schedule.pop(0)
            what = w1("level", 0.0) if ev[1] == "low" else w1("level", 5.0) if ev[1] == "high" else w1("square", float(ev[1]), float(ev[2]))
            events.append({"asked_s": ev[0], "done_s": time.monotonic() - t0, "sample": got, **what})
        must(dwf.FDwfAnalogInStatus(hdwf, c_int(1), byref(sts)), "AnalogInStatus")
        must(dwf.FDwfAnalogInStatusRecord(hdwf, byref(avail), byref(lost), byref(corr)), "StatusRecord")
        n_lost, n_corr = n_lost + lost.value, n_corr + corr.value
        k = min(avail.value, 65536, total - got)
        if k > 0:
            must(dwf.FDwfAnalogInStatusData16(hdwf, c_int(1 - DET), b1, c_int(0), c_int(k)), "StatusData16")
            must(dwf.FDwfAnalogInStatusData16(hdwf, c_int(DET), b2, c_int(0), c_int(k)), "StatusData16")
            ch1[got:got + k], ch2[got:got + k] = np.frombuffer(b1, dtype=np.int16, count=k), np.frombuffer(b2, dtype=np.int16, count=k)
            got += k
        elif sts.value == 2 or now > seconds + 5:
            break
        else:
            time.sleep(0.0005)
    meta = dict(rate=got_rate.value, samples=got, samples_asked=total, lost=n_lost, corrupted=n_corr, events=events,
                ch1_range=sc[0][0], ch1_offset=sc[0][1], ch2_range=sc[1][0], ch2_offset=sc[1][1],
                note="volts = counts x scale + offset; trig = trigger line, det = detector; continuous record")
    save(c["file"], trig=ch1[:got], det=ch2[:got], trig_scale=sc[0][0] / 65536, trig_offset=sc[0][1],
         det_scale=sc[1][0] / 65536, det_offset=sc[1][1], fs_hz=got_rate.value, pre_s=0.0,
         t_host=np.array([time.time()]), meta=json.dumps({**c.get("meta", {}), **meta, "det_range_v": sc[1][0]}))
    return meta


def main():
    global DET
    DET = 0 if "--det-ch1" in sys.argv else 1
    must(dwf.FDwfDeviceConfigOpen(c_int(-1), c_int(1), byref(hdwf)) and hdwf.value, "AD3 not opened (WaveForms closed?)")
    print(json.dumps({"ok": True, "ready": f"AD3 open, configuration 1, detector on scope channel {DET + 1}, trigger line on channel {2 - DET}"}), flush=True)
    try:
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                c = json.loads(line)
                k = c["cmd"]
                if k == "quit":
                    break
                r = (w1("square", float(c["hz"]), float(c.get("duty", 50))) if k == "trig" else w1("level", float(c["v"])) if k == "level"
                     else w1("off") if k == "off" else capture(c) if k == "capture" else stream(c) if k == "stream" else None)
                if r is None:
                    raise RuntimeError(f"unknown command {k}")
                print(json.dumps({"ok": True, **r}), flush=True)
            except Exception as e:   # noqa: BLE001  (the caller decides; the device stays open)
                print(json.dumps({"ok": False, "error": f"{type(e).__name__}: {e}"}), flush=True)
    finally:
        dwf.FDwfAnalogOutConfigure(hdwf, W1, c_int(0))
        dwf.FDwfDeviceClose(hdwf)


if __name__ == "__main__":
    main()
