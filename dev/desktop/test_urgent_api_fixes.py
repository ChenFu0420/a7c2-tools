"""Extended icon bounds and recovery state from the desktop writer."""
import ast
import json
import os
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from desktopapp.paths import ROOT


def test_camera_api_icon_slot_bounds(tmp_path):
    """Check icon slot limits on all supported bank sizes."""
    cc = shutil.which('cc')
    if os.name != 'posix' or not cc:
        pytest.skip('POSIX C compiler required')
    for slot_count in (6, 12, 18):
        harness = tmp_path / f'icon_check_{slot_count}.c'
        harness.write_text(
            '#include <stdint.h>\n'
            '#include <stddef.h>\n'
            '#include <stdio.h>\n'
            '#include <stdlib.h>\n'
            '#include <string.h>\n'
            '#include <fcntl.h>\n'
            '#include <unistd.h>\n'
            '#include <sys/stat.h>\n'
            f'enum {{ LOOK_SLOT_COUNT = {slot_count} }};\n'
            '#define API_MENU_ICONS 1\n'
            'static const char *root = "/nonexistent-icon-test";\n'
            'static const char *icon_names[4] = {"a","b","c","d"};\n'
            'static const char *last_err = NULL;\n'
            'static int bad(const char *msg){ last_err = msg; return -1; }\n'
            'static unsigned get32(const unsigned char *p){return p[0]|(p[1]<<8)|(p[2]<<16)|(p[3]<<24);}\n'
            'static void put32(unsigned char *p,uint32_t v){p[0]=v;p[1]=v>>8;p[2]=v>>16;p[3]=v>>24;}\n'
            'struct edit { off_t at; const unsigned char *data; size_t size; };\n'
            'static int transfer(int fd,void *buf,size_t n,off_t at,int w){(void)fd;(void)buf;(void)n;(void)at;(void)w;return -1;}\n'
            'static int replace_ordered(int fd,const struct edit *e,unsigned n){(void)fd;(void)e;(void)n;return -1;}\n'
            '#include "look_icons.h"\n'
            f'_Static_assert(LOOK_SLOT_COUNT == {slot_count}, "icon header overrode slot count");\n'
            'int main(void) {\n'
            '  (void)icon_unwrap; (void)icons_prepare; (void)icons_publish; (void)icons_close;\n'
            '  /* Slot 0 and LOOK_SLOT_COUNT+1 must fail with icon-slot before open() */\n'
            '  if (i_one(0, 0) != -1 || strcmp(last_err, "icon-slot") != 0) return 1;\n'
            '  if (i_one(0, LOOK_SLOT_COUNT + 1) != -1 || strcmp(last_err, "icon-slot") != 0) return 2;\n'
            '  /* Slot LOOK_SLOT_COUNT (including 18!) must pass slot check and reach icon-open */\n'
            '  if (i_one(0, LOOK_SLOT_COUNT) != -1 || strcmp(last_err, "icon-open") != 0) return 3;\n'
            '  if (LOOK_SLOT_COUNT >= 7 && (i_one(0, 7) != -1 || strcmp(last_err, "icon-open") != 0)) return 4;\n'
            '  return 0;\n'
            '}\n',
            encoding='ascii',
        )
        exe = tmp_path / f'icon_check_{slot_count}'
        res = subprocess.run(
            [cc, '-Wall', '-Wextra', '-Werror', '-I', str(ROOT / 'src/camera_api'), str(harness), '-o', str(exe)],
            capture_output=True, text=True,
        )
        assert res.returncode == 0, res.stderr
        run = subprocess.run([str(exe)], capture_output=True, text=True)
        assert run.returncode == 0, (slot_count, run.returncode)


def test_window_look_pending_state_checks_look_ssh_work_and_not_started(tmp_path):
    """Regression: window.py look_pending_state used ssh_look_work instead of look_ssh_work."""
    window_src = (ROOT / 'src/desktopapp/window.py').read_text(encoding='utf-8')
    tree = ast.parse(window_src)
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'Window')
    method = next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == 'look_pending_state')
    ns = {'json': json, 'Path': Path}
    exec(compile(ast.Module(body=[method], type_ignores=[]), 'window.py', 'exec'), ns)
    look_pending_state = ns['look_pending_state']

    # Unresolved SSH look write saved under look_ssh_work MUST be detected!
    ssh_ws = tmp_path / 'ssh-look'
    ssh_ws.mkdir()
    (ssh_ws / 'command.private.json').write_text(json.dumps({'phase': 'APPLIED_UNKNOWN'}), encoding='utf-8')
    fake = SimpleNamespace(settings={'look_ssh_work': str(ssh_ws)}, process=None)
    pending = look_pending_state(fake)
    assert pending == (str(ssh_ws), {'phase': 'APPLIED_UNKNOWN'})

    # NOT_STARTED is a clean resolved phase, not pending.
    (ssh_ws / 'command.private.json').write_text(json.dumps({'phase': 'NOT_STARTED'}), encoding='utf-8')
    assert look_pending_state(fake) is None
