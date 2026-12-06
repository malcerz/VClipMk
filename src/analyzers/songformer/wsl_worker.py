import json,os,sys,time,resource
from pathlib import Path

def main():
    inp=Path(sys.argv[1]);out=Path(sys.argv[2]);root=Path('/mnt/j/VClipMk')
    # PID file first, so the Windows side can cancel by Linux PID even during imports.
    phase=(lambda name:Path(sys.argv[3]+'.phase').write_text(name)) if len(sys.argv)>3 else (lambda name:None)
    if len(sys.argv)>3:Path(sys.argv[3]).write_text(str(os.getpid()))
    phase('loading')
    os.environ.update({'HF_HOME':str(root/'cache'/'huggingface'),'HUGGINGFACE_HUB_CACHE':str(root/'cache'/'huggingface'/'hub'),'TORCH_HOME':str(root/'cache'/'torch'),'TMPDIR':str(root/'temp'),'SONGFORMER_LOCAL_DIR':''})
    import torch
    from transformers import AutoModel
    from huggingface_hub import snapshot_download
    t=time.perf_counter();local=snapshot_download('ASLP-lab/SongFormer',cache_dir=str(root/'cache'/'huggingface'),ignore_patterns=['SongFormer.pt','SongFormer.safetensors'])
    # SongFormer remote code imports sibling modules by top-level names; mirror
    # the official Hugging Face quickstart before AutoModel loads that code.
    sys.path.insert(0,local)
    os.environ['SONGFORMER_LOCAL_DIR']=local;model=AutoModel.from_pretrained(local,trust_remote_code=True,low_cpu_mem_usage=False)
    device='cuda:0' if torch.cuda.is_available() else 'cpu';model.to(device);model.eval();loaded=time.perf_counter()
    phase('inference')
    with torch.inference_mode():result=model(str(inp))
    phase('done')
    inference=time.perf_counter()-loaded
    if hasattr(result,'tolist'):result=result.tolist()
    if isinstance(result,tuple):result=list(result)
    cuda=device.startswith('cuda')
    payload={'result':result,'benchmark':{'load_seconds':loaded-t,'inference_seconds':inference,'device':device,'precision':str(next(model.parameters()).dtype),
             'peak_vram_bytes':int(torch.cuda.max_memory_allocated()) if cuda else 0,
             'torch_allocated_peak_bytes':int(torch.cuda.max_memory_allocated()) if cuda else 0,
             'torch_reserved_peak_bytes':int(torch.cuda.max_memory_reserved()) if cuda else 0,
             'peak_process_rss_bytes':int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)*1024}}
    out.write_text(json.dumps(payload,ensure_ascii=False),encoding='utf-8')
    print('SongFormer inference complete',flush=True)
if __name__=='__main__':main()
