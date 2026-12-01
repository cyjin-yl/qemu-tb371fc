import hashlib,json,os,subprocess,time
from pathlib import Path
b=Path('/work/dbd0-vsfs-20261130/repo'); out=Path('/work/vsfs-reg003'); out.mkdir(exist_ok=False)
old=json.loads(Path('/work/dbd0-r1130b/summary.json').read_text())
qemu='/work/dbd0-vsfs-20261130/build003/qemu-system-aarch64'
summary={'passed':False,'physical_execution':False,'qemu':qemu,'qemu_sha256':'2f43824ed7861b5553883b52ecbdb8d1c22a60c3b13fd8ae0ff53c49a73ed8ba','tests':[]}
for test in old['tests']:
 if test['name'] not in ('original-compute','original-label-double','authored-readonly'): continue
 argv=[x.replace('/work/dbd0-gpu-20261130/repo',str(b)).replace('/work/dbd0-gpu-20261130/build002/qemu-system-aarch64',qemu).replace('/work/dbd0-r1130b/',str(out)+'/') for x in test['argv']]
 started=time.monotonic()
 with (out/(test['name']+'.log')).open('w') as log: p=subprocess.run(argv,stdout=log,stderr=subprocess.STDOUT,timeout=120)
 result={'name':test['name'],'argv':argv,'returncode':p.returncode,'passed':p.returncode==0,'seconds':time.monotonic()-started}
 summary['tests'].append(result); (out/'summary.json').write_text(json.dumps(summary,indent=2)+'\n'); print(test['name'],p.returncode,flush=True)
summary['passed']=all(t['passed'] for t in summary['tests']); (out/'summary.json').write_text(json.dumps(summary,indent=2)+'\n')
raise SystemExit(0 if summary['passed'] else 1)
