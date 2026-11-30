#!/usr/bin/env python3
import argparse,gzip,hashlib,importlib.util,io,json,math,struct,tarfile,tempfile
from datetime import datetime, timezone
from pathlib import Path
HERE=Path(__file__).resolve().parent
parser=argparse.ArgumentParser(description='Independently verify preserved real A650 VS/FS captures; this does not execute a GPU.')
parser.add_argument('--capture-dir',type=Path)
parser.add_argument('--probe',type=Path,default=HERE.parent.parent/'tests'/'probes'/'gles_vsfs_joint_probe.py')
parser.add_argument('--out',type=Path)
args=parser.parse_args()
source=args.probe
scratch=None
if args.capture_dir is not None:
 CAP=args.capture_dir
else:
 archive=(HERE/'native-capture.tar.gz').read_bytes()
 manifest=json.loads((HERE/'manifest.json').read_text())
 assert hashlib.sha256(archive).hexdigest()==manifest['archive_sha256']
 scratch=tempfile.TemporaryDirectory(prefix='a650-native-capture-')
 root=Path(scratch.name)
 with tarfile.open(fileobj=io.BytesIO(archive),mode='r:gz') as tf:
  entries=tf.getmembers()
  assert len(entries)==len(manifest['files'])
  by_name={entry['path']:entry for entry in manifest['files']}
  assert len(by_name)==len(entries)
  for member in entries:
   assert member.isfile() and member.name in by_name
   assert not Path(member.name).is_absolute() and '..' not in Path(member.name).parts
   expected_file=by_name[member.name]
   assert member.size==expected_file['bytes'] and member.size<1024*1024
   data=tf.extractfile(member).read()
   assert hashlib.sha256(data).hexdigest()==expected_file['sha256']
   target=root/member.name
   target.parent.mkdir(parents=True,exist_ok=True)
   target.write_bytes(data)
 CAP=root/'capture'
source_sha=hashlib.sha256(source.read_bytes()).hexdigest()
assert source_sha=='6b4cc5cde8e3a812338d887f1aae78673bc679a6a05c66210243a8a71ca2d5dc'
assert (CAP/'reference-source.sha256').read_text().strip()==source_sha
spec=importlib.util.spec_from_file_location('reference_probe',source)
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
rows=[]
for phase in ['source','binary']:
 for case in m.cases():
  name=case['id']; ref=m.expected(case)
  raw={k:(CAP/f'{phase}-{name}-{k}.bin').read_bytes() for k in ['rgba8','rgba32f','rgba32ui']}
  tf=(CAP/f'{phase}-{name}-transform-feedback.bin').read_bytes()
  vertices=(CAP/f'{phase}-{name}-vertices.bin').read_bytes()
  covered={(p['x'],p['y']) for p in ref['pixels']}
  errors=[];background=True;finite=True
  for y in range(8):
   for x in range(8):
    offset=(y*8+x)*16
    if (x,y) not in covered:
     background &= raw['rgba32f'][offset:offset+16]==bytes([0xa5]*16)
     continue
    actual=struct.unpack_from('<4f',raw['rgba32f'],offset)
    wanted=struct.unpack_from('<4f',ref['raw']['rgba32f'],offset)
    finite &= all(math.isfinite(v) for v in actual)
    errors.extend(abs(a-b) for a,b in zip(actual,wanted))
  checks={
   'shader_sources_exact':(CAP/'vertex.glsl').read_bytes()==m.VS and (CAP/'fragment.glsl').read_bytes()==m.FS,
   'vertices_exact':vertices==m.vertex_bytes(case),
   'transform_feedback_exact':tf==ref['transform_feedback'],
   'rgba8_exact':raw['rgba8']==ref['raw']['rgba8'],
   'float_exports_finite':finite,
   'float_error_bounded':bool(errors) and max(errors)<=m.FLOAT_TOLERANCE,
   'background_untouched':background,
   'mrt_inverse_swizzle_bit_identity':m.canonical_export_bits(raw['rgba32f'],'rgba32f')==m.canonical_export_bits(raw['rgba32ui'],'rgba32ui'),
   'source_binary_outputs_equal':all((CAP/f'source-{name}-{s}.bin').read_bytes()==(CAP/f'binary-{name}-{s}.bin').read_bytes() for s in ['rgba8','rgba32f','rgba32ui','transform-feedback','vertices'])
  }
  rows.append({'phase':phase,'case':name,'checks':checks,'passed':all(checks.values()),'covered_pixels':len(covered),'max_float_error':max(errors),'rgba8_sha256':hashlib.sha256(raw['rgba8']).hexdigest()})
report={'schema':'tb371fc-native-vsfs-independent-review-v1','validated_utc':datetime.now(timezone.utc).isoformat(),'source_commit':'63ae197fbc02f070bf914dab8314bfb761727c09','reference_source_sha256':source_sha,'capture_archive':'native-capture.tar.gz','capture_utc':'2026-11-30T02:40:37.216606+00:00','new_physical_execution':False,'scope':'Independent revalidation of existing physical Adreno 650 captures using the exact committed Python oracle. Does not establish QEMU raster or Android display readiness.','checks_per_case':9,'cases':rows,'passed':all(r['passed'] for r in rows)}
if args.out is not None:
 args.out.write_text(json.dumps(report,indent=2)+'\n')
print(json.dumps({'passed':report['passed'],'cases':len(rows),'assertions':len(rows)*9,'max_float_error':max(r['max_float_error'] for r in rows),'output':str(args.out) if args.out else None}))
if scratch is not None:
 scratch.cleanup()
raise SystemExit(0 if report['passed'] else 1)
