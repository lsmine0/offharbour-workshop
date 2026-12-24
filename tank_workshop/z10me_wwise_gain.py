"""Raise the level of embedded Hunter PCM without touching the silence event."""
import math
import struct
import sys
from pathlib import Path

import numpy as np


def split(raw):
    p = 0
    while p < len(raw):
        tag, size = struct.unpack_from('<4sI', raw, p)
        end = p + 8 + size
        assert end <= len(raw)
        yield tag, raw[p + 8:end]
        p = end


def db(x):
    return 20 * math.log10(x / 32768.)


def main(source, destination, gain_db=8., ceiling_db=-5.):
    chunks = dict(split(source.read_bytes()))
    assert tuple(chunks) == (b'BKHD', b'DIDX', b'DATA', b'HIRC')
    media = bytearray(chunks[b'DATA'])
    gain = 10 ** (gain_db / 20.)
    ceiling = 32768 * 10 ** (ceiling_db / 20.)
    knee = ceiling * .75
    count = 0
    for media_id, offset, size in struct.iter_unpack('<III', chunks[b'DIDX']):
        assert offset % 64 == 0 and media[offset:offset + 4] == b'RIFF'
        assert media[offset + 44:offset + 48] == b'data'
        byte_count, = struct.unpack_from('<I', media, offset + 48)
        assert byte_count == size - 52
        i = offset + 52
        src = np.frombuffer(bytes(media[i:i + byte_count]), dtype='<i2').astype(np.float64)
        if not np.any(src):
            continue
        amp = np.abs(src) * gain
        limited = np.where(amp <= knee, amp, knee + (ceiling - knee) * np.tanh((amp - knee) / (ceiling - knee)))
        pcm = np.rint(np.sign(src) * limited).astype('<i2')
        assert np.max(np.abs(pcm.astype(np.int32))) <= math.ceil(ceiling)
        media[i:i + byte_count] = pcm.tobytes()
        count += 1
        old = np.sqrt(np.mean(src ** 2))
        new = np.sqrt(np.mean(pcm.astype(np.float64) ** 2))
        print('%08x RMS %+0.2f dB, peak %.2f dBFS' % (media_id, db(new) - db(old), db(np.max(np.abs(pcm)))))
    assert count == 7
    chunks[b'DATA'] = bytes(media)
    result = b''.join(struct.pack('<4sI', tag, len(body)) + body for tag, body in chunks.items())
    assert len(result) == source.stat().st_size
    with destination.open('xb') as f:
        f.write(result)


if __name__ == '__main__':
    main(Path(sys.argv[1]), Path(sys.argv[2]), float(sys.argv[3]), float(sys.argv[4]))
