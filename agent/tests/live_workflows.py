"""Живой ручной цикл /tools, история LLM и отмена HTTP → NATS."""
import asyncio,json,time
from pathlib import Path
import httpx
import nats

BASE='http://backend:8080'
async def main():
 async with httpx.AsyncClient(timeout=180) as c:
  async def post(path,body):
   r=await c.post(BASE+path,json=body);r.raise_for_status();return r.json()
  prompt=await post('/api/tools/prompt',{'tools':['pg_get_repo'],'protocol':'react','overrides':{}})
  messages=[{'role':'system','content':prompt['prompt']},{'role':'user','content':'Сколько звёзд? Используй pg_get_repo.'}]
  request={'messages':messages,'tools':['pg_get_repo'],'model':'qwen/qwen3.7-flash','reasoning_effort':'low'}
  first=await post('/api/tools/step',request)
  assert first['kind']=='tool_call' and first['check']['known'] and first['check']['allowed'],first
  observation=await post('/api/tools/call',{'tool':first['decision']['tool'],'arguments':first['decision'].get('arguments',{}),'allowed':['pg_get_repo']})
  assert observation['ok']
  messages.extend([{'role':'assistant','content':first['raw']},{'role':'user','content':observation['observation']}])
  second=await post('/api/tools/step',request)
  assert second['kind']=='final' and str(observation['data']['stars']) in ''.join(ch for ch in str(second['decision']['answer']) if ch.isdigit()),second
  async def llm(history):
   r=await c.post(BASE+'/api/chat',json={'mode':'llm','model':'qwen/qwen3.7-flash','messages':history});r.raise_for_status()
   events=[json.loads(line[5:]) for line in r.text.splitlines() if line.startswith('data:')]
   assert events[-1]['type']=='done',events[-1]
   return ''.join(e['content'] for e in events if e['type']=='token')
  history=[{'role':'user','content':'Запомни код 4358. Ответь коротко.'}]
  answer=await llm(history);history.extend([{'role':'assistant','content':answer},{'role':'user','content':'Какой код я назвал? Только число.'}])
  assert '4358' in await llm(history)
  nc=await nats.connect('nats://nats:4222')
  sub=await nc.subscribe('agent.cancel');await nc.flush()
  async with c.stream('POST',BASE+'/api/chat',json={'messages':[{'role':'user','content':'Привет'}]}) as r:
   async for line in r.aiter_lines():
    if line.startswith('data:'): break
  cancel=await sub.next_msg(timeout=5)
  assert json.loads(cancel.data)['reqId']
  await nc.close()
  result={'tools_cycle':True,'llm_history':True,'http_disconnect_publishes_nats_cancel':True,'steps_usage':[{'tin':s['tin'],'tout':s['tout'],'estimated':s['estimated']} for s in [first,second]]}
  Path(__file__).with_name('workflow-results.json').write_text(json.dumps(result,ensure_ascii=False,indent=2))
  print(json.dumps(result,ensure_ascii=False))
asyncio.run(main())
