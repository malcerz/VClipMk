import os,sys
from pathlib import Path
ROOT=Path(__file__).resolve().parent
for k,v in {'HF_HOME':ROOT/'cache'/'huggingface','HF_HUB_CACHE':ROOT/'cache'/'huggingface'/'hub','TORCH_HOME':ROOT/'cache'/'torch','TEMP':ROOT/'temp','TMP':ROOT/'temp'}.items():
 os.environ[k]=str(v);Path(os.environ[k]).mkdir(parents=True,exist_ok=True)
sys.path.insert(0,str(ROOT))
from src.gui.app import main
if __name__=='__main__':raise SystemExit(main())
