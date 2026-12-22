"""Reported cross-volume cleanup failure and preservation of real data errors."""
import errno
import os
from pathlib import Path

import pytest
from desktopapp import firmwarelocal


@pytest.fixture
def appledouble_volume(monkeypatch):
    """Like macOS on exFAT: removing a file or folder also removes its ._ companion."""
    def with_companion(remove):
        def removed(path,*args,**kwargs):
            remove(path,*args,**kwargs)
            folder,name=os.path.split(os.fspath(path))
            if not name.startswith('._'):
                try:unlink(os.path.join(folder,'._'+name),*args,**kwargs)
                except FileNotFoundError:pass
        return removed
    unlink=os.unlink
    monkeypatch.setattr(os,'unlink',with_companion(unlink))
    monkeypatch.setattr(os,'rmdir',with_companion(os.rmdir))
    # Directory order is unspecified; list every file ahead of its companion.
    iterdir=Path.iterdir
    monkeypatch.setattr(Path,'iterdir',lambda path:iter(sorted(iterdir(path),reverse=True)))


def test_cross_volume_build_records_preserve_data_and_skip_appledouble(tmp_path,monkeypatch,appledouble_volume):
    destination=tmp_path/'card';output=destination/(firmwarelocal.STAGE_PREFIX+'test')
    baseline=output/'baseline';baseline.mkdir(parents=True)
    (output/'BODYDATA.DAT').write_bytes(b'signed firmware')
    (output/'firmware-public.pem').write_bytes(b'public key')
    (output/'original.FDAT.private.bin').write_bytes(b'intermediate')
    (baseline/'settings-ram.bin').write_bytes(b'original settings')
    (baseline/'.DS_Store').write_bytes(b'finder metadata')
    for path in [*output.iterdir(),baseline/'settings-ram.bin']:
        path.with_name('._'+path.name).write_bytes(b'filesystem metadata')
    job=tmp_path/'job';job.mkdir()
    rename=Path.rename
    def cross_volume(source,target):
        if source.parent==output:raise OSError(errno.EXDEV,'Cross-device link')
        return rename(source,target)
    monkeypatch.setattr(Path,'rename',cross_volume)
    report=dict(signed=True,candidate=str(output/'BODYDATA.DAT'))
    records=firmwarelocal.finish_output(output,report,job,destination=destination)
    assert (records/'baseline/settings-ram.bin').read_bytes()==b'original settings'
    assert (records/'firmware-public.pem').read_bytes()==b'public key'
    assert not (records/'baseline/._settings-ram.bin').exists()
    assert not (records/'baseline/.DS_Store').exists()
    assert [path.name for path in destination.iterdir()]==['BODYDATA.DAT']
    assert (destination/'BODYDATA.DAT').read_bytes()==b'signed firmware'
    assert report['intermediate_files_removed']


def test_other_missing_intermediate_still_stops_publication(tmp_path,monkeypatch):
    output=tmp_path/(firmwarelocal.STAGE_PREFIX+'test');output.mkdir()
    (output/'BODYDATA.DAT').write_bytes(b'signed firmware')
    iterdir=Path.iterdir
    monkeypatch.setattr(Path,'iterdir',lambda path:iter([*iterdir(path),path/'original.FDAT.private.bin']))
    with pytest.raises(FileNotFoundError):
        firmwarelocal.finish_output(output,dict(signed=True,candidate=str(output/'BODYDATA.DAT')),
                                    tmp_path/'job',destination=tmp_path)
    assert not (tmp_path/'BODYDATA.DAT').exists()
    assert (output/'BODYDATA.DAT').read_bytes()==b'signed firmware'


def test_only_missing_appledouble_is_ignored_during_owned_output_cleanup():
    metadata=FileNotFoundError(errno.ENOENT,'vanished','._settings-ram.bin')
    firmwarelocal._cleanup_output_error(None,metadata.filename,(type(metadata),metadata,None))
    missing=FileNotFoundError(errno.ENOENT,'vanished','settings-ram.bin')
    with pytest.raises(FileNotFoundError):
        firmwarelocal._cleanup_output_error(None,missing.filename,(type(missing),missing,None))
    denied=PermissionError(errno.EACCES,'denied','._settings-ram.bin')
    with pytest.raises(PermissionError):
        firmwarelocal._cleanup_output_error(None,denied.filename,(type(denied),denied,None))
