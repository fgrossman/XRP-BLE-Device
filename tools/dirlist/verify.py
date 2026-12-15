"""Check that the 'slash' listing gives exactly the same tree as XRPWeb's script."""
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'ctrlc'))
import xrplink
from variants import XRPWEB, SLASH


def parse_slash(line):
    out, stack = [], []
    for t in line.split('/'):
        if t == '':
            stack.pop()
        elif t[0] == 'D':
            out.append(('D', '/'.join(stack + [t[1:]]))); stack.append(t[1:])
        else:
            out.append(('F', '/'.join(stack + [t[1:]])))
    return out


def parse_xrpweb(line):
    # XRPWeb's format only names the parent's basename; rebuild paths the way
    # dirRoutine does (pre-order, children directly follow their directory)
    ents = [p.split(',') for p in line.split(';') if p]
    out, i = [], 0

    def rec(parent, path):
        nonlocal i
        while i < len(ents) and ents[i][0] == parent:
            _, _, typ, name = ents[i]; i += 1
            full = path + [name]
            out.append((typ, '/'.join(full)))
            if typ == 'D':
                rec(name, full)
    rec('', [])
    return out


b = xrplink.Bridge()
assert b.enter_raw()
a = parse_xrpweb(b.raw_exec(XRPWEB, timeout=60).splitlines()[0])
s = parse_slash(b.raw_exec(SLASH, timeout=60).splitlines()[0])
print(len(a), len(s), 'identical' if a == s else 'DIFFERENT')
b.friendly_prompt()
