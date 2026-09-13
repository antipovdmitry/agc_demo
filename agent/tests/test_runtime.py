import asyncio
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import agent
import openrouter
from nats_transport import serve_requests, serve_rpc
from stop_controller import StopController, halt
from tools import registry
from tools.base import ok


class Bytes(httpx.AsyncByteStream):
    def __init__(self, chunks, delay=0): self.chunks, self.delay = chunks, delay
    async def __aiter__(self):
        for chunk in self.chunks:
            if self.delay: await asyncio.sleep(self.delay)
            yield chunk.encode()


def frame(obj): return f"data:{json.dumps(obj)}\n\n"
def delta(**fields): return frame({"choices": [{"delta": fields}]})
def end(reason="stop"): return frame({"choices": [{"delta": {}, "finish_reason": reason}]})


class StreamTests(unittest.IsolatedAsyncioTestCase):
    async def run_stream(self, chunks, status=200, delay=0, timeout=1):
        client = httpx.AsyncClient(transport=httpx.MockTransport(
            lambda req: httpx.Response(status, stream=Bytes(chunks, delay))))
        events = []
        with patch.object(openrouter.httpx, "AsyncClient", return_value=client), \
             patch.object(openrouter, "_headers", return_value={}), \
             patch.object(openrouter, "MODEL_TIMEOUT", timeout):
            async for event in openrouter.stream_chat([], "test"):
                events.append(event)
        return events

    async def test_reasoning_is_separate_and_usage_exact(self):
        events = await self.run_stream([delta(reasoning="мысль"), delta(content="Ответ"), end(),
            frame({"usage":{"prompt_tokens":20,"completion_tokens":30}}), "data: [DONE]\n\n"])
        self.assertEqual([e["type"] for e in events], ["reasoning","delta","usage"])
        self.assertEqual(events[-1]["completion_tokens"], 30)

    async def test_reasoning_details_is_not_duplicated(self):
        events = await self.run_stream([delta(reasoning="one", reasoning_details=[{"type":"reasoning.text","text":"one"}]), delta(content="ok"), end()])
        self.assertEqual([e["text"] for e in events if e["type"] == "reasoning"], ["one"])

    async def test_empty_response_is_error(self):
        with self.assertRaisesRegex(RuntimeError, "пустой ответ"):
            await self.run_stream([delta(reasoning="only reasoning"), end(), "data: [DONE]\n\n"])

    async def test_stream_error_after_http_200_is_error(self):
        with self.assertRaisesRegex(RuntimeError, "provider failed"):
            await self.run_stream([frame({"error":{"message":"provider failed"}})])

    async def test_truncated_stream_is_error(self):
        with self.assertRaisesRegex(RuntimeError, "оборвался"):
            await self.run_stream([delta(content="partial")])

    async def test_length_is_not_success(self):
        with self.assertRaisesRegex(RuntimeError, "finish_reason=length"):
            await self.run_stream([delta(content="partial"), end("length")])

    async def test_whole_call_timeout_includes_continuous_reasoning(self):
        with self.assertRaises(TimeoutError):
            await self.run_stream([delta(reasoning="thinking")]*100, delay=.005, timeout=.03)

    async def test_http_error_is_error(self):
        with self.assertRaisesRegex(RuntimeError, "OpenRouter 401"):
            await self.run_stream(["bad key"], status=401)

    def test_effort_defaults_and_explicit_provider_default(self):
        with patch.object(openrouter, "DEFAULT_REASONING_EFFORT", "low"):
            self.assertEqual(openrouter._payload([],"deepseek/deepseek-v4-flash-0731",None,None,None)["reasoning"], {"effort":"low"})
            self.assertNotIn("reasoning", openrouter._payload([],"deepseek/deepseek-v4-flash-0731",None,None,"default"))
            self.assertNotIn("reasoning", openrouter._payload([],"mistralai/mistral-nemo",None,None,"low"))


class AgentTests(unittest.IsolatedAsyncioTestCase):
    def fake_stream(self, responses, with_usage=True):
        calls = []
        async def stream(messages, *args):
            calls.append([dict(m) for m in messages])
            text = responses[min(len(calls)-1,len(responses)-1)]
            yield {"type":"reasoning","text":"separate"}
            yield {"type":"delta","text":text}
            if with_usage: yield {"type":"usage","prompt_tokens":10,"completion_tokens":20}
        return stream, calls

    async def test_llm_has_no_tools_and_marks_estimates(self):
        stream, calls = self.fake_stream(["hello"], False)
        with patch.object(agent,"stream_chat",stream), patch.object(agent,"load_prompt",return_value="Используй инструменты"):
            events = [e async for e in agent.run_llm(agent.AgentRequest(messages=[{"role":"user","content":"hi"}]))]
        self.assertIn("Инструменты и доступ к БД", calls[0][0]["content"])
        self.assertEqual([e for e in events if isinstance(e,str)], ["hello"])
        snap = next(e for e in events if isinstance(e,agent.Snapshot))
        self.assertTrue(snap.estimated)
        self.assertEqual(snap.reasoning,"separate")
        self.assertGreater(snap.tout,0)

    async def test_react_passes_real_observation_and_separate_reasoning(self):
        raw = '{"type":"tool_call","tool":"pg_get_repo","arguments":{}}'
        stream, calls = self.fake_stream([raw,'{"type":"final","answer":"42 звезды"}'])
        with patch.object(agent,"stream_chat",stream), patch.object(registry,"execute",AsyncMock(return_value=ok({"stars":42}))) as execute:
            events = [e async for e in agent.run_react(agent.AgentRequest(mode="react"))]
        execute.assert_awaited_once_with("pg_get_repo",{})
        self.assertEqual(calls[1][-2]["content"],raw)
        self.assertIn('"stars": 42', calls[1][-1]["content"])
        self.assertEqual([e for e in events if isinstance(e,str)],["42 звезды"])
        self.assertEqual([e for e in events if isinstance(e,agent.Usage)][-1].tout,40)

    async def test_controller_can_prevent_final_call(self):
        class Limit(StopController):
            def before_step(self):
                super().before_step()
                return halt("budget") if self.steps > 3 else super().before_tool("",{})
        stream, calls = self.fake_stream(['{"type":"tool_call","tool":"pg_get_repo","arguments":{}}'])
        with patch.object(agent,"stream_chat",stream), patch.object(agent,"StopController",Limit), patch.object(registry,"execute",AsyncMock(return_value=ok({}))):
            events = [e async for e in agent.run_react(agent.AgentRequest(mode="react"))]
        self.assertEqual(len(calls),3)
        self.assertIn("budget", [e.text for e in events if isinstance(e,agent.Trace)][-1])

    async def test_final_has_plain_protocol_controller_and_log(self):
        controller=StopController()
        stream,calls = self.fake_stream(['{"type":"tool_call","tool":"pg_get_repo","arguments":{}}']*3+["Итог"])
        log = SimpleNamespace(start=AsyncMock(),step=AsyncMock(),finish=AsyncMock())
        with patch.object(agent,"stream_chat",stream), patch.object(agent,"StopController",return_value=controller), patch.object(agent,"RunLog",return_value=log), patch.object(registry,"execute",AsyncMock(return_value=ok({}))):
            events = [e async for e in agent.run_react(agent.AgentRequest(mode="react"))]
        self.assertEqual(len(calls),4)
        self.assertNotIn("РОВНО ОДИН JSON",calls[-1][0]["content"])
        self.assertEqual(controller.spent_out,80)
        self.assertEqual(log.finish.await_args.kwargs["answer"],"Итог")

    async def test_react_logs_failure_with_usage(self):
        async def broken(*args):
            yield {"type":"usage","prompt_tokens":12,"completion_tokens":19}
            raise RuntimeError("provider failure")
        log=SimpleNamespace(start=AsyncMock(),step=AsyncMock(),finish=AsyncMock())
        with patch.object(agent,"stream_chat",broken), patch.object(agent,"RunLog",return_value=log):
            with self.assertRaisesRegex(RuntimeError,"provider failure"):
                [e async for e in agent.run_react(agent.AgentRequest(mode="react"))]
        self.assertEqual(log.finish.await_args.kwargs["status"],"failed")
        self.assertEqual(log.finish.await_args.kwargs["tokens_out"],19)

    async def test_bad_plan_does_not_execute(self):
        stream,_=self.fake_stream(['{"steps":[null]}'])
        with patch.object(agent,"stream_chat",stream), patch.object(registry,"execute",AsyncMock()) as execute:
            with self.assertRaisesRegex(ValueError,"некорректный шаг"):
                [e async for e in agent.run_plan_execute(agent.AgentRequest(mode="plan_execute"))]
        execute.assert_not_called()

    async def test_single_step_missing_usage_has_estimate(self):
        stream,_=self.fake_stream(['{"type":"final","answer":"ok"}'], False)
        with patch.object(agent,"stream_chat",stream):
            result=await agent.run_single_step([],"test")
        self.assertTrue(result["estimated"])
        self.assertGreater(result["tout"],0)
        self.assertEqual(result["reasoning"],"separate")

    async def test_falsy_malformed_arguments_do_not_execute(self):
        with patch.dict(registry.TOOLS,{"test":registry.Tool("test","",{},AsyncMock(return_value=ok({})))}):
            for args in [False,0,"",[]]:
                self.assertFalse((await registry.execute("test",args)).ok)
            registry.TOOLS["test"].fn.assert_not_called()

    async def test_scope_and_dropped_arguments_match_executor(self):
        accepted,dropped=registry.split_args("pg_list_issues",{"limit":1,"extra":2},[])
        self.assertEqual(accepted,{})
        self.assertEqual(dropped,{"limit":1,"extra":2})
        self.assertFalse((await registry.execute("pg_list_issues",{"limit":1},[])).ok)


class FakeNats:
    def __init__(self): self.callbacks={}; self.messages=[]
    async def subscribe(self,subject,cb): self.callbacks[subject]=cb
    async def publish(self,subject,data): self.messages.append((subject,json.loads(data)))


class TransportTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancel_interrupts_running_handler(self):
        nc=FakeNats(); started=asyncio.Event(); cancelled=asyncio.Event()
        async def handler(req,responder):
            started.set()
            try: await asyncio.Event().wait()
            finally: cancelled.set()
        await serve_requests(nc,"agent.requests",handler)
        await nc.callbacks["agent.requests"](SimpleNamespace(data=b'{"reqId":"test","reply":"out"}'))
        await asyncio.wait_for(started.wait(),1)
        await nc.callbacks["agent.cancel"](SimpleNamespace(data=b'{"reqId":"test"}'))
        await asyncio.wait_for(cancelled.wait(),1)
        self.assertEqual(nc.messages[0][1]["type"],"status")

    async def test_rpc_requests_are_concurrent(self):
        nc=FakeNats(); first=asyncio.Event(); second=asyncio.Event(); release=asyncio.Event()
        async def handler(req):
            if req["id"]==1:
                first.set(); await release.wait()
            else: second.set()
            return {"ok":True}
        await serve_rpc(nc,"rpc",handler)
        await nc.callbacks["rpc"](SimpleNamespace(data=b'{"id":1}',reply="one"))
        await first.wait()
        await nc.callbacks["rpc"](SimpleNamespace(data=b'{"id":2}',reply="two"))
        await asyncio.wait_for(second.wait(),1)
        release.set()
        await asyncio.sleep(.01)
        self.assertEqual(len(nc.messages),2)

if __name__ == "__main__": unittest.main()
