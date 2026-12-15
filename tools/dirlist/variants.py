"""Directory-listing scripts for the XRP, in XRPWeb's output format unless noted."""

# XRPWeb today (commandstoxrpmgr.ts getOnBoardFSTree), verbatim
XRPWEB = (
    "import os\n"
    "import gc\n"
    "outstr = ''\n"
    "gc.collect()\n"
    "def walk(top, structure, dir):\n"
    "    global outstr\n"
    "    extend = \"\";\n"
    "    if top != \"\":\n"
    "        extend = extend + \"/\"\n"
    "    item_index = 0\n"
    "    structure[dir] = {}\n"
    "    for dirent in os.listdir(top):\n"
    "        if(os.stat(top + extend + dirent)[0] == 32768):\n"
    "            outstr = outstr + dir + ',' + str(item_index) + ',F,' + dirent + ';'\n"
    "            item_index = item_index + 1\n"
    "        elif(os.stat(top + extend + dirent)[0] == 16384):\n"
    "            outstr = outstr + dir + ',' + str(item_index) + ',D,' + dirent + ';'\n"
    "            item_index = item_index + 1\n"
    "            walk(top + extend + dirent, structure[dir], dirent)\n"
    "    return structure\n"
    "struct = {}\n"
    "walk(\"\", struct, \"\")\n"
    "print(outstr)\n"
    "a = os.statvfs('/')\n"
    "print(a[0], a[2], a[3])\n"
)

# Same output, ilistdir gives the type (no stat), pieces joined once
ILIST = (
    "import os,gc\n"
    "gc.collect()\n"
    "o=[]\n"
    "def w(p,d):\n"
    " i=0\n"
    " for e in os.ilistdir(p):\n"
    "  n=e[0]\n"
    "  if e[1]==16384:\n"
    "   o.append('%s,%d,D,%s;'%(d,i,n));i+=1\n"
    "   w(p+'/'+n,n)\n"
    "  else:\n"
    "   o.append('%s,%d,F,%s;'%(d,i,n));i+=1\n"
    "w('','')\n"
    "print(''.join(o))\n"
    "a=os.statvfs('/')\n"
    "print(a[0],a[2],a[3])\n"
)

# Same output, printed as it goes (sending overlaps the walk)
ILIST_STREAM = (
    "import os,gc\n"
    "gc.collect()\n"
    "def w(p,d):\n"
    " i=0\n"
    " for e in os.ilistdir(p):\n"
    "  n=e[0]\n"
    "  if e[1]==16384:\n"
    "   print('%s,%d,D,%s;'%(d,i,n),end='');i+=1\n"
    "   w(p+'/'+n,n)\n"
    "  else:\n"
    "   print('%s,%d,F,%s;'%(d,i,n),end='');i+=1\n"
    "w('','')\n"
    "print()\n"
    "a=os.statvfs('/')\n"
    "print(a[0],a[2],a[3])\n"
)

# Compact format: one line per directory "path|f1/f2/...|d1/d2" isn't simpler to
# parse than this: pre-order list, a name ending in '/' opens a directory and a
# lone ':' closes it.  e.g.  a.py;lib/;x.py;:;b.py;
ILIST_COMPACT = (
    "import os,gc\n"
    "gc.collect()\n"
    "o=[]\n"
    "def w(p):\n"
    " for e in os.ilistdir(p):\n"
    "  n=e[0]\n"
    "  if e[1]==16384:\n"
    "   o.append(n+'/');w(p+'/'+n);o.append(':')\n"
    "  else:o.append(n)\n"
    "w('')\n"
    "print(';'.join(o))\n"
    "a=os.statvfs('/')\n"
    "print(a[0],a[2],a[3])\n"
)

VARIANTS = {
    'xrpweb': XRPWEB,
    'ilist': ILIST,
    'stream': ILIST_STREAM,
    'compact': ILIST_COMPACT,
}

# Robust compact format ("slash"): tokens joined by '/', which can't appear in a
# file name.  'F'+name = file, 'D'+name = directory (its contents follow),
# '' (i.e. '//') = end of that directory.  Commas/semicolons in names are safe.
SLASH = (
    "import os,gc\n"
    "gc.collect()\n"
    "o=[]\n"
    "def w(p):\n"
    " for e in os.ilistdir(p):\n"
    "  n=e[0]\n"
    "  if e[1]==16384:\n"
    "   o.append('D'+n);w(p+'/'+n);o.append('')\n"
    "  else:o.append('F'+n)\n"
    "w('')\n"
    "print('/'.join(o))\n"
    "a=os.statvfs('/')\n"
    "print(a[0],a[2],a[3])\n"
)
SLASH_NATIVE = SLASH.replace("o=[]\n", "o=[]\nimport micropython\n@micropython.native\n")
SLASH_NOGC = SLASH.replace("gc.collect()\n", "")
VARIANTS.update(slash=SLASH, native=SLASH_NATIVE, nogc=SLASH_NOGC)

# The exact script now in XRPWeb's commandstoxrpmgr.ts (read from the source)
def _from_xrpweb():
    import re, os
    p = os.path.expanduser('~/dev/github/XRPWeb/src/managers/commandstoxrpmgr.ts')
    try:
        ts = open(p).read()
        blk = ts[ts.index('const getFilesystemCmd ='):ts.index('//window.setPercent(25')]
    except (OSError, ValueError):
        return None
    parts = re.findall(r'^\s*"((?:[^"\\]|\\.)*)"', blk, re.M)
    return ''.join(bytes(x, 'utf-8').decode('unicode_escape') for x in parts)


_x = _from_xrpweb()
if _x and 'ilistdir' in _x:
    VARIANTS['xrpweb_new'] = _x
