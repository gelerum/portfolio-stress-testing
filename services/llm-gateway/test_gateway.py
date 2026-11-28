import json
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
        result = {'turn': {'id': 'turn'}}
    else: raise AssertionError(kind)
    emit(id=req['id'], result=result)
    if kind == 'turn/start':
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


def post(port, **updates):
    body = {'model': 'test', 'messages': [{'role': 'user', 'content': 'hello'}], **updates}
    conn = HTTPConnection('127.0.0.1', port, timeout=5)
    try:
        conn.request('POST', '/v1/chat/completions', json.dumps(body), {'Authorization': 'Bearer caller'})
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

    def test_codex_timeout(self):
        with self.codex('stall', timeout=0.5) as port:
            self.assertEqual(post(port)[0], 504)

    def test_openai_still_forwards_with_its_own_key(self):
        seen = []

        class FakeOpenAI(BaseHTTPRequestHandler):
            def do_POST(self):
                seen.append((self.path, self.headers.get('Authorization'),
                             json.loads(self.rfile.read(int(self.headers['Content-Length'])))))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"choices":[]}')

            def log_message(self, *args):
                pass

        with server(FakeOpenAI) as upstream:
            with server(handler_for(f'http://127.0.0.1:{upstream}/v1', 'upstream-key')) as port:
                self.assertEqual(post(port, temperature=0.4), (200, {'choices': []}))
        self.assertEqual(seen[0][:2], ('/v1/chat/completions', 'Bearer upstream-key'))
        self.assertEqual(seen[0][2]['temperature'], 0.4)
