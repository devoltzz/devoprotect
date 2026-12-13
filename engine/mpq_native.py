# Validates and reads the MPQ blocks in native code (native/mpq_blocks, Rust, on threads) when its library is there; what it does not decide, and everything without it, runs in Python.
import ctypes
import os
import struct
import sys


HERE = os.path.dirname(os.path.abspath(__file__))
DLL = 'mpq_blocks.so' if sys.platform.startswith('linux') else 'mpq_blocks.dll'
VERSION = 2
_LOADED_DLL = [None]
_NATIVE_SOUND = [None]

REQUEST = struct.Struct('<IIIIIIQQ')
ANSWER = struct.Struct('<iiqqq8sIIQQQ')
UNDECIDED = object()

FLAG_ENCRYPT = 0x00010000
FLAG_EXISTS = 0x80000000


def _paths():
    out = [os.environ.get('MPQ_NATIVE') or '', os.path.join(HERE, DLL),
           os.path.normpath(os.path.join(HERE, '..', 'cache', 'mpq_blocks', DLL))]
    if getattr(sys, '_MEIPASS', None):
        out.append(os.path.join(sys._MEIPASS, DLL))
    return [p for p in out if p and p != '0']


def _dll():
    if _LOADED_DLL[0] is None:
        _LOADED_DLL[0] = False
        if os.name == 'nt' or sys.platform.startswith('linux'):
            for p in _paths():
                if not os.path.isfile(p):
                    continue
                try:
                    dll = ctypes.CDLL(p)
                    dll.mpqb_versao.restype = ctypes.c_uint32
                    if dll.mpqb_versao() != VERSION:
                        continue
                    dll.mpqb_lote.argtypes = [ctypes.c_uint32, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_uint64,
                                              ctypes.c_uint64, ctypes.c_char_p, ctypes.c_void_p, ctypes.c_size_t,
                                              ctypes.c_uint32]
                    dll.mpqb_lote.restype = ctypes.c_int
                    dll.mpqb_solta.argtypes = [ctypes.c_uint64, ctypes.c_uint64, ctypes.c_uint64]
                    dll.mpqb_solta.restype = None
                    for f in (dll.mpqb_inflate, dll.mpqb_setor):
                        f.argtypes = [ctypes.c_char_p, ctypes.c_size_t, ctypes.c_size_t, ctypes.c_void_p,
                                      ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
                        f.restype = ctypes.c_int
                except (OSError, AttributeError):
                    continue
                _LOADED_DLL[0] = dll
                break
    return _LOADED_DLL[0]


def default_threads():
    v = os.environ.get('MPQ_NATIVE_THREADS')
    if v and v.isdigit() and int(v) > 0:
        return int(v)
    return max(1, min(os.cpu_count() or 1, 8))


def _texts():
    import mpqread as R
    return R


def validate_text(r):
    R = _texts()
    code_part, sub, a, b, c, pre = r
    if code_part == 1:
        return 'invalid', 'block without the exists flag'
    if code_part == 2:
        return 'invalid', 'data past the end of the file'
    if code_part == 3:
        return 'ok', R.VALID_FOR_GAME_ONLY
    if code_part == 4:
        return 'ok', 'empty'
    if code_part == 5:
        return 'invalid', 'the declared size (%d B) is above the limit of %d MB' % (a, b)
    if code_part == 6:
        return 'uncertain', 'encrypted, single unit, without a name'
    if code_part == 7:
        return 'invalid', 'encrypted without a name: no key makes the sector table start at its own size'
    if code_part == 8:
        return 'uncertain', 'encrypted, uncompressed, without a name and without the start of a known format'
    if code_part == 9:
        return 'ok', 'single unit'
    if code_part == 10:
        return 'invalid', 'single unit with %d B of %d' % (a, b)
    if code_part == 12:
        return 'ok', 'compressed single unit'
    if code_part == 13:
        return 'invalid', 'not compressed with %d B stored for %d' % (a, b)
    if code_part == 14:
        return 'ok', 'not compressed'
    if code_part == 15:
        return 'invalid', 'block smaller than the sector table'
    if code_part == 16:
        return 'invalid', 'the sector table does not start at its own size (%d, expected %d)' % (a, b)
    if code_part == 17:
        return 'invalid', 'sector table out of order'
    if code_part == 18:
        return 'invalid', 'the sector table ends at %d, the block has %d' % (a, b)
    if code_part == 19:
        if sub == 1:
            return 'invalid', 'sector %d has %d B, more than the %d of the file' % (a, b, c)
        if sub == 5:
            return 'invalid', 'sector %d decompresses to %d B, expected %d' % (a, b, c)
        return 'invalid', 'sector %d does not decompress (%s)' % (a, _sector_error(sub, b, pre)[:60])
    if code_part == 20:
        return 'ok', R.VALID_SLACK
    if code_part == 21:
        return 'ok', '%d sector(s)' % a
    return None


def _sector_error(sub, b, pre):
    if sub == 2:
        return 'inflate: the stream gives more than the %d B of the sector' % b
    if sub == 3:
        return 'inflate failed: %s' % pre.hex()
    return 'index out of range'


def read_result(r, bi, data_bytes):
    code_part, sub, a, b, c, pre = r
    if code_part == 0:
        return data_bytes
    if code_part == 1:
        return None
    if code_part == 30:
        raise ValueError('block %d: smaller than the sector table (%d B)' % (bi, a))
    if code_part == 31:
        raise ValueError('block %d: sector table out of order at sector %d (%d > %d)' % (bi, a, b, c))
    if code_part == 32:
        raise ValueError('block %d: sector %d has %d B, more than the file sector (%d)' % (bi, a, b, c))
    if code_part == 33:
        raise ValueError('block %d: the sector table starts at %d, more than 0x400 past its size (%d)'
                         % (bi, a, b))
    if code_part == 34:
        raise ValueError('block %d: sector %d goes past the end of the file' % (bi, a))
    if code_part == 35:
        raise ValueError('inflate: the stream gives more than the %d B of the sector' % a)
    if code_part == 36:
        raise ValueError('inflate failed: %s' % pre.hex())
    if code_part == 37:
        raise IndexError('index out of range')
    if code_part == 38:
        raise ValueError('block %d: the uncompressed file (%d B) goes past the end of the MPQ' % (bi, a))
    if code_part == 39:
        raise ValueError('block %d: the declared size (%d B) is above the limit of %d MB' % (bi, a, b))
    return UNDECIDED


class Native(object):
    UNDECIDED = UNDECIDED

    def __init__(self, dll):
        self.dll = dll

    def validate_1(self, a, bi, fname=None, _key=None):
        if not self.serve(a):
            return None
        off, cs, fs, fl = a.blocks[bi]
        method, hash_key = 0, 0
        if fname is not None:
            method = 1
            if fl & FLAG_ENCRYPT:
                import mpqread as R
                hash_key, method = R.key_from_name(fname, off, fs, fl), 3
        elif _key is not None:
            hash_key, method = _key & 0xFFFFFFFF, 2
        resp = ctypes.create_string_buffer(ANSWER.size)
        if self.dll.mpqb_lote(0, a.d, len(a.d), a.h.offset, a.sector_size,
                              REQUEST.pack(off, cs, fs, fl, method, hash_key, 0, 0), resp, 1, 1) != 0:
            return None
        r = ANSWER.unpack_from(resp, 0)
        return validate_text((r[0], r[1], r[2], r[3], r[4], r[5][:r[6]]))

    @staticmethod
    def serve(a):
        return type(getattr(a, 'd', None)) is bytes and a.sector_size > 0

    def _call(self, op, a, requested_ones, search_threads):
        k = len(requested_ones)
        buf = b''.join(REQUEST.pack(*p) for p in requested_ones)
        resp = ctypes.create_string_buffer(ANSWER.size * k)
        if self.dll.mpqb_lote(op, a.d, len(a.d), a.h.offset, a.sector_size, buf, resp, k,
                              search_threads or default_threads()) != 0:
            return None
        return [ANSWER.unpack_from(resp, i * ANSWER.size) for i in range(k)]

    def validate_batch(self, a, pairs, search_threads=None, _key=None):
        if not pairs:
            return []
        if not self.serve(a):
            return [None] * len(pairs)
        import mpqread as R
        requested_ones = []
        for i, (bi, fname) in enumerate(pairs):
            off, cs, fs, fl = a.blocks[bi]
            method, hash_key = 0, 0
            if fname is not None:
                method = 1
                if fl & FLAG_ENCRYPT:
                    hash_key, method = R.key_from_name(fname, off, fs, fl), 3
            elif _key and i in _key:
                hash_key, method = _key[i] & 0xFFFFFFFF, 2
            requested_ones.append((off, cs, fs, fl, method, hash_key, 0, 0))
        rs = self._call(0, a, requested_ones, search_threads)
        if rs is None:
            return [None] * len(pairs)
        return [validate_text((r[0], r[1], r[2], r[3], r[4], r[5][:r[6]])) for r in rs]

    def read_batch(self, a, requested_ones, search_threads=None):
        if not requested_ones:
            return []
        if not self.serve(a):
            return [UNDECIDED] * len(requested_ones)
        import mpqread as R
        out = [UNDECIDED] * len(requested_ones)
        batch, idx = [], []
        for i, (fname, bi, hash_key) in enumerate(requested_ones):
            if bi >= len(a.blocks):
                out[i] = None
                continue
            off, cs, fs, fl = a.blocks[bi]
            if not (fl & FLAG_EXISTS) or bi >= 0xFFFFFFFE:
                out[i] = None
                continue
            if fs == 0:
                out[i] = b''
                continue
            method, k = 0, 0
            if fl & FLAG_ENCRYPT:
                if hash_key is not None:
                    k, method = hash_key & 0xFFFFFFFF, 2
                elif fname is not None:
                    k, method = R.key_from_name(fname, off, fs, fl), 3
                else:
                    continue
            if fs > R.FILE_SIZE_CAP:
                continue
            batch.append((off, cs, fs, fl, method, k, 0, 0))
            idx.append((i, bi))
        if batch:
            rs = self._call(1, a, batch, search_threads)
            if rs is not None:
                for (i, bi), r in zip(idx, rs):
                    data_bytes = b''
                    if r[9]:
                        try:
                            data_bytes = ctypes.string_at(r[9], r[8])
                        finally:
                            self.dll.mpqb_solta(r[9], r[8], r[10])
                    try:
                        out[i] = read_result((r[0], r[1], r[2], r[3], r[4], r[5][:r[6]]), bi, data_bytes)
                    except Exception as e:
                        out[i] = e
        return out

    def read_data(self, a, fname, bi, hash_key=None):
        r = self.read_batch(a, [(fname, bi, hash_key)], search_threads=1)[0]
        if isinstance(r, BaseException):
            raise r
        return r

    def inflate(self, body, expected):
        out = ctypes.create_string_buffer(expected + 1)
        n = ctypes.c_size_t()
        r = self.dll.mpqb_inflate(bytes(body), len(body), expected, out, expected + 1, ctypes.byref(n))
        if r == 0:
            return out.raw[:n.value]
        if r == 1:
            raise ValueError('inflate: the stream gives more than the %d B of the sector' % expected)
        raise ValueError('inflate failed: %s' % bytes(body[:8]).hex())

    def sector_bytes(self, sector, expected):
        out = ctypes.create_string_buffer(max(expected, len(sector)) + 1)
        n = ctypes.c_size_t()
        r = self.dll.mpqb_setor(bytes(sector), len(sector), expected, out, len(out), ctypes.byref(n))
        if r == 0:
            return out.raw[:n.value]
        if r == -1:
            return UNDECIDED
        if r == 4:
            raise IndexError('index out of range')
        if r == 2:
            raise ValueError('inflate: the stream gives more than the %d B of the sector' % expected)
        body = sector[1:]
        raise ValueError('inflate failed: %s' % bytes(body[:8]).hex())


def load_data():
    if os.environ.get('MPQ_NATIVE') == '0' or sys.platform == 'emscripten':
        return None
    if _NATIVE_SOUND[0] is None:
        dll = _dll()
        _NATIVE_SOUND[0] = Native(dll) if dll else False
    return _NATIVE_SOUND[0] or None

