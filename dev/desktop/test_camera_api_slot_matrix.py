"""Exercise the production command on local six/twelve/eighteen-slot files."""
import copy
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess

import pytest

from desktopapp import menuicons
from desktopapp.iconresources import NAMES as ICON_NAMES
from desktopapp.paths import ROOT
from looktool import editrecipe, fixedbank, photoformat
from test_camera_api_flush import CONFIG, CP_SIZE, CURVE_AT, FIXED_BASE, FIXED_CAPACITY, FIXED_ROOT, FIXED_SOURCE, fixed_image
from test_native_icon_slots import fixture_bank
from test_photoformat import curve


def native_path(path):
    path = Path(path).resolve()
    return '/mnt/' + path.drive[0].lower() + path.as_posix()[2:] if os.name == 'nt' else str(path)


def title_bank(labels):
    count = 2866 + len(labels) - 6
    pointers = [65535] * count
    data = bytearray()
    for label in labels:
        pointers[(label & 0xffffff) - 0xa000] = len(data) // 4
        data += struct.pack('<I', 0x1e000000 | (label & 0xffffff)) + b'ST\0\0'
    header = struct.pack('<8sHHI', b'uxc\7\0\0\0\0', 8, 5, count | (((count + 1) & ~1) << 12))
    result = bytearray(header + struct.pack('<' + 'H' * count, *pointers))
    result.extend(bytes((-len(result)) % 4))
    return bytes(result + data)


def title(raw, label):
    count = struct.unpack_from('<I', raw, 12)[0] & 8191
    base = (16 + count * 2 + 3) & ~3
    pointer = struct.unpack_from('<H', raw, 16 + 2 * ((label & 0xffffff) - 0xa000))[0]
    start = base + pointer * 4 + 4
    return raw[start:raw.index(b'\0', start)].decode('utf-8')


def dense_color(grid):
    baseline = dict(matrix_780f_hex=bytes(276).hex(), cc1_direct_raw=[0] * 8,
                    gamma_7806_y=[i * 2000 for i in range(128)])
    fitted = copy.deepcopy(baseline)
    matrix = bytearray(276)
    matrix[25] = 64
    fitted['matrix_780f_hex'] = matrix.hex()
    fitted['cc1_direct_raw'][4] = 8
    nodes = photoformat.gamma_coordinates(curve())
    axis = [v * 32 for v in (*nodes[:127], nodes[128])]
    recipe = editrecipe.from_fit(fitted, baseline, axis, 'a' * 64)
    return b'A7F3LOOK' + grid + editrecipe.wire_pack(recipe, validated=True)


def wrapped(color):
    return b'A7ICLK02' + struct.pack('<II', len(color), 846) + color + b'\xff' * 846


@pytest.mark.parametrize('all_icons', [False, True])
@pytest.mark.parametrize('slots', [6, 12, 18])
def test_native_command_all_slots_colors_names_ids_icons_and_reset(tmp_path, slots, all_icons):
    if os.name != 'nt' and not shutil.which('cc'):
        pytest.skip('A POSIX C compiler is required')
    prefix = ['wsl.exe', '--exec'] if os.name == 'nt' else []
    labels = list(range(0x0200ab2c, 0x0200ab2c + slots))
    native, six = fixed_image()
    old = fixedbank.parse(six)
    image = fixedbank.build(native, old['basis'], [old['entries'][0]] * slots, (1 << slots) - 1)
    names = [f'string_n{i}_horizontal.uxc' for i in range(68)]
    icon_names = list(ICON_NAMES)
    values = dict(CP=CP_SIZE, LABELS=','.join(map(str, labels)),
                  NAMES=','.join(map(json.dumps, names)), COUNT=len(names),
                  SOURCE=FIXED_SOURCE, BYTES=len(image), ROOT=FIXED_ROOT,
                  BASE=FIXED_BASE, CAPACITY=FIXED_CAPACITY)
    config = CONFIG.replace('#define API_MENU_ICONS 0', '#define API_MENU_ICONS 2')
    config = config.replace('slot_mask = 63,', f'slot_mask = {(1 << slots) - 1},')
    for key, value in values.items():
        config = config.replace('@' + key + '@', str(value))
    (tmp_path / 'cfg.h').write_text(config, encoding='ascii')
    binary = tmp_path / 'api'
    built = subprocess.run(prefix + ['cc', '-std=c11', '-O1', '-I', native_path(tmp_path),
        '-DCAMERA_CONFIG="cfg.h"', '-DCAMERA_API_TEST=1', native_path(ROOT / 'src/camera_api/command.c'),
        '-o', native_path(binary)], capture_output=True, timeout=60)
    assert built.returncode == 0, built.stderr.decode(errors='replace')
    tree = tmp_path / 'camera'
    for folder in ('cp', 'usr/lib', 'usr/share/app', 'usr/share/avsystemsound',
                   'setting', 'tmp_wbshd', 'proc/sys/kernel/random'):
        (tree / folder).mkdir(parents=True)
    cp_path = tree / 'cp/cpapp-b.bin'
    with cp_path.open('wb') as stream:
        stream.truncate(CP_SIZE)
        for at, raw in ((CURVE_AT, curve()), (0x1209480 - 0x108000, native),
                        (FIXED_ROOT, struct.pack('<II', FIXED_BASE, FIXED_CAPACITY)), (FIXED_SOURCE, image)):
            stream.seek(at)
            stream.write(raw)
    (tree / 'usr/lib/appFw.so').write_bytes(bytes(64))
    assets = tree / 'usr/share/app'
    for name in names:
        (assets / name).write_bytes(title_bank(labels))
    for index, name in enumerate(icon_names):
        (assets / name).write_bytes(fixture_bank(slots, index & 1))
    (tree / 'proc/sys/kernel/random/boot_id').write_text('00000000-0000-0000-0000-000000000001\n')

    def call(*args, payload=b''):
        command = prefix + (['env', 'A7C2_TEST_ROOT=' + native_path(tree)] if prefix else [])
        result = subprocess.run(command + [native_path(binary), *map(str, args)], input=payload,
            env=dict(os.environ, A7C2_TEST_ROOT=native_path(tree)), capture_output=True, timeout=45)
        body = json.loads(result.stdout)
        return result.returncode, body

    code, info = call('info')
    assert code == 0 and info['slots'] == list(range(1, slots + 1))
    assert info['menu_icons_protocol'] == 2 and info['native_look_protocol'] == 2
    expected_names = ['ST'] * slots
    original_cp = cp_path.read_bytes()
    previous = image
    for selected in range(1, slots + 1):
        grid = bytes([selected]) * 1215
        full = selected % 2 == 0
        with_icon = all_icons or selected % 3 == 1
        color = (dense_color(grid) if full else grid + bytes(109)) + f'T{selected:03}'.encode()
        before_icons = {name: (assets / name).read_bytes() for name in icon_names}
        name = '理' * 21 if selected == slots else f'Look {selected}'
        code, body = call('look', selected, name, payload=wrapped(color) if with_icon else color)
        assert code == 0 and body['state'] == 'pending_reload', body
        assert body['menu_icons'] is with_icon
        with cp_path.open('rb') as stream:
            stream.seek(FIXED_SOURCE)
            current = stream.read(len(image))
            stream.seek(FIXED_ROOT)
            assert stream.read(8) == struct.pack('<II', FIXED_BASE, FIXED_CAPACITY)
        actual = fixedbank.parse(current)
        before = fixedbank.parse(previous)
        complete_cp = cp_path.read_bytes()
        assert complete_cp[:FIXED_SOURCE] == original_cp[:FIXED_SOURCE]
        assert complete_cp[FIXED_SOURCE + len(image):] == original_cp[FIXED_SOURCE + len(image):]
        assert actual['entries'][selected - 1][0] == grid
        assert actual['entries'][selected - 1][2] == (2 if full else 0)
        assert actual['ids'][selected - 1] == f'T{selected:03}'
        for other in range(slots):
            if other != selected - 1:
                assert actual['entries'][other] == before['entries'][other]
                assert actual['ids'][other] == before['ids'][other]
        expected_names[selected - 1] = name
        for filename in names:
            assert [title((assets / filename).read_bytes(), label) for label in labels] == expected_names
        if not with_icon:
            assert all((assets / name).read_bytes() == data for name, data in before_icons.items())
        else:
            for bank, filename in enumerate(icon_names):
                prior = before_icons[filename]
                after = (assets / filename).read_bytes()
                expected_prefix = bytearray(prior)
                descriptor = struct.unpack_from('<I', prior, 12)[0]
                base = 16 + ((descriptor >> 11) & 0x7ffc)
                group = bank & 1
                if group:
                    indices = [0x13a3 + selected - 1 if selected <= 6 else 0x1ec8 + selected - 7]
                elif selected <= 6:
                    indices = [0x6c5 + selected - 1, 0x8ef + 13 * (selected - 1), 0x181a + 13 * (selected - 1)]
                else:
                    indices = list(range(0x1ea4 + 3 * (selected - 7), 0x1ea4 + 3 * (selected - 7) + 3))
                for family, index in enumerate(indices):
                    record = base + 4 * struct.unpack_from('<H', prior, 16 + 2 * index)[0]
                    expected_prefix[record + 12:record + 20] = after[record + 12:record + 20]
                    size, offset = struct.unpack_from('<II', after, record + 12)
                    compact = group or family == 2
                    stride, width, height, ox, oy = (64, 22, 16, 22, 8) if compact else (80, 26, 19, 27, 10)
                    shade = 0xaaaf if group else (0xffff, 0xd63f, 0xa51f)[family]
                    pixels = bytearray(3840 if compact else 5600)
                    for y in range(oy, oy + height):
                        for x in range(ox, ox + width):
                            struct.pack_into('<H', pixels, 2 * (y * stride + x), shade)
                    assert menuicons.decode(after[record + 4 + offset:record + 4 + offset + size], len(pixels)) == pixels
                assert after[:len(prior)] == expected_prefix
        assert (tree / 'usr/lib/appFw.so').read_bytes() == bytes(64)
        previous = current
    # A reset uses the same command, including a replacement icon and an empty ID.
    code, body = call('look', slots, 'ST', payload=wrapped(bytes(1324)))
    assert code == 0 and body['state'] == 'pending_reload', body
    with cp_path.open('rb') as stream:
        stream.seek(FIXED_SOURCE)
        reset = fixedbank.parse(stream.read(len(image)))
    assert reset['entries'][-1][0] == bytes(1215) and reset['entries'][-1][2] == 0
    assert reset['ids'][-1] is None
    assert reset['entries'][:-1] == fixedbank.parse(previous)['entries'][:-1]
    assert reset['ids'][:-1] == fixedbank.parse(previous)['ids'][:-1]
    expected_names[-1] = 'ST'
    for filename in names:
        assert [title((assets / filename).read_bytes(), label) for label in labels] == expected_names
    snapshot = cp_path.read_bytes()
    untouched = {p: p.read_bytes() for p in tree.rglob('*') if p.is_file() and p != cp_path}
    for selected, name in ((0, 'ST'), (slots + 1, 'ST'), (slots, 'x' * 64)):
        code, body = call('look', selected, name, payload=bytes(1324))
        assert code != 0 and body['write_attempted'] is False, body
        assert cp_path.read_bytes() == snapshot
        assert all(path.read_bytes() == data for path, data in untouched.items())
