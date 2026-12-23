import sys,os
from pathlib import Path
sys.dont_write_bytecode = True
# One Python worker plus the preview or independent verifier. Numerical libraries
# must not silently create an additional CPU pool in either process.
for variable in ('OPENBLAS_NUM_THREADS','MKL_NUM_THREADS','OMP_NUM_THREADS','NUMEXPR_NUM_THREADS'):
    os.environ[variable]='1'
if len(sys.argv)==2 and Path(sys.argv[1]).suffix.lower()=='.json':
    import gc
    gc.set_threshold(50000,10,10)
sys.path.insert(0,str(Path(__file__).resolve().parent/'engine'))
if __name__=='__main__':
    try:
        from go import main
        main()
    except Exception as error:
        sys.exit('执行失败，请核对输入文件、图号和运行环境')
