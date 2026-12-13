# Opens the art packages (.cpg) whose MPQ archive is under a one-byte XOR and saves a copy of the package in the clear.
import os
import struct



HEADER_GRID = 0x200
SCAN_BYTES = 4 << 20
CHUNK_SIZE = 1 << 24
SIGNATURE = b'MPQ\x1a'


def _table(k):
    return bytes(c ^ k for c in range(256))


def _pe_end(begin_pos):
    if begin_pos[:2] != b'MZ' or len(begin_pos) < 0x40:
        return None
    pe = struct.unpack_from('<I', begin_pos, 0x3C)[0]
    if not 0 < pe < len(begin_pos) - 24 or begin_pos[pe:pe + 4] != b'PE\0\0':
        return None
    n, opt = struct.unpack_from('<H', begin_pos, pe + 6)[0], struct.unpack_from('<H', begin_pos, pe + 20)[0]
    sec = pe + 24 + opt
    end_pos = 0
    for i in range(n):
        if sec + 40 * i + 40 > len(begin_pos):
            return None
        raw_size, raw_pos = struct.unpack_from('<II', begin_pos, sec + 40 * i + 16)
        end_pos = max(end_pos, raw_pos + raw_size)
    return end_pos or None


def _header_at(d32, o, sz):
    if len(d32) < 32:
        return None
    k = d32[0] ^ SIGNATURE[0]
    if k == 0 or bytes(c ^ k for c in d32[:4]) != SIGNATURE:
        return None
    h = d32.translate(_table(k))
    mpq_header_len, _archive_size, _ver, _sector_shift, pos_h, pos_b, n_h, n_b = struct.unpack_from('<IIHHIIII', h, 4)
    if mpq_header_len != 0x20 or not 0 < n_h <= 0x100000 or not 0 < n_b <= 0x100000 or n_h & (n_h - 1):
        return None
    if o + pos_h + n_h * 16 > sz or o + pos_b + n_b * 16 > sz:
        return None
    return k


def probe_scan(file_path):
    try:
        sz = os.path.getsize(file_path)
        with open(file_path, 'rb') as f:
            begin_pos = f.read(min(SCAN_BYTES, sz))
            overlay_pos = _pe_end(begin_pos)
            cands = ([overlay_pos] if overlay_pos is not None and overlay_pos + 32 <= sz else []) + list(
                range(0, max(len(begin_pos) - 31, 0), HEADER_GRID)
            )
            for o in cands:
                if o + 32 <= len(begin_pos):
                    d32 = begin_pos[o:o + 32]
                else:
                    f.seek(o)
                    d32 = f.read(32)
                k = _header_at(d32, o, sz)
                if k is not None:
                    return o, k
    except (OSError, TypeError, ValueError, struct.error):
        return None
    return None


_PLAIN_CACHE = []


def _file_identity(file_path):
    try:
        st = os.stat(file_path)
    except (OSError, TypeError, ValueError):
        return None
    return (os.path.normcase(os.path.abspath(file_path)), st.st_size, st.st_mtime_ns)


def plaintext(file_path, finding):
    ident = _file_identity(file_path)
    if _PLAIN_CACHE and ident is not None and _PLAIN_CACHE[0][:2] == (ident, finding):
        return _PLAIN_CACHE[0][2]
    o, k = finding
    t = _table(k)
    pieces = []
    with open(file_path, 'rb') as f:
        pieces.append(f.read(o))
        while True:
            b = f.read(CHUNK_SIZE)
            if not b:
                break
            pieces.append(b.translate(t))
    d = b''.join(pieces)
    del pieces
    del _PLAIN_CACHE[:]
    if ident is not None:
        _PLAIN_CACHE.append((ident, finding, d))
    return d


def view_name(file_path, finding):
    import mpqread

    class MaskedView(mpqread.BytesOnDisk):
        def _from_disk(self, begin, n):
            raw_data = mpqread.BytesOnDisk._from_disk(self, begin, n)
            o, k = finding
            if begin + len(raw_data) <= o:
                return raw_data
            cut = max(0, o - begin)
            return raw_data[:cut] + raw_data[cut:].translate(_table(k))

    return MaskedView(file_path)

