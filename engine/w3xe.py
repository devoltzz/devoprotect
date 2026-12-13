# The W3XE map of the Reforged campaigns (the whole MPQ archive in AES-256-CCM under an xorshift32 layer): decrypted without the license, the tag checked.
import hashlib
import struct


TAIL_SIZE = 0x40
MIN_HEADER = 0x6C
ZEROS_OFFSET, ZEROS_LEN = 0x16, 0x16
NONCE_LEN = 10
NONCE_SCAN = 0x400
MAGICS = (b'MPQ\x1a', b'HM3W')
SALTS = (b'W3MEAES0', b'W3MEAES1')
M32 = 0xFFFFFFFF


class W3xeError(Exception):
    pass


def step(s):
    s ^= (s << 13) & M32
    s ^= s >> 17
    s ^= (s << 5) & M32
    return s


def _base():
    rows = [0] * 32
    for j in range(32):
        v = step(1 << j)
        for i in range(32):
            if (v >> i) & 1:
                rows[i] |= 1 << j
    return rows


BASE = _base()


def _mul(a, b):
    out = []
    for m in b:
        r = 0
        while m:
            low = m & -m
            r ^= a[low.bit_length() - 1]
            m ^= low
        out.append(r)
    return out


def _pow(n):
    r = [1 << i for i in range(32)]
    e = BASE
    while n:
        if n & 1:
            r = _mul(e, r)
        e = _mul(e, e)
        n >>= 1
    return r


def _apply(rows, v):
    out = 0
    for i, row in enumerate(rows):
        if bin(row & v).count('1') & 1:
            out |= 1 << i
    return out


def state_at(seed, n):
    return _apply(_pow(n), seed) if n else seed


def xorstream_seed(data):
    n = len(data)
    if n < MIN_HEADER + TAIL_SIZE:
        return None
    first = n - TAIL_SIZE + ZEROS_OFFSET
    mat = _pow(first + 1)
    piv_row, piv_rhs = {}, {}
    for j in range(ZEROS_LEN):
        if j:
            mat = _mul(mat, BASE)
        ct = data[first + j]
        for bit in range(8):
            row, rhs = mat[bit], (ct >> bit) & 1
            while row:
                p = row.bit_length() - 1
                if p in piv_row:
                    row ^= piv_row[p]
                    rhs ^= piv_rhs[p]
                else:
                    piv_row[p], piv_rhs[p] = row, rhs
                    break
            if not row and rhs:
                return None
    seed = 0
    for p in range(32):
        if p in piv_row and piv_rhs[p] ^ (bin(seed & piv_row[p] & ~(1 << p)).count('1') & 1):
            seed |= 1 << p
    return seed


def keystream(state, n):
    out = bytearray(n)
    s = state
    for i in range(n):
        s ^= (s << 13) & M32
        s ^= s >> 17
        s ^= (s << 5) & M32
        out[i] = s & 0xFF
    return out


def xor_bytes(a, b):
    n = len(a)
    return (int.from_bytes(a, 'little') ^ int.from_bytes(b, 'little')).to_bytes(n, 'little')


def unxor(data, seed, start=0, n=None):
    n = len(data) - start if n is None else n
    return xor_bytes(bytes(data[start:start + n]), keystream(state_at(seed, start), n))


def unpack_tail(tail, size):
    version, flags, tail_size, header_size, payload_size, license_ = struct.unpack_from('<BBHHQQ', tail, 0)
    if version != 1 or tail_size != TAIL_SIZE:
        return None
    if header_size + payload_size + tail_size != size:
        return None
    if any(tail[ZEROS_OFFSET:ZEROS_OFFSET + ZEROS_LEN]):
        return None
    return {'version': version, 'flags': flags, 'header_size': header_size, 'payload_size': payload_size,
            'license': license_}


def derive_key(license_):
    le = struct.pack('<Q', license_)
    return (hashlib.sha1(le + SALTS[0]).digest() + hashlib.sha1(le + SALTS[1]).digest())[:32]


def _aes_tables():
    sbox = [0] * 256
    p = q = 1
    while True:
        p = (p ^ (p << 1) ^ (0x1B if p & 0x80 else 0)) & 0xFF
        q ^= q << 1
        q ^= q << 2
        q ^= q << 4
        q &= 0xFF
        if q & 0x80:
            q ^= 0x09
        x = q
        for k in (1, 2, 3, 4):
            x ^= ((q << k) | (q >> (8 - k))) & 0xFF
        sbox[p] = x ^ 0x63
        if p == 1:
            break
    sbox[0] = 0x63
    t0 = []
    for s in sbox:
        s2 = ((s << 1) ^ (0x1B if s & 0x80 else 0)) & 0xFF
        t0.append((s2 << 24) | (s << 16) | (s << 8) | (s2 ^ s))
    ror = lambda w, k: ((w >> k) | (w << (32 - k))) & M32
    return sbox, t0, [ror(w, 8) for w in t0], [ror(w, 16) for w in t0], [ror(w, 24) for w in t0]


_SBOX, _T0, _T1, _T2, _T3 = _aes_tables()


def _expand_key(key):
    w = list(struct.unpack('>8I', key))
    rcon = 1
    for i in range(8, 60):
        t = w[i - 1]
        if i % 8 == 0:
            t = ((t << 8) | (t >> 24)) & M32
            t = (_SBOX[t >> 24] << 24) | (_SBOX[(t >> 16) & 255] << 16) | (_SBOX[(t >> 8) & 255] << 8) | _SBOX[t & 255]
            t ^= rcon << 24
            rcon = ((rcon << 1) ^ (0x1B if rcon & 0x80 else 0)) & 0xFF
        elif i % 8 == 4:
            t = (_SBOX[t >> 24] << 24) | (_SBOX[(t >> 16) & 255] << 16) | (_SBOX[(t >> 8) & 255] << 8) | _SBOX[t & 255]
        w.append(w[i - 8] ^ t)
    return w


def _encrypt_words(rk, s0, s1, s2, s3):
    T0, T1, T2, T3, S = _T0, _T1, _T2, _T3, _SBOX
    s0 ^= rk[0]
    s1 ^= rk[1]
    s2 ^= rk[2]
    s3 ^= rk[3]
    for r in range(4, 56, 4):
        s0, s1, s2, s3 = (
            T0[s0 >> 24] ^ T1[(s1 >> 16) & 255] ^ T2[(s2 >> 8) & 255] ^ T3[s3 & 255] ^ rk[r],
            T0[s1 >> 24] ^ T1[(s2 >> 16) & 255] ^ T2[(s3 >> 8) & 255] ^ T3[s0 & 255] ^ rk[r + 1],
            T0[s2 >> 24] ^ T1[(s3 >> 16) & 255] ^ T2[(s0 >> 8) & 255] ^ T3[s1 & 255] ^ rk[r + 2],
            T0[s3 >> 24] ^ T1[(s0 >> 16) & 255] ^ T2[(s1 >> 8) & 255] ^ T3[s2 & 255] ^ rk[r + 3])
    out = []
    for a, b, c, d, k in ((s0, s1, s2, s3, rk[56]), (s1, s2, s3, s0, rk[57]), (s2, s3, s0, s1, rk[58]),
                          (s3, s0, s1, s2, rk[59])):
        out.append(((S[a >> 24] << 24) | (S[(b >> 16) & 255] << 16) | (S[(c >> 8) & 255] << 8) | S[d & 255]) ^ k)
    return out


class _PureAes:
    name = 'pure'

    def __init__(self, key):
        self.rk = _expand_key(key)

    def ecb(self, block):
        return struct.pack('>4I', *_encrypt_words(self.rk, *struct.unpack('>4I', block)))

    def ctr(self, prefix, data, counter):
        rk = self.rk
        w0, w1 = struct.unpack('>2I', prefix[:8])
        w2 = int.from_bytes(prefix[8:11], 'big') << 8
        ks = bytearray()
        for _ in range((len(data) + 15) // 16):
            c = counter & 0xFFFFFFFFFF
            ks += struct.pack('>4I', *_encrypt_words(rk, w0, w1, w2 | (c >> 32), c & M32))
            counter += 1
        return xor_bytes(bytes(data), bytes(ks[:len(data)]))

    def cbc_mac(self, first, data):
        rk = self.rk
        x = _encrypt_words(rk, *struct.unpack('>4I', first))
        n = len(data)
        pad = data if n % 16 == 0 else bytes(data) + bytes(16 - n % 16)
        for off in range(0, len(pad), 16):
            b = struct.unpack_from('>4I', pad, off)
            x = _encrypt_words(rk, x[0] ^ b[0], x[1] ^ b[1], x[2] ^ b[2], x[3] ^ b[3])
        return struct.pack('>4I', *x)


class _CryptoAes:
    name = 'pycryptodome'

    def __init__(self, key, aes):
        self.key, self.AES = key, aes
        self._ecb = aes.new(key, aes.MODE_ECB)

    def ecb(self, block):
        return self._ecb.encrypt(block)

    def ctr(self, prefix, data, counter):
        return self.AES.new(self.key, self.AES.MODE_CTR, nonce=prefix, initial_value=counter).decrypt(data)

    def cbc_mac(self, first, data):
        n = len(data)
        pad = b'' if n % 16 == 0 else bytes(16 - n % 16)
        return self.AES.new(self.key, self.AES.MODE_CBC, iv=bytes(16)).encrypt(first + bytes(data) + pad)[-16:]


def new_aes(key, pure=False):
    if not pure:
        try:
            from Crypto.Cipher import AES
            return _CryptoAes(key, AES)
        except ImportError:
            pass
    return _PureAes(key)


def _counter_prefix(nonce):
    return b'\x04' + bytes(nonce)


def find_nonce(aes, layer, header_size, scan=NONCE_SCAN):
    if header_size < NONCE_LEN:
        return None
    first = bytes(layer[header_size:header_size + 16])
    for off in range(0, min(header_size, scan) - NONCE_LEN + 1):
        if aes.ctr(_counter_prefix(layer[off:off + NONCE_LEN]), first[:4], 1) in MAGICS:
            return off
    return None


def expected_tag(aes, nonce, plain):
    b0 = bytes([((16 - 2) // 2) << 3 | 0x04]) + bytes(nonce) + len(plain).to_bytes(5, 'big')
    mac = aes.cbc_mac(b0, plain)
    return aes.ctr(_counter_prefix(nonce), mac, 0)


def tag_offsets(nonce_offset, header_size, payload_size, layer_len):
    quick = nonce_offset + 12
    quick_ok = quick + 16 <= header_size and quick + 16 <= layer_len
    if quick_ok:
        yield quick
    if header_size > 16:
        for off in range(0, header_size - 16 + 1):
            if (quick_ok and off == quick) or off + 16 > layer_len:
                continue
            yield off
    last = header_size + payload_size
    if last + 16 <= layer_len:
        yield last


def _layer_parts(data):
    seed = xorstream_seed(data)
    if seed is None:
        return None
    size = len(data)
    tail = unxor(data, seed, size - TAIL_SIZE, TAIL_SIZE)
    t = unpack_tail(tail, size)
    if t is None:
        return None
    return seed, t


def probe(data, pure=False):
    try:
        parts = _layer_parts(data)
    except (struct.error, IndexError, ValueError):
        return None
    if parts is None:
        return None
    seed, t = parts
    hs = t['header_size']
    head = unxor(data, seed, 0, hs + 16)
    aes = new_aes(derive_key(t['license']), pure)
    off = find_nonce(aes, head, hs)
    if off is None:
        return None
    return {'version': t['version'], 'flags': t['flags'], 'header_size': hs, 'payload_size': t['payload_size'],
            'nonce_offset': off, 'aes': aes.name}


def decrypt(data, check_tag=True, pure=False):
    parts = _layer_parts(data)
    if parts is None:
        raise W3xeError('not a W3XE map (the trailer does not check)')
    seed, t = parts
    layer = unxor(data, seed)
    hs, ps = t['header_size'], t['payload_size']
    aes = new_aes(derive_key(t['license']), pure)
    off = find_nonce(aes, layer, hs)
    if off is None:
        raise W3xeError('no nonce in the W3XE header decrypts the payload to an MPQ')
    nonce = layer[off:off + NONCE_LEN]
    plain = aes.ctr(_counter_prefix(nonce), layer[hs:hs + ps], 1)
    if check_tag:
        tag = expected_tag(aes, nonce, plain)
        if not any(layer[o:o + 16] == tag for o in tag_offsets(off, hs, ps, len(layer))):
            raise W3xeError('the W3XE tag does not match (damaged file)')
    return plain
