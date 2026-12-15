#!/usr/bin/env python3
"""Exercise real framebuffer scanout, TCG writes, reset and migrated RAM."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import socket
import struct
import subprocess
import tempfile
import time
import zlib

WIDTH, HEIGHT, STRIDE = 2944, 1840, 11776
BASE = 0x9c000000
# Separate XNU firmware fixture. Keep the board's original default unchanged.
VIDEO_BASE = 0xbe000000
VIDEO_ARGS = 0x95600000
VIDEO_MACHINE = ('tb371fc,ufs-enabled=off,kernel-load-base=0x80000000,'
                 f'firmware-framebuffer=on,firmware-framebuffer-base={VIDEO_BASE:#x}')
# The generated board DTB occupies 0x80000000..0x80100000.
MAILBOX = 0x80180000
PALETTE = [(216, 79, 87), (49, 181, 165), (65, 125, 224), (230, 186, 74)]

if not __debug__:
    raise SystemExit('Assertions are required; do not use -O.')


class Guest:
    def __init__(self, qemu, out, enabled=True, probe=None, incoming=False, video=None):
        self.out = out
        out.mkdir()
        # Each temporary PPM is discarded after a lossless PNG is saved.
        # Avoid repeated multi-megabyte disk writes on a shared build host.
        shared = Path('/dev/shm')
        temp_root = (str(shared) if shared.is_dir() and
                     shutil.disk_usage(shared).free > WIDTH * HEIGHT * 6
                     else None)
        self.temp = tempfile.TemporaryDirectory(prefix='tfb-', dir=temp_root)
        self.qmp_path = Path(self.temp.name) / 'q'
        self.qt_path = Path(self.temp.name) / 't'
        self.log = (out / 'qemu.stderr').open('wb')
        machine = 'tb371fc,ufs-enabled=off'
        if enabled:
            machine += ',firmware-framebuffer=on'
        if video is not None:
            machine = VIDEO_MACHINE
        self.argv = [qemu, '-M', machine, '-accel', 'tcg,thread=single',
                     '-m', '1027M' if video is not None else '512M', '-smp', '8', '-S', '-display', 'none',
                     '-serial', 'null', '-serial', 'null', '-monitor', 'none',
                     '-qmp', f'unix:{self.qmp_path},server=on,wait=off',
                     '-qtest', f'unix:{self.qt_path},server=on,wait=off',
                     '-qtest-log', str(out / 'qtest.log')]
        if probe:
            self.argv += ['-device', f'loader,file={probe},cpu-num=0']
        if video is not None:
            self.argv += ['-device', f'loader,file={video},addr={VIDEO_ARGS:#x},force-raw=on']
        if incoming:
            self.argv += ['-incoming', 'defer']
        self.process = subprocess.Popen(self.argv, stdin=subprocess.DEVNULL,
                                        stdout=subprocess.DEVNULL, stderr=self.log)
        self.qsock = self.tsock = self.qfile = self.tfile = None
        try:
            self.qsock = self.connect(self.qmp_path)
            self.tsock = self.connect(self.qt_path)
            self.qfile = self.qsock.makefile('rwb', buffering=0)
            self.tfile = self.tsock.makefile('rwb', buffering=0)
            assert 'QMP' in self.qread()
            self.qmp('qmp_capabilities')
        except BaseException:
            if self.process.poll() is None:
                self.process.terminate()
                try:
                    self.process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait(timeout=5)
            for stream in (self.qfile, self.tfile, self.qsock, self.tsock, self.log):
                if stream is not None:
                    stream.close()
            self.temp.cleanup()
            raise

    def connect(self, path):
        end = time.monotonic() + 15
        while time.monotonic() < end:
            s = socket.socket(socket.AF_UNIX)
            s.settimeout(20)
            try:
                s.connect(str(path))
                return s
            except (FileNotFoundError, ConnectionRefusedError):
                s.close()
                assert self.process.poll() is None, self.out
                time.sleep(.03)
        raise TimeoutError(str(path))

    def qread(self):
        line = self.qfile.readline()
        assert line, 'QMP unexpectedly closed'
        return json.loads(line)

    def qmp(self, name, arguments=None, error=False):
        message = {'execute': name}
        if arguments:
            message['arguments'] = arguments
        self.qfile.write((json.dumps(message) + '\n').encode())
        while True:
            reply = self.qread()
            if 'event' in reply:
                continue
            if error:
                assert 'error' in reply, reply
                return reply['error']
            assert 'return' in reply, reply
            return reply['return']

    def qt(self, command):
        self.tfile.write((command + '\n').encode())
        response = self.tfile.readline().decode().strip()
        assert response.startswith('OK'), response
        return response[2:].strip()

    def write_pixel(self, x, y, color):
        self.qt(f'writel {BASE + y * STRIDE + x * 4:#x} {color:#x}')

    def dump(self, name):
        path = Path(self.temp.name) / name
        self.qmp('screendump', {'filename': str(path), 'format': 'ppm'})
        with path.open('rb') as f:
            assert f.readline().strip() == b'P6'
            line = f.readline()
            while line.startswith(b'#'):
                line = f.readline()
            assert tuple(map(int, line.split())) == (WIDTH, HEIGHT), line
            assert f.readline().strip() == b'255'
            pixels = f.read()
        assert len(pixels) == WIDTH * HEIGHT * 3
        path.unlink()
        (self.out / (Path(name).stem + '.png')).write_bytes(png(pixels))
        return pixels

    def close(self):
        if self.process.poll() is None:
            self.qmp('quit')
        assert self.process.wait(timeout=15) == 0
        for stream in (self.qfile, self.tfile, self.qsock, self.tsock, self.log):
            stream.close()
        self.temp.cleanup()


def pixel(image, x, y):
    start = (y * WIDTH + x) * 3
    return tuple(image[start:start + 3])


def png(pixels):
    """Losslessly store the RGB bytes actually returned by QMP screendump."""
    def chunk(kind, data):
        return (struct.pack('>I', len(data)) + kind + data +
                struct.pack('>I', zlib.crc32(kind + data)))
    rows = b''.join(b'\0' + pixels[y * WIDTH * 3:(y + 1) * WIDTH * 3]
                    for y in range(HEIGHT))
    return (b'\x89PNG\r\n\x1a\n' +
            chunk(b'IHDR', struct.pack('>IIBBBBB', WIDTH, HEIGHT, 8, 2, 0, 0, 0)) +
            chunk(b'IDAT', zlib.compress(rows)) + chunk(b'IEND', b''))


def wait_migration(g):
    end = time.monotonic() + 30
    while time.monotonic() < end:
        status = g.qmp('query-migrate')
        if status.get('status') == 'completed':
            return
        assert status.get('status') not in ('failed', 'cancelled'), status
        time.sleep(.05)
    raise TimeoutError('migration did not complete')


def paint(producer):
    producer.qmp('cont')
    end = time.monotonic() + 20
    while time.monotonic() < end:
        if int(producer.qt(f'readl {MAILBOX:#x}'), 0) == 0x46574231:
            break
        time.sleep(.02)
    else:
        raise TimeoutError('TCG producer did not finish')
    producer.qmp('stop')
    image = producer.dump('guest-painted.ppm')
    for y in (0, 1, HEIGHT // 2, HEIGHT - 1):
        for band, rgb in enumerate(PALETTE):
            assert pixel(image, band * 736, y) == rgb
            assert pixel(image, band * 736 + 735, y) == rgb
    return image


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--qemu', required=True)
    p.add_argument('--out', required=True, type=Path)
    p.add_argument('--cc', default='aarch64-linux-gnu-gcc')
    args = p.parse_args()
    args.qemu = str(Path(args.qemu).resolve())
    args.out = args.out.resolve()
    args.out.mkdir(parents=True, exist_ok=False)
    results = {'passed': False, 'cases': [],
               'qemu_sha256': hashlib.sha256(Path(args.qemu).read_bytes()).hexdigest()}
    guests = []
    try:
        disabled = Guest(args.qemu, args.out / 'disabled', enabled=False)
        guests.append(disabled)
        disabled.qmp('screendump', {'filename': str(args.out / 'disabled.ppm')}, error=True)
        results['cases'].append('default remains without a graphic console')
        disabled.close()
        guests.remove(disabled)

        small = subprocess.run([args.qemu, '-M',
            'tb371fc,ufs-enabled=off,firmware-framebuffer=on', '-m', '128M',
            '-smp', '8', '-display', 'none', '-serial', 'null', '-serial', 'null'],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15)
        assert small.returncode != 0 and b'at least -m 512M' in small.stderr, small.stderr
        results['cases'].append('out-of-RAM display rejected before access')

        g = Guest(args.qemu, args.out / 'scanout')
        guests.append(g)
        before = g.qt(f'read {BASE:#x} 0x20')
        initial = g.dump('initial.ppm')
        assert pixel(initial, 0, 0) == pixel(initial, WIDTH - 1, HEIGHT - 1) == (0, 0, 0)
        assert before == g.qt(f'read {BASE:#x} 0x20')
        results['cases'].append('empty guest RAM remains black and unchanged')
        points = [(0, 0, 0xff123456), (WIDTH - 1, 0, 0xffabcdef),
                  (0, 1, 0xff334455), (WIDTH - 1, HEIGHT - 1, 0xff0088ee)]
        for x, y, color in points:
            g.write_pixel(x, y, color)
        updated = g.dump('updated.ppm')
        for x, y, color in points:
            assert pixel(updated, x, y) == ((color >> 16) & 255, (color >> 8) & 255, color & 255)
        assert pixel(updated, 1, 0) == (0, 0, 0)
        results['cases'].append('ARGB byte order, stride and last-pixel bounds')
        g.write_pixel(0, 0, 0xffedcba9)
        changed = g.dump('changed.ppm')
        assert pixel(changed, 0, 0) == (237, 203, 169)
        assert pixel(changed, WIDTH - 1, HEIGHT - 1) == (0, 136, 238)
        results['cases'].append('dirty RAM updates preserve unaffected pixels')
        g.qmp('system_reset')
        assert g.dump('reset.ppm') == changed
        results['cases'].append('system reset preserves the inherited RAM pixels')

        dest = Guest(args.qemu, args.out / 'destination', incoming=True)
        guests.append(dest)
        migration = str(Path(dest.temp.name) / 'migration')
        dest.qmp('migrate-incoming', {'uri': 'unix:' + migration})
        g.qmp('migrate', {'uri': 'unix:' + migration})
        wait_migration(g)
        wait_migration(dest)
        assert dest.dump('migrated.ppm') == changed
        dest.write_pixel(0, 0, 0xff102030)
        assert pixel(dest.dump('migrated-dirty.ppm'), 0, 0) == (16, 32, 48)
        results['cases'].append('RAM migration rebuilds display and tracks new dirty pixels')
        for guest in (g, dest):
            guest.close()
            guests.remove(guest)

        probe = args.out / 'paint.elf'
        assembly = Path(__file__).parent / 'firmware-framebuffer/paint.S'
        subprocess.run([args.cc, '-nostdlib', '-static', '-Wl,--build-id=none',
            '-Wl,-Ttext=0x80200000', str(assembly), '-o', str(probe)], check=True, timeout=30)
        producer = Guest(args.qemu, args.out / 'tcg', probe=probe)
        guests.append(producer)
        image = paint(producer)
        results['cases'].append('real AArch64 CPU stores produce all four full-height RGB bands')
        results['guest_image_sha256'] = hashlib.sha256(image).hexdigest()
        producer.close()
        guests.remove(producer)
        # 0xbe000000 has only 32 MiB left in 1 GiB. The device checks
        # the full 35 MiB inherited region, even though one frame is smaller.
        short = subprocess.run([args.qemu, '-M', VIDEO_MACHINE, '-m', '1024M',
            '-smp', '8', '-display', 'none', '-serial', 'null', '-serial', 'null'],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15)
        assert short.returncode != 0 and b'firmware framebuffer region' in short.stderr, short.stderr
        results['cases'].append('relocated display rejects truncated firmware reservation')

        # Supply just the six arm64 boot_args.Video fields at their ABI
        # offset. No Apple executable or system image is involved.
        video = args.out / 'video.bin'
        video.write_bytes(bytes(0x28) + struct.pack('<6Q', VIDEO_BASE | 1, 1,
                                                    STRIDE, WIDTH, HEIGHT, 32))
        relocated = args.out / 'video.elf'
        subprocess.run([args.cc, '-nostdlib', '-static', '-Wl,--build-id=none',
            '-Wl,-Ttext=0x80200000', f'-DBOOT_ARGS_PA={VIDEO_ARGS:#x}',
            str(assembly), '-o', str(relocated)], check=True, timeout=30)
        guest = Guest(args.qemu, args.out / 'video', probe=relocated, video=video)
        guests.append(guest)
        # A write to the old base must not show up in the relocated console.
        guest.write_pixel(0, 0, 0xffabcdef)
        assert pixel(guest.dump('before.ppm'), 0, 0) == (0, 0, 0)
        other = paint(guest)
        assert other == image
        assert int(guest.qt(f'readl {BASE:#x}'), 0) == 0xffabcdef
        assert int(guest.qt(f'readl {VIDEO_BASE:#x}'), 0) == 0xffd84f57
        assert int(guest.qt(f'readl {VIDEO_BASE + HEIGHT * STRIDE - 4:#x}'), 0) == 0xffe6ba4a
        results['video_image_sha256'] = hashlib.sha256(other).hexdigest()
        results['cases'].append('TCG Boot_Video stores match every original RGB byte at the new base')
        guest.close()
        guests.remove(guest)
        results['passed'] = True
    finally:
        for guest in guests:
            guest.close()
        (args.out / 'result.json').write_text(json.dumps(results, indent=2) + '\n')
    print(json.dumps(results, indent=2))


if __name__ == '__main__':
    main()
