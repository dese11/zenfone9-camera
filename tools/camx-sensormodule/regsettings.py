#!/usr/bin/env python3
"""Decode the register sequences of a QTI camx sensormodule .bin (Parameter Parser V3).

Each "regSetting" leaf is an array of 40-byte elements:
  u32 slave_present, u32 slave_entry, u32 reg_addr, u32 data_count, u32 data_entry,
  u32 addr_type (bytes), u32 data_type (bytes), u32 operation (0=write),
  u32 delay_present, u32 delay_entry
registerData / delayUs / slaveAddr values live in the referenced leaf entries.
Output: one block per regSetting, in table order, with a guess of its role.
"""
import struct, sys
sys.path.insert(0, __import__('os').path.dirname(__file__))
from dump import load

def leafval(b, d, ents, i, count=1):
    _, _, _, _, _, off, size = ents[i - 1]
    v = b[d+off:d+off+size]
    if size == 0:
        return 0
    w = size // max(count, 1)
    if count > 1:
        return [int.from_bytes(v[k*w:(k+1)*w], 'little') for k in range(count)]
    return int.from_bytes(v, 'little')

def main(path):
    b, d, ents = load(path)
    nblk = 0
    for idx, name, a, bb, c, off, size in ents:
        if name != 'regSetting' or size % 40:
            continue
        rec = b[d+off:d+off+size]
        regs = []
        for k in range(0, size, 40):
            sp, se, addr, dc, de, at, dt, op, dp, dl = struct.unpack_from('<10I', rec, k)
            data = leafval(b, d, ents, de, dc)
            slave = leafval(b, d, ents, se) if sp else None
            delay = leafval(b, d, ents, dl) if dp else 0
            regs.append((addr, data, at, dt, op, delay, slave))
        addrs = {r[0]: r[1] for r in regs}
        role = '?'
        if len(regs) <= 2 and 0x0100 in addrs:
            role = 'streamOn' if addrs[0x0100] else 'streamOff'
        elif len(regs) <= 2 and 0x0104 in addrs:
            role = 'groupHoldOn' if addrs[0x0104] else 'groupHoldOff'
        elif 0x0340 in addrs or 0x0342 in addrs:
            role = 'resolution'
        elif 0x0136 in addrs:
            role = 'init'
        nblk += 1
        print(f'# block {nblk} entry {idx} role={role} count={len(regs)}')
        for addr, data, at, dt, op, delay, slave in regs:
            ds = ' '.join(f'0x{x:0{2*dt}x}' for x in data) if isinstance(data, list) else f'0x{data:0{2*dt}x}'
            extra = (f' op={op}' if op else '') + (f' delay_us={delay}' if delay else '') + \
                    (f' slave=0x{slave:x}' if slave else '')
            print(f'0x{addr:0{2*at}x} {ds}{extra}')
        print()

if __name__ == '__main__':
    main(sys.argv[1])
