"""Regressions for offline compilation with an extended slot count."""
import json

import pytest

from desktopapp import iconresources, sshupdates
from looktool import device_layout, fixedbank, fixedbankcode, nameworker
from test_icon_api import document
from test_native_icon_slots import fixture_bank


@pytest.mark.parametrize('slots', [6, 12, 18])
def test_offline_compiler_uses_its_baseline_slot_count(tmp_path, monkeypatch, slots):
    source = tmp_path / 'look.a7look'
    source.write_text(json.dumps(document()), encoding='utf-8')
    images = {name: fixture_bank(slots, index % 2)
              for index, name in enumerate(iconresources.NAMES)}
    current = {'appFw.so': b'AP', 'cpapp-b.bin': b'CP',
               **{'images/' + name: data for name, data in images.items()}}
    monkeypatch.setattr(sshupdates, 'baseline', lambda _: (tmp_path, current, None, {}))
    monkeypatch.setattr(fixedbankcode, 'present', lambda _: True)
    monkeypatch.setattr(device_layout, 'structural', lambda *_: dict(mask=(1 << slots) - 1,
                        label_ids=list(range(0x0200ab2c, 0x0200ab2c + slots))))
    monkeypatch.setattr(fixedbank, 'extract_cp', lambda _: b'fixed')
    selected = []

    def update(cp, image, documents):
        selected.extend(documents)
        return b'next'

    monkeypatch.setattr(fixedbank, 'update_documents', update)
    monkeypatch.setattr(fixedbank, 'replace_cp', lambda *_: b'CQ')
    monkeypatch.setattr(nameworker, 'filenames', lambda: [])
    result = sshupdates.compile_look(tmp_path, [dict(slot=slots, path=str(source))], tmp_path / 'prepared')
    assert selected == [slots]
    assert {row['path'] for row in result['rows']} == {
        '/cp/cpapp-b.bin', *('/usr/share/app/' + name for name in iconresources.NAMES)}
