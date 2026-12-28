#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Offline tests for tools/release-lenovo.py. Nothing is built, signed with the release key or published.

    python3 tools/test_release_lenovo.py
"""
import gzip
import hashlib
import importlib.util
import io
import os
import struct
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.dont_write_bytecode = True
import techo5lib  # noqa: E402

_spec = importlib.util.spec_from_file_location('release_lenovo', os.path.join(HERE, 'release-lenovo.py'))
rel = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rel)

V = 'v1.2.3'


def elf64(machine=183, segment=1):
    head = bytearray(64)
    head[:5] = b'\x7fELF\x02'
    struct.pack_into('<H', head, 18, machine)
    struct.pack_into('<Q', head, 32, 64)
    struct.pack_into('<HH', head, 54, 56, 1)
    return bytes(head) + struct.pack('<I', segment) + bytes(52) + b''.join(rel.FFMPEG64_MARKS)


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = tmp.name

    def write(self, name, data):
        path = os.path.join(self.d, name)
        with open(path, 'wb') as f:
            f.write(data)
        return path

    def refused(self, why, fn, *args):
        with self.assertRaises(techo5lib.Fail) as e:
            fn(*args)
        self.assertIn(why, str(e.exception))


class Rootfs(Case):
    def setUp(self):
        super().setUp()
        self.boot, self.daemon = self.write('boot.img', b'kernel'), self.write('echod-arm', b'daemon')
        kernel = 'usr/share/techo5/kernel/boot-thinksmart.img'
        self.files = {
            'etc/techo5/device.conf': b'A=1\nT5_BOARD=thinksmart\n',
            'etc/techo5-release': b'techo5 rootfs v1.2.3 built now, daemon echod version v1.2.3 (abc, now)\n',
            kernel: b'kernel', kernel + '.sha256': hashlib.sha256(b'kernel').hexdigest().encode() + b'  x\n',
            'usr/local/bin/techo5': b'daemon', 'usr/local/bin/techo5-ffmpeg64': elf64(),
            'usr/local/bin/tailscaled': b'tail', 'usr/share/licenses/tailscale/LICENSE': b'l',
            'lib/firmware/regulatory.db': b'r',
        }
        for n in ('ffmpeg', 'aec', 'librespot', 'shairport-sync', 'nqptp'):
            self.files['usr/local/bin/techo5-' + n] = b'x'

    def check(self, version=V, **_):
        path = os.path.join(self.d, 'rootfs.tar.gz')
        with tarfile.open(path, 'w:gz') as t:
            for name, data in self.files.items():
                m = tarfile.TarInfo('./' + name)
                m.size = len(data)
                t.addfile(m, io.BytesIO(data))
        return rel.check_rootfs(path, version, self.boot, self.daemon)

    def test_a_good_one(self):
        self.assertEqual(self.check(), b'tail')

    def test_what_is_refused(self):
        for name, data, why in (
                ('vendor/lib/x.so', b'x', 'vendor tree'),
                ('lib/modules/7/x.ko', b'x', 'modules or firmware'),
                ('lib/firmware/board-2.bin', b'x', 'modules or firmware'),
                ('etc/techo5/device.conf', b'T5_BOARD=skylight\n', "not a ThinkSmart View's"),
                ('etc/techo5-release', b'techo5 rootfs v1.2.4 built now, daemon echod version v1.2.4 (a)\n', 'not v1.2.3'),
                ('usr/share/techo5/kernel/boot-thinksmart.img', b'other', 'another kernel'),
                ('usr/local/bin/techo5', b'other', 'another usr/local/bin/techo5'),
                ('usr/local/bin/techo5-ffmpeg64', elf64(machine=40), 'static aarch64'),
                ('usr/local/bin/techo5-ffmpeg64', elf64(segment=3), 'static aarch64'),
                ('usr/local/bin/techo5-ffmpeg64', elf64()[:80], 'static aarch64'),
                ('usr/local/bin/techo5-ffmpeg64', elf64()[:-10], 'without H.265'),
                ('usr/local/bin/techo5-gpu', b'x', 'does not')):
            with self.subTest(name, why=why):
                before = dict(self.files)
                self.files[name] = data
                self.refused(why, self.check)
                self.files = before

    def test_what_must_be_there(self):
        for name in list(self.files):
            if name == 'lib/firmware/regulatory.db':
                continue
            with self.subTest(name):
                before = dict(self.files)
                del self.files[name]
                self.refused('has no ' + name, self.check)
                self.files = before


class System(Case):
    """A small image stands in: the sizes are taken from the installer module given."""

    class Installer:
        SYSTEM1, SYSTEM2, SYSTEM_SECTORS, STORE_LABEL = (1, 7), (8, 24), 32, b'techo5-store'

    def image(self, boot, version=V, label=b'techo5-store', size=32):
        d = bytearray(32 * 512)
        for i, p in enumerate((self.Installer.SYSTEM1, self.Installer.SYSTEM2)):
            struct.pack_into('<4xB3xII', d, 446 + 16 * i, 0x83, *p)
        d[510:512] = b'\x55\xaa'
        sb = 8 * 512 + 1024
        d[sb + 56:sb + 58] = b'\x53\xef'
        d[sb + 120:sb + 120 + len(label)] = label
        text = ('%s  boot-thinksmart.img\ntecho5 rootfs %s built ' % (hashlib.sha256(boot).hexdigest(), version)).encode()
        d[20 * 512:20 * 512 + len(text)] = text
        return self.write('system.img.gz', gzip.compress(bytes(d[:size * 512])))

    def test_it(self):
        boot = self.write('boot.img', b'kernel')
        rel.check_system(self.image(b'kernel'), V, boot, self.Installer)
        for kw, why in (({'boot': b'other'}, 'boot-thinksmart.img'), ({'boot': b'kernel', 'version': 'v1.2.4'}, 'techo5 rootfs v1.2.3'),
                        ({'boot': b'kernel', 'label': b'other'}, 'not a ThinkSmart View system image'),
                        ({'boot': b'kernel', 'size': 31}, 'not a ThinkSmart View system image')):
            with self.subTest(kw):
                self.refused(why, rel.check_system, self.image(**kw), V, boot, self.Installer)


class Files(Case):
    def test_six_files_one_of_each(self):
        names = rel.asset_names(V, '7.1.3', '23.1')
        for n in names.values():
            self.write(n, b'x')
        self.write('SHA256SUMS', b'x')
        self.assertEqual({k: os.path.basename(p) for k, p in rel.find_images(self.d, V).items()}, names)
        second = self.write(rel.asset_names(V, '7.1.4')['ksrc'], b'x')
        self.refused('has 2 linux-', rel.find_images, self.d, V)
        os.remove(second)
        self.write(names['lk2nd'], b'')
        self.refused('is empty', rel.find_images, self.d, V)
        os.remove(os.path.join(self.d, names['lk2nd']))
        self.refused('has no techo5-lk2nd', rel.find_images, self.d, V)

    def test_the_names_the_installer_downloads(self):
        i, names = rel.install_thinksmart(), rel.asset_names(V)
        self.assertEqual((names['system'], names['lk2nd']), (i.system_name(V), i.lk2nd_name(V)))
        self.assertEqual(i.REPO, rel.REPO)


class Main(Case):
    """main() with the checks stood in for: what is signed, and that only --publish publishes."""

    def run_main(self, *more, version=V, signed=True, tag='head', dirty=''):
        images = os.path.join(self.d, 'images')
        os.makedirs(images, exist_ok=True)
        for n in rel.asset_names(V, '7.1.3', '23.1').values():
            self.write(os.path.join('images', n), n.encode())
        self.ran = []

        def run(cmd, **kw):
            self.ran.append(cmd)
            if 'run' in cmd[:2] and './cmd/mkmanifest' in cmd:
                out = cmd[cmd.index('-out') + 1]
                for p, data in ((out, b'{}'), (out + '.sig', b's')):
                    with open(p, 'wb') as f:
                        f.write(data)
            out = ''
            if cmd[:3] == ['gh', 'release', 'view']:
                names = [os.path.basename(x) for x in self.ran[-2] if os.path.isfile(x)]
                out = '{"assets": [%s]}' % ', '.join('{"name": "%s"}' % n for n in names)
            elif 'refs/tags/%s^{commit}' % V in cmd:
                out = tag
            return mock.Mock(returncode=0, stdout=out)

        def verify(raw, sig):
            if not signed:
                raise techo5lib.Fail('not the release key')
        argv = ['--version', version, '--images', images, '--daemon', self.write('d', b'daemon'),
                '--third-party-sources', self.write('s', b'src'), '--notes-file', self.write('n', b'Notes\n'),
                '--sign-key', self.write('k', b'key')] + list(more)
        fake = {'pinned': lambda: (V, 'c'), 'techo5_tree': lambda g, c: self.d, 'ROOT': self.d, 'verify_manifest': verify,
                'check_kernel': lambda *x: '7.1.3', 'check_rootfs': lambda *x: b'', 'check_tailscale': lambda *x: None,
                'check_image': lambda *x: None, 'check_system': lambda *x: None, 'check_lk2nd_source': lambda *x: '23.1',
                'install_thinksmart': mock.Mock, 'git': lambda f, *x: dirty if x[0] == 'status' else 'head'}
        with mock.patch.multiple(rel, **fake), mock.patch.object(rel.subprocess, 'run', run), \
                mock.patch('sys.stdout', io.StringIO()):
            rel.main(argv)

    def published(self):
        return [c for c in self.ran if c[:3] == ['gh', 'release', 'create']]

    def test_a_dry_run_publishes_nothing(self):
        self.run_main()
        self.assertEqual(self.published(), [])
        mk = next(c for c in self.ran if './cmd/mkmanifest' in c)
        self.assertIn('https://github.com/HuskerMinion/techo5-lenovo/releases/download/' + V, mk)
        self.assertTrue(mk[mk.index('-rootfs') + 1].startswith('arm-thinksmart='))
        self.assertEqual(mk.count('-asset'), 3)
        with open(os.path.join(self.d, 'bin', 'release', V, 'SHA256SUMS')) as f:
            self.assertEqual(len(f.read().splitlines()), 10)
        self.run_main(signed=False)  # a throwaway key is fine for a dry run

    def test_publish(self):
        self.run_main('--publish')
        cmd, = self.published()
        self.assertEqual(sum(os.path.isfile(x) for x in cmd), 11)
        self.assertIn('--verify-tag', cmd)
        self.assertNotIn('--prerelease', cmd)
        self.run_main('--publish', '--prerelease')
        self.assertIn('--prerelease', self.published()[0])

    def test_what_stops_it(self):
        for kw, why in (({'version': 'v1.2.4'}, 'the two numbers are always the same'), ({'signed': False}, 'not the release key'),
                        ({'tag': 'other'}, 'not at tag'), ({'dirty': ' M x'}, 'has changes')):
            with self.subTest(kw):
                with self.assertRaises(techo5lib.Fail) as e:
                    self.run_main('--publish', **kw)
                self.assertIn(why, str(e.exception))
                self.assertEqual(self.published(), [])


if __name__ == '__main__':
    unittest.main()
