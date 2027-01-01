"""Start the simulated controller and give its port to a program.

    python3 sim/sim_port.py --rows 2 a.pat b.pat -- pytest tests/test_commands.py --transport=serial --port {port}

What stands before "--" goes to the simulator: rows of panels (else 4), pattern files for
its card, and "--world FILE" for what is connected (world.txt). {port} in the command is replaced by the simulator's port. A command without
{port} is refused. On a Mac the command cannot open a real serial port at all: many of our
programs look for a controller by themselves, and some tests format its card. From Python
(there, nothing keeps your program from opening a real port):

    with SimPort('--rows', 2, 'a.pat') as port:
        ...   # any program that opens a serial port by name can use it

A setting can change while it runs, and the state of the panels can be read:

    sim = SimPort('--world', 'sim/world.txt')
    with sim as port:
        sim.set('panel 7 absent')
        sim.state()['panels'][0]['light']

The port has a name of its own, a link to the software port. After a restart (0x01, the watchdog, the setting
"power-cycle") the software port is another one behind the same name; for 0.3 s there is none. With "--cold" the
port comes as USB does after power-on, 0.3 s after it, and the controller is silent until its start-up is over.
"""
import json
import select
import subprocess
import sys
import threading
from pathlib import Path

PROGRAM = Path(__file__).resolve().parent / 'build' / 'arena-sim'
START_S = 20
ANSWER_S = 10
# macOS: the command may not open USB serial ports (the simulator's own is a link to /dev/ttysNNN).
NO_REAL_PORT = r'(version 1)(allow default)(deny file-read* file-write* (regex #"^/dev/(cu|tty)\..*"))'


class SimPort:
    def __init__(self, *args, program=PROGRAM):
        self._args = [str(program), '--port', *map(str, args)]
        self._lock = threading.Lock()

    def __enter__(self):
        self._p = subprocess.Popen(self._args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        ready = select.select([self._p.stdout], [], [], START_S)[0]
        port = self._p.stdout.readline().strip() if ready else ''
        if not port:
            self.__exit__()
            raise RuntimeError('the simulator did not start')
        self._port = Path(port)
        return port

    def _kill(self):
        self._p.kill()
        self._p.wait()
        self._clean()

    def _clean(self):
        port = getattr(self, '_port', None)                  # a program that was killed leaves its link
        if port and port.is_symlink():
            port.unlink()
        if port and port.parent.is_dir() and not any(port.parent.iterdir()):
            port.parent.rmdir()

    def _tell(self, line):
        with self._lock:
            self._p.stdin.write(line.replace('\n', ' ') + '\n')
            self._p.stdin.flush()
            if not select.select([self._p.stdout], [], [], ANSWER_S)[0]:
                self._kill()                                 # a late answer would be taken for the next one
                raise RuntimeError('the simulator does not answer')
            return self._p.stdout.readline().strip()

    def set(self, line):
        """One line of a settings file, now."""
        answer = self._tell(line)
        if answer != 'ok':
            raise ValueError(answer or 'the simulator has ended')

    def state(self):
        """What the panels show and hold, the supply current and Analog Out."""
        return json.loads(self._tell('state'))

    def __exit__(self, *_):
        self._p.stdin.close()   # the simulator ends when its input closes
        try:
            self._p.wait(5)
        except subprocess.TimeoutExpired:
            self._kill()
        self._p.stdout.close()
        if self._p.returncode:
            self._clean()
            raise RuntimeError(f'the simulator failed (exit {self._p.returncode})')


if __name__ == '__main__':
    if '--' not in sys.argv:
        sys.exit(__doc__)
    at = sys.argv.index('--')
    command = sys.argv[at + 1:]
    if not any('{port}' in a for a in command):
        sys.exit('refused: no {port} in the command, so it could open a real controller')
    with SimPort(*sys.argv[1:at]) as port:
        command = [a.replace('{port}', port) for a in command]
        if sys.platform == 'darwin':
            command = ['sandbox-exec', '-p', NO_REAL_PORT, *command]
        status = subprocess.run(command).returncode
    sys.exit(status)
