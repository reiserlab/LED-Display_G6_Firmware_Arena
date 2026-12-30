"""Download the SD archive (0x8A) several times and check every pattern file in it.

    pixi run python -u bench-10-10-v2/archive_check.py <port> [--times 3] [--backup <dir>]

Each archive must be a whole ZIP (every entry's CRC right), must name every pattern file the
controller lists, once, and each entry must be the same bytes as the single-file download
(0x84) of that file. With --backup, every file of that folder's INDEX.txt (as written by
sd_restore.py backup) must also be in the archive with the same bytes. All archives of a run
must be the same bytes.

Why several times: the firmware keeps its archive index (name, path, size, offset per file)
between archives, in memory that is not zeroed at start. The first archive after a start runs
on a fresh index, the later ones on a used one.

Not checked: the content of the two manifest entries (only their CRC, and the firmware pads a
file it cannot read with zeros and sends a CRC that fits), and the data descriptors that follow
each file in the stream. Everything is held in memory (the card's files twice, two archives):
made for a test card of tens of MB, not for a full library.

Writes nothing to the card, but it is not without effect: it sends Stop first and last (the
archive is refused while a display runs), and Stop ends a running trial and turns the outputs
off. Do not run it on a controller that is in use. Exit status: 0 all checks passed and the
last Stop was acknowledged, 1 a check failed, 2 aborted.
"""
import argparse
import hashlib
import io
import os
import sys
import time
import zipfile

sys.path.insert(0, ".")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from tests.commands import GET_SD_ARCHIVE_CMD, STOP_DISPLAY_CMD  # noqa: E402
from tests.transport import SerialTransport  # noqa: E402
from sd_restore import Abort, fetch, must, names, read_index  # noqa: E402


def check_archive(data, card, backup):
    """card: {name: bytes} from single-file downloads; backup: {name: bytes} or None.
    Returns the list of faults (empty = good)."""
    faults = []
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as e:
        return [f"not a ZIP: {e}"]
    bad = zf.testzip()
    if bad is not None:
        faults.append(f"CRC wrong in entry {bad}")
    listed = zf.namelist()
    if len(set(listed)) != len(listed):
        faults.append("an entry name comes twice")
    pats = {n[len("patterns/"):]: n for n in listed if n.startswith("patterns/")}
    other = sorted(n for n in listed if not n.startswith("patterns/"))
    for n in other:
        if n not in ("MANIFEST.bin", "MANIFEST.txt"):
            faults.append(f"entry {n} is neither a pattern nor a manifest")
    if set(pats) != set(card):
        faults.append(f"pattern entries differ from the file list: only in archive {sorted(set(pats) - set(card))}, "
                      f"only on the list {sorted(set(card) - set(pats))}")
    for name, content in card.items():
        if name in pats and bad is None and zf.read(pats[name]) != content:
            faults.append(f"{name}: archive entry differs from the single-file download")
    for name, content in (backup or {}).items():
        if name not in pats:
            faults.append(f"{name}: in the backup, not in the archive")
        elif bad is None and zf.read(pats[name]) != content:
            faults.append(f"{name}: archive entry differs from the backup")
    return faults


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("port")
    p.add_argument("--times", type=int, default=3)
    p.add_argument("--backup", help="folder written by sd_restore.py backup")
    a = p.parse_args(argv)
    if a.times < 1:
        print("ABORTED, nothing sent: --times must be 1 or more")
        return 2
    backup = None
    if a.backup:
        try:
            backup = {}
            for name in read_index(a.backup):
                with open(os.path.join(a.backup, name), "rb") as f:
                    backup[name] = f.read()
        except (Abort, OSError) as e:
            print(f"ABORTED, nothing sent: {e}")
            return 2
    t = SerialTransport(a.port)
    ok = True
    stopped = False
    try:
        t.open()
        must(t, STOP_DISPLAY_CMD)
        card = {name: fetch(t, i) for i, name in enumerate(names(t), 1)}
        print(f"{time.strftime('%Y-%m-%d %H:%M:%S')}: {len(card)} pattern files listed, "
              f"{sum(len(v) for v in card.values())} B", flush=True)
        first = None
        for k in range(1, a.times + 1):
            t0 = time.time()
            st, echo, data, _ = t.get_sd_archive(timeout=120.0)
            dt = time.time() - t0
            if st != 0 or echo != GET_SD_ARCHIVE_CMD:
                print(f"archive {k}: FAIL status {st}, echo {echo}", flush=True)
                ok = False
                break
            faults = check_archive(data, card, backup)
            if first is None:
                first = data
            elif data != first:
                faults.append("differs from the first archive of this run")
            n_entries = len(zipfile.ZipFile(io.BytesIO(data)).namelist()) if not any(
                f.startswith("not a ZIP") for f in faults) else 0
            print(f"archive {k}: {len(data)} B, {n_entries} entries, {dt:.1f} s, sha1 "
                  f"{hashlib.sha1(data).hexdigest()[:12]}: {'PASS' if not faults else 'FAIL'}", flush=True)
            for f in faults:
                print(f"    {f}", flush=True)
            ok = ok and not faults
        if card.keys() != {n: 0 for n in names(t)}.keys():
            print("FAIL: the file list changed during the run", flush=True)
            ok = False
    except (Abort, RuntimeError, OSError) as e:
        print(f"ABORTED: {e}", flush=True)
        return 2
    finally:
        try:
            stopped = t.command(STOP_DISPLAY_CMD, timeout=2.0)[0] == 0
        except Exception:      # noqa: BLE001 (the port may be gone)
            pass
        t.close()
    if not stopped:
        print("FAIL: the last Stop was not acknowledged", flush=True)
        ok = False
    print("ALL PASS" if ok else "FAILED", flush=True)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
