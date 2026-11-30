from pathlib import Path
import subprocess,json,hashlib
work=Path('/work/gpu-vsfs-ir3-1130');root=work/'repo'
source='tb371fc/tests/test_adreno_ir3_register_limits.c'
commands=[['cc','-std=c11','-O2','-Wall','-Wextra','-Werror','-I'+str(root/'include'),str(root/'hw/display/qcom-adreno-ir3.c'),str(root/source),'-lm','-o',str(work/'test-ir3-limits003')],[str(work/'test-ir3-limits003')]]
results=[]
for i,command in enumerate(commands):
 p=work/('verification003-'+str(i)+'.log')
 with p.open('wb') as out:r=subprocess.run(command,stdout=out,stderr=subprocess.STDOUT)
 results.append({'command':command,'exit_code':r.returncode,'log':str(p)})
 if r.returncode:break
report={'passed':len(results)==len(commands) and all(x['exit_code']==0 for x in results),'results':results,'files':{rel:hashlib.sha256((root/rel).read_bytes()).hexdigest() for rel in ['hw/display/qcom-adreno-ir3.c','include/hw/display/qcom-adreno-ir3.h',source]}}
(work/'verification003-result.json').write_text(json.dumps(report,indent=2)+'\n')
