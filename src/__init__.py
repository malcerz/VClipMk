import os
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
for key,value in {'HF_HOME':ROOT/'cache'/'huggingface','HF_HUB_CACHE':ROOT/'cache'/'huggingface'/'hub','TRANSFORMERS_CACHE':ROOT/'cache'/'huggingface'/'transformers','TORCH_HOME':ROOT/'cache'/'torch','TEMP':ROOT/'temp','TMP':ROOT/'temp'}.items():
 os.environ[key]=str(value);Path(os.environ[key]).mkdir(parents=True,exist_ok=True)
__version__='0.1.2'
