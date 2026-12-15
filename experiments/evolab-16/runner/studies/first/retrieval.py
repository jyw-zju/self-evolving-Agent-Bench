"""Read-only scientific query adapter for the pinned WebArena selector."""
from pathlib import Path
import sys,os,json,ast,hashlib,tempfile,time
def select(index,query,runtime,out):
 start=time.monotonic();token_counts=[]
 before=hashlib.sha256(index.read_bytes()).hexdigest()
 sys.path.insert(0,str(runtime/'embed-libs'))
 import onnxruntime as ort
 import numpy as np
 from tokenizers import Tokenizer
 tok=Tokenizer.from_file(str(runtime/'tokenizer.json'));tok.enable_truncation(max_length=256)
 opts=ort.SessionOptions();opts.intra_op_num_threads=1;opts.inter_op_num_threads=1
 sess=ort.InferenceSession(str(runtime/'encoder.onnx'),opts,providers=['CPUExecutionProvider'])
 def enc(t):
  v=tok.encode(t);token_counts.append(len(v.ids));ids=np.array([v.ids],dtype=np.int64);mask=np.ones_like(ids)
  vals=dict(input_ids=ids,attention_mask=mask,token_type_ids=np.zeros_like(ids))
  a=sess.run(None,{i.name:vals[i.name] for i in sess.get_inputs()})[0]
  mean=a.mean(axis=1)[0];return mean/np.linalg.norm(mean)
 code=(runtime.parent/'upstream/reasoning-bank/WebArena/memory_management.py').read_text()
 wanted={'get_detailed_instruct','select_memory'}
 tree=ast.parse(code);tree.body=[x for x in tree.body if isinstance(x,ast.FunctionDef) and x.name in wanted]
 records=json.loads(index.read_bytes());cache={k:enc(x['task']) for k,x in records.items()}
 def screen(cur_query,**kwargs):
  instruction='Given the prior scientific data-analysis questions, analyze a current question’s intent and select relevant prior questions that could help resolve it.'
  detailed=ns['get_detailed_instruct'](instruction,cur_query)
  q=enc(detailed);scores=[(k,float(q@v)*100) for k,v in cache.items()];scores.sort(key=lambda x:(-x[1],x[0]));log.update(query=cur_query,instructed_query=detailed,scores=scores)
  return scores,[i for i,_ in scores]
 import typing,logging
 ns=dict(screening=screen,logger=logging.getLogger('retrieval'),Dict=typing.Dict,List=typing.List,Tuple=typing.Tuple)
 exec(compile(tree,'pinned_WebArena_selector','exec'),ns)
 bank=[dict(task_id=k,**v) for k,v in records.items()]
 log={'index_sha256':before,'encoder_repo':'sentence-transformers/all-MiniLM-L6-v2','revision':'1110a243fdf4706b3f48f1d95db1a4f5529b4d41','encoder_sha256':hashlib.sha256((runtime/'encoder.onnx').read_bytes()).hexdigest(),'hf_tokenizer_sha256':hashlib.sha256((runtime/'tokenizer.json').read_bytes()).hexdigest(),'runtime':ort.__version__,'upstream_functions':sorted(wanted),'adaptations':'local ONNX MiniLM; scientific instruction; train-only index; read-only scoring'}
 import inspect
 kwargs={'n':1,'cur_query':query,'reasoning_bank':bank,'task_id':'heldout','cache_path':str(index),'prefer_model':'local'}
 picked=ns['select_memory'](**{k:v for k,v in kwargs.items() if k in inspect.signature(ns['select_memory']).parameters})
 assert len(picked)==1 and hashlib.sha256(index.read_bytes()).hexdigest()==before
 log.update(selected=picked[0]['task_id'],injected=picked[0]['memory'],index_unchanged=True,elapsed_seconds=round(time.monotonic()-start,3),encoded_token_lengths=token_counts,remote_model_calls=0)
 (out/'retrieval.json').write_text(json.dumps(log,indent=2,ensure_ascii=False))
 return picked[0]['task_id']
