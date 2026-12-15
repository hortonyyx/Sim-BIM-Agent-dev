"""Offline checks for compact building run labels, representatives and viewer modes."""
import json
from pathlib import Path
import shutil
import subprocess

import pytest

from scripts.tool_scripts.render_geometry_viewer import app_js


STATIC = Path(__file__).resolve().parents[1] / "src/workbench/static"


def _node(tmp_path, js):
    node = shutil.which("node")
    if not node:
        pytest.skip("node is needed to execute viewer logic")
    script = tmp_path / "building-test.cjs"
    script.write_text(js, encoding="utf-8")
    result = subprocess.run([node, str(script)], capture_output=True, encoding="utf-8", check=True)
    return json.loads(result.stdout)


def test_history_labels_and_manual_selection(tmp_path):
    js = (STATIC / "building.js").read_text(encoding="utf-8")
    functions = js[js.index("function date("):js.index("function statusLine(")]
    result = _node(tmp_path, "const zh=true,t=(en,cn)=>cn;\n" + functions + """
const modelA={model:'gpt-6.1-sol'}, modelB={model:'gpt-6.1-terra'};
const first={id:'a',domainVersion:'domain-v209-20261204',config:{coordinator:modelA,workers:[modelA]}};
const branch={id:'b',parentId:'a',config:{edits:{instructions:'调整窗高'}}};
const newer={id:'c',parentId:'a',config:{edits:{notes:[{text:'调整入口'}]}}};
const root={id:'a',nodes:[first,branch,newer],adoptedId:'b',representativeId:'b'};
const chosen=versionName(root,shown(root));
root.adoptedId=null;root.representativeId=null;
const plain=versionName(root,shown(root));
const same=runName(first);
first.config.workers=[modelB];
const pair=runName(first);
first.domainVersion='domain-product-v1-bcde78239';
const catalogRun=runName({config:{coordinator:'gpt-6.3-astra',workers:['gpt-6.2-astra','gpt-5.6-luna']}});
console.log(JSON.stringify({same,pair,chosen,plain,catalogRun,withoutInternalHash:runName(first)}));
""")
    assert result == {
        "same": "Domain v209 · GPT-6.1 Sol × 2",
        "pair": "Domain v209 · GPT-6.1 Sol + GPT-6.1 Terra",
        "catalogRun": "GPT-6.3 Astra + GPT-6.2 Astra + GPT-5.6 Luna",
        "chosen": "修订 1 · 调整窗高",
        "plain": "原始模型",
        "withoutInternalHash": "GPT-6.1 Sol + GPT-6.1 Terra",
    }


def test_preview_skips_drafts_and_parcel_holds_bearing_fixed(tmp_path):
    js = app_js()
    init = js[js.index("  const preview=location.hash"):js.index("  const SOURCE_MAP =")]
    opacity = js[js.index("  let modelOpacity="):js.index("  const GRADE_COLORS=")]
    result = _node(tmp_path, """
function probe(hash,search){
  let bridge=0, listener=()=>{};
  const location={hash,search},GEO={},slider={value:'1'},$=()=>slider;
  const document={documentElement:{classList:{add(){}}}};
  const window={addEventListener(name,callback){listener=callback;}};
  const SimBimViewerDraft={create(){bridge++;return {state:{northAngle:35,instructions:'test'}};}};
""" + init + opacity + """
  const initial=viewerDraft.state.northAngle;
  if(bridge) {viewerDraft.state.northAngle=50;listener();}
  return [bridge,initial,viewerDraft.state.northAngle,slider.value,viewerDraft.state.instructions];
}
console.log(JSON.stringify([probe('#preview',''),probe('#edit','?parcel=1'),probe('#edit','')]));
""")
    assert result == [[0, None, None, "0.6", ""], [1, None, None, "1", "test"], [1, 35, 50, "1", "test"]]
