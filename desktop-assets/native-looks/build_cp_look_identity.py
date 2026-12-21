"""Write captured look text at the original CP B020/SR2 buffers.

This composes an offline CP component; it never opens USB or publishes it.
The resident path uses its existing per-Frame binding. The public cold-load
profile resolves the frame's captured style against its boot-only color image.
Disk edits take effect on the next cold load. Neither path reads the menu.
"""
import struct
from keystone import Ks,KS_ARCH_ARM,KS_MODE_THUMB

BASE=0x108000
CODE=0x2700000
SOURCE=0xa400
SOURCE_END=0x20000


def fixed_id_source():
    """The native constructor copies source+0x964 to header+0x100.
    Metadata +8 points at that header. The ID is in the same immutable cold
    image as the color record. This reader is unsuitable for live bank swaps.
    """
    from looktool import fixedbank as bank
    from looktool.fixedlayout import ROOT_VA, DATA_START, DATA_BYTES, MAX_LOOK_SLOTS
    def literal(reg,value):
        return f'movw {reg},#{value&65535};movt {reg},#{value>>16};'
    return (
        'ldr r0,[r0,#8];cmp r0,#0;beq native;tst r0,#3;bne native;'
        'ldr.w r2,[r0,#0x100];cmp r2,#254;bhi native;cmp r2,#249;blo extra;'
        'subs r2,#249;b slot;extra:rsb.w r2,r2,#254;'
        f'cmp r2,#{MAX_LOOK_SLOTS};bhs native;slot:'
        +literal('r0',ROOT_VA)+'ldr r3,[r0,#4];'+literal('r4',DATA_BYTES)+
        'cmp r3,r4;bne native;ldr r0,[r0];'+literal('r4',DATA_START)+
        'cmp r0,r4;bne native;ldr r3,[r0,#4];cmp r2,r3;bhs native;'
        f'cmp r3,#{MAX_LOOK_SLOTS};bhi native;'
        'ldr r3,[r0,#8];lsrs r3,r3,r2;lsls r3,r3,#31;beq native;'
        +literal('r3',bank.SLOT_STRIDE)+'ldr r4,[r0,#12];cmp r3,r4;bne native;'
        'mla r0,r2,r3,r0;'+literal('r3',bank.SLOTS_OFFSET+bank.ID_OFFSET)+
        'ldr r0,[r0,r3];cmp r0,#0;beq native;'
        'mov r2,r0;check: uxtb r3,r2;subs r4,r3,#48;cmp r4,#9;bls valid;'
        'subs r4,r3,#65;cmp r4,#25;bhi native;valid:lsrs r2,r2,#8;bne check;'
    )


def build(cp,code_bytes,read_id=None,parameters=0x2700424):
    from looktool.fixedbank import copy_length_edits,startup_copies
    cp=bytes(cp);target=bytearray(cp)
    thumb=Ks(KS_ARCH_ARM,KS_MODE_THUMB)
    def asm(text,at):return bytes(thumb.asm(text,at)[0])
    def call(at):return f'movw r12,#{at&65535};movt r12,#{at>>16};blx r12;'
    def jump(at,label):return f'ldr.w pc,{label};.align 2;{label}:.word {at|1};'
    from looktool.fixedregion import SOURCE_CODE_START
    if SOURCE_CODE_START!=SOURCE:
        raise ValueError('Unexpected CP code source')
    if read_id is None:
        # Both the frame constructor and the metadata writer must match the
        # native C2 layout before dereferencing a captured header.
        for va,expected in ((0x4716c2,'d1f86429c0f80021'),(0xb0c468,'65f520f0')):
            original=bytes.fromhex(expected)
            if cp[va-BASE:va-BASE+len(original)]!=original:
                raise ValueError('Native frame style layout differs')
    patches=[];helpers={};cursor=(code_bytes+3)&~3
    for name,entry,continuation,native_return,native,frame_source,destination in (
        ('B020',0x250e56,0x250ef2,0x250e60,'ldr r0,[r5];ldrb.w r2,[r0,#0x3f];ldr r0,[sp,#16];cmp r2,#0x14',
         'ldr r0,[r5];ldr r4,[r0,#8];sub.w r4,r4,#0x20;', 'ldr r1,[sp,#56];'),
        ('SR2',0x251e0c,0x251e8a,0x251e14,'ldrb.w r2,[r1,#0x3f];add.w r0,r0,#0xff0',
         'ldr r4,[r1,#8];sub.w r4,r4,#0x20;', 'ldr r1,[sp,#8];addw r1,r1,#0xff0;')):
        if read_id is None and name=='B020':
            # Stock 2.01 uses SUBS here. FL2/FL3 replaces it with CMP and
            # supplies a different continuation. Replay the exact predecessor.
            stock=native.rsplit(';',1)[0]+';subs r1,r2,#1'
            if cp[entry-BASE:entry-BASE+10]==asm(stock,entry):
                native=stock
        if read_id is None:
            load=('ldr r0,[r5];' if name=='B020' else 'mov r0,r1;')+fixed_id_source()
        else:
            load=(frame_source+call(parameters)+'mov r1,r4;mov r2,sp;'+call(read_id)+
                  'cmp r0,#0;beq native;ldr r0,[sp];')
        at=CODE+cursor
        helper=asm('push.w {r0,r1,r2,r3,r4,r5,r6,lr};mrs r6,apsr;sub sp,#8;'+
           load+destination+
           'str r0,[r1];movs r2,#0;str r2,[r1,#4];str r2,[r1,#8];str r2,[r1,#12];'+
           'msr APSR_nzcvq,r6;add sp,#8;pop.w {r0,r1,r2,r3,r4,r5,r6,lr};'+
           jump(continuation,'custom_return')+'native:msr APSR_nzcvq,r6;add sp,#8;'+
           'pop.w {r0,r1,r2,r3,r4,r5,r6,lr};'+native+';'+jump(native_return,'native_return'),at)
        old=asm(native,entry)
        if cp[entry-BASE:entry-BASE+len(old)]!=old:raise ValueError('Native '+name+' writer changed')
        branch=asm(('ldr.w pc,[pc,#4];nop;.word ' if entry&3 else 'ldr.w pc,[pc,#0];.word ')+str(at|1),entry)
        if len(branch)!=len(old):raise ValueError('Native writer window length differs')
        file=SOURCE+cursor
        if file+len(helper)>SOURCE_END:raise ValueError('ID writer exceeds retained source-code extent')
        # Ownership is the named fixed-code source remainder after its actual
        # boot-copy extent. Do not search the firmware for arbitrary zero holes.
        if any(cp[file:file+len(helper)]):raise ValueError('Retained code remainder has another occupant')
        for pos,after,label in [(file,helper,name+'_text'),(entry-BASE,branch,name+'_entry')]:
            patches.append(dict(name=label,offset=pos,before=cp[pos:pos+len(after)].hex(),after=after.hex()))
            target[pos:pos+len(after)]=after
        helpers[name]=dict(address=at,bytes=len(helper),native_entry=entry)
        cursor=(cursor+len(helper)+3)&~3
    copies=[row for row in startup_copies(cp)if row['destination']==CODE]
    if len(copies)!=1 or copies[0]['bytes']!=code_bytes or copies[0]['source']!=SOURCE:
        raise ValueError('Unexpected photo writer copy extent')
    for pos,after in copy_length_edits(copies[0],cursor):
        patches.append(dict(name='code_copy_length',offset=pos,before=cp[pos:pos+4].hex(),after=after.hex()))
        target[pos:pos+4]=after
    inverse=bytearray(target)
    for p in reversed(patches):inverse[p['offset']:p['offset']+len(bytes.fromhex(p['before']))]=bytes.fromhex(p['before'])
    if inverse!=cp:raise ValueError('Photo writer inverse differs')
    return bytes(target),dict(code_bytes=cursor,helpers=helpers,patches=patches,
        camera_io=False,captured_frame_reader=read_id,
        identity_source="frame_binding" if read_id is not None else "captured_style_cold_bank",source_file_size_unchanged=len(target)==len(cp),
        native_factory_path_preserved=True,exact_inverse=True)
