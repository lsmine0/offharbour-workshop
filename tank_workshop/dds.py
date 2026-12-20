"""Self-contained legacy DDS BC1/BC3 writer; Pillow is only used for resizing.

``write_dds`` accepts a Pillow image or an H x W x 4 uint8 RGBA array.
DXT1/BC1 has binary alpha (threshold 128); use DXT5/BC3 for smooth alpha.
``semantic`` controls mip filtering: data=BOX, color=linear-light sRGB,
normal99a=ANM A=X and G=Y with vector reconstruction/normalization.
No Pillow DXT encoder, external converter, or optional plugin is required.
"""
from pathlib import Path
import struct

import numpy as np
from PIL import Image

__all__ = ["write_dds", "inspect_dds"]

_DDSD_CAPS = 0x1
_DDSD_HEIGHT = 0x2
_DDSD_WIDTH = 0x4
_DDSD_PIXELFORMAT = 0x1000
_DDSD_MIPMAPCOUNT = 0x20000
_DDSD_LINEARSIZE = 0x80000
_DDSCAPS_TEXTURE = 0x1000
_DDSCAPS_COMPLEX = 0x8
_DDSCAPS_MIPMAP = 0x400000
_REQUIRED_FLAGS = (_DDSD_CAPS | _DDSD_HEIGHT | _DDSD_WIDTH |
                   _DDSD_PIXELFORMAT | _DDSD_LINEARSIZE)
_BLOCK_BYTES = {"DXT1": 8, "DXT5": 16}
# Bounded temporary palettes/distances even for large source images.
_BATCH_BLOCKS = 4096
_BOX = Image.Resampling.BOX


def _level_size(width, height, block_bytes):
    return ((width + 3) // 4) * ((height + 3) // 4) * block_bytes


def _dimensions(width, height):
    while True:
        yield width, height
        if width == 1 and height == 1:
            return
        width, height = max(1, width // 2), max(1, height // 2)


def _rgba(image):
    if isinstance(image, Image.Image):
        result = np.asarray(image.convert("RGBA"), dtype=np.uint8)
    elif isinstance(image, np.ndarray):
        result = image
    else:
        raise TypeError("image_or_rgba must be a Pillow image or uint8 RGBA ndarray")
    if result.dtype != np.uint8:
        raise ValueError("RGBA arrays must have dtype uint8")
    if result.ndim != 3 or result.shape[2] != 4:
        raise ValueError("RGBA arrays must have shape (height, width, 4)")
    if result.shape[0] < 1 or result.shape[1] < 1:
        raise ValueError("DDS dimensions must be positive")
    if max(result.shape[:2]) > 0xFFFFFFFF:
        raise ValueError("DDS dimensions exceed the legacy header range")
    return result


def _box_float(values, size):
    """Resize float channels without Pillow's 8-bit intermediate quantization."""
    return np.stack([
        np.asarray(Image.fromarray(values[:, :, c].astype(np.float32), mode="F")
                   .resize(size, _BOX), dtype=np.float32)
        for c in range(values.shape[2])
    ], axis=2)


def _quantize(values):
    return np.clip(np.rint(values), 0, 255).astype(np.uint8)


def _next_mip(rgba, semantic):
    size = (max(1, rgba.shape[1] // 2), max(1, rgba.shape[0] // 2))
    if semantic == "data":
        # RGBA.resize premultiplies RGB by alpha in Pillow. Texture channels
        # are independent data, so filter float planes instead.
        return _quantize(_box_float(rgba, size))
    values = rgba.astype(np.float32) / 255.0
    if semantic == "color":
        rgb = values[:, :, :3]
        linear = np.where(rgb <= 0.04045, rgb / 12.92,
                          ((rgb + 0.055) / 1.055) ** 2.4)
        resized = _box_float(np.concatenate((linear, values[:, :, 3:4]), axis=2), size)
        rgb = resized[:, :, :3]
        srgb = np.where(rgb <= 0.0031308, rgb * 12.92,
                        1.055 * np.maximum(rgb, 0.0) ** (1.0 / 2.4) - 0.055)
        return _quantize(np.concatenate((srgb, resized[:, :, 3:4]), axis=2) * 255.0)
    # Native WoT ANM normal99a: A stores X, G stores Y; R/B are masks.
    # Source-convention Y inversion belongs to the material converter.
    x = values[:, :, 3] * 2.0 - 1.0
    y = values[:, :, 1] * 2.0 - 1.0
    z = np.sqrt(np.maximum(0.0, 1.0 - x * x - y * y))
    xyz = np.stack((x, y, z), axis=2)
    xyz /= np.maximum(np.linalg.norm(xyz, axis=2, keepdims=True), 1e-20)
    averaged = _box_float(xyz, size)
    lengths = np.linalg.norm(averaged, axis=2, keepdims=True)
    # Opposing tangent normals cancel: choose the neutral +Z normal.
    averaged = np.divide(averaged, lengths, out=np.zeros_like(averaged),
                         where=lengths > 1e-12)
    out = _quantize(_box_float(values, size) * 255.0)
    out[:, :, 3] = _quantize((averaged[:, :, 0] + 1.0) * 127.5)
    out[:, :, 1] = _quantize((averaged[:, :, 1] + 1.0) * 127.5)
    return out


def _blocks(rgba):
    """Yield bounded N x 16 x 4 batches in DDS row-major block order.

    Clamp source indices to repeat edge texels, including every 1x1 level.
    Index construction and encoding are vectorized; no Python texel loops.
    """
    height, width = rgba.shape[:2]
    columns, rows = (width + 3) // 4, (height + 3) // 4
    texel_x = np.tile(np.arange(4), 4)
    texel_y = np.repeat(np.arange(4), 4)
    for start in range(0, columns * rows, _BATCH_BLOCKS):
        block_ids = np.arange(start, min(start + _BATCH_BLOCKS, columns * rows))
        xs = np.minimum((block_ids % columns)[:, None] * 4 + texel_x, width - 1)
        ys = np.minimum((block_ids // columns)[:, None] * 4 + texel_y, height - 1)
        yield rgba[ys, xs]


def _rgb565(rgb):
    rgb = rgb.astype(np.uint32)
    return (((rgb[:, 0] * 31 + 127) // 255) << 11 |
            ((rgb[:, 1] * 63 + 127) // 255) << 5 |
            ((rgb[:, 2] * 31 + 127) // 255)).astype(np.uint16)


def _unpack565(packed):
    packed = packed.astype(np.int32)
    r, g, b = packed >> 11, (packed >> 5) & 63, packed & 31
    return np.stack(((r << 3) | (r >> 2), (g << 2) | (g >> 4),
                     (b << 3) | (b >> 2)), axis=1)


def _bc1(blocks, binary_alpha=False):
    rgb = blocks[:, :, :3].astype(np.int32)
    transparent = blocks[:, :, 3] < 128 if binary_alpha else np.zeros(blocks.shape[:2], bool)
    has_alpha = transparent.any(axis=1)
    # Transparent texels must not drag visible color endpoint bounds to black.
    low = np.where(transparent[:, :, None], 255, rgb).min(axis=1)
    high = np.where(transparent[:, :, None], 0, rgb).max(axis=1)
    all_alpha = transparent.all(axis=1)
    low[all_alpha] = 0
    high[all_alpha] = 0
    lo, hi = _rgb565(low), _rgb565(high)
    c0, c1 = np.where(has_alpha, lo, hi), np.where(has_alpha, hi, lo)
    p0, p1 = _unpack565(c0), _unpack565(c1)
    palette = np.stack((p0, p1, (2 * p0 + p1) // 3, (p0 + 2 * p1) // 3), axis=1)
    palette[has_alpha, 2] = (p0[has_alpha] + p1[has_alpha]) // 2
    distances = ((rgb[:, :, None, :] - palette[:, None, :, :]) ** 2).sum(axis=3)
    distances[has_alpha, :, 3] = np.iinfo(np.int32).max
    indices = distances.argmin(axis=2).astype(np.uint32)
    indices[transparent] = 3
    bits = np.bitwise_or.reduce(indices << (np.arange(16, dtype=np.uint32) * 2), axis=1)
    result = np.empty((len(blocks), 8), dtype=np.uint8)
    result[:, :2] = np.ascontiguousarray(c0, dtype="<u2").view(np.uint8).reshape(-1, 2)
    result[:, 2:4] = np.ascontiguousarray(c1, dtype="<u2").view(np.uint8).reshape(-1, 2)
    result[:, 4:] = np.ascontiguousarray(bits, dtype="<u4").view(np.uint8).reshape(-1, 4)
    return result


def _bc3(blocks):
    alpha = blocks[:, :, 3].astype(np.int32)
    a0, a1 = alpha.max(axis=1), alpha.min(axis=1)
    palette = np.empty((len(blocks), 8), dtype=np.int32)
    palette[:, 0], palette[:, 1] = a0, a1
    for index in range(2, 8):
        palette[:, index] = ((8 - index) * a0 + (index - 1) * a1) // 7
    # The equal-endpoint case uses the DXT5 six-alpha palette. Index zero
    # remains exact even when a constant is neither 0 nor 255.
    equal = a0 == a1
    for index in range(2, 6):
        palette[equal, index] = ((6 - index) * a0[equal] + (index - 1) * a1[equal]) // 5
    palette[equal, 6], palette[equal, 7] = 0, 255
    indices = np.abs(alpha[:, :, None] - palette[:, None, :]).argmin(axis=2).astype(np.uint64)
    bits = np.bitwise_or.reduce(indices << (np.arange(16, dtype=np.uint64) * 3), axis=1)
    result = np.empty((len(blocks), 16), dtype=np.uint8)
    result[:, 0], result[:, 1] = a0, a1
    for byte in range(6):
        result[:, 2 + byte] = (bits >> (byte * 8)) & 255
    result[:, 8:] = _bc1(blocks)
    return result


def _header(width, height, compression, mip_count):
    flags = _REQUIRED_FLAGS
    caps = _DDSCAPS_TEXTURE
    if mip_count > 1:
        flags |= _DDSD_MIPMAPCOUNT
        caps |= _DDSCAPS_COMPLEX | _DDSCAPS_MIPMAP
    linear_size = _level_size(width, height, _BLOCK_BYTES[compression])
    if linear_size > 0xFFFFFFFF:
        raise ValueError("DDS top-level linear size exceeds the legacy header range")
    fields = [124, flags, height, width, linear_size, 0, mip_count]
    fields += [0] * 11
    fields += [32, 4, int.from_bytes(compression.encode("ascii"), "little"), 0, 0, 0, 0, 0]
    fields += [caps, 0, 0, 0, 0]
    return b"DDS " + struct.pack("<31I", *fields)


def write_dds(path, image_or_rgba, *, compression="DXT5", mipmaps=True, semantic="data"):
    """Write a standard 128-byte-header DDS and return its inspection report.

    BC1/BC3 are accepted aliases for DXT1/DXT5. ``mipmaps=True`` writes the
    entire floor-halved chain through 1x1; false writes only the base level.
    Color mips filter RGB in linear light and alpha as ordinary data.
    R/B masks in normal99a are ordinary BOX-filtered data.
    """
    if not isinstance(compression, str):
        raise ValueError("compression must be DXT1 or DXT5")
    compression = {"BC1": "DXT1", "BC3": "DXT5"}.get(compression.upper(), compression.upper())
    if compression not in _BLOCK_BYTES:
        raise ValueError("compression must be DXT1 or DXT5")
    if not isinstance(mipmaps, bool):
        raise ValueError("mipmaps must be a bool")
    if not isinstance(semantic, str) or semantic not in ("data", "color", "normal99a"):
        raise ValueError("semantic must be data, color, or normal99a")
    rgba = _rgba(image_or_rgba)
    height, width = rgba.shape[:2]
    dimensions = list(_dimensions(width, height)) if mipmaps else [(width, height)]
    header = _header(width, height, compression, len(dimensions))
    target = Path(path)
    encoder = _bc1 if compression == "DXT1" else _bc3
    # Stream the bounded encoded batches; retain only one uncompressed level.
    with target.open("wb") as stream:
        stream.write(header)
        for level in range(len(dimensions)):
            if level:
                rgba = _next_mip(rgba, semantic)
            for blocks in _blocks(rgba):
                encoded = encoder(blocks, binary_alpha=True) if compression == "DXT1" else encoder(blocks)
                stream.write(encoded.tobytes())
    report = inspect_dds(target)
    report.update(semantic=semantic, mipmaps=mipmaps)
    return report


def inspect_dds(source):
    """Inspect a legacy 2D DXT1/DXT5 DDS path or bytes, checking exact length.

    ``levels`` lists absolute file offsets and block-rounded sizes. Invalid
    headers, unsupported formats, truncated payloads and trailing bytes raise
    ValueError. No decoded pixels or external tools are needed.
    """
    if isinstance(source, (bytes, bytearray, memoryview)):
        data = bytes(source)
        path = None
    else:
        path = Path(source)
        # Only read the header: inspections of large files are constant-memory.
        with path.open("rb") as stream:
            data = stream.read(128)
            stream.seek(0, 2)
            file_size = stream.tell()
    if path is None:
        file_size = len(data)
    if len(data) < 128 or data[:4] != b"DDS ":
        raise ValueError("DDS requires its magic and a complete 128-byte header")
    f = struct.unpack_from("<31I", data, 4)
    header_size, flags, height, width, linear_size, depth, raw_mips = f[:7]
    if header_size != 124 or f[18] != 32:
        raise ValueError("invalid DDS header or pixel format size")
    if not width or not height:
        raise ValueError("DDS dimensions must be positive")
    if (flags & _REQUIRED_FLAGS) != _REQUIRED_FLAGS or flags & 0x8:
        raise ValueError("compressed DDS requires LINEARSIZE, not PITCH, and all required flags")
    fourcc = struct.pack("<I", f[20])
    if f[19] != 4 or fourcc not in (b"DXT1", b"DXT5"):
        raise ValueError("only legacy FOURCC DXT1/DXT5 DDS is supported")
    compression = fourcc.decode("ascii")
    if depth not in (0, 1) or f[27] != 0 or flags & 0x800000:
        raise ValueError("only 2D DDS textures without cubemap/volume caps are supported")
    mip_count = raw_mips or 1
    all_dimensions = list(_dimensions(width, height))
    if mip_count > len(all_dimensions):
        raise ValueError("DDS mip count exceeds the full 1x1 chain")
    caps = f[26]
    if not caps & _DDSCAPS_TEXTURE:
        raise ValueError("DDSCAPS_TEXTURE is required")
    if mip_count > 1 and (not flags & _DDSD_MIPMAPCOUNT or
                          (caps & (_DDSCAPS_COMPLEX | _DDSCAPS_MIPMAP)) !=
                          (_DDSCAPS_COMPLEX | _DDSCAPS_MIPMAP)):
        raise ValueError("multiple mip levels require MIPMAPCOUNT and COMPLEX/MIPMAP caps")
    block_bytes = _BLOCK_BYTES[compression]
    if linear_size != _level_size(width, height, block_bytes):
        raise ValueError("DDS LINEARSIZE does not match its top-level block payload")
    levels = []
    offset = 128
    for index, (w, h) in enumerate(all_dimensions[:mip_count]):
        size = _level_size(w, h, block_bytes)
        levels.append({"level": index, "width": w, "height": h,
                       "size": size, "offset": offset,
                       "blocks_x": (w + 3) // 4, "blocks_y": (h + 3) // 4})
        offset += size
    if file_size != offset:
        raise ValueError("DDS payload length mismatch: expected %d bytes, found %d" % (offset, file_size))
    result = {"width": width, "height": height, "size": [width, height],
              "compression": compression, "fourcc": compression,
              "mip_count": mip_count, "mipmap_count": mip_count,
              "mipmaps": mip_count > 1, "complete_mip_chain": mip_count == len(all_dimensions),
              "header_size": 128, "flags": flags, "caps": caps,
              "linear_size": linear_size, "block_bytes": block_bytes,
              "levels": levels, "data_size": offset - 128, "byte_length": offset}
    if path is not None:
        result["path"] = str(path.resolve())
    return result
