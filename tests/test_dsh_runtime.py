"""Offline regressions for real Responses assembly, recovery, and DSH wire accounting."""
import copy
import json

import httpx
import pytest

from src.dsh_runtime import relay
from src.dsh_runtime.continuation import verified_resume
from src.dsh_runtime.transport import PooledTransport


def test_delivery_smoke_routes_both_transports_to_one_loopback_server(tmp_path, monkeypatch):
    from urllib.parse import urlsplit
    from scripts.dev import smoke_dsh_delivery as smoke
    from src.dsh_runtime import ws_responses

    original = relay.ENDPOINT, ws_responses.ENDPOINT

    def inspect_endpoints(case, *, credential):
        http, ws = map(urlsplit, (relay.ENDPOINT, ws_responses.ENDPOINT))
        assert (http.scheme, ws.scheme) == ("http", "ws")
        assert http.hostname == ws.hostname == "127.0.0.1"
        assert http.port == ws.port and http.port > 0
        assert http.path == ws.path == "/v1/responses"
        raise RuntimeError("offline fixture interrupted")

    monkeypatch.setattr(smoke, "prepare_case", lambda *_: (tmp_path, tmp_path, "fixture", 0))
    monkeypatch.setattr(smoke.launcher, "run", inspect_endpoints)
    with pytest.raises(RuntimeError, match="offline fixture interrupted"):
        smoke.run_scenario(tmp_path, "early-text", tmp_path, None)
    assert (relay.ENDPOINT, ws_responses.ENDPOINT) == original


def test_official_deepseek_projects_flat_tools_and_replays_multimodal_history(monkeypatch):
    monkeypatch.setattr(relay, "MODEL", "deepseek-flash")
    tool = {"type": "function", "function": {"name": "view_image", "parameters": {"type": "object"}}}
    state = relay.Session([{"role": "user", "content": "Read the plan"}], [tool], {},
                          provider="deepseek", output_tokens=32000)
    host = {"model": "deepseek-flash", "stream": True, "reasoning": {"effort": "high"},
            "tools": [{"type": "function", "name": relay.native_name("view_image")}]}
    body = state.request(host)
    assert "include" not in body and "store" not in body
    assert body["tools"][0]["name"] == "view_image" and body["max_output_tokens"] == 32000
    reason = {"id": "r1", "type": "reasoning", "content": [{"type": "reasoning_text", "text": "fixture"}],
              "summary": []}
    call = {"id": "f1", "call_id": "c1", "type": "function_call", "name": "view_image", "arguments": "{}"}
    state.requests = 1
    state.observed(body, {"output": [reason, call]})
    image = {"type": "input_image", "image_url": "data:image/png;base64,fixture"}
    receipt = {"type": "function_call_output", "call_id": "c1", "output": [image]}
    raw = {**host, "input": [reason, relay.downstream(call), receipt]}
    following = state.request(raw)
    assert following["input"] == [*body["input"], reason, call, receipt]
    pending = {"raw": relay.clean(raw), "body": relay.clean(following), "redacted": True,
               "body_sha256": relay.digest(relay.encoded(following))}
    resumed = {**raw, "input": [*raw["input"], {"role": "user", "content": [
        {"type": "input_text", "text": relay.RESUME_MARKER}]}]}
    assert verified_resume(pending, resumed, relay.RESUME_MARKER) == following


def test_sparse_completed_stream_preserves_exact_opaque_and_rejects_conflicts():
    hidden={"id":"rs_1","type":"reasoning","encrypted_content":"private-fixture","summary":[]}
    call={"id":"fc_1","type":"function_call","name":"inputs","call_id":"call_1","arguments":"{}","namespace":"runtime"}
    done={}
    relay.collect_item(done,{"output_index":1,"item":call})
    relay.collect_item(done,{"output_index":0,"item":hidden})
    result=relay.assembled({"output":[]},done)
    assert result["output"]==[hidden,call]
    assert relay.assembled({"output":[hidden,call]},done)==result
    with pytest.raises(relay.Gate,match="conflicting"):
        relay.assembled({"output":[hidden,{**call,"arguments":"changed"}]},done)
    with pytest.raises(relay.Gate,match="gap"):
        relay.assembled({"output":[]},{1:call})


def test_resume_recovers_opaque_with_same_canonical_bytes_and_rejects_tool_mutation():
    hidden={"id":"rs_1","type":"reasoning","encrypted_content":"private-fixture","summary":[]}
    call={"id":"fc_1","type":"function_call","name":"inputs","call_id":"call_1","arguments":"{}"}
    receipt={"type":"function_call_output","call_id":"call_1","output":"actual saved result"}
    raw={"model":"fixture","input":[hidden,call,receipt]}
    body={"model":"fixture","input":[hidden,call,receipt],"stream":True}
    pending={"raw":relay.clean(raw),"body":relay.clean(body),"redacted":True,
             "body_sha256":relay.digest(relay.encoded(body))}
    resumed={**raw,"input":raw["input"]+[{"role":"user","content":[{"type":"input_text","text":relay.RESUME_MARKER}]}]}
    assert verified_resume(pending,resumed,relay.RESUME_MARKER)==body
    assert "private-fixture" not in json.dumps(pending)
    broken=copy.deepcopy(resumed)
    broken["input"][-2]["output"]="different result"
    with pytest.raises(ValueError,match="differs"):
        verified_resume(pending,broken,relay.RESUME_MARKER)
    broken=copy.deepcopy(resumed)
    broken["input"][0]["encrypted_content"]="different"
    with pytest.raises(ValueError,match="differs"):
        verified_resume(pending,broken,relay.RESUME_MARKER)


@pytest.mark.parametrize("error,started,attempts",[
    (httpx.ConnectError,False,5),(httpx.ConnectTimeout,False,5),
    (httpx.ConnectError,True,1),(httpx.WriteError,True,1),(httpx.ReadTimeout,True,1)])
def test_only_verified_connection_establishment_is_retried(error,started,attempts):
    count=0
    delays=[]
    records=[]
    class Broken(httpx.BaseTransport):
        def handle_request(self,request):
            nonlocal count
            count+=1
            trace=request.extensions["trace"]
            trace("connection.connect_tcp.started",{})
            if started:trace("http11.send_request_headers.started",{})
            raise error("fixture",request=request)
    with httpx.Client(transport=Broken()) as client:
        pool=PooledTransport("https://api.openai.com/v1/responses",
            lambda event,**kw:records.append((event,kw)),client=client,wait=delays.append)
        with pytest.raises(error):
            with pool.stream("POST",pool.endpoint,content=b"{}",headers={},timeout=httpx.Timeout(1)):
                pytest.fail("transport must fail")
    assert count==attempts
    assert delays==([1,2,4,8] if attempts==5 else [])
    assert pool.safe_to_repeat==(not started)


def test_project_legacy_registration_keeps_native_refresh_store(monkeypatch,tmp_path):
    from src.agent_runtime import openai_subscription as module
    path=tmp_path/"EnergyPlus-Agent/openai-subscription"
    path.mkdir(parents=True)
    (path/"credentials.bin").write_bytes(b"protected fixture")
    monkeypatch.setenv("LOCALAPPDATA",str(tmp_path))
    monkeypatch.setattr(module.os,"name","nt")
    credentials=module.SubscriptionCredentials.legacy_project_registration()
    assert credentials.directory==path
    assert credentials._store._protector._entropy==b"EnergyPlus-Agent/openai-subscription/v1"
    assert credentials._store.lock_path==path/"credentials.lock"

@pytest.mark.parametrize("with_tool",[False,True])
def test_live_session_resume_handles_first_request_and_completed_tool_batch(tmp_path,monkeypatch,with_tool):
    monkeypatch.setattr(relay,"CONTROL",tmp_path)
    monkeypatch.setattr(relay,"audit",lambda *a,**k:None)
    state=relay.Session([{"role":"user","content":"fixture"}],[],{"model_calls":10,"tool_calls":20,"wall_seconds":None})
    raw={"input":[{"role":"user","content":[{"type":"input_text","text":"fixture"}]}]}
    body=copy.deepcopy(state.initial)
    if with_tool:
        call={"type":"function_call","call_id":"c","id":"fc","name":"inputs","arguments":"{}"}
        receipt={"type":"function_call_output","call_id":"c","output":"actual"}
        body["input"] += [call,receipt]
        raw["input"] += [call,receipt]
    state.pending={"raw":raw,"body":body,"turn":1}
    resumed={**raw,"input":raw["input"]+[{"role":"user","content":[{"type":"input_text","text":relay.RESUME_MARKER}]}]}
    assert state.request(resumed)==body
    assert len(state.last_calls)==int(with_tool)
    assert state.pending is None

def test_resume_attempts_append_after_every_existing_number(tmp_path):
    from src.dsh_runtime.launcher import next_attempt
    assert next_attempt(tmp_path)==1
    (tmp_path/"events.jsonl").write_text("")
    assert next_attempt(tmp_path)==2
    (tmp_path/"attempt-002").mkdir()
    assert next_attempt(tmp_path)==3
    (tmp_path/"attempt-007").mkdir()
    assert next_attempt(tmp_path)==8


def test_host_start_failure_keeps_execution_receipt_without_a_journal(tmp_path):
    from src.dsh_runtime.launcher import execute_host
    (tmp_path/"shared").mkdir()
    (tmp_path/"shared/task.txt").write_text("fixture",encoding="utf8")
    session=tmp_path/"session"
    config={"dsh_executable":str(tmp_path/"missing.exe"),"model":"gpt-6.1-sol"}
    assert execute_host(tmp_path,session,config,"http://127.0.0.1:1/dsh/v1","fixture-token",1,False)==1
    receipt=json.loads((session/"execution.json").read_text())
    assert receipt["native_session_id"] is None
    assert receipt["startup_error"]["type"]=="FileNotFoundError"

@pytest.mark.parametrize("during_stream",[False,True])
def test_safe_connect_retry_does_not_survive_later_uncertain_send(during_stream):
    class Interrupted(httpx.SyncByteStream):
        def __iter__(self):
            raise httpx.ReadTimeout("after response headers")
            yield b""
    count=0
    class Sequence(httpx.BaseTransport):
        def handle_request(self,request):
            nonlocal count
            count+=1
            trace=request.extensions["trace"]
            trace("connection.connect_tcp.started",{})
            if count==1:
                raise httpx.ConnectError("before write",request=request)
            trace("http11.send_request_headers.started",{})
            if during_stream:
                return httpx.Response(200,stream=Interrupted())
            raise httpx.WriteError("possibly submitted",request=request)
    with httpx.Client(transport=Sequence()) as client:
        pool=PooledTransport("https://api.openai.com/v1/responses",lambda *a,**k:None,
                             client=client,wait=lambda _:None)
        with pytest.raises(httpx.TransportError):
            with pool.stream("POST",pool.endpoint,content=b"{}",headers={},timeout=httpx.Timeout(1)) as response:
                response.read()
    assert count==2
    assert pool.safe_to_repeat is False

@pytest.mark.parametrize("status,pending",[(429,True),(503,True),(400,False)])
@pytest.mark.parametrize('problem', [{'error': {'type': 'fixture'}}, [], {'error': 'temporarily unavailable'}, {'error': None}])
def test_http_rejection_is_recorded_with_classified_recovery(tmp_path,monkeypatch,status,pending,problem):
    import threading
    import time
    shared=tmp_path/"shared"
    shared.mkdir()
    run=tmp_path/"private/dsh/work/bim"
    run.mkdir(parents=True)
    epoch=time.time()
    (run/"inputs.json").write_text(json.dumps({"started_epoch":epoch}))
    (tmp_path/"private/start.json").write_text(json.dumps({"epoch":epoch}))
    for name,value in {
        "initial-messages.json":[{"role":"user","content":"fixture"}],"tools.json":[],
        "limits.json":{"model_calls":10,"tool_calls":20,"wall_seconds":None}}.items():
        (shared/name).write_text(json.dumps(value))
    class Credential:
        async def get_access_token(self):return "offline-fixture-token"
    server=relay.create_server(tmp_path,tmp_path/"control","gpt-6.1-sol",Credential())
    server.auth="Bearer local-fixture"
    server.transport.client.close()
    received=[]
    def reject(request):
        received.append(request)
        return httpx.Response(status,json=problem)
    server.transport.client=httpx.Client(transport=httpx.MockTransport(reject))
    threading.Thread(target=server.serve_forever,daemon=True).start()
    try:
        with httpx.Client(trust_env=False) as client:
            response=client.post(f"http://127.0.0.1:{server.server_port}/dsh/v1/responses",
                headers={"Authorization":server.auth},
                json={"model":"gpt-6.1-sol","stream":True,"reasoning":{"effort":"high"},"input":[],"tools":[]})
        assert response.status_code==status
        assert len(received)==1 and server.state.requests==1
        if status == 400 and problem in ({'error': None}, {'error': 'temporarily unavailable'}):
            pending = True
            diagnosis = server.state.failure['diagnostic']
            assert diagnosis['recovery'] == 'retry_full_request_once'
            assert diagnosis['rejection'] == ('unspecified_rejection' if problem['error'] is None
                                               else 'transient_rejection')
        assert (server.state.pending is not None)==pending
        if pending:
            assert not server.state.pending["safe_to_repeat"]
            assert json.loads((tmp_path/"control/pending.json").read_text())["reason"]==f"HTTP {status}"
        assert "offline-fixture-token" not in (tmp_path/"control/relay.jsonl").read_text()
    finally:
        server.shutdown()
        server.server_close()
        server.transport.client.close()


def image_body():
    import base64
    def image(value):
        return {'type': 'input_image', 'image_url': 'data:image/png;base64,' + base64.b64encode(value).decode(), 'detail': 'high'}
    initial = {'role': 'user', 'content': [image(b'user-image'), {'type': 'input_text', 'text': 'original scope'}]}
    body = {'input': [initial], 'reasoning': {'effort': 'high'}}
    for batch in range(5):
        count = 4 if batch == 4 else 1
        calls = [{'type': 'function_call', 'name': 'view_mesh_observation', 'call_id': f'call_{batch}_{i}',
                  'arguments': json.dumps({'observation': f'obs-{batch}-{i}'})} for i in range(count)]
        body['input'].extend(calls)
        body['input'].extend({'type': 'function_call_output', 'call_id': c['call_id'], 'output': [
            {'type': 'input_text', 'text': 'unaltered geometry and coordinates'}, image(c['call_id'].encode())]} for c in calls)
    body['input'].insert(1, {'type': 'reasoning', 'id': 'rs', 'encrypted_content': 'private fixture', 'summary': []})
    return body


def test_subscription_prefix_persists_until_token_or_media_pressure(tmp_path):
    from src.dsh_runtime.image_history import ImageHistory
    body = image_body()
    body['input'][3]['output'].append({'type': 'input_text', 'text': 'archived coordinates ' * 8000})
    history = ImageHistory(tmp_path, batches=3, compact_results=True, prefix_window=1050000)
    short, _ = history.project({**body, 'input': body['input'][:10]})
    projected, audit = history.project(body)
    assert projected == body and projected['input'][:10] == short['input']
    assert audit['prefix_budget']['retained'] and audit['prefix_budget']['images'] == 9
    assert audit['tool_images_before'] == audit['tool_images_after'] == 8
    history.max_image_bytes = audit['prefix_budget']['image_bytes'] - 1
    small, media_audit = history.project(body)
    assert not media_audit['prefix_budget']['retained'] and small != body
    assert history.restore_full(small) == body
    limited = ImageHistory(tmp_path, batches=3, compact_results=True, prefix_window=1024)
    assert limited.project(body)[0] == small
    assert limited.restore_full(small) == body
    reopened = ImageHistory(tmp_path, batches=3, compact_results=True, prefix_window=1050000)
    assert reopened.project(body) == (projected, audit)


def test_compact_history_preserves_prefix_until_a_whole_group_can_be_evicted(tmp_path):
    from src.dsh_runtime.image_history import ImageHistory
    history = ImageHistory(tmp_path, batches=3, compact_results=True)
    complete = image_body()
    # Initial scope, opaque item and four batches of one call and one result.
    four = {**complete, 'input': complete['input'][:10]}
    four['input'][3]['output'].append({'type': 'input_text', 'text': 'archived coordinates ' * 8000})
    projected, audit = history.project(four)
    assert audit['retained_image_batches'] == [2, 3]
    assert audit['result_history']['archived_parts'] == 1
    assert history.restore_full(projected) == four
    following, audit = history.project(complete)
    assert following['input'][:10] == projected['input']
    assert audit['retained_image_batches'] == [2, 3, 4]
    assert history.restore_full(following) == complete


def test_auth_disconnect_is_external_without_submitting_or_replaying_model_request(tmp_path):
    import threading
    import time
    from src.agent_runtime.openai_subscription import SubscriptionAuthError
    shared = tmp_path / 'shared'
    shared.mkdir()
    run = tmp_path / 'private/dsh/work/bim'
    run.mkdir(parents=True)
    epoch = time.time()
    (run / 'inputs.json').write_text(json.dumps({'started_epoch': epoch}))
    (tmp_path / 'private/start.json').write_text(json.dumps({'epoch': epoch}))
    for name, value in {
        'initial-messages.json': [{'role': 'user', 'content': 'fixture'}], 'tools.json': [],
        'limits.json': {'model_calls': 10, 'tool_calls': 20, 'wall_seconds': None},
    }.items():
        (shared / name).write_text(json.dumps(value))
    class Credential:
        attempts = 0
        async def get_access_token(self):
            self.attempts += 1
            try:
                raise httpx.ReadTimeout('private-credential-fixture')
            except httpx.HTTPError:
                raise SubscriptionAuthError('Token refresh could not reach OpenAI.') from None
    credential = Credential()
    server = relay.create_server(tmp_path, tmp_path / 'control', 'gpt-6.1-sol', credential)
    server.auth = 'Bearer local-fixture'
    server.transport.client.close()
    # An old Responses diagnostic must not overwrite the new auth evidence.
    server.transport.last_failure = {'category': 'local_transport', 'reason_code': 'UnsupportedProtocol'}
    def unexpected(request):
        pytest.fail('No model request may be submitted after credential acquisition failed')
    server.transport.client = httpx.Client(transport=httpx.MockTransport(unexpected))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with httpx.Client(trust_env=False) as client:
            response = client.post(f'http://127.0.0.1:{server.server_port}/dsh/v1/responses',
                headers={'Authorization': server.auth},
                json={'model': 'gpt-6.1-sol', 'stream': True, 'reasoning': {'effort': 'high'}, 'input': [], 'tools': []})
        assert response.status_code == 502
        assert credential.attempts == 1 and server.state.requests == 0
        assert server.state.pending is None
        assert server.state.failure['category'] == 'external_auth'
        assert server.state.failure['diagnostic']['phase'] == 'authentication'
        audit = (tmp_path / 'control/relay.jsonl').read_text()
        assert 'private-credential-fixture' not in audit
        assert not (tmp_path / 'control/wire/dsh').exists()
    finally:
        server.shutdown()
        server.server_close()
        server.transport.client.close()


def test_image_projection_keeps_initial_and_three_complete_batches_and_exact_retrieval(tmp_path):
    import base64
    from src.dsh_runtime.image_history import ImageHistory, sha
    history = ImageHistory(tmp_path, 3)
    body = image_body()
    before = copy.deepcopy(body)
    projected, audit = history.project(body)
    assert body == before
    assert projected['input'][:2] == body['input'][:2]
    assert audit['tool_images_before'] == 8 and audit['tool_images_after'] == 6
    assert audit['retained_image_batches'] == [2, 3, 4]
    assert history.restore_full(projected) == body
    for record in history.records():
        result = history.call({'view_id': record['view_id'], 'sha256': record['sha256']})
        assert sha(base64.b64decode(result[1].data)) == record['sha256']
    with pytest.raises(ValueError, match='Exact registered'):
        history.call({'view_id': history.records()[0]['view_id'], 'sha256': '0' * 64})
    listed = json.loads(history.call({'action': 'list', 'limit': 2})[0].text)
    assert len(listed['images']) == 2
    assert listed['next_arguments']['before_index'] == 6
    # A subsequent exact retrieval is a new image-bearing batch, even if its bytes repeat.
    record = history.records()[0]
    original = json.loads((tmp_path / 'blocks' / record['block_sha256']).read_bytes())
    body['input'] += [
        {'type': 'function_call', 'call_id': 'read_1', 'name': 'read_context_image', 'arguments': '{}'},
        {'type': 'function_call_output', 'call_id': 'read_1', 'output': [original]},
    ]
    next_projected, audit = history.project(body)
    assert next_projected['input'][-1] == body['input'][-1]
    assert audit['retained_image_batches'] == [3, 4, 5]
    assert history.restore_full(next_projected) == body


def test_mistyped_sha_rejects_read_and_identifies_only_the_requested_saved_view(tmp_path):
    import base64
    from src.dsh_runtime.image_history import ImageHistory, NAME, sha
    history = ImageHistory(tmp_path)
    body = image_body()
    call = next(i for i in body['input'] if i.get('type') == 'function_call')
    call.update(name='view_image', arguments=json.dumps({'name': 'north.png', 'box': [1, 2, 8, 9]}))
    history.project(body)
    record = history.records()[0]
    with pytest.raises(ValueError) as wrong:
        history.call({'view_id': record['view_id'], 'sha256': '0' * 64})
    hint = json.loads(str(wrong.value).split(': ', 1)[1])
    assert hint['source'] == {'tool': 'view_image', 'call_id': call['call_id'], 'name': 'north.png', 'box': [1, 2, 8, 9]}
    assert hint['read'] == {'tool': NAME, 'arguments': {'view_id': record['view_id'], 'sha256': record['sha256']}}
    with pytest.raises(ValueError) as unknown:
        history.call({'view_id': 'unknown', 'sha256': record['sha256']})
    assert str(unknown.value) == 'Exact registered view_id and sha256 are required'
    assert not (tmp_path / 'reads.jsonl').exists()
    recovered = history.call(hint['read']['arguments'])
    assert sha(base64.b64decode(recovered[1].data)) == record['sha256']


def test_consecutive_exact_image_reads_keep_distinct_bytes_until_other_work(tmp_path):
    from src.dsh_runtime.image_history import ImageHistory, NAME, PREFIX
    history = ImageHistory(tmp_path / 'images', 3)
    body = image_body()
    history.project(body)
    originals = history.records()[:4]
    sha_values = {r['sha256'] for r in originals}

    def read(call_id, source, *, name=NAME, output_source=None):
        arguments = {'view_id': source['view_id'], 'sha256': source['sha256']}
        block_hash = (output_source or source)['block_sha256']
        block = json.loads((history.directory / 'blocks' / block_hash).read_bytes())
        body['input'].extend([
            {'type': 'function_call', 'name': name, 'call_id': call_id, 'arguments': json.dumps(arguments)},
            {'type': 'function_call_output', 'call_id': call_id, 'output': [block]}])

    for i, source in enumerate(originals):
        read(f'read_{i}', source, name=PREFIX + NAME)
    # A list has no pixels; reading a prior retrieval uses a new view ID for the same bytes.
    projected, audit = history.project(body)
    assert set(audit['comparison_sha256']) == sha_values and audit['tool_images_after'] == 4
    body['input'].extend([
        {'type': 'function_call', 'name': NAME, 'call_id': 'list', 'arguments': '{"action":"list"}'},
        {'type': 'function_call_output', 'call_id': 'list', 'output': 'directory'}])
    read('reread', history.records()[-1])
    projected, audit = history.project(body)
    assert audit['tool_images_after'] == 4 and set(audit['comparison_sha256']) == sha_values
    assert next(i for i in projected['input'] if i.get('call_id') == 'read_3' and 'output' in i)['output'][0]['type'] == 'input_text'
    assert projected['input'][-1] == body['input'][-1]
    assert history.restore_full(projected) == body

    # The untouched initial user image counts towards comparison expansion limits.
    limited = ImageHistory(history.directory, 3, max_images=4)
    _, audit = limited.project(body)
    assert audit['tool_images_after'] == 3
    history.max_image_bytes = len(b'user-image') + 3 * originals[0]['bytes']
    _, audit = history.project(body)
    assert audit['tool_images_after'] == 3
    # An unverified return never extends a previous comparison through it.
    read('wrong_bytes', originals[0], output_source=originals[2])
    _, audit = history.project(body)
    assert not audit['comparison_sha256']
    body['input'] = body['input'][:-2]
    body['input'].extend([
        {'type': 'function_call', 'call_id': 'next', 'name': 'inspect_plan', 'arguments': '{}'},
        {'type': 'function_call_output', 'call_id': 'next', 'output': 'done'}])
    projected, audit = history.project(body)
    assert not audit['comparison_sha256'] and audit['tool_images_after'] == 3
    assert history.restore_full(projected) == body


def test_direct_and_archived_comparison_keeps_each_actual_crop_once(tmp_path):
    from src.dsh_runtime.image_history import ImageHistory, PREFIX, NAME
    history = ImageHistory(tmp_path, 3)
    body = image_body()
    history.project(body)
    north, east, south, west = history.records()[:4]
    expected = {r['sha256'] for r in (north, east, south, west)}

    def read(call_id, tool, arguments, record):
        block = json.loads((tmp_path / 'blocks' / record['block_sha256']).read_bytes())
        body['input'].extend([
            {'type': 'function_call', 'call_id': call_id, 'name': tool, 'arguments': json.dumps(arguments)},
            {'type': 'function_call_output', 'call_id': call_id, 'output': [block]}])

    def archived(record):
        return {'view_id': record['view_id'], 'sha256': record['sha256']}

    # Different crops of one source are distinct; equal returned bytes across tools are one view.
    read('north', 'view_image', {'name': 'sheet.png', 'box': [0, 0, 10, 10]}, north)
    read('east', PREFIX + NAME, archived(east), east)
    read('south', 'mcp__sim_bim__view_image', {'name': 'sheet.png', 'box': [10, 0, 20, 10]}, south)
    read('west', 'view_image', {'name': 'west.png'}, west)
    read('east-again', 'view_image', {'name': 'east.png'}, east)
    read('south-again', NAME, archived(south), south)
    read('west-again', 'view_image', {'name': 'west.png', 'display_scale': 1}, west)
    projected, audit = history.project(body)
    assert audit['tool_images_after'] == 4 and set(audit['comparison_sha256']) == expected
    kept = {i['call_id'] for i in projected['input'] if i.get('type') == 'function_call_output'
            and any(b['type'] == 'input_image' for b in i['output'])}
    assert kept == {'north', 'east-again', 'south-again', 'west-again'}
    assert history.restore_full(projected) == body

    limited = ImageHistory(tmp_path, 3, max_images=4)
    projected, audit = limited.project(body)
    assert audit['tool_images_after'] == 3  # initial user image occupies the fourth slot
    assert limited.restore_full(projected) == body
    # A failed original read and a new user task both release the extended comparison.
    for boundary in ([
        {'type': 'function_call', 'call_id': 'missing', 'name': 'view_image', 'arguments': '{"name":"missing"}'},
        {'type': 'function_call_output', 'call_id': 'missing', 'output': 'not found'},
    ], [{'role': 'user', 'content': 'start another task'}]):
        switched = {**body, 'input': body['input'] + boundary}
        projected, audit = history.project(switched)
        assert audit['tool_images_after'] == 3 and not audit['comparison_sha256']
        assert history.restore_full(projected) == switched


@pytest.mark.parametrize('reverse_outputs', [False, True])
def test_parallel_image_reads_are_one_comparison_and_release_on_any_failed_or_mixed_batch(tmp_path, reverse_outputs):
    from src.dsh_runtime.image_history import ImageHistory, NAME
    history = ImageHistory(tmp_path)
    body = image_body()
    history.project(body)
    views = history.records()[:4]

    def pair(call_id, record, *, archive=False):
        arguments = ({'view_id': record['view_id'], 'sha256': record['sha256']} if archive
                     else {'name': call_id + '.png'})
        call = {'type': 'function_call', 'call_id': call_id, 'name': NAME if archive else 'view_image',
                'arguments': json.dumps(arguments)}
        block = json.loads((tmp_path / 'blocks' / record['block_sha256']).read_bytes())
        reply = {'type': 'function_call_output', 'call_id': call_id, 'output': [block]}
        return call, reply

    for direction, view in zip(('north', 'east', 'south', 'west'), views):
        body['input'].extend(pair(direction, view))
    s_call, s_reply = pair('south-again', views[2], archive=True)
    w_call, w_reply = pair('west-again', views[3])

    def last_batch(call, reply):
        replies = [reply, w_reply]
        if reverse_outputs:
            replies.reverse()
        return {**body, 'input': [*body['input'], call, w_call, *replies]}

    complete = last_batch(s_call, s_reply)
    projected, audit = history.project(complete)
    visible = [i['call_id'] for i in projected['input'] if i.get('type') == 'function_call_output'
               and any(b['type'] == 'input_image' for b in i['output'])]
    assert set(visible) == {'north', 'east', 'south-again', 'west-again'} and len(visible) == 4
    assert set(audit['comparison_sha256']) == {r['sha256'] for r in views}
    assert history.restore_full(projected) == complete

    for limit in ('count', 'bytes'):
        bounded = ImageHistory(tmp_path, max_images=4 if limit == 'count' else 16)
        if limit == 'bytes':
            bounded.max_image_bytes = len(b'user-image') + sum(r['bytes'] for r in views[1:])
        projected, audit = bounded.project(complete)
        assert audit['tool_images_after'] == 3
        assert set(audit['comparison_sha256']) == {r['sha256'] for r in views[1:]}
        assert bounded.restore_full(projected) == complete

    invalid_cases = (last_batch({**s_call, 'name': 'inspect_candidate'}, s_reply),
                     last_batch(s_call, {**s_reply, 'output': 'read failed'}),
                     last_batch(s_call, {**s_reply, 'output': w_reply['output']}),
                     {**complete, 'input': complete['input'][:-1]})
    for index, invalid in enumerate(invalid_cases):
        isolated = ImageHistory(tmp_path / f'invalid-{index}')
        projected, audit = isolated.project(invalid)
        assert audit['comparison_sha256'] == []
        assert isolated.restore_full(projected) == invalid


def test_latest_parallel_batch_cannot_exceed_comparison_budget(tmp_path):
    from src.agent_runtime.adapter import decode_image_url
    from src.dsh_runtime.image_history import ImageHistory
    # The initial user image occupies a slot. Five different tool images arrive together.
    seed = image_body()
    user_image = seed['input'][0]
    calls = [i for i in seed['input'] if i.get('type') == 'function_call'][:5]
    replies = [i for i in seed['input'] if i.get('type') == 'function_call_output'][:5]
    body = {'input': [user_image, *[{**c, 'name': 'view_image'} for c in calls], *replies]}
    for limit in ('count', 'bytes'):
        history = ImageHistory(tmp_path / limit, max_images=4 if limit == 'count' else 16)
        if limit == 'bytes':
            history.max_image_bytes = len(b'user-image') + 3 * len(b'call_0_0')
        projected, audit = history.project(body)
        assert projected['input'][0] == user_image
        wire_images = [block for item in projected['input'] for key in ('content', 'output')
                       for block in item.get(key, []) if block['type'] == 'input_image']
        assert len(wire_images) == 4 and len(wire_images) <= history.max_images
        assert sum(len(decode_image_url(b['image_url'])[0]) for b in wire_images) <= history.max_image_bytes
        assert len(audit['comparison_sha256']) == audit['tool_images_after'] == 3
        assert audit['archived_view_ids'] == [r['view_id'] for r in history.records()[:2]]
        assert history.restore_full(projected) == body


def test_image_overlay_resume_is_exact_and_projected_pending_restores_full_history(tmp_path, monkeypatch):
    from src.dsh_runtime.image_history import ImageHistory, native_tool
    monkeypatch.setattr(relay, 'CONTROL', tmp_path)
    monkeypatch.setattr(relay, 'audit', lambda *a, **k: None)
    history = ImageHistory(tmp_path / 'images')
    state = relay.Session([{'role': 'user', 'content': 'fixture'}], [],
                          {'model_calls': 10, 'tool_calls': 20, 'wall_seconds': None}, history)
    original = {**state.initial, 'input': image_body()['input'], 'tools': []}
    raw = copy.deepcopy(original)
    marker = {'role': 'user', 'content': [{'type': 'input_text', 'text': relay.RESUME_MARKER}]}
    resumed = {**raw, 'tools': [native_tool()], 'input': raw['input'] + [marker]}
    pending = {'raw': relay.clean(raw), 'body': relay.clean(original), 'redacted': True,
               'body_sha256': relay.digest(relay.encoded(original)), 'turn': 28}
    state.pending = pending
    full = state.request(resumed)
    assert full['input'] == original['input']
    assert full['tools'] == state.initial['tools']
    broken = copy.deepcopy(resumed)
    broken['tools'][0]['description'] += 'changed'
    with pytest.raises(ValueError, match='registered overlay'):
        verified_resume(pending, broken, relay.RESUME_MARKER, runtime_tool=native_tool())
    projected, _ = history.project(full)
    state.pending = {'raw': relay.clean(resumed), 'body': relay.clean(projected), 'redacted': True,
                     'body_sha256': relay.digest(relay.encoded(projected)), 'turn': 29}
    resumed_again = {**resumed, 'input': resumed['input'] + [marker]}
    assert state.request(resumed_again) == full
    state.observed(full, {'output': []})
    assert state.history == original['input']


@pytest.mark.parametrize('terminal,category,retryable,external,cleanup_error', [
    (None, 'external_transport', True, True, False),
    ({'status': 'incomplete', 'output': [], 'incomplete_details': {'reason': 'max_output_tokens'}},
     'model_output_incomplete', True, False, False),
    ({'status': 'completed', 'output': []}, 'model_output_incomplete', True, False, False),
    ({'status': 'failed', 'output': [], 'error': {'code': 'server_error'}},
     'external_service', True, True, False),
    ({'type': 'error', 'error': {'code': 'server_is_overloaded',
                                 'headers': {'retry-after': '304'}}},
     'external_service', True, True, False),
    ({'type': 'error', 'error': {'code': 'server_is_overloaded',
                                 'headers': {'retry-after': '304'}}},
     'external_service', True, True, True),
    ({'type': 'error', 'error': {'code': 'unknown_vendor_error'}},
     'internal_request', False, False, False),
    ({'type': 'error', 'error': {'message': 'unclassified fixture'}},
     'unclassified', False, False, False),
    ({'type': 'error', 'message': 'unclassified flat fixture'},
     'unclassified', False, False, False),
    ({'preceding_error': {'code': 'unknown_vendor_error'}, 'status': 'failed', 'output': [],
      'error': {'code': 'server_is_overloaded', 'headers': {'retry-after': '304'}}},
     'external_service', True, True, False),
    ({'status': 'incomplete', 'output': [], 'incomplete_details': {'reason': 'content_filter'}},
     'external_policy', False, True, False),
    ({'status': 'completed', 'output': [{'id': 'fc_partial', 'type': 'function_call',
       'call_id': 'call_partial', 'name': 'build_bim', 'arguments': '{}', 'namespace': 'runtime'}]},
     None, False, None, False),
    ({'status': 'completed', 'output': [{'id': 'fc_partial', 'type': 'function_call',
       'call_id': 'call_partial', 'name': 'build_bim', 'arguments': '{}', 'namespace': 'runtime'}]},
     None, False, None, True),
])
def test_stream_interruptions_never_forward_an_executable_terminal(
        tmp_path, monkeypatch, terminal, category, retryable, external, cleanup_error):
    """A partial function proposal must not become an executed native tool."""
    import threading
    import time
    shared = tmp_path / 'shared'
    shared.mkdir()
    run = tmp_path / 'private/dsh/work/bim'
    run.mkdir(parents=True)
    epoch = time.time()
    (run / 'inputs.json').write_text(json.dumps({'started_epoch': epoch}))
    (tmp_path / 'private/start.json').write_text(json.dumps({'epoch': epoch}))
    for name, value in {
        'initial-messages.json': [{'role': 'user', 'content': 'fixture'}], 'tools.json': [],
        'limits.json': {'model_calls': 10, 'tool_calls': 20, 'wall_seconds': None},
    }.items():
        (shared / name).write_text(json.dumps(value))
    class Credential:
        async def get_access_token(self):
            return 'offline-fixture-token'
    server = relay.create_server(tmp_path, tmp_path / 'control', 'gpt-6.1-sol', Credential())
    server.auth = 'Bearer local-fixture'
    server.transport.client.close()
    events = [{'type': 'response.created', 'response': {'id': 'resp_fixture', 'status': 'in_progress', 'output': []}},
              {'type': 'response.output_item.added', 'output_index': 0,
               'item': {'id': 'fc_partial', 'type': 'function_call', 'call_id': 'call_partial',
                        'name': 'build_bim', 'arguments': '', 'namespace': 'runtime'}}]
    if terminal is not None and terminal.get('type') == 'error':
        events.append(terminal)
    elif terminal is not None:
        terminal = dict(terminal)
        if preceding := terminal.pop('preceding_error', None):
            events.append({'type': 'error', 'error': preceding})
        if category is None:
            events.append({'type': 'response.output_item.done', 'output_index': 0,
                           'item': terminal['output'][0]})
        events.append({'type': 'response.' + terminal['status'], 'response': terminal})
    content = b''.join(relay.wire_frame(event['type'], event) for event in events)
    class TrailingDisconnect(httpx.SyncByteStream):
        def __iter__(self):
            yield content
            if category != 'unclassified':
                raise httpx.RemoteProtocolError('peer closed incomplete body after completed terminal')
        def close(self):
            if cleanup_error:
                raise httpx.CloseError('fixture close failed')
    server.transport.client = httpx.Client(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, stream=TrailingDisconnect(), headers={'Content-Type': 'text/event-stream'})))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    raw = {'model': 'gpt-6.1-sol', 'stream': True, 'reasoning': {'effort': 'high'}, 'input': [], 'tools': []}
    try:
        with httpx.Client(trust_env=False) as client:
            response = client.post(f'http://127.0.0.1:{server.server_port}/dsh/v1/responses',
                                   headers={'Authorization': server.auth}, json=raw)
        assert response.status_code == 200
        if category is None:
            assert 'response.completed' in response.text
            assert server.state.failure is None and server.state.pending is None
            assert server.state.tool_calls == 1
            assert server.state.last_calls[0]['call_id'] == 'call_partial'
            return
        assert 'response.completed' not in response.text
        assert 'response.incomplete' not in response.text
        assert 'response.failed' not in response.text
        assert server.state.failure['category'] == category
        assert server.state.failure['external'] is external
        assert (server.state.pending is not None) is retryable
        if terminal and (terminal.get('error') or {}).get('code') == 'server_is_overloaded':
            failure = json.loads((tmp_path / 'control/pending.json').read_bytes())['failure']
            assert failure['code'] == 'server_is_overloaded' and failure['retry_after_seconds'] == 304
        if terminal and terminal.get('type') == 'error':
            problem = terminal.get('error', terminal)
            assert (problem.get('code') or problem['message']) in response.text
            assert json.loads((relay.WIRE / '01-stream-error.json').read_bytes())['failure'] == server.state.failure
        assert server.state.last_calls == [] and server.state.tool_calls == 0
        if retryable:
            from src.dsh_runtime.lifecycle_evidence import work_snapshot
            assert server.state.pending['work_snapshot'] == work_snapshot(run)
            pending_body = copy.deepcopy(server.state.pending['body'])
            resumed = {**raw, 'input': [{'role': 'user', 'content': [
                {'type': 'input_text', 'text': relay.RESUME_MARKER}]}]}
            restored = server.state.request(resumed)
            if category == 'model_output_incomplete':
                assert restored['tool_choice'] == 'required'
                assert restored['input'][:-1] == pending_body['input']
                assert restored['input'][-1]['role'] == 'developer'
            else:
                assert restored == pending_body
        assert 'offline-fixture-token' not in (tmp_path / 'control/relay.jsonl').read_text()
    finally:
        server.shutdown()
        server.server_close()
        server.transport.client.close()


def test_request_archive_reuses_only_exact_sanitized_prefixes(monkeypatch):
    import gzip
    import zlib

    calls = []
    original = zlib.compressobj

    def start(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    # Use a small limit to exercise several checkpoint advances and the cap.
    packer = relay.RequestArchive()
    monkeypatch.setattr(packer, '_LIMIT', 2 * packer._BLOCK)
    monkeypatch.setattr(relay.zlib, 'compressobj', start)
    large = 'A' * (packer._BLOCK + 90000)
    for stream, payload, count in (
            ('full', large, 1), ('full', large + 'tail', 1),
            ('in', large, 2), ('full', large * 2, 2),
            ('full', large * 3, 2), ('full', 'B' + large[1:] * 3, 3),
            ('full', large, 4)):
        value = {'api_key': 'never-store', 'text': payload, 'reasoning_content': 'private'}
        buf = packer.pack(stream, value)
        assert len(calls) == count
        decoder = zlib.decompressobj(31)
        unpacked = decoder.decompress(buf)
        assert decoder.eof and not decoder.unused_data
        assert unpacked == relay.encoded(relay.clean(value))
        assert b'never-store' not in unpacked and b'private' not in unpacked
        assert packer._prefixes[stream][0] <= packer._LIMIT
    assert gzip.decompress(packer.pack('in', {})) == b'{}'
    assert 'in' not in packer._prefixes


@pytest.mark.parametrize('mode', ['no_history', 'retained', 'projected'])
def test_request_archive_preserves_independent_redacted_views(tmp_path, monkeypatch, mode):
    import gzip
    from types import SimpleNamespace
    from src.dsh_runtime.image_history import ImageHistory

    body = image_body()
    raw = {'cookie': 'never-store', 'input': body['input']}
    monkeypatch.setattr(relay, 'WIRE', tmp_path / 'wire')
    monkeypatch.setattr(relay, 'CONTROL', tmp_path)
    history = None if mode == 'no_history' else ImageHistory(
        tmp_path / 'images', compact_results=True,
        prefix_window=1050000 if mode == 'retained' else 1024)
    state = SimpleNamespace(image_history=history, request_archive=relay.RequestArchive())
    original = copy.deepcopy(body)
    output, sha, size = relay.archive_request(state, raw, body, 4)
    assert body == original
    assert (output != body) == (mode == 'projected')
    assert sha == relay.digest(relay.encoded(output)) and size == len(relay.encoded(output))
    views = {'in': raw, 'out': output}
    full_path = relay.WIRE / '04-full.json.gz'
    if history:
        views['full'] = original
        proof = json.loads((relay.WIRE / '04-projection.json').read_bytes())
        assert proof['full_body_sha256'] == relay.digest(relay.encoded(original))
        assert proof['projected_body_sha256'] == sha
        assert proof['full_body_bytes'] == len(relay.encoded(original))
        assert proof['projected_body_bytes'] == size
        assert history.restore_full(output) == original
        assert not full_path.samefile(relay.WIRE / '04-out.json.gz')
    else:
        assert not full_path.exists()
    for name, obj in views.items():
        data = gzip.decompress((relay.WIRE / f'04-{name}.json.gz').read_bytes())
        assert data == relay.encoded(relay.clean(obj))
        assert b'private fixture' not in data and b'never-store' not in data
    assert not list(relay.WIRE.glob('*.tmp'))


def test_image_digest_memo_never_bypasses_identity_or_provenance(tmp_path, monkeypatch):
    from src.dsh_runtime import image_history

    history = image_history.ImageHistory(tmp_path)
    original = image_body()
    result = history.project(original)
    seen = []
    decode = image_history.decode_image_url

    def capture(url):
        seen.append(url)
        return decode(url)

    monkeypatch.setattr(image_history, 'decode_image_url', capture)
    assert history.project(copy.deepcopy(original)) == result
    assert seen == []
    changed = copy.deepcopy(original)
    changed['input'][2]['arguments'] = '{"changed":true}'
    with pytest.raises(ValueError, match='identity changed'):
        history.project(changed)
    changed = copy.deepcopy(original)
    changed['input'][3]['output'][1]['detail'] = 'low'
    with pytest.raises(ValueError, match='identity changed'):
        history.project(changed)
    assert len(seen) == 1
    # A new process must derive the values from the original, not trust disk.
    assert image_history.ImageHistory(tmp_path).project(original) == result
    assert len(seen) > 1
    records = history.records()
    records[0]['sha256'] = '0' * 64
    image_history.write_json(tmp_path / 'index.json', records)
    with pytest.raises(ValueError, match='identity changed'):
        history.project(original)
