"""List the pattern files on the controller's SD card, back them up, or put a backup back.

    pixi run python -u bench-10-10-v2/sd_restore.py <port> list
    pixi run python -u bench-10-10-v2/sd_restore.py <port> backup <new or empty dir>
    pixi run python -u bench-10-10-v2/sd_restore.py <port> restore <backup dir> [--prune] [--keep NAME ...]

`list` prints index, name, size and SHA-1 of every pattern file (it downloads each one).

`backup` downloads every pattern file into the folder and writes INDEX.txt. It reads the list
again at the end: a list that changed meanwhile fails the backup. Pattern files only: the
controller has no command that lists anything else on the card.

`restore` reads <backup dir>/INDEX.txt, one line per file:
    <n> <name> status 0 <size> B sha1 <first 12 hex digits> ...
with n counting 1, 2, 3 ..., and as its last line `# end: <count> files` (written by `backup`;
an index from before this tool may lack it). The run stops before anything is sent when a
line does not read like that, a status is not 0, a name comes twice or is not a plain file
name, a backup file does not match its line, the count of the end line is not the number of
lines, or the folder holds a file the index does not name: an index that lost lines must not
pass for a whole one.

Then, in this order: a file of the same name and content is left alone; one of the same name
and other content is written over in place; a missing one is uploaded. Every file of the index
is then downloaded and compared. Only after that, and only with --prune, the files on the card
that the index does not name are deleted (not the names given with --keep). Without --prune
they stay and the run says so.

What it cannot do: undo. Writing over a file removes the old content first (the firmware's
way), so a write that fails leaves that file missing, and the controller still lists it:
restart the controller, then run it again. Nothing else may talk to
the controller meanwhile: files are addressed by their number in the sorted list, and another
client that adds or deletes a file changes the numbers. Sends Stop first (SD writes are
refused while a display runs).

Exit status: 0 the index's files are on the card and no other file is (but --keep), 1 not so,
2 aborted before the end.
"""
import argparse
import hashlib
import os
import re
import struct
import sys
import time

sys.path.insert(0, ".")
from tests.commands import (DELETE_PATTERN_FILE_CMD, GET_FILE_COUNT_CMD, GET_PATTERN_FILENAME_CMD,  # noqa: E402
                            STOP_DISPLAY_CMD)
from tests.transport import SerialTransport  # noqa: E402

LINE = re.compile(r"\s*(\d+)\s+(\S+)\s+status (\d+)\s+(\d+) B sha1 ([0-9a-f]{12})(\s.*)?$")
END = re.compile(r"# end: (\d+) files$")
NAME = re.compile(r"[A-Za-z0-9._-]{1,63}$")     # a plain file name, as long as the firmware takes


class Abort(Exception):
    pass


def read_index(folder):
    """{name: (size, sha)} from INDEX.txt, or Abort when any line is not a good file line."""
    want = {}
    lines = [ln.rstrip("\n") for ln in open(os.path.join(folder, "INDEX.txt")) if ln.strip()]
    count = None
    if lines and END.match(lines[-1]):
        count = int(END.match(lines.pop()).group(1))
    for k, line in enumerate(lines, 1):
        m = LINE.match(line)
        if not m:
            raise Abort(f"INDEX.txt line {k} is not a file line: {line!r}")
        n, name, status, size, sha = int(m.group(1)), m.group(2), int(m.group(3)), int(m.group(4)), m.group(5)
        if n != k:
            raise Abort(f"INDEX.txt line {k} is numbered {n}: a line is missing or doubled")
        if status != 0:
            raise Abort(f"INDEX.txt line {k}: {name} was not downloaded (status {status})")
        if name in want:
            raise Abort(f"INDEX.txt names {name} twice")
        if not NAME.match(name) or name == "INDEX.txt":
            raise Abort(f"INDEX.txt line {k}: {name!r} is not a plain file name of 1 to 63 characters")
        if size == 0:
            raise Abort(f"INDEX.txt line {k}: {name} is empty (the controller takes no empty file)")
        want[name] = (size, sha)
    if not want:
        raise Abort("INDEX.txt names no file")
    if count is not None and count != len(want):
        raise Abort(f"INDEX.txt ends with 'end: {count} files' and has {len(want)} file lines")
    # A line lost at the end leaves no gap in the numbers: the folder says what was backed up.
    stray = sorted(set(os.listdir(folder)) - set(want) - {"INDEX.txt"})
    if stray:
        raise Abort("the backup folder holds files the index does not name: " + ", ".join(stray[:5]))
    for name, (size, sha) in want.items():
        path = os.path.join(folder, name)
        if not os.path.isfile(path):
            raise Abort(f"{name}: not in the backup folder")
        data = open(path, "rb").read()
        if len(data) != size or hashlib.sha1(data).hexdigest()[:12] != sha:
            raise Abort(f"{name}: the backup file does not match its index line")
    return want


def must(t, op, args=b"", timeout=5.0):
    st, echo, payload, _ = t.command(op, args, timeout=timeout)
    if st != 0 or echo != op:
        raise Abort(f"0x{op:02X}: status {st}, echo {echo}, {bytes(payload)[:60]!r}")
    return bytes(payload)


def names(t):
    n = struct.unpack_from("<H", must(t, GET_FILE_COUNT_CMD))[0]
    out = []
    for i in range(1, n + 1):
        p = must(t, GET_PATTERN_FILENAME_CMD, struct.pack("<H", i))   # [length, characters]
        out.append(p[1:1 + p[0]].decode("ascii", "replace"))
    return out


def fetch(t, idx):
    st, _, data, _ = t.download_file(idx, timeout=120.0)
    if st != 0:
        raise Abort(f"download of file {idx}: status {st} (a file the controller lists and cannot open: "
                    "restart the controller so that it reads the card again)")
    return bytes(data)


def listing(t, say=True):
    out = {}
    for i, name in enumerate(names(t), 1):
        data = fetch(t, i)
        out[name] = (i, len(data), hashlib.sha1(data).hexdigest()[:12])
        if say:
            print(f"{i:2d} {name:28s} {len(data):9d} B sha1 {out[name][2]}", flush=True)
    return out


def backup(t, folder):
    """Returns the exit status (0 or 1)."""
    os.makedirs(folder, exist_ok=True)
    if os.listdir(folder):
        raise Abort(f"{folder} is not empty")
    first = names(t)
    if not first:
        print("the controller lists no pattern file (no card, or an empty one): NOT A BACKUP (no INDEX.txt written)", flush=True)
        return 1
    lines = []
    for i, name in enumerate(first, 1):
        if not NAME.match(name) or name == "INDEX.txt":
            raise Abort(f"file {i} has a name the index cannot hold: {name!r}")
        data = fetch(t, i)
        with open(os.path.join(folder, name), "wb") as f:
            f.write(data)
        lines.append(f"{i:2d} {name:24s} status 0 {len(data):8d} B sha1 {hashlib.sha1(data).hexdigest()[:12]}")
        print(lines[-1], flush=True)
    if names(t) != first:
        print("the file list changed during the backup: NOT A BACKUP (no INDEX.txt written)", flush=True)
        return 1
    # Written whole or not at all, with the count as its last line.
    tmp = os.path.join(folder, "INDEX.txt.part")
    with open(tmp, "w") as f:
        f.write("\n".join(lines) + f"\n# end: {len(lines)} files\n")
    os.replace(tmp, os.path.join(folder, "INDEX.txt"))
    print(f"BACKED UP: {len(lines)} files", flush=True)
    return 0


def restore(t, folder, prune, keep):
    """Returns the exit status (0 or 1)."""
    want = read_index(folder)                      # before the card is touched
    print(f"the index names {len(want)} files, all present in the backup folder", flush=True)
    print("files on the card before:", flush=True)
    have = listing(t)
    now = names(t)
    for name, (size, sha) in want.items():
        if name in have and have[name][1:] == (size, sha):
            print(f"kept         {name} (same content)", flush=True)
            continue
        data = open(os.path.join(folder, name), "rb").read()
        t0 = time.perf_counter()
        if name in now:
            st, _, _, _ = t.upload_file(now.index(name) + 1, data, timeout=600.0)
            if st != 0:
                raise Abort(f"{name}: writing over file {now.index(name) + 1} failed, status {st}; the file may be gone: "
                            "restart the controller, then run again")
            how = "written over"
        else:
            st, _, _, _ = t.upload_file(0, data, timeout=600.0)
            if st != 0:
                raise Abort(f"{name}: upload failed, status {st}")
            st, _, _, _ = t.rename_file(0, name, timeout=30.0)
            if st != 0:
                raise Abort(f"{name}: naming the uploaded file failed, status {st}")
            how = "uploaded"
            now = names(t)                         # a new file renumbers the ones after it
        print(f"{how:12s} {name} ({len(data)} B, {time.perf_counter() - t0:.1f} s)", flush=True)
    after = listing(t, say=False)
    bad = [n for n, v in want.items() if after.get(n, (0, 0, ""))[1:] != v]
    if bad:
        print("DIFFERENT after the writes, nothing deleted: " + ", ".join(bad), flush=True)
        return 1
    extra = [n for n in after if n not in want and n not in keep]
    if extra and prune:
        for name in extra:
            now = names(t)                         # by name, looked up again before every deletion
            if name in now:
                must(t, DELETE_PATTERN_FILE_CMD, struct.pack("<H", now.index(name) + 1), timeout=30.0)
                print(f"deleted      {name} (not in the index)", flush=True)
    print("files on the card after:", flush=True)
    after = listing(t)
    bad = [n for n, v in want.items() if after.get(n, (0, 0, ""))[1:] != v]
    extra = [n for n in after if n not in want and n not in keep]
    kept = [n for n in after if n not in want and n in keep]
    print(f"{len(want) - len(bad)} of {len(want)} files match the index; kept by name: {kept or 'none'}; "
          f"other files not in the index: {extra or 'none'}", flush=True)
    if bad or extra:
        print("NOT RESTORED" + ("" if prune or not extra else " (files not in the index are still there: --prune deletes them)"), flush=True)
        return 1
    print("RESTORED", flush=True)
    return 0


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("port")
    p.add_argument("action", choices=["list", "backup", "restore"])
    p.add_argument("folder", nargs="?")
    p.add_argument("--prune", action="store_true", help="delete the files on the card that the index does not name")
    p.add_argument("--keep", nargs="+", action="extend", default=[], help="names --prune leaves on the card")
    a = p.parse_args(argv)
    if a.action != "list" and not a.folder:
        print(f"{a.action} needs the backup folder")
        return 2
    if a.action == "restore":
        try:
            read_index(a.folder)                   # a bad index stops the run before the port is opened
        except (Abort, OSError) as e:
            print(f"ABORTED, nothing sent: {e}")
            return 2
    t = SerialTransport(a.port)
    t.open()
    try:
        must(t, STOP_DISPLAY_CMD)
        if a.action == "list":
            print(f"files on the card, {time.strftime('%Y-%m-%d %H:%M:%S')}:", flush=True)
            listing(t)
            return 0
        if a.action == "backup":
            return backup(t, a.folder)
        return restore(t, a.folder, a.prune, set(a.keep))
    except (Abort, RuntimeError, OSError) as e:
        print(f"ABORTED: {e}", flush=True)
        return 2
    finally:
        try:
            t.command(STOP_DISPLAY_CMD, timeout=2.0)
        except Exception:      # noqa: BLE001 (the port may be gone)
            pass
        t.close()


if __name__ == "__main__":
    sys.exit(main())
