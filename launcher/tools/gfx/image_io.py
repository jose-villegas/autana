"""Read bottom-up BMP and 8-bit PNG rows and encode PNGs with the ESP-IDF Python standard library."""

import struct
import zlib

PNG_GREY, PNG_RGB, PNG_INDEXED, PNG_RGBA = 0, 2, 3, 6


class Image:
    """Rows of (r, g, b) bytes, top row first; `alpha`, when the source had
    an alpha channel, rows of one coverage byte a pixel (0 clear, 255 solid)."""

    def __init__(self, width, height, rows, alpha=None):
        self.width = width
        self.height = height
        self.rows = rows
        self.alpha = alpha

    @property
    def opaque(self):
        """True when no pixel's alpha is below 255."""
        return self.alpha is None or all(min(row) == 255 for row in self.alpha)

    def pixel(self, x, y):
        row = self.rows[y]
        return row[x * 3], row[x * 3 + 1], row[x * 3 + 2]

    def coverage(self, x, y):
        """The pixel's alpha, 255 for a source without one."""
        return 255 if self.alpha is None else self.alpha[y][x]


def read_bmp(data):
    if data[:2] != b"BM":
        raise ValueError("not a BMP: missing the 'BM' signature")
    pixel_offset, = struct.unpack_from("<I", data, 10)
    width, height = struct.unpack_from("<ii", data, 18)
    depth, = struct.unpack_from("<H", data, 28)
    if depth != 24:
        raise ValueError("expected a 24bpp BMP, got %dbpp" % depth)
    if height <= 0:
        raise ValueError("expected a positive (bottom-up) height, got %d" % height)

    stride = ((width * 3 + 3) // 4) * 4
    rows = []
    for y in range(height):
        start = pixel_offset + (height - 1 - y) * stride
        bgr = data[start:start + width * 3]
        rgb = bytearray(len(bgr))
        rgb[0::3], rgb[1::3], rgb[2::3] = bgr[2::3], bgr[1::3], bgr[0::3]
        rows.append(bytes(rgb))
    return Image(width, height, rows)


def _unfilter(raw, width, height, bpp, unfiltered):
    """Undoes each scanline's filter, the five of the PNG spec (W3C PNG Specification),
    Paeth included."""
    stride = width * bpp
    out = []
    previous = bytearray(stride)
    pos = 0
    for _ in range(height):
        method = raw[pos]
        line = bytearray(raw[pos + 1:pos + 1 + stride])
        pos += 1 + stride
        if unfiltered and method != 0:
            raise ValueError("expected unfiltered PNG rows")
        if method == 0:
            out.append(bytes(line))
            previous = line
            continue
        for i in range(stride):
            left = line[i - bpp] if i >= bpp else 0
            up = previous[i]
            upleft = previous[i - bpp] if i >= bpp else 0
            if method == 1:
                line[i] = (line[i] + left) & 0xff
            elif method == 2:
                line[i] = (line[i] + up) & 0xff
            elif method == 3:
                line[i] = (line[i] + (left + up) // 2) & 0xff
            elif method == 4:
                p = left + up - upleft
                pa, pb, pc = abs(p - left), abs(p - up), abs(p - upleft)
                if pa <= pb and pa <= pc:
                    nearest = left
                elif pb <= pc:
                    nearest = up
                else:
                    nearest = upleft
                line[i] = (line[i] + nearest) & 0xff
            else:
                raise ValueError("unknown PNG filter %d" % method)
        out.append(bytes(line))
        previous = line
    return out


def read_png(data, *, rgb_only=False, unfiltered=False):
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("not a PNG")

    pos = 8
    header = None
    palette = b""
    idat = []
    while pos < len(data):
        length, = struct.unpack_from(">I", data, pos)
        tag = data[pos + 4:pos + 8]
        body = data[pos + 8:pos + 8 + length]
        pos += 12 + length
        if tag == b"IHDR":
            header = struct.unpack(">IIBBBBB", body)
        elif tag == b"PLTE":
            palette = body
        elif tag == b"IDAT":
            idat.append(body)
        elif tag == b"IEND":
            break

    if header is None:
        raise ValueError("PNG with no IHDR")
    width, height, depth, colour, compression, filtering, interlace = header
    if depth != 8 or compression != 0 or filtering != 0 or interlace != 0:
        raise ValueError("only 8-bit, non-interlaced PNGs are read here")
    if rgb_only and colour != PNG_RGB:
        raise ValueError("expected an 8-bit RGB PNG without interlace")
    samples = {PNG_GREY: 1, PNG_RGB: 3, PNG_INDEXED: 1, PNG_RGBA: 4}
    if colour not in samples:
        raise ValueError("unsupported PNG colour type %d" % colour)

    lines = _unfilter(zlib.decompress(b"".join(idat)), width, height, samples[colour], unfiltered)

    if colour == PNG_RGB:
        return Image(width, height, lines)

    rows = []
    alpha = [] if colour == PNG_RGBA else None
    for line in lines:
        if colour == PNG_RGBA:
            alpha.append(bytes(line[3::4]))
        rgb = bytearray(width * 3)
        for x in range(width):
            if colour == PNG_INDEXED:
                index = line[x] * 3
                rgb[x * 3:x * 3 + 3] = palette[index:index + 3]
            elif colour == PNG_GREY:
                rgb[x * 3] = rgb[x * 3 + 1] = rgb[x * 3 + 2] = line[x]
            else:
                rgb[x * 3:x * 3 + 3] = line[x * 4:x * 4 + 3]
        rows.append(bytes(rgb))
    return Image(width, height, rows, alpha)


def encode_png(width: int, height: int, rows, colour: int = PNG_RGB) -> bytes:
    """An 8-bit PNG of `rows` in PNG colour type `colour`, top row first, unfiltered.
    A chunk is a 4-byte big-endian length, the 4-byte type, the data, then a
    big-endian CRC32 over type+data; the file is these end to end after the
    fixed 8-byte signature."""
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xffffffff)

    raw = b"".join(b"\x00" + bytes(row) for row in rows)    # filter byte 0 = None
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, colour, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


def write_png(path, width, height, rows):
    with open(path, "wb") as f:
        f.write(encode_png(width, height, rows))
