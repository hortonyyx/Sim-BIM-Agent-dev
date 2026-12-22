import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent/'engine'))
if __name__=='__main__':
    try:
        from go import main
        main()
    except Exception as error:
        sys.exit('执行失败，请核对输入文件、图号和运行环境')
