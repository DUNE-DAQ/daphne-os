"""Stage beside daphneServer.{raw-dma,self-trigger,dma-st}. Install only in DAQ."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile

BASE = Path('/opt/daphne-alt')
REL = BASE / 'releases/20261021-4a-r1'
CONTROLS = [BASE / 'control' / name for name in
            ('20261106-daq-r1', 'spybuffer-st-a95e9e9', 'dma-st-6ba8480')]
HASHES = {
    'self-trigger': ('2b8819cac6063d9f8eff56d7341c67045f5258fd675231093b4401aa6cb2a5b0',
                     '713c64a9d6d528b98b9903c49785786e883b3e8cb34efb9f7fc55fea99fc5c79'),
    'raw-dma': ('adb4afd8fc3a7d934ce3f34881d96af017276aa2e35facbbfad88b823cc66c7b',
                '0ce3033a53b37d90b801bd8c1718a205ce53183176e5192115b5968a5634ad84'),
    'dma-st': ('83ddc6619b875fe1ca2ba46c52a69f7bee050df2780a34216689c3f5e5488daa',
               'd83b2aa7eac7e59e5524c9ad17d606bdb97a291509ac3315fc54e4182a10eb2a')}

def require(ok, msg):
    if not ok:
        raise RuntimeError(str(msg))

def sha(data):
    return hashlib.sha256(data).hexdigest()

def validate():
    code = """
import sys
sys.path.insert(0,sys.argv[1])
import daphne_alt as alt
from linux_backend import LinuxBackend, LinuxIO
LinuxBackend(alt.config(),alt.ReadStore(),LinuxIO(),alt.live_state.snapshot,planning=True).check_assets()
"""
    for folder in CONTROLS:
        subprocess.run(['/usr/bin/python3','-IB','-c',code,str(folder)],check=True,timeout=90)

def replace(path, data, mode):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(data)
        f.flush()
        os.fchmod(f.fileno(),mode)
        os.fsync(f.fileno())
    os.replace(f.name,path)

def install(changes):
    require(os.geteuid()==0, 'Use sudo')
    locks = []
    for name in ('/run/lock/daphne-firmware-mode.lock','/run/daphne-gateware/switch.lock'):
        fd = os.open(name,os.O_RDWR|os.O_NOFOLLOW)
        locks.append(fd)
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
    require(b'APP=daphne_selftrigger_ol_bf11a6e' in
            Path('/run/daphne-gateware/active.env').read_bytes().splitlines(),'Select daq first')
    require(not Path('/run/daphne-alt/permit.json').exists(),'Selector busy')
    for unit in ('daphne-alt-coordinator','daphne-alt-a95e9e9','daphne-alt-6ba8480','daphne-alt'):
        require(subprocess.check_output(['systemctl','show',unit,'-p','ActiveState','--value']).strip()
                == b'inactive',unit+' busy')
    validate()
    for folder in CONTROLS:
        path = folder/'control.json'
        cfg = json.loads(path.read_bytes())
        pins = cfg['server_hashes']
        for role,(old,new) in HASHES.items():
            if role=='dma-st' and folder!=CONTROLS[-1] and role not in pins:
                continue
            require(pins[role]==old, (folder,role))
            pins[role]=new
        for entry in cfg['checks']:
            target = Path(entry['path'])
            if target in changes:
                entry['sha256']=sha(changes[target])
        changes[path]=(json.dumps(cfg,indent=2)+'\n').encode()
    backup=Path(tempfile.mkdtemp(prefix='server-backup-',dir=BASE))
    print('Backup',backup,flush=True)
    originals={}
    for p in changes:
        s=p.lstat()
        require(stat.S_ISREG(s.st_mode) and s.st_uid==s.st_gid==0 and not s.st_mode & 0o022,p)
        originals[p]=(p.read_bytes(),stat.S_IMODE(s.st_mode))
        dest=backup/p.relative_to(BASE)
        dest.parent.mkdir(parents=True,exist_ok=True)
        replace(dest,*originals[p])
    done=[]
    try:
        for p,data in changes.items():
            done.append(p)
            replace(p,data,originals[p][1])
            require(p.read_bytes()==data,p)
        validate()
    except BaseException:
        for p in reversed(done):
            replace(p,*originals[p])
        validate()
        raise
    print('PASS installed and verified all three coordinator manifests')

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--install',action='store_true')
    args=parser.parse_args()
    changes={}
    for role,(old,new) in HASHES.items():
        target=(CONTROLS[-1] if role=='dma-st' else REL/role/'bin')/'daphneServer'
        source=Path(__file__).resolve().with_name('daphneServer.'+role)
        data=source.read_bytes()
        require(sha(data)==new and sha(target.read_bytes())==old,role+' unexpected hash')
        changes[target]=data
        if not args.install:
            lib=REL/('raw-dma' if role=='dma-st' else role)/'lib'
            helptext=subprocess.check_output([str(source),'--help'],env={'LD_LIBRARY_PATH':str(lib)},timeout=10)
            require(b'--gateware-mode' in helptext and b'--dma-afe-readback-policy' in helptext,role)
        print('PASS',role,target)
    if args.install:
        install(changes)
    else:
        print('Dry run only. Root manifest validation deferred.')

if __name__=='__main__':
    main()
