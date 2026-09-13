"""API + Postgres + настоящие эмбеддинги/Chroma. Векторизует 2 существующие строки issues."""
import asyncio,json,math,os,time
from pathlib import Path
import httpx

BASE=os.getenv("AUDIT_BASE_URL","http://backend:8080")
async def main():
 results=[]
 async with httpx.AsyncClient(timeout=180) as c:
  async def get(path,status=200):
   r=await c.get(BASE+path); assert r.status_code==status,(path,r.status_code,r.text[:200]); return r.json()
  async def post(path,body,status=200):
   r=await c.post(BASE+path,json=body); assert r.status_code==status,(path,r.status_code,r.text[:200]); return r.json()
  tables=(await get('/api/db/tables'))['tables']
  assert len(tables)==7
  for t in tables:
   page=await get('/api/db/tables/'+t['name']+'?limit=2')
   assert page['rowCount']==t['rowCount'] and len(page['rows'])<=2
  await get('/api/db/tables/forbidden',404)
  await get('/api/db/tables/issues?limit=1.5',400)
  results.append({'check':'db tables and pagination','counts':{t['name']:t['rowCount'] for t in tables}})
  tools=(await get('/api/tools'))['tools']; names=[t['name'] for t in tools]
  assert len(tools)==3 and all(t['source'] and t['file'] and t['params'] is not None for t in tools)
  for name in names:
   out=await post('/api/tools/call',{'tool':name,'arguments':{'limit':2,'foo':'ignored'}})
   assert out['ok'] and 'foo' in out['dropped'] and out['observation'].startswith('Результат '+name+': ')
   assert json.loads(out['observation'].split(': ',1)[1])['data']==out['data']
  for args in [[],False,0,'']:
   out=await post('/api/tools/call',{'tool':'pg_list_issues','arguments':args})
   assert out['ok'] is False and 'object' in out['error'],out
  out=await post('/api/tools/call',{'tool':'pg_list_issues','arguments':{'limit':'wrong'}})
  assert out['ok'] is False
  for name,scope in [('nonexistent',None),('pg_get_repo',[])]:
   out=await post('/api/tools/call',{'tool':name,'arguments':{'x':1},'allowed':scope})
   assert out['ok'] is False and out['accepted']=={} and out['dropped']=={'x':1}
  for protocol in ['react','plan']:
   prompt=await post('/api/tools/prompt',{'tools':['pg_get_repo'],'overrides':{'pg_get_repo':'AUDIT temporary description'},'protocol':protocol})
   assert 'AUDIT temporary description' in prompt['prompt'] and 'pg_list_issues' not in prompt['prompt']
   empty=await post('/api/tools/prompt',{'tools':[],'protocol':protocol})
   assert all(t['name'] not in empty['prompt'] for t in tools)
  assert (await get('/api/tools'))['tools']==tools
  results.append({'check':'tool contracts, scope, filtering, overrides and prompt protocols','ok':True})
  health=await get('/api/vector/health')
  assert health['model_ready'] and health['chroma_ok'] and health['dim']==384
  vt=(await get('/api/vector/tables'))['tables']; assert len(vt)==5
  issues=(await get('/api/db/tables/issues?limit=2'))['rows']
  request={'table':'issues','pks':[[r['repo_id'],r['number']] for r in issues],'columns':['title']}
  vectorized=await post('/api/vector/vectorize',request)
  assert vectorized['count']==2 and vectorized['dim']==384
  for item,row in zip(sorted(vectorized['items'],key=lambda i:i['metadata']['number']),sorted(issues,key=lambda r:r['number'])):
   assert item['document']=='title: '+row['title']
   assert item['id']==f"issues:{row['repo_id']}:{row['number']}"
   assert len(item['vector'])==384 and abs(sum(x*x for x in item['vector'])-1)<.0001
  collections=(await get('/api/memory/collections'))['collections']
  await post('/api/vector/vectorize',request)
  assert (await get('/api/memory/collections'))['collections']==collections
  for query in [issues[0]['title'],'абсолютно посторонний бессмысленный запрос 93842']:
   found=await post('/api/memory/retrieve',{'collection':'pg_issues','query':query,'topK':2})
   assert len(found['hits'])==2 and len(found['query_vector'])==384
   assert all(abs(h['similarity']-(1-h['distance']))<1e-8 for h in found['hits'])
   assert found['hits'][0]['similarity']>=found['hits'][1]['similarity']
  await post('/api/memory/retrieve',{'collection':'audit_missing_collection_xyz','query':'test'},404)
  await post('/api/memory/retrieve',{'collection':'pg_issues','query':[]},400)
  await post('/api/vector/vectorize',{'table':'issues','pks':[None]},400)
  await post('/api/vector/vectorize',{'table':'issues','pks':[[1,1]],'columns':'title'},400)
  await post('/api/vector/vectorize',{'table':'__proto__','pks':[[1]]},404)
  results.append({'check':'Postgres → e5 → Chroma, normalized 384D vectors, idempotent upsert, cosine retrieve and negative inputs','ok':True,'health':health,'collections':collections})
  # Удаление проверяем только на нашей изолированной коллекции.
  v='http://vectorizer:9000'; name='audit_disposable_'+str(int(time.time()))
  r=await c.post(v+'/vectorize',json={'collection':name,'items':[{'id':'test','document':'audit cleanup'}]});r.raise_for_status()
  try:
   r=await c.delete(BASE+'/api/memory/collections/'+name);r.raise_for_status();assert r.json()['ok']
   r=await c.delete(BASE+'/api/memory/collections/'+name);assert r.status_code==404
  finally:
   await c.delete(v+'/collections/'+name)
  results.append({'check':'delete isolated test collection and missing collection','ok':True})
 Path(__file__).with_name('service-results.json').write_text(json.dumps(results,ensure_ascii=False,indent=2))
 print(json.dumps(results,ensure_ascii=False,indent=2))
asyncio.run(main())
