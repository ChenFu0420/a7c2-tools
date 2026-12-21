"""Offline execution of composed CP writers, MPR parser and 14 playback labels."""

from io import BytesIO
from pathlib import Path
import json, struct, sys
import unicorn as uc
from unicorn import arm_const as R, arm64_const as A
from elftools.elf.elffile import ELFFile

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "src/looks"), str(ROOT / "desktop-assets/native-looks")]
from looktool import fixedbank
import build_ap_playback_identity as display
from build_mpr_look_identity import HOOK

BASE, FRAME, SOURCE, META, DEST, STACK, STOP = (
    0x108000,
    0x3100000,
    0x3110000,
    0x3120000,
    0x3130000,
    0x3200000,
    0x3300000,
)
HEAP, STK = 0x14000000, 0x14100000


def put(u, at, v):
    u.mem_write(at, struct.pack("<I", v))


def word(u, at):
    return int.from_bytes(u.mem_read(at, 4), "little")


def image(raw):
    elf = ELFFile(BytesIO(raw))
    u = uc.Uc(uc.UC_ARCH_ARM64, uc.UC_MODE_ARM)
    loads = [p for p in elf.iter_segments() if p["p_type"] == "PT_LOAD"]
    u.mem_map(0, (max(p["p_vaddr"] + p["p_memsz"] for p in loads) + 4095) & ~4095)
    for p in loads:
        u.mem_write(p["p_vaddr"], p.data())
    u.mem_map(HEAP, 0x110000)
    return u


def cp_run(folder, report):
    raw = (folder / "cpapp-b.bin").read_bytes()
    before = (folder / "source-cp.bin").read_bytes()
    fixedbank.check_startup(raw)
    u = uc.Uc(uc.UC_ARCH_ARM, uc.UC_MODE_ARM)
    u.mem_map(0x100000, 0x3F00000)
    u.mem_write(BASE, raw)

    def stub(cpu, pc, n, _):
        cpu.reg_write(R.UC_ARM_REG_R0, 0)
        cpu.reg_write(R.UC_ARM_REG_PC, cpu.reg_read(R.UC_ARM_REG_LR))

    for pc in (0x108974, 0x5F267C, 0xB0F356):
        u.hook_add(uc.UC_HOOK_CODE, stub, begin=pc, end=pc)

    def go(start, end=STOP):
        u.reg_write(R.UC_ARM_REG_SP, STACK)
        u.reg_write(R.UC_ARM_REG_LR, STOP)
        try:
            u.emu_start(start, end, count=6000000)
        except Exception:
            print("CP", hex(start), hex(u.reg_read(R.UC_ARM_REG_PC)))
            raise
        assert u.reg_read(R.UC_ARM_REG_PC) == end

    go(0x1083A0, 0x1083A4)
    for row in fixedbank.startup_copies(raw):
        start, n = row["source"], row["bytes"]
        assert u.mem_read(row["destination"], n) == raw[start : start + n]
    bank = fixedbank.parse(fixedbank.extract_cp(raw))
    assert bank["count"] == report["slots"]
    rows = []
    for style, identity in [(0, None), (1, None), (16, None), (20, None), (255, None)] + [
        (249 + i if i < 6 else 254 - i, v) for i, v in enumerate(bank["ids"])
    ]:
        source = SOURCE + 0x100
        put(u, source + 0x964, style)
        u.reg_write(R.UC_ARM_REG_R0, FRAME + 0x20)
        u.reg_write(R.UC_ARM_REG_R1, source)
        go(0xB0C469, 0xB0C46C)
        assert word(u, FRAME + 0x120) == style
        u.reg_write(R.UC_ARM_REG_R9, META)
        u.reg_write(R.UC_ARM_REG_R10, FRAME + 0x20)
        u.reg_write(R.UC_ARM_REG_R1, 0)
        go(0x24F0BD, 0x24F0C6)
        assert word(u, META + 8) == FRAME + 0x20
        put(u, source + 0x964, 250 if style != 250 else 249)
        put(u, META + 0x100, META)
        u.mem_write(META + 0x3F, bytes([style]))
        pair = []
        for entry, end, length in ((0x250E56, 0x250EF2, 10), (0x251E0C, 0x251E8A, 8)):

            def write(src):
                u.mem_write(entry, src[entry - BASE : entry - BASE + length])
                u.ctl_remove_cache(entry, entry + length)
                u.mem_write(DEST - 4, b"\xa5" * 24)
                put(u, STACK + 16, DEST)
                u.reg_write(R.UC_ARM_REG_R5, META + 0x100)
                u.reg_write(R.UC_ARM_REG_R0, DEST - 0xFF0)
                u.reg_write(R.UC_ARM_REG_R1, META)
                go(entry | 1, end)
                assert u.reg_read(R.UC_ARM_REG_SP) == STACK
                data = bytes(u.mem_read(DEST - 4, 24))
                assert data[:4] == data[-4:] == b"\xa5" * 4
                return data[4:20]

            actual = write(raw)
            if identity:
                assert actual == identity.encode().ljust(16, b"\0"), (style, identity, hex(entry), actual)
            else:
                assert actual == write(before), (style, hex(entry), actual)
            pair.append(actual)
        if identity:
            assert pair[0] == pair[1]
        rows.append((style, identity, pair[0]))
    return rows


def playback(folder, rep, cases):
    u = image((folder / "libmpr.so").read_bytes())
    src = HEAP + 0x100
    cam = HEAP + 0x300

    def tag(cpu, pc, n, _):
        assert cpu.reg_read(A.UC_ARM64_REG_W1) == 0xB020
        cpu.reg_write(A.UC_ARM64_REG_X0, src)
        cpu.reg_write(A.UC_ARM64_REG_PC, cpu.reg_read(A.UC_ARM64_REG_LR))

    u.hook_add(uc.UC_HOOK_CODE, tag, begin=0xC7674, end=0xC7674)

    def decode(data, b029, valid):
        u.mem_write(src, data.ljust(16, b"\0"))
        put(u, cam + 0x1E4, b029)
        put(u, cam + 0x1E0, valid)
        u.reg_write(A.UC_ARM64_REG_SP, STK)
        u.reg_write(A.UC_ARM64_REG_X19, cam)
        u.emu_start(HOOK, HOOK + 4, count=900)
        assert u.reg_read(A.UC_ARM64_REG_PC) == HOOK + 4
        return bytes(u.mem_read(cam + 0x1E0, 8))

    ap = image((folder / "appFw.so").read_bytes())
    scene, table, desc, icon, snap = HEAP, HEAP + 0x3000, HEAP + 0x6000, HEAP + 0x7000, HEAP + 0x9000
    seen = []

    def output(cpu, pc, n, _):
        if pc == display.ORIGINAL_CONVERTER:
            seen.append(None)
            cpu.emu_stop()
            return
        if pc == 0x17AFF40:
            seen.append(bytes(cpu.mem_read(cpu.reg_read(A.UC_ARM64_REG_X1), 5)).split(b"\0")[0])
        cpu.reg_write(A.UC_ARM64_REG_PC, cpu.reg_read(A.UC_ARM64_REG_LR))

    for entry in (0x183BC74, 0x17AFF40, display.ORIGINAL_CONVERTER):
        ap.hook_add(uc.UC_HOOK_CODE, output, begin=entry, end=entry)
    labels = [(v, decode(data, 0, 1)) for style, v, data in cases if v]
    labels.extend(
        [
            (None, bytes(8)),
            (None, decode(b"FL2", 20, 1)),
            (None, decode(b"Standard", 1, 1)),
            (None, decode(b"BAD!", 0, 1)),
            ("FL2", decode(b"FL2", 0, 1)),
            ("5207", decode(b"5207", 0, 1)),
        ]
    )
    scenes = rep["AP_playback"]["scenes"]
    assert len(scenes) == 14
    for spec in scenes:
        ap.mem_write(scene + spec["param_member"], struct.pack("<Q", table))
        ap.mem_write(table + spec["text_index"] * 16 + 8, struct.pack("<Q", desc))
        for mode in (0, 1):
            put(ap, snap + 0x4360, mode)
            for label, field in labels:
                ap.mem_write(snap + (0x2F10 if mode else 0xD60), field)
                ap.mem_write(desc, bytes(0x100))
                ap.reg_write(A.UC_ARM64_REG_SP, STK)
                ap.reg_write(A.UC_ARM64_REG_X19, scene)
                ap.reg_write(A.UC_ARM64_REG_X1, icon)
                ap.reg_write(A.UC_ARM64_REG_X3, snap)
                prior = len(seen)
                call = spec["call"]
                ap.emu_start(call, call + 4, count=1500)
                assert len(seen) == prior + 1 and seen[-1] == (label.encode() if label else None), (
                    spec["call"],
                    label,
                    field,
                    seen[-1:],
                )
                if label:
                    assert word(ap, desc + 0x30) == display.TEXT_TEMPLATE
                    assert word(ap, desc + 0x44) in [row[0] for row in display.FONT_STYLES]
                    assert word(ap, icon + 0x3C) == 0xFFFFFFFF
    return len(seen)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit("Supply at least one composed look-identity directory")
    for value in sys.argv[1:]:
        folder = Path(value)
        report = json.loads((folder / "composition.private.json").read_text(encoding="utf8"))
        rows = cp_run(folder, report)
        total = playback(folder, report, rows)
        print(
            folder.parent.name,
            "CP:",
            len(rows) * 2,
            "scene calls:",
            total,
            "ids:",
            [v for _, v, _ in rows if v],
            flush=True,
        )
