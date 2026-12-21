"""Offline C2 photo labels. Execute the boot copy and both emitted Thumb writers."""

import importlib
import struct
import sys

import pytest

from looktool import fixedbank, fixedregion, fixedlayout
from test_fixedregion_boot import _synthetic_cp, _run_synthetic_copier

BASE = fixedregion.BASE
JPEG, RAW = 0x250E56, 0x251E0C
FRAME, META, DEST, STACK = 0x3100000, 0x3200000, 0x3300000, 0x3400000
LABELS = ("NC", "CC", "NN", "AS", "RP", "RN")


def _writer():
    from desktopapp.lookidentity import source_directory

    sys.path.insert(0, str(source_directory()))
    try:
        return importlib.import_module("build_cp_look_identity")
    finally:
        sys.path.pop(0)


def _synthetic(slots, fl23):
    from keystone import Ks, KS_ARCH_ARM, KS_MODE_THUMB

    asm = Ks(KS_ARCH_ARM, KS_MODE_THUMB)
    cp = bytearray(_synthetic_cp())
    for address, instructions in (
        (0x4716C2, "ldr.w r2,[r1,#0x964];str.w r2,[r0,#0x100]"),
        (0xB0C468, "bl 0x4714ac"),
        (
            JPEG,
            "ldr r0,[r5];ldrb.w r2,[r0,#0x3f];ldr r0,[sp,#16];"
            + ("cmp r2,#20" if fl23 else "subs r1,r2,#1"),
        ),
        (RAW, "ldrb.w r2,[r1,#0x3f];add.w r0,r0,#0xff0"),
    ):
        raw = bytes(asm.asm(instructions, address)[0])
        cp[address - BASE : address - BASE + len(raw)] = raw
    size = fixedbank.SLOTS_OFFSET + fixedbank.SLOT_STRIDE * slots
    bank = bytearray(size)
    struct.pack_into("<4I", bank, 0, size, slots, (1 << slots) - 1, fixedbank.SLOT_STRIDE)
    for i in range(slots):
        text = LABELS[i] if i < 6 else f"T{i+1:03d}"
        at = fixedbank.SLOTS_OFFSET + i * fixedbank.SLOT_STRIDE + fixedbank.ID_OFFSET
        bank[at : at + 4] = text.encode().ljust(4, b"\0")
    # Normally installed by fixedbankcode.prepare, before fixedregion.prepare.
    struct.pack_into("<II", cp, fixedlayout.ROOT_VA - BASE, fixedlayout.DATA_START, fixedlayout.DATA_BYTES)
    cp, _ = fixedregion.prepare(bytes(cp), bytes(1016), bytes(bank))
    return cp


def _cpu(cp, boot):
    uc = pytest.importorskip("unicorn")
    cpu = uc.Uc(uc.UC_ARCH_ARM, uc.UC_MODE_ARM)
    cpu.mem_map(0x100000, 0x1200000)
    cpu.mem_write(BASE, cp)
    cpu.mem_map(fixedlayout.REGION_START, len(boot))
    cpu.mem_write(fixedlayout.REGION_START, boot)
    cpu.mem_map(FRAME, 0x400000)
    return cpu


def _write(cpu, entry, style, end, *, header=FRAME + 32):
    from unicorn import arm_const as reg

    def put(at, value):
        cpu.mem_write(at, struct.pack("<I", value))

    put(META + 8, header)
    put(META + 0x100, META)
    cpu.mem_write(META + 0x3F, bytes([style & 255]))
    put(STACK + 16, DEST)
    cpu.mem_write(DEST - 4, b"\xa5" * 24)
    for r, v in [
        (reg.UC_ARM_REG_R5, META + 0x100),
        (reg.UC_ARM_REG_R0, DEST - 0xFF0),
        (reg.UC_ARM_REG_R1, META),
        (reg.UC_ARM_REG_SP, STACK),
        (reg.UC_ARM_REG_LR, 0x370001),
    ]:
        cpu.reg_write(r, v)
    cpu.emu_start(entry | 1, end, count=1000)
    assert cpu.reg_read(reg.UC_ARM_REG_PC) == end
    assert cpu.reg_read(reg.UC_ARM_REG_SP) == STACK
    assert cpu.reg_read(reg.UC_ARM_REG_LR) == 0x370001
    data = bytes(cpu.mem_read(DEST - 4, 24))
    assert data[:4] == data[-4:] == b"\xa5" * 4
    return data[4:20]


@pytest.mark.parametrize("slots", [6, 12, 18])
@pytest.mark.parametrize("fl23", [True, False])
def test_capture_time_labels_and_fallback(slots, fl23):
    old = _synthetic(slots, fl23)
    cp, report = _writer().build(old, 1016)
    assert report["exact_inverse"]
    fixedbank.check_startup(cp)
    boot = _run_synthetic_copier(cp)
    cpu = _cpu(cp, boot)
    for index in range(slots):
        wire = 249 + index if index < 6 else 254 - index
        label = LABELS[index] if index < 6 else f"T{index+1:03d}"
        cpu.mem_write(FRAME + 0x120, struct.pack("<I", wire))
        # Deliberately disagree with the style in the later metadata context.
        for entry, end in ((JPEG, 0x250EF2), (RAW, 0x251E8A)):
            assert _write(cpu, entry, 0, end) == label.encode().ljust(16, b"\0")
    first = fixedlayout.DATA_START + fixedbank.SLOTS_OFFSET + fixedbank.ID_OFFSET
    cpu.mem_write(FRAME + 0x120, struct.pack("<I", 249))
    # Editing the persistent source cannot replace the active session's ID.
    src = BASE + fixedregion.SOURCE_DATA_START + fixedbank.SLOTS_OFFSET + fixedbank.ID_OFFSET
    cpu.mem_write(src, b"NEW\0")
    assert _write(cpu, JPEG, 0, 0x250EF2).startswith(b"NC\0")
    for entry, end in ((JPEG, 0x250E60), (RAW, 0x251E14)):
        for missing in (b"\0\0\0\0", b"N\0XC", b"BAD!", b"abcd"):
            cpu.mem_write(first, missing)
            assert _write(cpu, entry, 0, end) == b"\xa5" * 16
        cpu.mem_write(first, b"NC\0\0")
        assert _write(cpu, entry, 0, end, header=0) == b"\xa5" * 16
        cpu.mem_write(fixedlayout.ROOT_VA, bytes(8))
        assert _write(cpu, entry, 0, end) == b"\xa5" * 16
        cpu.mem_write(
            fixedlayout.ROOT_VA, struct.pack("<II", fixedlayout.DATA_START, fixedlayout.DATA_BYTES)
        )
        for style in (0, 1, 16, 20, 255, 254 - slots, 0xFFFFFFFF):
            cpu.mem_write(FRAME + 0x120, struct.pack("<I", style))
            assert _write(cpu, entry, 0, end) == b"\xa5" * 16
        cpu.mem_write(FRAME + 0x120, struct.pack("<I", 249))
        cpu.mem_write(fixedlayout.DATA_START + 8, bytes(4))
        assert _write(cpu, entry, 0, end) == b"\xa5" * 16
        cpu.mem_write(fixedlayout.DATA_START + 8, struct.pack("<I", (1 << slots) - 1))


@pytest.mark.parametrize("address", [JPEG, RAW, 0x4716C2, 0xB0C468])
def test_unknown_writer_layout_is_rejected(address):
    cp = bytearray(_synthetic(12, True))
    cp[address - BASE] ^= 1
    with pytest.raises(ValueError, match="Native"):
        _writer().build(cp, 1016)
