"""Run the production icon preparer for every configured slot on local fixtures."""
import os
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import unittest


HARNESS = r'''
#define _GNU_SOURCE
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>
#define API_MENU_ICONS 1
enum { LOOK_SLOT_COUNT = TEST_SLOT_COUNT };
static const char *root, *error;
static const char *icon_names[] = {"G0", "G1", "P0", "P1"};
static int bad(const char *why) { error=why; return -1; }
static unsigned get32(const unsigned char *p) {
    return (unsigned)p[0]|(unsigned)p[1]<<8|(unsigned)p[2]<<16|(unsigned)p[3]<<24;
}
static void put32(unsigned char *p, uint32_t value) {
    for(unsigned i=0;i<4;i++) p[i]=(unsigned char)(value>>(8*i));
}
static int transfer(int fd,void *data,size_t size,off_t at,int writing) {
    unsigned char *p=data;
    while(size) {
        ssize_t n=writing?pwrite(fd,p,size,at):pread(fd,p,size,at);
        if(n<=0)return bad("fixture-io");
        p+=n;size-=n;at+=n;
    }
    return 0;
}
struct edit { off_t offset; const void *data; size_t size; };
static int replace_ordered(int fd,struct edit *rows,unsigned count) {
    (void)fd;(void)rows;(void)count;return bad("publish-not-under-test");
}
#include "look_icons.h"
int main(int argc,char **argv) {
    if(argc!=2)return 2;
    root=argv[1];unsigned char mask[I_MASK_BYTES];memset(mask,255,sizeof mask);
    for(unsigned slot=1;slot<=LOOK_SLOT_COUNT;slot++) {
        icon_masks=mask;
        if(icons_prepare(slot)) {
            fprintf(stderr,"slot=%u error=%s\n",slot,error);return 3;
        }
        for(unsigned bank=0;bank<4;bank++) {
            struct icon_bank *v=&icon_banks[bank];unsigned group=bank&1;
            if(v->count!=(group?1:3))return 4;
            for(unsigned image=0;image<v->count;image++) {
                int compact=group||image==2;
                unsigned n=compact?3840:5600,stride=compact?64:80;
                unsigned ox=compact?22:27,oy=compact?8:10;
                unsigned width=compact?22:26,height=compact?16:19;
                unsigned shade=group?0xaaaf:image==0?0xffff:image==1?0xd63f:0xa51f;
                unsigned char raw[5600];
                size_t start=v->windows[image]-12+4+get32(v->window_after[image]+4);
                size_t size=get32(v->window_after[image]);
                if(start<v->size||start+size>v->length)return 5;
                if(i_decode(v->after+start-v->size,size,raw,n))return 6;
                for(unsigned pixel=0;pixel<n/2;pixel++) {
                    unsigned x=pixel%stride,y=pixel/stride;
                    unsigned wanted=x>=ox&&x<ox+width&&y>=oy&&y<oy+height?shade:0;
                    if(i_u16(raw+2*pixel)!=wanted)return 7;
                }
            }
        }
        /* Each case models a fresh one-shot command invocation. */
        icons_close();memset(icon_banks,0,sizeof icon_banks);icon_growth=0;icon_masks=NULL;
    }
    unsigned rejected[]={0,LOOK_SLOT_COUNT+1};
    for(unsigned i=0;i<2;i++) {
        icon_masks=mask;error=NULL;
        if(!icons_prepare(rejected[i])||!error||strcmp(error,"icon-slot"))return 8;
        icons_close();memset(icon_banks,0,sizeof icon_banks);icon_growth=0;icon_masks=NULL;
    }
    printf("slots=%u banks=%u rejected=2\n",LOOK_SLOT_COUNT,4*LOOK_SLOT_COUNT);
    return 0;
}
'''


def literal_image(size):
    result = bytearray()
    for start in range(0, size, 4096):
        count = min(4096, size - start)
        result.append(0xf0)
        for pos in range(0, count, 8):
            length = min(8, count - pos)
            result.append(0 if length == 8 else 1 << length)
            result.extend(bytes(length))
            if length < 8:
                result.extend(bytes(2))
        if count % 8 == 0:
            result.extend(b'\x01\x00\x00')
    return bytes(result)


def fixture_bank(slots, group):
    records = []
    for slot in range(1, slots + 1):
        if group:
            records.append((0x13a3 + slot - 1 if slot <= 6 else 0x1ec8 + slot - 7, True))
        elif slot <= 6:
            records.extend(((0x6c5 + slot - 1, False), (0x8ef + 13 * (slot - 1), False),
                            (0x181a + 13 * (slot - 1), True)))
        else:
            first = 0x1ea4 + 3 * (slot - 7)
            records.extend(((first, False), (first + 1, False), (first + 2, True)))
    count = max(index for index, _ in records) + 1
    rounded = (count + 1) & ~1
    base = 16 + 2 * rounded
    result = bytearray(base + 20 * len(records))
    result[:16] = struct.pack('<8sHHI', b'uxd\x07\0\0\0\0', 8, group, count | (rounded << 12))
    result[16:base] = b'\xff' * (base - 16)
    streams = {}
    for compact in (False, True):
        encoded = literal_image(3840 if compact else 5600)
        streams[compact] = (len(result), len(encoded))
        result.extend(encoded)
    for number, (index, compact) in enumerate(records):
        at = base + 20 * number
        start, size = streams[compact]
        struct.pack_into('<H', result, 16 + 2 * index, (at - base) // 4)
        struct.pack_into('<IIHHII', result, at, 0x1a000000 + group * 8192 + index, 0xc0000000,
                         58 if compact else 70, 30 if compact else 35, size, start - at - 4)
    result.extend(bytes((-len(result)) % 4))
    return bytes(result)


class NativeIconSlotsTest(unittest.TestCase):
    def test_all_configured_slots_and_capacity_boundaries(self):
        header = Path(os.environ.get('A7C2_ICON_TEST_HEADER') or
                      Path(__file__).resolve().parents[2] / 'src/camera_api/look_icons.h')
        windows = os.name == 'nt'
        compiler = 'cc' if windows else shutil.which('cc')
        if not compiler:
            self.skipTest('A POSIX C compiler is required')
        prefix = ['wsl.exe', '--exec'] if windows else []

        def native(path):
            path = Path(path).resolve()
            return '/mnt/' + path.drive[0].lower() + path.as_posix()[2:] if windows else str(path)

        with tempfile.TemporaryDirectory(prefix='a7c2-icon-slots-') as directory:
            work = Path(directory)
            source = work / 'icons.c'
            source.write_text(HARNESS, encoding='utf-8')
            for slots in (6, 12, 18):
                with self.subTest(slots=slots):
                    tree = work / str(slots)
                    assets = tree / 'usr/share/app'
                    assets.mkdir(parents=True)
                    originals = {}
                    for index, name in enumerate(('G0', 'G1', 'P0', 'P1')):
                        originals[name] = fixture_bank(slots, index & 1)
                        (assets / name).write_bytes(originals[name])
                    binary = work / f'icons-{slots}'
                    subprocess.run(prefix + [compiler, '-std=c11', '-O2', f'-DTEST_SLOT_COUNT={slots}',
                                   '-I', native(header.parent), native(source), '-o', native(binary)],
                                   check=True, capture_output=True, text=True, timeout=45)
                    result = subprocess.run(prefix + [native(binary), native(tree)],
                                            capture_output=True, text=True, timeout=45)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(result.stdout.strip(), f'slots={slots} banks={slots * 4} rejected=2')
                    for name, content in originals.items():
                        self.assertEqual((assets / name).read_bytes(), content)


if __name__ == '__main__':
    unittest.main()
