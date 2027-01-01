"""The simulator is kept together with the firmware (linkage.py)."""
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import linkage  # noqa: E402

ROOT = linkage.ROOT
NOTE = json.loads(linkage.NOTE.read_text())


def test_the_simulator_was_compared_with_this_firmware():
    bad = linkage.firmware_problems(NOTE)
    assert not bad, '\n'.join(bad) + '\n\nsim/README.md, "When the firmware changes", says what to do'


def test_a_change_is_noticed():
    now = linkage.firmware_now()
    sources = {f'src/{p.name}' for p in (ROOT / 'src').glob('*.cpp')}
    for f in linkage.BY_HAND:
        assert [x.split()[:2] for x in linkage.firmware_problems(NOTE, {**now, f: '0'})] == [[f, 'changed.']]
    assert 'src/New.cpp: new' in linkage.firmware_problems(NOTE, now, sources | {'src/New.cpp'})[0]
    assert 'src/Metronome.cpp: gone' in linkage.firmware_problems(NOTE, now, sources - {'src/Metronome.cpp'})[0]
    panel = NOTE['panel']['files']
    assert set(panel) == set(linkage.PANEL) and not linkage.panel_problems(NOTE, panel)
    one, other = linkage.PANEL[:2]
    bad = linkage.panel_problems(NOTE, {**{f: panel[f] for f in panel if f != other}, one: '0'})
    assert [b.split()[0] for b in bad] == [one, other]               # changed, gone


def test_the_copies_of_the_panel_firmware_are_exact():
    """Change them in the panel firmware, then `linkage.py --panel DIR --reviewed`."""
    assert {f: linkage.blob(copy.read_bytes()) for f, copy in linkage.copies().items()} == {f: NOTE['panel']['files'][f] for f in linkage.SHARED}
    assert {p.name for p in (ROOT / 'sim/panel').iterdir()} == {p.name for p in linkage.copies().values()}


def test_the_build_takes_its_flags_from_platformio_ini():
    section = re.search(r'^\[env:arena-10-10-v2\]\n(.*?)^\n', (ROOT / 'platformio.ini').read_text() + '\n', re.S | re.M).group(1)
    flags = re.findall(r'-D\w+', section)
    import build
    assert len(flags) >= 6 and set(flags) <= set(build.FLAGS)
