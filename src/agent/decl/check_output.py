"""python -B -X utf8 check_output.py [out目录 ...]"""
import sys,json
from pathlib import Path
from concurrent.futures import ProcessPoolExecutor
sys.path.insert(0,str(Path(__file__).resolve().parent/'engine'))
from strict import check

def inspect(path):
    try:
        root=Path(path).resolve()
        if (root/'uncertainties.json').exists():
            raise ValueError('内部清单 uncertainties.json 不应进入成品包')
        import reading_policy
        audit=reading_policy.read(root.parent/'audit/result.json', {})
        if reading_policy.active(root.parent) and audit.get('errors'):
            raise ValueError('必须改：'+'；'.join(audit['errors']))
        return True,check(path)
    except Exception as e:return False,f'{type(e).__name__} {e}'

if __name__=='__main__':
    paths=sys.argv[1:] or ['out']
    if len(paths)==1:
        passed,result=inspect(paths[0])
        print(paths[0],'通过' if passed else '失败',result,flush=True)
        sys.exit(0 if passed else 1)
    with ProcessPoolExecutor(max_workers=min(2,len(paths))) as pool:
        ok=True
        for p,(passed,result) in zip(paths,pool.map(inspect,paths)):
            print(p,'通过' if passed else '失败',result,flush=True)
            ok &= passed
    sys.exit(0 if ok else 1)
