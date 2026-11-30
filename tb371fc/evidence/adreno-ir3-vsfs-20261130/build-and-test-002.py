from pathlib import Path
import subprocess,json,hashlib
work=Path('/work/gpu-vsfs-ir3-1130');root=work/'repo';cap=work/'captures/mrt-001'
common=['cc','-std=c11','-O2','-Wall','-Wextra','-Werror','-I'+str(root/'include'),str(root/'hw/display/qcom-adreno-ir3.c')]
commands=[common+[str(root/'tb371fc/tests/test_adreno_ir3_register_limits.c'),'-lm','-o',str(work/'test-ir3-limits002')],common+[str(root/'tb371fc/tests/test_adreno_ir3_captured.c'),'-lm','-o',str(work/'test-ir3-captured002')],[str(work/'test-ir3-limits002')],[str(work/'test-ir3-captured002'),str(cap/'vs-native-descriptor.bin'),str(cap/'fs-native.bin'),str(cap/'vs-constants.bin'),str(cap/'rgba32ui.bin')]]
results=[]
for i,command in enumerate(commands):
 p=work/('verification002-'+str(i)+'.log')
 with p.open('wb') as out:r=subprocess.run(command,stdout=out,stderr=subprocess.STDOUT)
 results.append({'command':command,'exit_code':r.returncode,'log':str(p)})
 if r.returncode:break
report={'passed':len(results)==len(commands) and all(x['exit_code']==0 for x in results),'results':results,'files':{rel:hashlib.sha256((root/rel).read_bytes()).hexdigest() for rel in ['hw/display/qcom-adreno-ir3.c','include/hw/display/qcom-adreno-ir3.h']},'inputs':{name:hashlib.sha256((cap/name).read_bytes()).hexdigest() for name in ['program.bin','program-inflated.bin','vs-native-descriptor.bin','fs-native.bin','vs-constants.bin','rgba32ui.bin']}}
(work/'verification002-result.json').write_text(json.dumps(report,indent=2)+'\n')
