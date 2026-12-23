"""Replay external archived answers through scaffold and a local fake HTTP model.

Supports a real process kill/resume and a failed-vote repair conversation. No
external model or connection store is used. Acceptance artifacts stay in output.
"""
from __future__ import annotations

import argparse
import base64
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

from scripts.dev.replay_reading import Archive, prepare, read, write
from scripts.tool_scripts import scaffold_mcp as mcp
from src.agent import scaffold


def execute(source, archive_root, run, handoff=False):
    prepare(source, run)
    archive = Archive(source, archive_root)
    key = run.parent/(run.name+'-fake-key')
    key.write_text('local-replay-only', encoding='utf8')
    paused, release = threading.Event(), threading.Event()
    counts, cached, conversation, failures = Counter(), {}, [], []

    def manifests():
        return {j['id']:dict(j, stage=p.stem) for p in (run/'read').glob('*.json')
                if isinstance((v := read(p)), dict) for j in v.get('jobs', [])}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            try:
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                assert self.headers.get('Authorization') == 'Bearer local-replay-only'
                if body.get('tools'):
                    if not conversation:
                        task = body['input'][0]['content']
                        text = task if isinstance(task, str) else '\n'.join(p['text'] for p in task if p.get('type')=='input_text')
                        result = read(run/'read/result.json')
                        assert result['errors'] and not result['passed']
                        assert (run/'building.json').read_text('utf8') in text
                        assert json.dumps(result['errors'], ensure_ascii=False) in text
                        assert '剩余必须改' in text and '# 备料' not in text
                        conversation.append(dict(task=text, errors=result['errors']))
                        write(run/'replayed-conversation.json', conversation)
                        target = read(source/'building.json')
                        current = read(run/'building.json')
                        ops = [dict(op='replace' if k in current else 'add',path=[k],value=v)
                               for k,v in target.items() if current.get(k)!=v]
                        output = [dict(type='function_call',name='patch',call_id='replay-fix',
                                       arguments=json.dumps(dict(rev=mcp.state(run)['rev'],key='replayed-repair',ops=ops)))]
                    else:
                        output = [dict(type='message',role='assistant',content=[dict(type='output_text',text='交稿')])]
                else:
                    pending = [read(p) for p in (run/'read/calls').glob('*.json') if read(p).get('pending')]
                    assert len(pending)==1, pending
                    ident = pending[0]['question']
                    job = manifests()[ident]
                    content = body['input'][-1]['content']
                    assert content[0]['text'] == job['text']
                    actual = [base64.b64decode(p['image_url'].split(',',1)[1]) for p in content if p.get('type')=='input_image']
                    assert actual == [(run/p).read_bytes() for p in job['images']]
                    counts[ident] += 1
                    if handoff and job['kind']=='plan':
                        raw = dict(text='',error='Injected unreadable plan')
                    else:
                        if ident not in cached:
                            cached[ident] = archive.answer(run, job, job['variant'], job['stage'])
                        raw = cached[ident]
                    if not handoff and sum(counts.values())==10:
                        paused.set()
                        release.wait(120)
                    output = [dict(type='message',role='assistant',content=[dict(type='output_text',text=raw.get('text') or 'unreadable')])]
                reply = dict(status='completed',output=output,usage=dict(input_tokens=10,output_tokens=5))
                self.send_response(200)
                self.send_header('Content-Type','application/json')
                self.end_headers()
                self.wfile.write(json.dumps(reply, ensure_ascii=False).encode('utf8'))
            except (BrokenPipeError,ConnectionResetError,ConnectionAbortedError):
                pass
            except Exception as exc:
                failures.append(repr(exc))
                write(run/'replay-failures.json', failures)
                self.send_error(500)

    with ThreadingHTTPServer(('127.0.0.1',0), Handler) as server:
        server.daemon_threads = True
        thread = threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        config = dict(protocol='responses',model='local-replay',host='stdio',key_file=str(key),
                      url=f'http://127.0.0.1:{server.server_port}',question_concurrency=1,
                      question_hedge_after=3600,question_retry_delays=[0])
        if handoff:
            config['read_profile'] = dict(read(run/'read/profile.json'),repair=dict(rounds=0))
        else:
            config['read_profile'] = read(run/'read/profile.json')
        write(run/'read/profile.json', config['read_profile'])
        write(run/'job.json',dict(config=config,text=[],inputs=[],parent=None))
        write(run/'prepared.json',dict(ready=True))
        command = [sys.executable,'-B','-X','utf8','-m','src.agent.scaffold','resume','--run',str(run)]
        env = {**os.environ,'PYTHONPATH':str(Path.cwd())}
        try:
            with (run/'product.log').open('a', encoding='utf8') as log:
                proc = subprocess.Popen(command,stdout=log,stderr=log,env=env,
                    creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
                if not handoff:
                    while not paused.wait(.2):
                        if proc.poll() is not None:
                            raise RuntimeError('Product exited before interruption')
                    saved = {p.name:p.read_bytes() for p in (run/'read/answers').glob('*.json')}
                    # The process is blocked in a question HTTP request here;
                    # no engine/tool child is active at this interruption point.
                    proc.kill()
                    proc.wait()
                    release.set()
                    proc = subprocess.Popen(command,stdout=log,stderr=log,env=env,
                        creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
                    proc.wait()
                    assert saved == {p:(run/'read/answers'/p).read_bytes() for p in saved}
                else:
                    proc.wait()
                assert proc.returncode==0, (failures, (run/'product.log').read_text('utf8')[-3000:])
            assert not failures, failures
            assert scaffold.verified(run)
            if not handoff:
                assert (run/'building.json').read_bytes()==(source/'building.json').read_bytes()
                assert sum(n-1 for n in counts.values())==1
            else:
                assert len(conversation)==1
            assert not any(b'local-replay-only' in p.read_bytes() for p in run.rglob('*') if p.is_file())
            result = dict(case=source.name,verified=True,killed_and_resumed=not handoff,
                          questions=len(counts),requests=sum(counts.values()),conversation=bool(conversation),
                          remaining_errors=conversation[0]['errors'] if conversation else [],
                          metrics=read(run/'metrics.json'))
            write(run/'product-acceptance.json', result)
            print(json.dumps({k:v for k,v in result.items() if k!='metrics'},ensure_ascii=False))
        finally:
            if 'proc' in locals() and proc.poll() is None:
                proc.kill()
                proc.wait()
            release.set()
            server.shutdown()
            thread.join()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source',type=Path,required=True)
    parser.add_argument('--archive-root',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--repair-handoff',action='store_true')
    args = parser.parse_args()
    execute(args.source.resolve(),args.archive_root.resolve(),args.output.resolve(),args.repair_handoff)


if __name__ == '__main__':
    main()
