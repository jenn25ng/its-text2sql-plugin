"""Run the production Mac worker's single-job entry point with the default plugin preset."""
import json,sys
from pathlib import Path
root=next(p for p in Path(__file__).resolve().parents if (p/'scripts/live_bridge_plugin_worker.py').is_file())
sys.path.insert(0,str(root/'scripts'))
from live_bridge_plugin_worker import plugin_pipeline,run_job
pipe=plugin_pipeline()
print(json.dumps(run_job(json.load(sys.stdin),{'C1_A4':pipe}),ensure_ascii=False))
