import json
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import contextmanager
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from codex_backend import CodexBackend
from gateway import handler_for

FAKE_CODEX = '''
import json, sys, time
mode = sys.argv[1]
def emit(**event): print(json.dumps(event), flush=True)
def usage(input_tokens, turn='turn', thread='thread'):
    emit(method='thread/tokenUsage/updated', params=dict(threadId=thread, turnId=turn,
         tokenUsage=dict(last=dict(inputTokens=1, outputTokens=1, totalTokens=2),
                         total=dict(inputTokens=input_tokens, outputTokens=5, totalTokens=input_tokens + 5))))
for line in sys.stdin:
    req = json.loads(line)
    kind, params = req['method'], req.get('params', {})
    if kind == 'initialized': continue
    if kind == 'initialize': result = {}
    elif kind == 'account/read':
        if mode == 'stall': time.sleep(20)
        result = {'account': None if mode == 'logged-out' else {'type': 'chatgpt'}}
    elif kind == 'thread/start':
        assert params['ephemeral'] and params['sandbox'] == 'read-only'
        result = {'thread': {'id': 'thread'}}
    elif kind == 'turn/start':
        if mode == 'turn-rejected':
            emit(id=req['id'], error=dict(code=-32602, message='private upstream detail'))
            continue
        assert params['input'][0]['text'] == 'hello'
        assert params['effort'] == 'high'
        text = '{"answer":"ok"}' if params.get('outputSchema') else 'ok'
        emit(method='item/completed', params=dict(threadId='thread', turnId='turn',
             item=dict(type='agentMessage', phase='final_answer', text=text)))
        if mode in ('ok', 'bad-model'):
            usage(12)  # Can arrive before the turn/start response.
        result = {'turn': {'id': 'turn'}}
    else: raise AssertionError(kind)
    emit(id=req['id'], result=result)
    if kind == 'turn/start':
        if mode == 'ok':
            usage(30)
            usage(100, turn='other')
            usage(200, thread='other')
        emit(method='turn/completed', params=dict(threadId='thread',
             turn=(dict(id='turn', status='failed', error=dict(codexErrorInfo='modelNotFound',
                       message='private upstream detail')) if mode == 'bad-model' else
                   dict(id='turn', status='completed'))))
'''


@contextmanager
def server(handler):
    with ThreadingHTTPServer(('127.0.0.1', 0), handler) as srv:
        worker = threading.Thread(target=srv.serve_forever)
        worker.start()
        try:
            yield srv.server_port
        finally:
            srv.shutdown()
            worker.join()


def post(port, *, agent=None, **updates):
    body = {'model': 'test', 'messages': [{'role': 'user', 'content': 'hello'}], **updates}
    headers = {'Authorization': 'Bearer caller'}
    if agent is not None:
        headers['X-LLM-Agent'] = agent
    conn = HTTPConnection('127.0.0.1', port, timeout=5)
    try:
        conn.request('POST', '/v1/chat/completions', json.dumps(body), headers)
        response = conn.getresponse()
        return response.status, json.loads(response.read())
    finally:
        conn.close()


class GatewayTests(unittest.TestCase):
    @contextmanager
    def codex(self, mode='ok', timeout=4):
        with tempfile.TemporaryDirectory() as home:
            script = Path(home) / 'fake.py'
            script.write_text(FAKE_CODEX)
            backend = CodexBackend('test', home, timeout, (sys.executable, str(script), mode),
                                   reasoning_effort='high')
            with server(handler_for(codex=backend)) as port:
                yield port

    def test_codex_text_and_schema(self):
        with self.codex() as port:
            status, result = post(port)
            self.assertEqual(status, 200)
            self.assertEqual(result['choices'][0]['message']['content'], 'ok')
            status, result = post(port, response_format={'type': 'json_schema', 'json_schema': {
                'name': 'answer', 'schema': {'type': 'object'},
            }})
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(result['choices'][0]['message']['content']), {'answer': 'ok'})

    def test_codex_rejects_unsupported_options(self):
        with self.codex() as port:
            self.assertEqual(post(port, stream=True)[0], 400)
            self.assertEqual(post(port, model='other')[0], 400)
            self.assertEqual(post(port, tools=[])[0], 400)

    def test_codex_requires_login(self):
        with self.codex('logged-out') as port:
            status, result = post(port)
            self.assertEqual((status, result['error']['code']), (503, 'codex_chatgpt_login_required'))

    def test_codex_turn_error_does_not_leak_provider_details(self):
        with self.codex('bad-model') as port:
            status, result = post(port)
            self.assertEqual((status, result['error']['code']), (502, 'codex_model_unavailable'))
            self.assertNotIn('private upstream detail', json.dumps(result))

    def test_codex_rpc_error_identifies_stage(self):
        with self.codex('turn-rejected') as port:
            status, result = post(port)
            self.assertEqual((status, result['error']['code']), (502, 'codex_turn_start_failed'))
            self.assertNotIn('private upstream detail', json.dumps(result))

    def test_codex_logs_cumulative_usage_for_matching_turn(self):
        with self.assertLogs('llm_gateway', 'INFO') as logs:
            with self.codex() as port:
                self.assertEqual(post(port, agent='scenario-agent')[0], 200)
        self.assertEqual(len(logs.records), 1)
        log = json.loads(logs.records[0].getMessage())
        self.assertEqual((log['agent'], log['backend'], log['status']), ('scenario-agent', 'codex', 200))
        self.assertEqual((log['prompt_tokens'], log['completion_tokens'], log['total_tokens']), (30, 5, 35))
        self.assertGreaterEqual(log['latency_ms'], 0)
        self.assertNotIn('hello', logs.output[0])

    def test_codex_logs_usage_received_before_failed_turn(self):
        with self.assertLogs('llm_gateway', 'INFO') as logs:
            with self.codex('bad-model') as port:
                self.assertEqual(post(port)[0], 502)
        self.assertEqual(len(logs.records), 1)
        log = json.loads(logs.records[0].getMessage())
        self.assertEqual((log['status'], log['total_tokens']), (502, 17))
        self.assertNotIn('private upstream detail', logs.output[0])

    def test_rejected_request_logs_unknown_usage_and_agent(self):
        with self.assertLogs('llm_gateway', 'INFO') as logs:
            with self.codex() as port:
                self.assertEqual(post(port, agent='invalid agent', stream=True)[0], 400)
        self.assertEqual(len(logs.records), 1)
        log = json.loads(logs.records[0].getMessage())
        self.assertEqual((log['status'], log['agent'], log['total_tokens']), (400, 'unknown', None))
        self.assertGreater(log['request_bytes'], 0)

    def test_request_log_appends_across_processes(self):
        script = """
import sys
from gateway import configure_logging, handler_for
from test_gateway import post, server

configure_logging(sys.argv[1])
with server(handler_for(codex=object())) as port:
    assert post(port, agent=sys.argv[2], stream=True)[0] == 400
"""
        with tempfile.TemporaryDirectory() as home:
            log_path = Path(home) / 'requests.jsonl'
            live_logs = []
            for agent in ('before-restart', 'after-restart'):
                result = subprocess.run([sys.executable, '-c', script, str(log_path), agent],
                                        cwd=Path(__file__).resolve().parent, capture_output=True,
                                        text=True, timeout=5, check=True)
                live_logs.append(json.loads(result.stderr))
            history = [json.loads(line) for line in log_path.read_text(encoding='utf-8').splitlines()]
        self.assertEqual(history, live_logs)
        self.assertEqual([entry['agent'] for entry in history], ['before-restart', 'after-restart'])

    def test_codex_timeout(self):
        with self.codex('stall', timeout=0.5) as port:
            self.assertEqual(post(port)[0], 504)

    def test_openai_still_forwards_with_its_own_key(self):
        seen = []

        class FakeOpenAI(BaseHTTPRequestHandler):
            def do_POST(self):
                raw = self.rfile.read(int(self.headers['Content-Length']))
                seen.append((self.path, self.headers.get('Authorization'), json.loads(raw),
                             self.headers.get('X-LLM-Agent'), len(raw)))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(result).encode())

            def log_message(self, *args):
                pass

        result = {'choices': [], 'usage': {'prompt_tokens': 7, 'completion_tokens': 0, 'total_tokens': 7}}
        with self.assertLogs('llm_gateway', 'INFO') as logs:
            with server(FakeOpenAI) as upstream:
                with server(handler_for(f'http://127.0.0.1:{upstream}/v1', 'upstream-key')) as port:
                    self.assertEqual(post(port, agent='module-builder', temperature=0.4), (200, result))
        self.assertEqual(seen[0][:2], ('/v1/chat/completions', 'Bearer upstream-key'))
        self.assertEqual(seen[0][2]['temperature'], 0.4)
        self.assertIsNone(seen[0][3])
        self.assertEqual(len(logs.records), 1)
        log = json.loads(logs.records[0].getMessage())
        self.assertEqual((log['event'], log['agent'], log['backend']), ('llm_request', 'module-builder', 'openai'))
        self.assertEqual((log['status'], log['request_bytes']), (200, seen[0][4]))
        self.assertEqual({key: log[key] for key in result['usage']}, result['usage'])
        self.assertNotIn('upstream-key', logs.output[0])
        self.assertNotIn('caller', logs.output[0])
