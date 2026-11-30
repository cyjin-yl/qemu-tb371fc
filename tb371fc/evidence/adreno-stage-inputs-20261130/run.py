from pathlib import Path
import subprocess,json,hashlib
work=Path('/work/gpu-vsfs-ir3-1130');directory=work/'stage-input-validation';snap=directory/'snapshot';repo=work/'repo';cap=repo/'tb371fc/evidence/adreno-ir3-vsfs-20261130/captured-program'
commands=[['cc','-std=c11','-O2','-Wall','-Wextra','-Werror','-I'+str(snap/'include'),'-I'+str(snap/'tb371fc/tests'),str(snap/'hw/display/qcom-adreno-ir3.c'),str(snap/'hw/display/qcom-adreno-raster.c'),str(repo/'tb371fc/tests/test_adreno_raster_stage_inputs.c'),'-lm','-o',str(directory/'test-stage-inputs')],[str(directory/'test-stage-inputs'),str(cap/'vs-code.bin'),str(cap/'fs-code.bin'),str(cap/'vs-constants.bin'),str(cap/'physical-rgba32ui.bin'),str(work/'captures/mrt-001/rgba8.bin')]]
results=[]
for i,cmd in enumerate(commands):
 log=directory/('step-'+str(i)+'.log')
 with log.open('wb') as stream:r=subprocess.run(cmd,stdout=stream,stderr=subprocess.STDOUT)
 results.append({'command':cmd,'returncode':r.returncode,'log':str(log)})
 if r.returncode:break
result={'passed':len(results)==len(commands) and all(x['returncode']==0 for x in results),'results':results,'test_sha256':hashlib.sha256((repo/'tb371fc/tests/test_adreno_raster_stage_inputs.c').read_bytes()).hexdigest(),'source_snapshot':json.loads((directory/'source-snapshot.json').read_text())}
(directory/'result.json').write_text(json.dumps(result,indent=2)+'\n')
