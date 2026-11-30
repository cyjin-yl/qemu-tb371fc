from pathlib import Path
import subprocess,json,hashlib
root=Path('/work/gpu-vsfs-ir3-1130/repo')
work=root.parent
commands=[['cc','-std=c11','-O2','-Wall','-Wextra','-Werror','-I'+str(root/'include'),str(root/'hw/display/qcom-adreno-ir3.c'),str(root/'tb371fc/tests/test_adreno_ir3.c'),'-lm','-o',str(work/'test-ir3-regression001')],[str(work/'test-ir3-regression001')]]
results=[]
for i,command in enumerate(commands):
 p=work/('regression001-'+str(i)+'.log')
 with p.open('wb') as out:
  r=subprocess.run(command,stdout=out,stderr=subprocess.STDOUT)
 results.append({'command':command,'exit_code':r.returncode,'log':str(p)})
 if r.returncode:break
report={'passed':len(results)==len(commands) and all(x['exit_code']==0 for x in results),'results':results,'files':{rel:hashlib.sha256((root/rel).read_bytes()).hexdigest() for rel in ['hw/display/qcom-adreno-ir3.c','include/hw/display/qcom-adreno-ir3.h']}}
(work/'regression001-result.json').write_text(json.dumps(report,indent=2)+'\n')
