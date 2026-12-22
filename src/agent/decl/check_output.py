"""python -B -X utf8 check_output.py [out目录 ...]"""
import sys,json
from pathlib import Path
from concurrent.futures import ProcessPoolExecutor
sys.path.insert(0,str(Path(__file__).resolve().parent/'engine'))
from strict import check

def inspect(path):
    try:return True,check(path)
    except Exception as e:return False,f'{type(e).__name__} {e}'

if __name__=='__main__':
    paths=sys.argv[1:] or ['out']
    with ProcessPoolExecutor() as pool:
        ok=True
        for p,(passed,result) in zip(paths,pool.map(inspect,paths)):
            print(p,'通过' if passed else '失败',result,flush=True)
            ok &= passed
    sys.exit(0 if ok else 1)
