"""Build J5's native PCM Wwise150 bank from the proven Hunter bank schema.
No installed files are changed. build(package, audio_root, output) returns artifact paths.
"""
import hashlib
import json
import math
import os
import struct
import wave
import zipfile
from pathlib import Path
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = ROOT / 'artifacts/Z10ME_wwise_battle_05/z10_hunter_ground.bnk'

def fnv(value):
    result = 2166136261
    for byte in value.lower().encode('ascii'):
        result = ((result * 16777619) & 0xffffffff) ^ byte
    return result

def chunks(raw):
    p = 0
    while p < len(raw):
        tag, size = struct.unpack_from('<4sI', raw, p)
        assert p + 8 + size <= len(raw)
        yield tag, raw[p + 8:p + 8 + size]
        p += 8 + size
    assert p == len(raw)

def chunk(tag, data):
    return struct.pack('<4sI', tag, len(data)) + data

def object_record(kind, data):
    return struct.pack('<BI', kind, len(data)) + data

# Since v150 native RTPC targets use AkPropID, not the legacy
# AkRTPC_ParameterID table still printed by wwiser v20260808.
# Stock engines.bnk has ParamID=1 with -300..600 cent curves.
PARAM_VOLUME = 0
PARAM_PITCH = 1


def curve(name, parameter, points, scaling=0):
    data = struct.pack('<IBBBIBH', fnv(name), 0, 2, parameter,
                       fnv(name + '_curve'), scaling, len(points))
    return data + b''.join(struct.pack('<ffI', x, y, 4) for x, y in points)

def pcm_wem(path):
    with wave.open(str(path), 'rb') as stream:
        assert stream.getnchannels() == 1 and stream.getsampwidth() == 2
        assert stream.getcomptype() == 'NONE'
        rate = stream.getframerate()
        pcm = stream.readframes(stream.getnframes())
    # Identical accepted WEM fmt shape to the Hunter bank: PCM extensible, 24 bytes.
    fmt = struct.pack('<HHIIHHH', 0xfffe, 1, rate, rate * 2, 2, 16, 6) + bytes.fromhex('000001410000')
    raw = b'WAVE' + chunk(b'fmt ', fmt) + chunk(b'data', pcm)
    return b'RIFF' + struct.pack('<I', len(raw)) + raw, rate, len(pcm) // 2

def derive_bass(source, target, ratio, cutoff):
    """Periodic phase-preserving resample/lowpass; DSP-derived, not original GTA audio."""
    import numpy as np
    from scipy.signal import resample
    with wave.open(str(source), 'rb') as stream:
        assert stream.getnchannels() == 1 and stream.getsampwidth() == 2
        rate = stream.getframerate()
        original = np.frombuffer(stream.readframes(stream.getnframes()), dtype='<i2').astype(float) / 32768.
    # Fourier resampling treats the full clip as a period, avoiding filter edge
    # transients and preserving spectral phases across the native loop boundary.
    samples = resample(original, round(len(original) / ratio))
    spectrum = np.fft.rfft(samples)
    frequencies = np.fft.rfftfreq(len(samples), 1. / rate)
    spectrum *= 1. / np.sqrt(1. + (frequencies / cutoff) ** 8)
    spectrum[0] = 0.
    samples = np.fft.irfft(spectrum, n=len(samples))
    rms = float(np.sqrt(np.mean(samples ** 2)))
    target_rms = float(np.sqrt(np.mean(original ** 2)))
    normalization = min(target_rms / max(rms, 1e-12), .60 / max(float(np.max(np.abs(samples))), 1e-12))
    samples *= normalization
    with wave.open(str(target), 'wb') as stream:
        stream.setparams((1, 2, rate, 0, 'NONE', 'not compressed'))
        stream.writeframes(np.rint(samples * 32767.).astype('<i2').tobytes())
    return dict(derived=True, provenance='DSP-derived HARRIER_REAR; not GTA-original bass audio',
                pitch_ratio=ratio, lowpass_hz=cutoff, lowpass_order=4,
                filter='periodic Fourier zero-phase Butterworth magnitude',
                rms=float(np.sqrt(np.mean(samples ** 2))), peak=float(np.max(np.abs(samples))),
                seam_delta=float(abs(samples[0] - samples[-1])), normalization=normalization)


def synthesize_rumble(target, rate=22050, seconds=8):
    """Synthetic broadband low rumble, separate from original GTA recordings."""
    import numpy as np
    count = int(rate * seconds)
    rng = np.random.default_rng(220522)
    frequency = np.fft.rfftfreq(count, 1. / rate)
    band = np.clip((frequency - 25.) / 10., 0., 1.) * np.clip((140. - frequency) / 25., 0., 1.)
    core = np.exp(-.5 * ((frequency - 60.) / 29.) ** 2)
    spectrum = (rng.standard_normal(len(frequency)) + 1j * rng.standard_normal(len(frequency)))
    spectrum *= band * core / np.sqrt(np.maximum(frequency, 25.))
    samples = np.fft.irfft(spectrum, n=count)
    # Periodic compression plus repeated band limiting lowers crest factor
    # without adding hiss or a tonal oscillator; every pass keeps zero DC.
    mask = (frequency >= 25.) & (frequency <= 140.)
    for _ in range(8):
        samples *= .18 / max(float(np.sqrt(np.mean(samples ** 2))), 1e-12)
        samples = np.clip(samples, -.40, .40)
        spectrum = np.fft.rfft(samples)
        spectrum *= mask
        samples = np.fft.irfft(spectrum, n=count)
    samples *= min(.18 / float(np.sqrt(np.mean(samples ** 2))), .5 / float(np.max(np.abs(samples))))
    with wave.open(str(target), 'wb') as stream:
        stream.setparams((1, 2, rate, 0, 'NONE', 'not compressed'))
        stream.writeframes(np.rint(samples * 32767.).astype('<i2').tobytes())
    return dict(derived=True, synthetic=True,
                provenance='Synthetic DSP seeded broadband rumble; not GTA-original audio',
                seed=220522, pitch_ratio=1., band_hz=[25., 140.], core_hz=[35., 90.],
                rms=float(np.sqrt(np.mean(samples ** 2))), peak=float(np.max(np.abs(samples))),
                seam_delta=float(abs(samples[0] - samples[-1])))


def build(package=None, audio_root=None, output=None, bass=False):
    audio_root = Path(audio_root or ROOT / 'artifacts/GTA_SA_Jet_Audio_01/named_group')
    output = Path(output or ROOT / 'artifacts/J5_audio_native_01')
    bank_path = output / 'res/audioww/j5_jet.bnk'
    bank_path.parent.mkdir(parents=True, exist_ok=True)
    source = dict(chunks(TEMPLATE.read_bytes()))
    hirc = source[b'HIRC']
    kind, size = struct.unpack_from('<BI', hirc, 4)
    template = bytearray(hirc[9:9 + size])
    assert kind == 2 and size == 121
    assert template[31:33] == b'\x01\x05'
    assert struct.unpack_from('<H', template, 69)[0] == 1
    bank_id = fnv('j5_jet')
    header = bytearray(source[b'BKHD'])
    struct.pack_into('<I', header, 4, bank_id)
    records, indices, media, entries = [], [], bytearray(), []
    sound_ids = []
    specs = [('01_HARRIER_FRONT.wav', 'front', .43, 'external'),
             ('02_HARRIER_REAR.wav', 'rear', .43, 'external'),
             ('04_LIFT_LOOP.wav', 'lift', .14, 'external'),
             ('03_JET_DIST.wav', 'dist', 1., 'sniper')]
    derived = {}
    if bass:
        bass_root = output / 'derived_pcm'
        bass_root.mkdir(parents=True, exist_ok=True)
        for label, ratio, cutoff, gain in [('bass', .4, 180., .18), ('sub', .25, 95., .12)]:
            target = bass_root / ('HARRIER_REAR_' + label + '.wav')
            derived[label] = derive_bass(audio_root / '02_HARRIER_REAR.wav', target, ratio, cutoff)
            specs.append((str(target.resolve()), label, gain, 'external'))
        target = bass_root / 'synthetic_low_rumble.wav'
        derived['rumble'] = synthesize_rumble(target)
        specs.append((str(target.resolve()), 'rumble', .30, 'external'))
    for filename, label, gain, group in specs:
        wem, rate, frames = pcm_wem(audio_root / filename)
        media_id, sound_id = fnv('j5_jet_' + label + '_media'), fnv('j5_jet_' + label + '_sound')
        padding = (-len(media)) % 64
        media.extend(b'\0' * padding)
        indices.append(struct.pack('<III', media_id, len(media), len(wem)))
        media.extend(wem)
        body = bytearray(template[:31])
        struct.pack_into('<I', body, 0, sound_id)
        struct.pack_into('<II', body, 9, media_id, len(wem))
        # MakeUpGain (5), Loop (84). Infinite loop is integer zero.
        body.extend(bytes([2, 5, 84]) + struct.pack('<fi', 20 * math.log10(gain), 0))
        remainder = bytearray(template[37:69])
        # Four persistent voices: a camera gain of zero must never kill a
        # source. Bit 4 overrides the parent's below-threshold policy; bit 1
        # alone only selects over-limit behavior and does not enable override.
        remainder[61 - 37] = (remainder[61 - 37] | 0x10) & ~0x02
        remainder[62 - 37] = 1  # FromElapsedTime (fallback if virtualized).
        remainder[65 - 37] = 0  # ContinueToPlay, including initial gain zero.
        body.extend(remainder)
        fixed_pitch = label in derived
        body.extend(struct.pack('<H', 1 if fixed_pitch else 2))
        if not fixed_pitch:
            body.extend(curve('j5_jet_pitch', PARAM_PITCH, [(-7200., -7200.), (702., 702.)]))
        # Scaling dB: -1 maps to silence, 0 maps to 0 dB; gain is exact linear amplitude.
        gain_name = label if fixed_pitch else group
        body.extend(curve('j5_jet_' + gain_name + '_gain', PARAM_VOLUME, [(0., -1.), (1., 0.)], 2))
        records.append(object_record(2, body))
        sound_ids.append((sound_id, group, label))
        entries.append(dict(source=str(audio_root / filename), rate=rate, frames=frames,
                            gain=gain, group=group, sound_id=sound_id, media_id=media_id,
                            pcm_unchanged=label not in derived, **derived.get(label, {})))
    for group in ('external', 'sniper'):
        actions = []
        for sound_id, sound_group, label in sound_ids:
            if sound_group != group:
                continue
            action_id = fnv('j5_jet_' + label + '_play_action')
            # Clone accepted ActionPlay: scope 3, type 4, target, flags, empty props,
            # fade curve, bank id, reserved.
            action = struct.pack('<IBBI', action_id, 3, 4, sound_id)
            action += bytes.fromhex('00000004') + struct.pack('<II', bank_id, 0)
            assert len(action) == 22
            records.append(object_record(3, action))
            actions.append(action_id)
        event = struct.pack('<IB', fnv('j5_jet_' + group), len(actions))
        event += b''.join(struct.pack('<I', a) for a in actions)
        records.append(object_record(4, event))
    raw_hirc = struct.pack('<I', len(records)) + b''.join(records)
    bank = b''.join(chunk(tag, data) for tag, data in
                    [(b'BKHD', header), (b'DIDX', b''.join(indices)), (b'DATA', media), (b'HIRC', raw_hirc)])
    bank_path.write_bytes(bank)
    # Read-only parser copy uses unmasked header fields; installed bank retains proven mask.
    plain = bank[:8] + struct.pack('<IIII', 150, bank_id, 0, 16) + bank[24:]
    (output / 'j5_jet_plain.bnk').write_bytes(plain)
    shared = None
    active_xml = Path(os.environ.get('WOT_CLIENT_ROOT', 'H:/WOT_DEV')) / 'res_mods' / '2.3.1.2' / 'audioww' / 'audio_mods.xml'
    if active_xml.is_file():
        shared = active_xml.read_bytes()
    if package and shared is None:
        with zipfile.ZipFile(package) as z:
            for member in ('res/audioww/audio_mods.xml', 'audioww/audio_mods.xml', 'res/audio_mods.xml'):
                if member in z.namelist():
                    shared = z.read(member)
                    break
    if shared is None:
        shared = (ROOT / 'artifacts/Z10ME_wwise_battle_01/audio_mods.xml').read_bytes()
    root = ET.fromstring(shared)
    banks = root.find('loadBanks')
    if banks is None:
        banks = ET.SubElement(root, 'loadBanks')
    if not any(e.findtext('name') == 'j5_jet.bnk' for e in banks.findall('bank')):
        entry = ET.SubElement(banks, 'bank')
        ET.SubElement(entry, 'name').text = 'j5_jet.bnk'
        ET.SubElement(entry, 'priority').text = '50'
    xml_path = output / 'res/audioww/audio_mods.xml'
    xml_path.write_bytes(ET.tostring(root, encoding='utf-8'))
    report = dict(bank=str(bank_path), audio_mods=str(xml_path), bank_id=bank_id,
                  sha256=hashlib.sha256(bank).hexdigest(), template=str(TEMPLATE),
                  events=['j5_jet_external', 'j5_jet_sniper'], loop='infinite, full original clips',
                  pitch_rtpc=dict(name='j5_jet_pitch', unit='cents', minimum=-7200, maximum=702,
                                   parameter_id=PARAM_PITCH, scaling=0, accumulation=2),
                   voice_policy=dict(override_parent=True, below_threshold='ContinueToPlay',
                                     virtual_queue='FromElapsedTime', persistent_voices=len(specs)),
                  gain_rtpcs=['j5_jet_external_gain', 'j5_jet_sniper_gain'] + (['j5_jet_bass_gain', 'j5_jet_sub_gain', 'j5_jet_rumble_gain'] if bass else []),
                   bass_enabled=bass,
                  gain_unit='linear amplitude 0..1', sources=entries,
                  validation='Bank construction complete; run wwiser on j5_jet_plain.bnk; game acceptance pending')
    (output / 'build_report.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
    return report

if __name__ == '__main__':
    import argparse
    p = argparse.ArgumentParser()
    p.add_argument('--package')
    p.add_argument('--audio-root')
    p.add_argument('--output')
    p.add_argument('--bass', action='store_true')
    args = p.parse_args()
    print(json.dumps(build(args.package, args.audio_root, args.output, bass=args.bass), indent=2))
