import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent/'engine'))
if __name__=='__main__':
    try:
        from go import main
        main()
    except Exception as error:
        sys.exit(f'执行失败，请核对输入和环境。{type(error).__name__} {error}')
