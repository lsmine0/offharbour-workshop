"""Windows PCM output for the local Hunter audition (Python 2.7 compatible)."""
import sys


def _make_audio_factory(pcm):
    if sys.platform != 'win32':
        raise RuntimeError('z10me_hunter_audio is Windows-only (winmm playback).')
    try:
        import ctypes as c
    except ImportError as error:
        if '_ctypes' not in str(error):
            raise
        # The `imp` module was removed in Python 3.12; load the bundled
        # _ctypes extension with importlib instead.
        import importlib.machinery
        import importlib.util
        import os
        exe = os.path.dirname(os.path.abspath(sys.executable))
        tail = ('res_mods', '2.3.1.2', 'z10me_hunter', '_ctypes.pyd')
        path = next(p for p in (os.path.join(exe, *tail),
                               os.path.join(os.path.dirname(exe), *tail)) if os.path.isfile(p))
        loader = importlib.machinery.ExtensionFileLoader('_ctypes', path)
        module = importlib.util.module_from_spec(
            importlib.util.spec_from_loader('_ctypes', loader))
        sys.modules['_ctypes'] = module
        loader.exec_module(module)
        import ctypes as c
    import math
    from array import array
    from collections import deque

    rate, block = 16000, 1000
    layers = []
    for raw, gain in zip(pcm, (.43, .38, .11)):
        data = array('h')
        data.frombytes(raw)
        layers.append((data, gain))
    win = c.WinDLL('winmm')
    u32, ptr = c.c_uint32, c.c_void_p

    class Format(c.Structure):
        _pack_ = 1
        _fields_ = [('tag', c.c_uint16), ('channels', c.c_uint16),
                    ('rate', u32), ('avg', u32), ('align', c.c_uint16),
                    ('bits', c.c_uint16), ('extra', c.c_uint16)]

    class Header(c.Structure):
        _fields_ = [('data', ptr), ('length', u32), ('recorded', u32),
                    ('user', c.c_size_t), ('flags', u32), ('loops', u32),
                    ('next', ptr), ('reserved', c.c_size_t)]

    win.waveOutOpen.argtypes = (c.POINTER(ptr), u32, c.POINTER(Format), c.c_size_t, c.c_size_t, u32)
    for name in ('waveOutPrepareHeader', 'waveOutWrite', 'waveOutUnprepareHeader'):
        getattr(win, name).argtypes = (ptr, c.POINTER(Header), u32)
    for name in ('waveOutReset', 'waveOutClose'):
        getattr(win, name).argtypes = (ptr,)
    fmt = Format(1, 1, rate, rate * 2, 2, 16, 0)

    def check(code):
        if code:
            raise RuntimeError('waveOut error %s' % code)

    def render(frames, main, near, pitch, target):
        out = array('h')
        for i in range(block):
            rotor = min(1., (frames + i) / float(SPINUP * rate))
            gain = max(0., min(1., (rotor - .15) / .85))
            ratio = min(1., max(0., (rotor - .15) / .48))
            pitch += (target - pitch) * .00045
            sample = 0.
            for j, (data, weight) in enumerate(layers):
                p = (near if j == 2 else main) % len(data)
                n = int(p)
                sample += weight * (data[n] + (data[(n + 1) % len(data)] - data[n]) * (p - n))
            out.append(int(max(-32768., min(32767., sample * gain))))
            main += pitch * ratio
            near += 1.
        return out.tobytes(), main, near, pitch

    class Voice(object):
        def __init__(self):
            self.handle = ptr()
            self.buffers = deque()
            self.frames, self.main, self.near, self.pitch = 0, 0., 0., 1.
            check(win.waveOutOpen(c.byref(self.handle), 0xffffffff, c.byref(fmt), 0, 0, 0))

        def pump(self, target):
            while self.buffers and self.buffers[0][0].flags & 1:
                h, data = self.buffers[0]
                check(win.waveOutUnprepareHeader(self.handle, c.byref(h), c.sizeof(h)))
                self.buffers.popleft()
            while len(self.buffers) < 3:
                pcm, self.main, self.near, self.pitch = render(self.frames, self.main, self.near, self.pitch, target)
                self.frames += block
                data = c.create_string_buffer(pcm)
                h = Header()
                h.data, h.length = c.addressof(data), len(pcm)
                check(win.waveOutPrepareHeader(self.handle, c.byref(h), c.sizeof(h)))
                self.buffers.append((h, data))
                check(win.waveOutWrite(self.handle, c.byref(h), c.sizeof(h)))

        def close(self):
            if self.handle:
                win.waveOutReset(self.handle)
                for h, data in self.buffers:
                    win.waveOutUnprepareHeader(self.handle, c.byref(h), c.sizeof(h))
                win.waveOutClose(self.handle)
                self.buffers.clear()
                self.handle = ptr()

    return Voice
