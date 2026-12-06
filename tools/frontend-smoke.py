#!/usr/bin/env python3
"""Dependency-free structural/runtime-contract smoke checks for the generated UI."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INDEX = ROOT / "web" / "index.html"
WORKER = ROOT / "web" / "solver-worker.js"
ROOT_LICENSE = ROOT / "LICENSE"
WASM_LICENSE = ROOT / "crates" / "cube_wasm" / "LICENSE"
RCUBE_LICENSE = ROOT / "src-tauri" / "rcube" / "LICENSE"
WASM_PACKAGE = ROOT / "web" / "pkg" / "package.json"
TAURI_CONFIG = ROOT / "src-tauri" / "tauri.conf.json"
FLATPAK_MANIFEST = ROOT / "packaging" / "flatpak" / "com.gmail.solvaus.hybridi.yml"
FLATPAK_METAINFO = ROOT / "packaging" / "flatpak" / "com.gmail.solvaus.hybridi.metainfo.xml"


class AuditParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.ids: set[str] = set()
        self.roles: list[tuple[str, dict[str, str]]] = []
        self.external_resources: list[str] = []
        self.tag_counts: dict[str, int] = {}
        self.inputs: list[dict[str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {key: value or "" for key, value in attrs}
        self.tag_counts[tag] = self.tag_counts.get(tag, 0) + 1
        if tag == "input":
            self.inputs.append(values)
        if values.get("id"):
            self.ids.add(values["id"])
        if values.get("role"):
            self.roles.append((values["role"], values))
        for key in ("src", "href"):
            ref = values.get(key, "")
            if ref.startswith(("http://", "https://", "//")):
                self.external_resources.append(ref)


def require(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def node_check(source: str, suffix: str) -> None:
    node = shutil.which("node")
    require(node is not None, "node is required for frontend syntax smoke checks")
    with tempfile.NamedTemporaryFile("w", suffix=suffix, encoding="utf-8", delete=False) as file:
        path = Path(file.name)
        file.write(source)
    try:
        subprocess.run([node, "--check", str(path)], check=True)
    finally:
        path.unlink(missing_ok=True)


def check_lattice_rotation(module: str) -> None:
    """Execute the authored index rotator across odd and even cube lattices."""
    match = re.search(
        r"rotatedIdx\(idx, m\) \{(?P<body>.*?)\n  \}\n\n  positionForIdx",
        module,
        re.DOTALL,
    )
    require(match is not None, "exact cubie lattice rotator missing")
    script = f"""
const rotate = function(idx, m) {{{match.group('body')}}};
for (let n = 2; n <= 11; n++) {{
  const ctx = {{ N: n }};
  const points = [];
  for (let x=0; x<n; x++) for (let y=0; y<n; y++) for (let z=0; z<n; z++)
    if (x===0 || y===0 || z===0 || x===n-1 || y===n-1 || z===n-1) points.push([x,y,z]);
  const matrixRotate = (point, axis, dir) => {{
    const half = (n - 1) / 2;
    const [x,y,z] = point.map(v => v - half);
    let q;
    if (axis === 0) q = dir > 0 ? [x,-z,y] : [x,z,-y];
    else if (axis === 1) q = dir > 0 ? [z,y,-x] : [-z,y,x];
    else q = dir > 0 ? [-y,x,z] : [y,-x,z];
    return q.map(v => Math.round(v + half));
  }};
  for (let axis=0; axis<3; axis++) for (const dir of [-1, 1]) {{
    const mapped = points.map(p => rotate.call(ctx, p, {{axis, dir}}));
    const keys = new Set(mapped.map(p => p.join(',')));
    if (keys.size !== points.length || mapped.some(p => p.some(v => v < 0 || v >= n)))
      throw new Error(`invalid ${{n}}x${{n}} axis=${{axis}} dir=${{dir}} lattice map`);
    for (const point of points) {{
      const expected = matrixRotate(point, axis, dir);
      const actual = rotate.call(ctx, point, {{axis, dir}});
      if (actual.some((v, i) => v !== expected[i])) throw new Error('index turn disagrees with right-hand quaternion rotation');
      let p = point;
      for (let turn=0; turn<4; turn++) p = rotate.call(ctx, p, {{axis, dir}});
      if (p.some((v, i) => v !== point[i])) throw new Error('quarter turn is not order four');
      p = rotate.call(ctx, rotate.call(ctx, point, {{axis, dir}}), {{axis, dir:-dir}});
      if (p.some((v, i) => v !== point[i])) throw new Error('inverse turn did not restore point');
    }}
  }}
}}
"""
    subprocess.run([shutil.which("node") or "node", "-e", script], check=True)


def check_cubie_layer_index(module: str) -> None:
    """Check layer membership stays exact as turns move cubies between layers."""
    build_match = re.search(
        r"buildCubieLayerIndex\(\) \{(?P<body>.*?)\n  \}\n\n  updateCubieLayerIndex",
        module,
        re.DOTALL,
    )
    update_match = re.search(
        r"updateCubieLayerIndex\(c, prevIdx, nextIdx, fixedAxis\) \{(?P<body>.*?)\n  \}\n\n  buildTextureCube",
        module,
        re.DOTALL,
    )
    rotate_match = re.search(
        r"rotatedIdx\(idx, m\) \{(?P<body>.*?)\n  \}\n\n  positionForIdx",
        module,
        re.DOTALL,
    )
    require(build_match is not None, "cubie layer index builder missing")
    require(update_match is not None, "cubie layer index updater missing")
    require(rotate_match is not None, "exact cubie lattice rotator missing")
    script = f"""
const build = function() {{{build_match.group('body')}}};
const update = function(c, prevIdx, nextIdx, fixedAxis) {{{update_match.group('body')}}};
const rotate = function(idx, m) {{{rotate_match.group('body')}}};
for (let n=2; n<=11; n++) {{
  const ctx={{N:n,cubies:[],cubieLayers:null}};
  for (let x=0; x<n; x++) for (let y=0; y<n; y++) for (let z=0; z<n; z++) {{
    if (x===0 || y===0 || z===0 || x===n-1 || y===n-1 || z===n-1)
      ctx.cubies.push({{mesh:{{userData:{{idx:[x,y,z]}}}}}});
  }}
  build.call(ctx);
  for (let pass=0; pass<3; pass++) {{
    for (let axis=0; axis<3; axis++) for (let layer=0; layer<n; layer++) {{
      const move={{axis,layer,dir:((pass+axis+layer)%2) ? 1 : -1}};
      Array.from(ctx.cubieLayers[axis][layer]).forEach(c=>{{
        const prev=c.mesh.userData.idx, next=rotate.call(ctx,prev,move);
        update.call(ctx,c,prev,next,axis);
        c.mesh.userData.idx=next;
      }});
      for (let a=0; a<3; a++) for (let l=0; l<n; l++) {{
        const expected=ctx.cubies.filter(c=>c.mesh.userData.idx[a]===l);
        const actual=ctx.cubieLayers[a][l];
        if (actual.size!==expected.length || expected.some(c=>!actual.has(c)))
          throw new Error(`stale layer index for ${{n}}x${{n}} axis=${{a}} layer=${{l}}`);
      }}
    }}
  }}
}}
"""
    subprocess.run([shutil.which("node") or "node", "-e", script], check=True)


def check_size_scaled_scramble_depth(module: str) -> None:
    """Verify scramble depths scale with supported size and preserve the 3x3 default."""
    limit_match = re.search(
        r"function scrambleDepthLimit\(n\)\{(?P<body>.*?)\n    \}",
        module,
        re.DOTALL,
    )
    default_match = re.search(
        r"function defaultScrambleDepth\(n\)\{(?P<body>.*?)\n    \}",
        module,
        re.DOTALL,
    )
    require(limit_match is not None, "size-scaled scramble depth limit missing")
    require(default_match is not None, "size-scaled default scramble depth missing")
    script = f"""
const limit=function(n) {{{limit_match.group('body')}}};
const scrambleDepthLimit=limit;
const defaultDepth=function(n) {{{default_match.group('body')}}};
const SOLVE_MAX_DEPTH=9, SOLVE_3X3_DEPTH=200, SCRAMBLE_TURNS_PER_LAYER=20;
for(let n=2;n<=21;n++) {{
  const expected=n===2?9:n===3?200:n*20;
  if(limit(n)!==expected || defaultDepth(n)!==expected)
    throw new Error(`wrong scramble depth for ${{n}}x${{n}}: ${{limit(n)}} / ${{defaultDepth(n)}}`);
}}
"""
    subprocess.run([shutil.which("node") or "node", "-e", script], check=True)


def check_texture_render_scaling(module: str) -> None:
    """Ensure large cubes use a display sample and frequent bounded redraws."""
    display_match = re.search(
        r"const d = (?P<expression>Math\.min\(N, maxTextureSize\));",
        module,
    )
    texture_size_match = re.search(
        r"const maxFaceSize = d <= 128 \? 2048 : 1024;\s*"
        r"const S = (?P<expression>[^;]+);",
        module,
    )
    match = re.search(
        r"textureSnapshotCount\(\) \{(?P<body>.*?)\n  \}\n\n(?:  //[^\n]*\n)*  textureReplayMoveAt",
        module,
        re.DOTALL,
    )
    require(display_match is not None, "bounded texture display sample missing")
    require(texture_size_match is not None, "high-resolution sticker texture sizing missing")
    require(match is not None, "large-cube texture redraw budget missing")
    script = f"""
const snapshotCount=function() {{{match.group('body')}}};
const expected=new Map([[48,120],[128,24],[512,24]]);
let previous=Infinity;
for(const [n,count] of expected) {{
  const actual=snapshotCount.call({{texFaces:[{{d:n}}]}});
  if(actual!==count || actual>previous)
    throw new Error(`wrong texture redraw budget for ${{n}}x${{n}}: ${{actual}}`);
  previous=actual;
}}
const displayDimension=function(N,maxTextureSize) {{
  return {display_match.group('expression')};
}};
const textureSize=function(d,maxTextureSize) {{
  const texelsPerSticker=d<=128?10:4;
  const maxFaceSize=d<=128?2048:1024;
  return {texture_size_match.group('expression')};
}};
for(const [d,maxTextureSize,expectedSize] of [[101,4096,1024],[48,4096,512],[512,4096,1024],[101,256,256]]) {{
  if(textureSize(d,maxTextureSize)!==expectedSize)
    throw new Error(`wrong sticker texture size for ${{d}}x${{d}}: ${{textureSize(d,maxTextureSize)}}`);
}}
for(const [n,maxTextureSize,expectedDim] of [[48,4096,48],[512,4096,512],[1001,4096,1001],[1001,256,256]]) {{
  if(displayDimension(n,maxTextureSize)!==expectedDim)
    throw new Error(`wrong display sample for ${{n}}x${{n}} at texture limit ${{maxTextureSize}}`);
}}
"""
    subprocess.run([shutil.which("node") or "node", "-e", script], check=True)


def check_compact_native_result_decode(module: str) -> None:
    """Keep the compact result decoder's RCube trust marker winner-specific."""
    match = re.search(
        r"function decodeNativeSolveResult\(raw\)\{(?P<body>.*?)\n    \}\n    function currentSolver",
        module,
        re.DOTALL,
    )
    require(match is not None, "compact native result decoder missing")
    script = "const decode=function(raw) {" + match.group("body") + """};
const makeResult = winner => {
  const metadata = new TextEncoder().encode(JSON.stringify({winner, elapsedMs: 42, lanes: []}));
  const buffer = new ArrayBuffer(13 + metadata.length);
  const bytes = new Uint8Array(buffer), view = new DataView(buffer);
  bytes[0] = 1;
  view.setUint32(1, 1, true);
  view.setUint32(5, 1, true);
  view.setUint32(9, (3 << 18) | (2 << 16), true);
  bytes.set(metadata, 13);
  return decode(buffer);
};
const rcube = makeResult('rcube');
const gullicube = makeResult('gullicube');
if (!rcube.solvedByRcube || rcube.winner !== 'rcube')
  throw new Error('RCube compact result lost its trusted postprocessing marker');
if (gullicube.solvedByRcube || gullicube.winner !== 'gullicube')
  throw new Error('Gullicube compact result was incorrectly marked as an RCube result');
"""
    subprocess.run([shutil.which("node") or "node", "-e", script], check=True)


def check_boot_recovery(module: str) -> None:
    """Execute pre-WASM state sync and no-WebGL/RAF recovery helpers."""
    sync_match = re.search(
        r"function syncLabFromVisibleScramble\(self\)\{(?P<body>.*?)\n    \}\n    syncLabFromVisibleScramble\(inst\)",
        module,
        re.DOTALL,
    )
    build_match = re.search(
        r"function recoverNoWebGLBuild\(self, n\)\{(?P<body>.*?)\n    \}\n    function useTextureBuildWithoutWebGL",
        module,
        re.DOTALL,
    )
    texture_match = re.search(
        r"function useTextureBuildWithoutWebGL\(self, n\)\{(?P<body>.*?)\}",
        module,
        re.DOTALL,
    )
    loop_match = re.search(
        r"function ensureAnimationLoop\(self\)\{(?P<body>.*?)\n    \}\n    ensureAnimationLoop\(inst\)",
        module,
        re.DOTALL,
    )
    require(sync_match is not None, "pre-WASM scramble synchronizer missing")
    require(build_match is not None, "no-WebGL build recovery missing")
    require(texture_match is not None, "no-WebGL texture initialization route missing")
    require(loop_match is not None, "single-RAF recovery helper missing")
    script = f"""
const sync=function(self) {{{sync_match.group('body')}}};
let applied=[];
const lab={{set_size(n){{this.n=n;}},reset(){{this.resets=(this.resets||0)+1;applied=[];}},apply_design_move(a,l,d){{applied.push([a,l,d]);}}}};
let state={{lab,n:6,scrambled:true,lastScramble:[{{axis:0,layer:5,dir:1}},{{axis:2,layer:0,dir:-1}}]}};
sync(state);
if (lab.n!==6 || lab.resets!==1 || JSON.stringify(applied)!=='[[0,5,1],[2,0,-1]]') throw new Error('pre-WASM scramble was not mirrored exactly');
state.scrambled=false; sync(state);
if (lab.resets!==2 || applied.length) throw new Error('solved visible state did not reset the lab');
const recover=function(self,n) {{{build_match.group('body')}}};
let badges=0, view={{CUBIE_MAX:11,cubies:[1],activeMove:{{}},updateBadges(){{badges++;}}}};
recover(view,6);
if (view.N!==6 || view.mode!=='cubie' || view.cubies.length || view.activeMove!==null || badges!==1) throw new Error('cubie no-WebGL recovery failed');
const useTexture=function(self,n) {{{texture_match.group('body')}}};
if (useTexture(view,6) || !useTexture(view,20)) throw new Error('no-WebGL texture path was not preserved for large cubes');
let loops=0;
globalThis.window={{THREE:{{Clock:class Clock{{}}}}}};
const ensure=function(self) {{{loop_match.group('body')}}};
let runtime={{_raf:null,clock:null,loop(){{loops++;this._raf=7;}}}};
ensure(runtime); ensure(runtime);
if (loops!==1 || !runtime.clock) throw new Error('RAF recovery duplicated or omitted the loop');
"""
    subprocess.run([shutil.which("node") or "node", "-e", script], check=True)


def check_custom_scramble(module: str) -> None:
    """Execute notation parsing and standard face-direction mapping."""
    format_match = re.search(
        r"function formatFaceTurn\(face, width, amount\)\{(?P<body>.*?)\n    \}\n    function makeFaceTurn",
        module,
        re.DOTALL,
    )
    make_match = re.search(
        r"function makeFaceTurn\(face, width, amount, n\)\{(?P<body>.*?)\n    \}\n    function parseCustomAlgorithm",
        module,
        re.DOTALL,
    )
    parse_match = re.search(
        r"function parseCustomAlgorithm\(text, n, solutionMoveCount\)\{(?P<body>.*?)\n    \}\n    function clearScrambleHistory",
        module,
        re.DOTALL,
    )
    use_solution_match = re.search(
        r"if\(useSolution\) useSolution\.addEventListener\('click',function\(\)\{(?P<body>.*?)\n      \}\);",
        module,
        re.DOTALL,
    )
    require(format_match is not None, "custom notation formatter missing")
    require(make_match is not None, "interactive face-turn mapper missing")
    require(parse_match is not None, "custom algorithm parser missing")
    require(use_solution_match is not None, "use last solution handler missing")
    script = f"""
const formatFaceTurn=function(face,width,amount) {{{format_match.group('body')}}};
const makeFaceTurn=function(face,width,amount,n) {{{make_match.group('body')}}};
const parseCustomAlgorithm=function(text,n,solutionMoveCount) {{{parse_match.group('body')}}};
const parsed=parseCustomAlgorithm("R U R' U' Rw2 F2 3Rw",6);
if (parsed.groups.map(g=>g.notation).join(' ')!=="R U R' U' Rw2 F2 3Rw") throw new Error('notation was not normalized');
if (parsed.moves.length!==13) throw new Error('wide/half turns expanded incorrectly');
const right=makeFaceTurn('R',1,1,4).moves[0];
const left=makeFaceTurn('L',1,1,4).moves[0];
const leftPrime=makeFaceTurn('L',1,-1,4).moves[0];
if (JSON.stringify(right)!=='{{"axis":0,"layer":3,"dir":1}}') throw new Error('R direction mismatch');
if (JSON.stringify(left)!=='{{"axis":0,"layer":0,"dir":-1}}' || leftPrime.dir!==1) throw new Error('L direction mismatch');
for (const invalid of [['Rw',3],['5Rw',4],['Q',6],['R '.repeat(10),2],['X[0..=4]',4]]) {{
  let failed=false; try {{ parseCustomAlgorithm(invalid[0],invalid[1]); }} catch(e) {{ failed=true; }}
  if (!failed) throw new Error('invalid/unsupported custom notation was accepted: '+invalid[0]);
}}
const longSolution='R '.repeat(30001).trim();
let limited=false; try {{ parseCustomAlgorithm(longSolution,4); }} catch(e) {{ limited=true; }}
if (!limited) throw new Error('ordinary custom scramble limit was bypassed');
const longParsed=parseCustomAlgorithm(longSolution,4,30001);
if (longParsed.groups.length!==30001 || longParsed.moves.length!==30001)
  throw new Error('long last solution was not parsed fully');
const input={{value:'old'}}, self={{busy:false,_solvePending:false,hasSolution:true,
  realNotation:['R',"X[2..=2]'"],root:{{querySelector:()=>input}}}};
const setCustomError=()=>{{}};
const useSolution=function() {{{use_solution_match.group('body')}}};
useSolution();
if(input.value!=="R X[2..=2]'") throw new Error('last solution was not copied into the input');
self.hasSolution=false; input.value='old'; useSolution();
if(input.value!=="R X[2..=2]'") throw new Error('cancelled replay lost the available solution');
self._solvePending=true; input.value='unchanged'; useSolution();
if(input.value!=='unchanged') throw new Error('last solution was loaded during solving');
"""
    subprocess.run([shutil.which("node") or "node", "-e", script], check=True)


def check_slider_touch_guard(module: str) -> None:
    """Scroll gestures must not dispatch slider changes or reset cube state."""
    match = re.search(
        r"function guardTouchSliders\(self\)\{(?P<body>.*?)\n    \}\n    guardTouchSliders\(inst\);",
        module,
        re.DOTALL,
    )
    require(match is not None, "slider touch guard missing")
    script = f"""
let now=1000;
const performance={{now:()=>now}};
class Event {{ constructor(type) {{ this.type=type; }} }}
const getComputedStyle=()=>({{direction:'ltr'}});
const handlers={{}}, docHandlers={{}}, events=[];
const root={{addEventListener:(type,fn)=>handlers[type]=fn}};
const document={{addEventListener:(type,fn)=>docHandlers[type]=fn}};
const slider={{value:'3',min:'2',max:'21',step:'1',disabled:false,
  getBoundingClientRect:()=>({{left:0,width:200}}),
  dispatchEvent:e=>events.push([e.type,slider.value])}};
const overlay={{previousElementSibling:slider,matches:s=>s==='[data-slider-touch]'}};
const guardTouchSliders=function(self) {{{match.group('body')}}};
guardTouchSliders({{root}});
const pointer=(x,y)=>({{isPrimary:true,target:overlay,pointerId:1,clientX:x,clientY:y}});
const down=(x,y)=>handlers.pointerdown(pointer(x,y));
const move=(x,y)=>docHandlers.pointermove(pointer(x,y));
const up=(x,y)=>docHandlers.pointerup(pointer(x,y));
const unchanged=()=>{{ if(slider.value!=='3'||events.length) throw Error('scroll changed slider'); }};
down(100,50); unchanged(); move(101,20); up(101,20); unchanged();
down(100,50); docHandlers.pointercancel(pointer(100,50)); unchanged();
docHandlers.scroll(); down(100,50); up(100,50); unchanged();
now+=400; down(100,50); docHandlers.scroll(); up(100,50); unchanged();
now+=400; down(18,50); up(18,50); unchanged();
down(100,50); unchanged(); up(100,50);
if(slider.value!=='12'||JSON.stringify(events)!=='[["input","12"],["change","12"]]')
  throw Error('tap did not commit exactly once');
"""
    subprocess.run([shutil.which("node") or "node", "-e", script], check=True)


def check_scramble_lifecycle_and_boot_gate(module: str) -> None:
    """Exercise coherent history reset/rebuild and the fail-closed WASM boot gate."""
    clear_match = re.search(
        r"function clearScrambleHistory\(self, clearInput\)\{(?P<body>.*?)\n    \}\n    function rebuildFromScrambleHistory",
        module,
        re.DOTALL,
    )
    rebuild_match = re.search(
        r"function rebuildFromScrambleHistory\(self\)\{(?P<body>.*?)\n    \}\n\n    inst\.scramble",
        module,
        re.DOTALL,
    )
    gate_match = re.search(
        r"function lockUntilSolverReady\(inst\)\{(?P<body>.*?)\n  \}\n  async function boot",
        module,
        re.DOTALL,
    )
    require(clear_match is not None, "coherent scramble-history reset helper missing")
    require(rebuild_match is not None, "visible/Rust scramble rebuild helper missing")
    require(gate_match is not None, "fail-closed solver boot gate missing")
    restore_index = module.index("gate.restoreMethods()")
    wire_index = module.index("wireRealSolver(inst)", restore_index)
    enable_index = module.index("gate.enableControls()", wire_index)
    require(
        restore_index < wire_index < enable_index,
        "solver methods must be restored for wiring but controls enabled only after wiring succeeds",
    )
    script = f"""
let input={{value:'R U'}}, error='';
globalThis.setCustomError=(self,value)=>{{error=value;}};
const clear=function(self,clearInput) {{{clear_match.group('body')}}};
let state={{lastScramble:[1],lastSolution:[2],_manualGroups:[3],_customBaseNotation:'R U',scrambleMoveCount:9,realNotation:['R'],realMoveCount:1,realWinner:'x',realLanes:[1],hasSolution:true,_lastSolveTelemetry:{{}},root:{{querySelector:()=>input}}}};
clear(state,true);
if (state.lastScramble.length||state.lastSolution.length||state._manualGroups.length||state._customBaseNotation||state.scrambleMoveCount||state.hasSolution||input.value||error) throw new Error('history reset left stale state');
let visual=[],rust=[],solved=true;
const rebuild=function(self) {{{rebuild_match.group('body')}}};
state={{n:4,lastScramble:[{{axis:0,layer:3,dir:1}},{{axis:1,layer:0,dir:-1}}],buildCube(n){{this.built=n;}},applyInstant(m){{visual.push([m.axis,m.layer,m.dir]);}},lab:{{set_size(n){{this.n=n;}},reset(){{rust=[];solved=true;}},apply_design_move(a,l,d){{rust.push([a,l,d]);solved=false;}},is_solved(){{return solved;}}}}}};
if (!rebuild(state)||state.built!==4||JSON.stringify(visual)!==JSON.stringify(rust)||!state.scrambled) throw new Error('visible and Rust scramble histories diverged');
const lockUntilSolverReady=function(inst) {{{gate_match.group('body')}}};
const original={{solve(){{}},scramble(){{}},replay(){{}},setN(){{}}}};
let elements=[{{disabled:false,setAttribute(){{}},removeAttribute(){{}}}}], inst={{...original,ui:{{status:{{textContent:''}}}},root:{{querySelectorAll(){{return elements;}}}}}};
let gate=lockUntilSolverReady(inst);
if (inst.solve===original.solve||!elements[0].disabled) throw new Error('boot did not fail closed');
inst.solve(); if (!inst.ui.status.textContent.includes('Loading')) throw new Error('blocked action lacked loading status');
gate.restoreMethods(); if (inst.solve!==original.solve) throw new Error('original methods were not restored for wiring');
gate.lockMethods(); gate.enableControls(); if (inst.solve===original.solve||elements[0].disabled) throw new Error('boot gate controls/methods are inconsistent');
"""
    subprocess.run([shutil.which("node") or "node", "-e", script], check=True)


def main() -> int:
    html = INDEX.read_text(encoding="utf-8")
    worker = WORKER.read_text(encoding="utf-8")
    parser = AuditParser()
    parser.feed(html)

    require(ROOT_LICENSE.exists(), "the integrated RCube engine requires the GPL-3.0 project license")
    require(not WASM_LICENSE.exists(), "generated WASM package must not contain a stale license file")
    require(
        "GNU GENERAL PUBLIC LICENSE" in ROOT_LICENSE.read_text(encoding="utf-8")
        and ROOT_LICENSE.read_bytes() == RCUBE_LICENSE.read_bytes(),
        "project license must match the integrated RCube GPL-3.0 license",
    )
    cargo_manifests = [
        ROOT / "Cargo.toml",
        ROOT / "src-tauri" / "Cargo.toml",
        *sorted((ROOT / "crates").glob("*/Cargo.toml")),
    ]
    for manifest in cargo_manifests:
        manifest_text = manifest.read_text(encoding="utf-8")
        require(
            re.search(r"^\s*license(?:\.workspace)?\s*=", manifest_text, re.MULTILINE) is None,
            f"stale project license metadata in {manifest.relative_to(ROOT)}",
        )
    if WASM_PACKAGE.exists():
        wasm_package = json.loads(WASM_PACKAGE.read_text(encoding="utf-8"))
        require("license" not in wasm_package, "generated WASM package must not declare a stale project license")
        require(not list(WASM_PACKAGE.parent.glob("LICENSE*")), "generated WASM package must not retain stale license files")
    flatpak_manifest = FLATPAK_MANIFEST.read_text(encoding="utf-8")
    flatpak_component = ET.parse(FLATPAK_METAINFO).getroot()
    require(flatpak_component.findtext("id") == "com.gmail.solvaus.hybridi", "Flatpak app ID drifted")
    require(flatpak_component.findtext("project_license") == "GPL-3.0-only", "Flatpak metadata must match the integrated RCube license")
    require("runtime-version: '50'" in flatpak_manifest, "Flatpak must use the supported GNOME 50 runtime")
    require("--share=network" not in flatpak_manifest and "filesystem=home" not in flatpak_manifest, "Flatpak permissions must stay local-only")
    security = json.loads(TAURI_CONFIG.read_text(encoding="utf-8"))["app"]["security"]
    require("'unsafe-inline'" in security["csp"].split("style-src", 1)[1].split(";", 1)[0], "inline-heavy authored UI requires style-src unsafe-inline")
    require("style-src" in security.get("dangerousDisableAssetCspModification", []), "Tauri nonce injection must stay disabled for style-src or packaged inline styles are blocked")

    require(parser.tag_counts.get("main") == 1, "generated page must have one <main>")
    require(parser.tag_counts.get("header") == 1, "generated page must have one <header>")
    require(not parser.external_resources, f"desktop UI must be offline-only: {parser.external_resources}")
    require("studio-panel" in parser.ids, "studio panel missing")
    require("swarm" not in html.lower(), "Swarm must not return")
    require({"custom-algorithm", "custom-algorithm-help", "custom-algorithm-error"} <= parser.ids, "custom scramble controls missing")
    require(any(
        attrs.get("data-n-input") is not None and attrs.get("type") == "number" and attrs.get("aria-label") == "Cube size"
        for attrs in parser.inputs
    ), "direct cube-size number field missing or inaccessible")
    require("data-phase-elapsed" not in html, "replay elapsed time must not be placed in the HUD")
    require("Solved · ${verificationLabel} · replay" in html, "texture replay lane status missing")

    require(any(role == "status" and attrs.get("aria-live") == "polite" for role, attrs in parser.roles), "live status missing")
    require(any(role == "progressbar" for role, _ in parser.roles), "solve progressbar semantics missing")

    module_match = re.search(r'<script type="module">(?P<source>.*?)</script>', html, re.DOTALL)
    require(module_match is not None, "generated module script missing")
    module = module_match.group("source")
    for marker in (
        "colors:colors",
        "reduction:'det'",
        "_solveDispatch",
        "jobId:self._solveJobId",
        "self._worker !== w",
        "core.invoke('solve_stickers'",
        "invoke('cancel_solve'",
        "requestToken:requestToken",
        "function refreshReplayActivity(self){",
        "self._replayElapsedLabel = elapsedLabel(elapsed);",
        "self.mode === 'texture'",
        "var streamingReplay = self._streamTextureSolve && self._textureMoveStream && self._textureMoveStream.started;",
        "var replaying = self.busy && self.phase === 'solving' && (!self._solvePending || streamingReplay);",
        "self._replayHeartbeat = setInterval(function(){ refreshReplayActivity(self); }, 500);",
        "updateReplayActivity(this);",
        "self._postprocessingScrollTriggered",
        "document.documentElement.scrollTop = 0",
        "lane.scrollIntoView({ behavior: 'instant', block: 'start' })",
        "clearInterval(this._replayHeartbeat);",
        "data-native-solve-progress",
        "data-sol-time",
        "verificationLabel+' · replay '+replayDone",
        "var winnerResult = (this.realLanes || []).find",
        "_resultElapsedMs",
        "The lane stays frozen at the solved result",
        "handoffElapsedMs",
        "if (self.showSolution) self.showSolution();",
        "display:none;width:100%;height:42px",
        "new coreApi.Channel()",
        "onProgress:progressChannel",
        "updateNativeSolveProgress",
        "estimateName + ' estimated solve progress '",
        "laneName + ' estimate · ' + estimatedProgress + '% · elapsed ' + elapsedLabel(laneElapsed)",
        "var remainingSeconds = Math.round(totalSeconds - minutes * 60)",
        "var SOLVE_MAX_N = nativeCore() ? MAX_NATIVE_CUBE_SIZE : CUBIE_RENDER_MAX",
        "function hasNativeReduction(self){ return !!nativeCore() && (self.n||0) >= 4 && (self.n||0) <= SOLVE_MAX_N; }",
        "core.invoke('scramble_rcube'",
        "Scrambled with RCube — ready to solve",
        "self.CUBIE_MAX=SOLVE_MAX_N;",
        "self.RENDER_CUBIE_MAX=Math.min(SOLVE_MAX_N,CUBIE_RENDER_MAX);",
        "this.mode = N <= (this.RENDER_CUBIE_MAX || this.CUBIE_MAX || 11) ? 'cubie' : 'texture';",
        "slider.max=String(SOLVE_MAX_N)",
        "data-n-input",
        "sizeInput.addEventListener('change',commitSize)",
        "self.setN(self.sliderToN(Number(value)))",
        "return n > (self.RENDER_CUBIE_MAX || self.CUBIE_MAX || 11)",
        "function syncTextureFromLab(self)",
        "res.solvedByRcube&&res.compactMoves&&self.mode==='texture'",
        "return {axis:m.axis,layer:m.layer,turns:Number.isInteger(m.turns)?m.turns:m.dir};",
        "self._textureReplayMoves = textureReplayMoves;",
        "self.texProg = 0;\n        self._textureDrawBucket = -1;",
        "this.lab.apply_design_move(move.axis, move.layer, direction);",
        "var streamedSolver = selectedNativeSolver(self);",
        "(streamedSolver === 'rcube' || streamedSolver === 'competition_fastest')){",
        "function postNativeSolve",
        "solver:streamedSolver, gullicubeFast:gullicubeFastMode(self)",
        "streamedPick === 'competition' || streamedPick === 'competition_fastest'",
        "if (streamedReady && laneKey === 'beam')",
        "if (!self._stoppedLaneStates[stoppedLaneKey])",
        "Math.max(self._laneSolveProgress.det, rcubeProgress)",
        "Number.isFinite(Number(L.elapsedMs))",
        "self._frozenLaneElapsedMs[k]",
        "payload.ready && Number.isFinite(payload.rcube)",
        "stream.complete) {\n          this.setReplayPct",
        'if (self._textureMoveStream && self._textureMoveStream.ready)',
        "Solved · '+(isTrustedResult(self)?'unverified':'verified')",
        "else if (selectedNativeSolver(self) === 'gullicube')",
        "if (reportedProgress <= 0 && self._streamRcubeProgress > 0)",
        "if (reportedProgress <= 0 && self._streamRcubeProgress > 0)",
        "(pickedSolver === 'competition' || pickedSolver === 'competition_fastest')",
        "var winner = (meta && meta.winner) || 'rcube';",
        "solvedByRcube:winner==='rcube'",
        "var compactTextureMoveList=!!(res&&res.compactMoves&&self.mode==='texture');",
        "var compactNativeTextureResult=!!(res&&res.solvedByRcube&&res.compactMoves&&self.mode==='texture');",
        "trusted:compactTextureMoveList",
        "if(!compactNativeTextureResult&&!rebuildFromScrambleHistory(self)){",
        "'Replaying verified ' + (winnerIsGullicube ? 'Gullicube' : 'RCube') + ' solution'",
        "this.n <= CUBIE_RENDER_MAX && !isTrustedResult(this) && !this.lab.is_solved()",
        "Verified replay failed — cube state mismatch",
        "this.renderTextureFromLab();",
        "self.lab.reset();",
        "this._textureDrawBucket = drawBucket;",
        "Math.floor(this.texProg * this.textureSnapshotCount())",
        "const d = Math.min(N, maxTextureSize);",
        "const target = Math.min(estimated, Math.floor(this.texProg * estimated));",
        "const CUBIE_RENDER_MAX = 21",
        "const MAX_NATIVE_CUBE_SIZE = 1001",
        "const FULL_SPEED_TEXTURE_SIZE = 100",
        "const ANIMATION_TARGET_FRAMES = 840",
        "const firstTexture = (this.RENDER_CUBIE_MAX || CUBIE_RENDER_MAX) + 1;",
        "const sizeRamp = n >= FULL_SPEED_TEXTURE_SIZE",
        "scr: new Uint8Array(d * d)",
        "const pixels = face.image.data, palette = face.palette;",
        "parseCustomAlgorithm",
        "applyCustomAlgorithm",
        "applyInteractiveTurn",
        "undoInteractiveTurn",
        "configureSupportedSizes",
        "clearScrambleHistory",
        "rebuildFromScrambleHistory",
        "lockUntilSolverReady",
        "Math.floor(N/2)",
        "rotatedIdx(idx, m)",
        "positionForIdx(idx)",
        "this.setSolvedPct(0)",
        "syncLabFromVisibleScramble(inst)",
        "recoverNoWebGLBuild",
        "useTextureBuildWithoutWebGL",
        "origMountBuildCube",
        "ensureAnimationLoop(inst)",
        "e.ctrlKey || e.metaKey || e.altKey",
    ):
        require(marker in module, f"frontend contract marker missing: {marker}")

    require("Math.round(np.x / this.step)" not in module, "even-N cubies must never snap to the integer-origin lattice")
    require("verificationPending" not in module, "large-cube replay must not become verification-pending")
    require("visualization-only" not in html.lower(), "visualization-only product mode must not return")
    require("Playing visual demo" not in html, "unsearched visual solve must not return")
    require("data-n=" not in html, "fixed cube-size preset buttons must stay removed")
    require('data-n="20"' not in html and 'max="1000"' not in html and "Math.pow(50000" not in html, "unsupported size controls must not return")
    require("inst.scrambleDepth = 200;" in module, "default 3x3 scramble depth must provide a full-length scramble")
    require("SOLVE_3X3_DEPTH = 200" in module, "3x3 scramble depth must support 200 turns")
    check_size_scaled_scramble_depth(module)
    check_texture_render_scaling(module)
    check_compact_native_result_decode(module)
    check_lattice_rotation(module)
    check_cubie_layer_index(module)
    check_boot_recovery(module)
    check_custom_scramble(module)
    check_slider_touch_guard(module)
    check_scramble_lifecycle_and_boot_gate(module)

    require("d.moves" not in worker, "solver worker must not receive scramble moves")
    require("lab.load_face_colors(d.colors)" in worker, "solver worker sticker-only boundary missing")
    require("jobId: d.jobId" in worker, "solver worker stale-job correlation missing")
    node_check(module, ".mjs")
    node_check(worker, ".mjs")

    print("frontend smoke passed: structure, accessibility, supported-size cap, custom scrambles, exact cubie lattice, JS syntax, worker/native privacy")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except AssertionError as error:
        print(f"frontend smoke failed: {error}", file=sys.stderr)
        raise SystemExit(1)
