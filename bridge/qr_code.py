"""Small dependency-free QR Code encoder for launcher pairing links.

Implements byte-mode QR Code symbols (ECC level M, versions 1-10) using only
the Python standard library. It is intentionally limited to the short local
HTTP URLs used by the Windows launcher.
"""
from __future__ import annotations

# (block count, total codewords per block, data codewords per block) groups for
# ECC level M, QR versions 1..10.
_BLOCKS_M = (
    ((1, 26, 16),),
    ((1, 44, 28),),
    ((1, 70, 44),),
    ((2, 50, 32),),
    ((2, 67, 43),),
    ((4, 43, 27),),
    ((4, 49, 31),),
    ((2, 60, 38), (2, 61, 39)),
    ((3, 58, 36), (2, 59, 37)),
    ((4, 69, 43), (1, 70, 44)),
)
_ALIGN = ((), (6, 18), (6, 22), (6, 26), (6, 30), (6, 34), (6, 22, 38),
          (6, 24, 42), (6, 26, 46), (6, 28, 50), (6, 30, 54))
# GF(256) primitive polynomial 0x11D and log/antilog tables.
_GF_EXP = [1] * 512
_GF_LOG = [0] * 256
_value = 1
for _index in range(255):
    _GF_EXP[_index] = _value
    _GF_LOG[_value] = _index
    _value <<= 1
    if _value & 0x100:
        _value ^= 0x11D
for _index in range(255, 512):
    _GF_EXP[_index] = _GF_EXP[_index - 255]


def _rs_generator(degree):
    poly = [1]
    for i in range(degree):
        nxt = [0] * (len(poly) + 1)
        factor = _GF_EXP[i]
        for j, coeff in enumerate(poly):
            nxt[j] ^= coeff
            if coeff:
                nxt[j + 1] ^= _GF_EXP[(_GF_LOG[coeff] + _GF_LOG[factor]) % 255]
        poly = nxt
    return poly


def _rs_remainder(data, degree):
    gen = _rs_generator(degree)
    rem = list(data) + [0] * degree
    for i in range(len(data)):
        factor = rem[i]
        if factor:
            for j in range(1, len(gen)):
                rem[i + j] ^= _GF_EXP[(_GF_LOG[gen[j]] + _GF_LOG[factor]) % 255]
    return rem[len(data):]


def _data_capacity(version):
    return sum(count * data for count, _total, data in _BLOCKS_M[version - 1])


def _encode_data(payload, version):
    bits = []

    def add(value, length):
        for shift in range(length - 1, -1, -1):
            bits.append((value >> shift) & 1)

    add(4, 4)  # byte mode
    add(len(payload), 8 if version < 10 else 16)
    for byte in payload:
        add(byte, 8)
    capacity = _data_capacity(version) * 8
    if len(bits) > capacity:
        return None
    bits.extend([0] * min(4, capacity - len(bits)))
    while len(bits) % 8:
        bits.append(0)
    codewords = []
    for i in range(0, len(bits), 8):
        value = 0
        for bit in bits[i:i + 8]:
            value = (value << 1) | bit
        codewords.append(value)
    pads = (0xEC, 0x11)
    index = 0
    while len(codewords) < _data_capacity(version):
        codewords.append(pads[index % 2])
        index += 1
    blocks = []
    groups = []
    for count, _total, data_len in _BLOCKS_M[version - 1]:
        groups.extend([data_len] * count)
    offset = 0
    for data_len in groups:
        data = codewords[offset:offset + data_len]
        offset += data_len
        ecc_len = _BLOCKS_M[version - 1][0][1] - _BLOCKS_M[version - 1][0][2]
        blocks.append((data, _rs_remainder(data, ecc_len)))
    # Interleave data codewords, then ECC codewords.
    result = []
    max_data = max(len(block[0]) for block in blocks)
    for pos in range(max_data):
        for data, _ecc in blocks:
            if pos < len(data):
                result.append(data[pos])
    max_ecc = len(blocks[0][1])
    for pos in range(max_ecc):
        for _data, ecc in blocks:
            result.append(ecc[pos])
    return result


def _format_bits(mask):
    # ECC level M has format bits 00.
    data = (0 << 3) | mask
    value = data << 10
    poly = 0x537
    for shift in range(4, -1, -1):
        if value & (1 << (shift + 10)):
            value ^= poly << shift
    return ((data << 10) | value) ^ 0x5412


def _version_bits(version):
    value = version << 12
    poly = 0x1F25
    for shift in range(5, -1, -1):
        if value & (1 << (shift + 12)):
            value ^= poly << shift
    return (version << 12) | value


def _mask_value(mask, row, col):
    if mask == 0:
        return (row + col) % 2 == 0
    if mask == 1:
        return row % 2 == 0
    if mask == 2:
        return col % 3 == 0
    if mask == 3:
        return (row + col) % 3 == 0
    if mask == 4:
        return (row // 2 + col // 3) % 2 == 0
    if mask == 5:
        return ((row * col) % 2 + (row * col) % 3) == 0
    if mask == 6:
        return ((row * col) % 2 + (row * col) % 3) % 2 == 0
    return ((row + col) % 2 + (row * col) % 3) % 2 == 0


class _Matrix:
    def __init__(self, version):
        self.version = version
        self.size = 17 + 4 * version
        self.modules = [[False] * self.size for _ in range(self.size)]
        self.reserved = [[False] * self.size for _ in range(self.size)]

    def set_function(self, row, col, dark):
        if 0 <= row < self.size and 0 <= col < self.size:
            self.modules[row][col] = bool(dark)
            self.reserved[row][col] = True

    def finder(self, row, col):
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                r, c = row + dr, col + dc
                if not (0 <= r < self.size and 0 <= c < self.size):
                    continue
                dark = (0 <= dr <= 6 and 0 <= dc <= 6 and
                        (dr in (0, 6) or dc in (0, 6) or
                         (2 <= dr <= 4 and 2 <= dc <= 4)))
                self.set_function(r, c, dark)

    def alignment(self, row, col):
        for dr in range(-2, 3):
            for dc in range(-2, 3):
                dark = max(abs(dr), abs(dc)) != 1
                self.set_function(row + dr, col + dc, dark)

    def place_patterns(self):
        n = self.size
        self.finder(0, 0)
        self.finder(0, n - 7)
        self.finder(n - 7, 0)
        for i in range(8, n - 8):
            self.set_function(6, i, i % 2 == 0)
            self.set_function(i, 6, i % 2 == 0)
        centers = _ALIGN[self.version - 1]
        for r in centers:
            for c in centers:
                if (r <= 8 and c <= 8) or (r <= 8 and c >= n - 9) or (r >= n - 9 and c <= 8):
                    continue
                self.alignment(r, c)
        # Reserve format information areas before data placement.
        for i in range(9):
            if i != 6:
                self.set_function(8, i, False)
                self.set_function(i, 8, False)
            if i < 8:
                self.set_function(8, n - 1 - i, False)
                self.set_function(n - 1 - i, 8, False)
        self.set_function(n - 8, 8, True)  # fixed dark module
        if self.version >= 7:
            bits = _version_bits(self.version)
            for i in range(18):
                bit = bool((bits >> i) & 1)
                self.set_function(i // 3, n - 11 + i % 3, bit)
                self.set_function(n - 11 + i % 3, i // 3, bit)

    def place_data(self, codewords):
        bits = []
        for codeword in codewords:
            for shift in range(7, -1, -1):
                bits.append(bool((codeword >> shift) & 1))
        index = 0
        upward = True
        col = self.size - 1
        while col > 0:
            if col == 6:
                col -= 1
            rows = range(self.size - 1, -1, -1) if upward else range(self.size)
            for row in rows:
                for c in (col, col - 1):
                    if not self.reserved[row][c]:
                        self.modules[row][c] = bits[index] if index < len(bits) else False
                        index += 1
            upward = not upward
            col -= 2

    def apply_mask(self, mask):
        out = [row[:] for row in self.modules]
        for r in range(self.size):
            for c in range(self.size):
                if not self.reserved[r][c] and _mask_value(mask, r, c):
                    out[r][c] = not out[r][c]
        return out

    def write_format(self, grid, mask):
        bits = _format_bits(mask)
        n = self.size
        for i in range(15):
            bit = bool((bits >> i) & 1)
            # Upper-left vertical column and lower-left column.
            if i < 6:
                grid[i][8] = bit
            elif i < 8:
                grid[i + 1][8] = bit
            else:
                grid[n - 15 + i][8] = bit
            # Upper-right row and upper-left row.
            if i < 8:
                grid[8][n - i - 1] = bit
            elif i == 8:
                grid[8][7] = bit
            else:
                grid[8][14 - i] = bit
        grid[n - 8][8] = True


def _penalty(grid):
    n = len(grid)
    score = 0
    for row in grid:
        run = 1
        for c in range(1, n):
            if row[c] == row[c - 1]:
                run += 1
            else:
                if run >= 5:
                    score += run - 2
                run = 1
        if run >= 5:
            score += run - 2
    for c in range(n):
        run = 1
        for r in range(1, n):
            if grid[r][c] == grid[r - 1][c]:
                run += 1
            else:
                if run >= 5:
                    score += run - 2
                run = 1
        if run >= 5:
            score += run - 2
    for r in range(n - 1):
        for c in range(n - 1):
            value = grid[r][c]
            if grid[r][c + 1] == value and grid[r + 1][c] == value and grid[r + 1][c + 1] == value:
                score += 3
    pattern1 = [True, False, True, True, True, False, True, False, False, False, False]
    pattern2 = list(reversed(pattern1))
    for r in range(n):
        for c in range(n - 10):
            seq = grid[r][c:c + 11]
            if seq == pattern1 or seq == pattern2:
                score += 40
    for c in range(n):
        col = [grid[r][c] for r in range(n)]
        for r in range(n - 10):
            seq = col[r:r + 11]
            if seq == pattern1 or seq == pattern2:
                score += 40
    dark = sum(1 for row in grid for cell in row if cell)
    ratio = dark * 100 // (n * n)
    score += abs(ratio - 50) // 5 * 10
    return score


def qr_matrix(text, error_correction='M'):
    """Return a square list-of-lists boolean QR matrix (True = dark)."""
    if error_correction.upper() != 'M':
        raise ValueError('Only ECC level M is supported')
    payload = text.encode('utf-8') if isinstance(text, str) else bytes(text)
    selected = None
    for version in range(1, 11):
        codewords = _encode_data(payload, version)
        if codewords is not None:
            selected = (version, codewords)
            break
    if selected is None:
        raise ValueError('Text is too long for supported QR versions')
    version, codewords = selected
    best = None
    best_score = None
    for mask in range(8):
        matrix = _Matrix(version)
        matrix.place_patterns()
        matrix.place_data(codewords)
        grid = matrix.apply_mask(mask)
        matrix.write_format(grid, mask)
        score = _penalty(grid)
        if best_score is None or score < best_score:
            best_score = score
            best = grid
    return best
