"""Time only the XRP-side work of each variant (output kept on the XRP)."""
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'ctrlc'))
import xrplink
from variants import VARIANTS

b = xrplink.Bridge()
assert b.enter_raw()
for name, src in VARIANTS.items():
    # capture print output into a buffer on the XRP and report time + size
    wrapped = ("import io,sys,time,gc\n_b=io.StringIO()\n"
               "def print(*a,end='\\n',**k):\n _b.write(' '.join(str(x) for x in a)+end)\n"
               "gc.collect()\n_t=time.ticks_ms()\n" + src +
               "_e=time.ticks_diff(time.ticks_ms(),_t)\n"
               "import builtins\nbuiltins.print(_e,len(_b.getvalue()),gc.mem_free())\ndel print\n")
    for r in range(3):
        out = b.raw_exec(wrapped, timeout=120).strip()
        print(name, 'ms,bytes,free =', out)
