#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Check, sign and publish a TECHO5 Lenovo release. Only the maintainer has the signing key.

    python3 tools/release-lenovo.py --version vX.Y.Z --images <release-images.sh --out> \\
        --daemon <echod-arm> --third-party-sources <archive> --notes-file <file> --sign-key <key> [--publish]

Without --publish it does everything but publish, and leaves the release's files in bin/release/<version>.

The version is the one of the techo5 release this repository builds with (TECHO5_VERSION), so a ThinkSmart View
that moves from one repository's releases to the other's never sees an older number.

What a release holds:
  echod-arm                                             the daemon in the images, as techo5's CI built it
  manifest.json, manifest.json.sig                      versions, addresses, sizes and SHA-256 of what is
                                                        installed (techo5's cmd/mkmanifest), signed
  techo5-rootfs-thinksmart-<version>.tar.gz             the ThinkSmart View's root filesystem, for updates
  techo5-boot-thinksmart-<version>.img                  the kernel in it
  techo5-system-thinksmart-<version>.img.gz             the image for a new unit
  techo5-lk2nd-thinksmart-<version>.img                 its boot loader
  linux-<kver>-techo5-thinksmart-<version>-source.tar.xz, lk2nd-<tag>-techo5-thinksmart-<version>-source.tar.gz,
  techo5-third-party-sources-<version>.tar.gz           their sources, for the GPL and the other licenses
  SHA256SUMS                                            for checking a download by hand; nothing signs it

techo5's own release comes after this one: the list it signs points ThinkSmart Views to the root filesystem here.
Windows, Linux and macOS alike; needs Python 3, git, gh and Go.
"""
import argparse
import getpass
import gzip
import hashlib
import importlib.util
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tarfile
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
from techo5lib import Fail, fail, note, run_main, step, verify_manifest  # noqa: E402

REPO = 'HuskerMinion/techo5-lenovo'
TECHO5 = 'HuskerMinion/techo5'
KERNEL = os.path.join(HERE, 'linux', 'thinksmart', 'kernel')
VERSION_RE = r'v\d+\.\d+\.\d+(-[0-9A-Za-z.]+)?'
# The unit's own firmware, which is Qualcomm's and Lenovo's: each unit makes it from its own partitions.
UNIT_FIRMWARE = ('firmware-sdio-6.bin', 'board-2.bin', 'rampatch_00150100.bin', 'nvm_00150100.bin', 'a506_zap.mdt',
                 'tas5728m_dsp_lenovo_cd-18781y.bin')
# What the daemon looks for to know H.265, VP8 and VP9 are in the 64-bit ffmpeg (techo5's feature/video, proc.go).
FFMPEG64_MARKS = (b'Two slices reporting being the first in the same frame',
                  b'Discarding interframe without a prior keyframe!', b'Invalid compressed header size')


def asset_names(version, kver='<kver>', lk2nd='<tag>'):
    """What the release publishes the six files of release-images.sh as."""
    return {
        'rootfs': 'techo5-rootfs-thinksmart-%s.tar.gz' % version,
        'boot': 'techo5-boot-thinksmart-%s.img' % version,
        'ksrc': 'linux-%s-techo5-thinksmart-%s-source.tar.xz' % (kver, version),
        'system': 'techo5-system-thinksmart-%s.img.gz' % version,
        'lk2nd': 'techo5-lk2nd-thinksmart-%s.img' % version,
        'lsrc': 'lk2nd-%s-techo5-thinksmart-%s-source.tar.gz' % (lk2nd, version),
    }


def sha256(f):
    h = hashlib.sha256()
    for chunk in iter(lambda: f.read(4 << 20), b''):
        h.update(chunk)
    return h.hexdigest()


def sha256_file(path):
    with open(path, 'rb') as f:
        return sha256(f)


def output(cmd, **kw):
    r = subprocess.run(cmd, stdout=subprocess.PIPE, text=True, **kw)
    return r.returncode, r.stdout


def git(folder, *args):
    code, out = output(['git', '-C', folder] + list(args))
    if code != 0:
        fail('git %s failed in %s' % (args[0], folder))
    return out.strip()


def pinned():
    """The techo5 release this repository builds with, and its commit."""
    with open(os.path.join(ROOT, 'TECHO5_VERSION'), encoding='ascii') as f:
        version, commit = f.read().split()
    return version, commit


def techo5_tree(given, commit):
    """The folder of that techo5 checkout: the one given, or the one tools/techo5-tree.sh fetches."""
    if not given:
        code, out = output(['bash', os.path.join(HERE, 'techo5-tree.sh')])
        if code != 0:
            fail('no techo5 checkout: see above, or pass --techo5 <folder>')
        given = out.strip()
    if git(given, 'rev-parse', 'HEAD') != commit:
        fail('%s is not at %s, the commit TECHO5_VERSION names' % (given, commit))
    if git(given, 'status', '--porcelain'):
        fail('%s has changes: the manifest and the checks come from the release itself' % given)
    return os.path.abspath(given)


def find_images(folder, version):
    """release-images.sh's six files in its --out folder, by what each is."""
    if not os.path.isdir(folder):
        fail('no folder at %s' % folder)
    found = {}
    for what, name in asset_names(version, '\0', '\0').items():
        want = re.compile(re.escape(name).replace(re.escape('\0'), r'(\d+(?:\.\d+)*)'))
        hits = [n for n in sorted(os.listdir(folder)) if want.fullmatch(n)]
        if len(hits) != 1:
            fail('%s has %s %s, and a release needs one: build all six with tools/linux/thinksmart/release-images.sh'
                 % (folder, len(hits) or 'no', name.replace('\0', '<version>')))
        path = os.path.join(folder, hits[0])
        if not os.path.getsize(path):
            fail('%s is empty' % path)
        found[what] = path
    return found


def static_arm64(data):
    """An ELF64 for AArch64 with no program interpreter: nothing of the 32-bit userspace can be linked to it."""
    if len(data) < 64 or data[:5] != b'\x7fELF\x02' or struct.unpack_from('<H', data, 18)[0] != 183:
        return False
    phoff, = struct.unpack_from('<Q', data, 32)
    phsize, phnum = struct.unpack_from('<HH', data, 54)
    return phoff + phnum * phsize <= len(data) and all(
        struct.unpack_from('<I', data, phoff + i * phsize)[0] != 3 for i in range(phnum))


def check_rootfs(path, version, boot, daemon):
    """The root filesystem is this board's, whole, this version's, and carries nothing that is not ours to publish.
    Returns its tailscaled, for techo5's own check."""
    with tarfile.open(path) as t:
        files = {re.sub(r'^\./', '', m.name): m for m in t}

        def read(name):
            m = files.get(name)
            if not m or not m.isfile():
                fail('%s has no %s' % (path, name))
            return t.extractfile(m).read()

        for name, m in files.items():
            if m.isdir():
                continue
            if name.startswith('vendor/'):
                fail('%s carries a vendor tree (%s)' % (path, name))
            if re.match(r'lib/(modules|firmware)/', name) and name not in ('lib/firmware/regulatory.db',
                                                                           'lib/firmware/regulatory.db.p7s'):
                fail('%s carries kernel modules or firmware (%s)' % (path, name))
        board = [x for x in read('etc/techo5/device.conf').decode().splitlines() if x.startswith('T5_BOARD=')]
        if board[-1:] != ['T5_BOARD=thinksmart']:
            fail("%s is not a ThinkSmart View's root filesystem (device.conf: %s)" % (path, board[-1:] or 'no T5_BOARD'))
        says = read('etc/techo5-release').decode()
        v = re.escape(version)
        if not re.search(r'rootfs %s .*daemon echod version %s ' % (v, v), says, re.S):
            fail("the root filesystem says '%s', not %s" % (says.strip(), version))
        note(says.strip().splitlines()[0])
        want = sha256_file(boot)
        if hashlib.sha256(read('usr/share/techo5/kernel/boot-thinksmart.img')).hexdigest() != want or \
                read('usr/share/techo5/kernel/boot-thinksmart.img.sha256').decode().split()[:1] != [want]:
            fail('%s carries another kernel than %s' % (path, os.path.basename(boot)))
        if hashlib.sha256(read('usr/local/bin/techo5')).hexdigest() != sha256_file(daemon):
            fail('%s carries another usr/local/bin/techo5 than %s' % (path, daemon))
        for name in ('techo5-ffmpeg', 'techo5-aec', 'techo5-librespot', 'techo5-shairport-sync', 'techo5-nqptp'):
            read('usr/local/bin/' + name)
        ffmpeg = read('usr/local/bin/techo5-ffmpeg64')
        if not static_arm64(ffmpeg):
            fail('%s carries a techo5-ffmpeg64 that is not a static aarch64 program' % path)
        for mark in FFMPEG64_MARKS:
            if mark not in ffmpeg:
                fail("%s carries a techo5-ffmpeg64 without H.265, VP8 or VP9 (no '%s')" % (path, mark.decode()))
        for name in ('techo5-jpeg', 'techo5-gpu'):
            if 'usr/local/bin/' + name in files:
                fail("%s carries %s, which the ThinkSmart View's does not" % (path, name))
        read('usr/share/licenses/tailscale/LICENSE')
        return read('usr/local/bin/tailscaled')


def check_kernel(boot, source):
    """The boot image is one lk2nd starts, and the source is what built it. Returns the kernel's version."""
    if subprocess.run([sys.executable, '-I', os.path.join(KERNEL, 'pack.py'), 'check', boot]).returncode != 0:
        fail('%s is not a ThinkSmart View boot image (pack.py check)' % boot)
    cmd = [sys.executable, '-I', os.path.join(KERNEL, 'check-source.py')]
    config = os.path.join(os.path.dirname(boot), 'kernel.config')
    if os.path.isfile(config):  # build.sh's own, beside the image
        cmd += ['--config', config]
    code, out = output(cmd + [source, boot])
    sys.stdout.write(out)
    kver = re.findall(r'^kver (\d+\.\d+\.\d+)$', out, re.M)
    if code != 0 or not kver:
        fail('%s is not the source of %s (check-source.py)' % (source, boot))
    return kver[-1]


def check_system(path, version, boot, installer):
    """The image for a new unit: laid out as the installer wants it, and holding this version and this kernel."""
    want = {('%s  boot-thinksmart.img\n' % sha256_file(boot)).encode(): False,
            ('techo5 rootfs %s built ' % version).encode(): False}
    tail, size = b'', 0
    at = installer.SYSTEM2[0] * 512 + 1024  # the store's superblock
    mbr, store = bytearray(), bytearray()
    with gzip.open(path, 'rb') as f:
        while True:
            chunk = f.read(4 << 20)
            if not chunk:
                break
            mbr += chunk[:512 - len(mbr)]
            store += chunk[max(at + len(store) - size, 0):max(at + 1024 - size, 0)]
            size += len(chunk)
            for w in want:
                want[w] = want[w] or w in tail + chunk
            tail = (tail + chunk)[-256:]
    parts = [struct.unpack_from('<4xB3xII', mbr, 446 + 16 * i)[1:] for i in range(2)] if len(mbr) == 512 else []
    if size != installer.SYSTEM_SECTORS * 512 or mbr[510:512] != b'\x55\xaa' or \
            parts != [installer.SYSTEM1, installer.SYSTEM2] or store[56:58] != b'\x53\xef' or \
            store[120:136].rstrip(b'\0') != installer.STORE_LABEL:
        fail('%s is not a ThinkSmart View system image (mkimage.sh)' % path)
    for w, there in want.items():
        if not there:
            fail("%s does not hold this release: no '%s' in it" % (path, w.decode().strip()))


def check_lk2nd_source(path):
    """lk2nd/build.sh's source archive. Returns its tag."""
    with tarfile.open(path) as t:
        names = t.getnames()
    top = {n.split('/')[0] for n in names}
    m = re.fullmatch(r'lk2nd-([0-9.]+)', top.pop()) if len(top) == 1 else None
    if not m or m.group(0) + '/lk2nd/device/dts/msm8953/apq8053-lenovo-cd-18781y.dts' not in names:
        fail("%s is not lk2nd/build.sh's source archive" % path)
    return m.group(1)


def public_models(tree):
    """The wake word models an image may carry: the ones techo5's fetch-inputs.py names."""
    with open(os.path.join(tree, 'tools', 'fetch-inputs.py'), encoding='utf-8') as f:
        models = sorted(set(re.findall(r"'([a-z0-9_]+\.tflite)':", f.read())))
    if not models:
        fail("no wake word models found in techo5's tools/fetch-inputs.py")
    return ','.join(models)


def check_image(tree, path, *more):
    """techo5's check-image.py: no SSH key, nothing of this computer's, no model but the public ones."""
    cmd = [sys.executable, '-I', os.path.join(tree, 'tools', 'check-image.py'), '--models', public_models(tree)]
    for word in {getpass.getuser(), socket.gethostname().split('.')[0], ROOT, tree}:
        cmd += ['--deny', word]
    if subprocess.run(cmd + list(more) + [path]).returncode != 0:
        fail('%s carries what no published image may (check-image.py)' % path)


def check_tailscale(tree, tailscaled, work, allow_stale):
    script = [sys.executable, '-I', os.path.join(tree, 'tools', 'check-tailscale-pin.py')]
    if allow_stale:
        script.append('--allow-stale')
    binary = os.path.join(work, 'tailscaled')
    with open(binary, 'wb') as f:
        f.write(tailscaled)
    try:
        for more in ([], ['--stamp-only', '--binary', binary]):
            if subprocess.run(script + more).returncode != 0:
                fail('the Tailscale in this release is behind, or could not be checked (check-tailscale-pin.py)')
    finally:
        os.remove(binary)


def install_thinksmart():
    spec = importlib.util.spec_from_file_location('install_thinksmart', os.path.join(HERE, 'install-thinksmart.py'))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main(argv=None):
    ap = argparse.ArgumentParser(description='Check, sign and publish a TECHO5 Lenovo release.')
    ap.add_argument('--version', required=True, help='vX.Y.Z, the techo5 release TECHO5_VERSION names')
    ap.add_argument('--images', required=True, help="release-images.sh's --out folder")
    ap.add_argument('--daemon', required=True, help="the echod-arm techo5's CI built from that release's tag")
    ap.add_argument('--third-party-sources', required=True, help="techo5's tools/linux/third-party-sources.sh archive")
    ap.add_argument('--notes-file', required=True, help='the release notes')
    ap.add_argument('--sign-key', default=os.environ.get('TECHO5_SIGN_KEY'), help='default $TECHO5_SIGN_KEY')
    ap.add_argument('--techo5', default=os.environ.get('TECHO5_TREE'), help='a techo5 checkout at that release')
    ap.add_argument('--go', default='go')
    ap.add_argument('--prerelease', action='store_true')
    ap.add_argument('--allow-stale-tailscale', action='store_true')
    ap.add_argument('--publish', action='store_true', help='publish it; without this it is a dry run')
    a = ap.parse_args(argv)

    step('checks')
    version, commit = pinned()
    if not re.fullmatch(VERSION_RE, a.version):
        fail('--version %s: expected vX.Y.Z or vX.Y.Z-suffix' % a.version)
    if a.version != version:
        fail('--version %s, but this repository builds with techo5 %s: the two numbers are always the same '
             '(change TECHO5_VERSION and tools/techo5lib.py first)' % (a.version, version))
    for path in (a.daemon, a.third_party_sources, a.notes_file):
        if not os.path.isfile(path) or not os.path.getsize(path):
            fail('nothing at %s' % path)
    if not a.sign_key or not os.path.isfile(a.sign_key):
        fail('no release signing key: set TECHO5_SIGN_KEY or pass --sign-key')
    with open(a.notes_file, encoding='utf-8') as f:
        notes = f.read().strip()
    if not notes:
        fail('%s says nothing' % a.notes_file)
    tree = techo5_tree(a.techo5, commit)
    if a.publish:
        # The tag is pushed first, and what is published was built and checked from it.
        if git(ROOT, 'status', '--porcelain'):
            fail('this checkout has changes: publish from a clean checkout of tag %s' % version)
        code, out = output(['git', '-C', ROOT, 'rev-parse', '--verify', '--quiet', 'refs/tags/%s^{commit}' % version])
        if code != 0 or out.strip() != git(ROOT, 'rev-parse', 'HEAD'):
            fail('this checkout is not at tag %s' % version)
    if subprocess.run(['gh', 'attestation', 'verify', a.daemon, '--repo', TECHO5, '--source-ref',
                       'refs/tags/' + version], stdout=subprocess.DEVNULL).returncode != 0:
        fail("%s is not attested as built by techo5's CI from tag %s" % (a.daemon, version))

    images = find_images(a.images, version)
    out = os.path.join(ROOT, 'bin', 'release', version)
    shutil.rmtree(out, ignore_errors=True)
    os.makedirs(out)

    step('the ThinkSmart View')
    installer = install_thinksmart()
    installer.check_lk2nd(images['lk2nd'])
    # The slow ones read different files, or only read, so they run side by side. The first that fails stops it.
    with ThreadPoolExecutor() as pool:
        kernel = pool.submit(check_kernel, images['boot'], images['ksrc'])
        rootfs = pool.submit(check_rootfs, images['rootfs'], version, images['boot'], a.daemon)
        others = [pool.submit(check_image, tree, images['rootfs'], '--empty-keys'),
                  pool.submit(check_system, images['system'], version, images['boot'], installer),
                  pool.submit(check_image, tree, images['system'],
                              *[x for n in UNIT_FIRMWARE for x in ('--no-file', n)])]
        kver, tailscaled = kernel.result(), rootfs.result()
        for f in others:
            f.result()
    check_tailscale(tree, tailscaled, out, a.allow_stale_tailscale)
    names = asset_names(version, kver, check_lk2nd_source(images['lsrc']))

    step('the signed manifest')
    paths = {}
    for what, name in names.items():
        paths[what] = os.path.join(out, name)
        shutil.copyfile(images[what], paths[what])
    daemon = os.path.join(out, 'echod-arm')
    shutil.copyfile(a.daemon, daemon)
    sources = os.path.join(out, 'techo5-third-party-sources-%s.tar.gz' % version)
    shutil.copyfile(a.third_party_sources, sources)
    manifest = os.path.join(out, 'manifest.json')
    page = 'https://github.com/%s/releases' % REPO
    cmd = [a.go, 'run', './cmd/mkmanifest', '-version', version, '-title', 'TECHO5 Lenovo ' + version, '-notes', notes,
           '-release-url', '%s/tag/%s' % (page, version), '-from', '%s/download/%s' % (page, version), '-arm', daemon,
           '-rootfs', 'arm-thinksmart=' + paths['rootfs'], '-out', manifest, '-sign-key', os.path.abspath(a.sign_key)]
    for what in ('boot', 'system', 'lk2nd'):
        cmd += ['-asset', paths[what]]
    if subprocess.run(cmd, cwd=os.path.join(tree, 'echod')).returncode != 0:
        fail('mkmanifest failed')
    with open(manifest, 'rb') as f, open(manifest + '.sig', 'rb') as s:
        raw, sig = f.read(), s.read()
    try:
        verify_manifest(raw, sig)
    except Fail as e:
        if a.publish:
            raise
        note('NOT signed with the release key, so this could not be published: %s' % e)
    print(raw.decode())

    files = [daemon, manifest, manifest + '.sig'] + list(paths.values()) + [sources]
    sums = os.path.join(out, 'SHA256SUMS')
    with open(sums, 'w', encoding='ascii', newline='\n') as f:
        for path in files:
            f.write('%s  %s\n' % (sha256_file(path), os.path.basename(path)))
    files.append(sums)

    if not a.publish:
        print('\nDry run: the release is in %s. Nothing was published.' % out)
        return
    step('publishing %s on %s' % (version, REPO))
    cmd = ['gh', 'release', 'create', version] + files + ['--repo', REPO, '--verify-tag', '--title',
                                                          'TECHO5 Lenovo ' + version, '--notes', notes]
    # A version with a suffix is never the latest release, which is what the installer takes.
    if a.prerelease or '-' in version:
        cmd.append('--prerelease')
    if subprocess.run(cmd).returncode != 0:
        fail('gh release create failed')
    code, listed = output(['gh', 'release', 'view', version, '--repo', REPO, '--json', 'assets'])
    there = {x['name'] for x in json.loads(listed)['assets']} if code == 0 else set()
    missing = sorted({os.path.basename(f) for f in files} - there)
    if missing:
        fail('published, but without %s: upload them before techo5\'s own release' % ', '.join(missing))
    print('\nPublished: %s/tag/%s' % (page, version))


if __name__ == '__main__':
    run_main(main)
