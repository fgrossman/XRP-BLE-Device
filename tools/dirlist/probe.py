import sys, os, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'ctrlc'))
import xrplink
b = xrplink.Bridge()
assert b.enter_raw()
# tree stats via ilistdir
print(b.raw_exec('''import os,time
t=time.ticks_ms()
nf=nd=0;mx=0
def w(p,d):
    global nf,nd,mx
    if d>mx: mx=d
    for e in os.ilistdir(p):
        if e[1]==0x4000:
            nd+=1; w(p+'/'+e[0],d+1)
        else: nf+=1
w('',0)
print('files',nf,'dirs',nd,'depth',mx,'ms',time.ticks_diff(time.ticks_ms(),t))
''', timeout=120))
