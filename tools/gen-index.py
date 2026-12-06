#!/usr/bin/env python3
# Regenerates web/index.html: wraps the design component (design-source.txt) with
# the real Rust/WASM solver wiring. Run from anywhere: `python3 tools/gen-index.py`.
import json, re, os, sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
design = open(os.path.join(_HERE, 'design-source.txt'), encoding='utf-8').read()
helmet = design[design.index('<helmet>')+8: design.index('</helmet>')]
xdc = design[design.index('<x-dc>')+6: design.index('</x-dc>')]
body = xdc[xdc.index('</helmet>')+9:]
helmet = helmet.replace('https://cdnjs.cloudflare.com/ajax/libs/three.js/r128/three.min.js', './vendor/three.min.js')
sopen = design.index('>', design.index('data-dc-script'))+1
js = design[sopen: design.rindex('</script>')]
js = js.replace('} else if (this.autoSpin && !this.activeMove) {', '} else if (this.autoSpin && !this.activeMove && !this.scrambled) {')
_scramble_status = "if (cur) { this.ui.status.textContent = 'Scrambling';"
assert _scramble_status in js
js = js.replace(_scramble_status, "if (cur) { if (this.ui.status.textContent !== 'Scrambling') this.ui.status.textContent = 'Scrambling';")
_replay_status = "if (cur) { this.ui.status.textContent = 'Solving';"
assert _replay_status in js
js = js.replace(_replay_status, "if (cur) { const solveStatus = this._lastSolveTelemetry?.verified ? 'Replaying verified solution' : this._lastSolveTelemetry?.trusted ? 'Replaying solution (replay check skipped)' : 'Solving'; if (this.ui.status.textContent !== solveStatus) this.ui.status.textContent = solveStatus;")

body = re.sub(r'ref="\{\{\s*rootRef\s*\}\}"', 'data-dcref="rootRef"', body)
body = re.sub(r'onClick="\{\{\s*(\w+)\s*\}\}"', r'data-onclick="\1"', body)
body = re.sub(r'onChange="\{\{\s*(\w+)\s*\}\}"', r'data-onchange="\1"', body)
assert '{{' not in body

SHIM = r'''
  function isTrustedResult(self){ var t = self && self._lastSolveTelemetry; return !!(t && t.trusted); }
  class DCLogic {
    constructor(props){ this.props = props || {}; this.state = {}; }
    q(sel){ return (this.root || document).querySelector(sel); }
    qa(sel){ return Array.from((this.root || document).querySelectorAll(sel)); }
    setState(u){ Object.assign(this.state, typeof u === 'function' ? u(this.state) : u); }
    forceUpdate(){}
  }
'''

WIRE = r'''  // ===== wire the real Rust solver (WASM) into the design =====
  function wireRealSolver(inst){
    // Engine id -> lane slot. The 3×3 is solved by the two-phase (Kociemba) solver,
    // which reuses the first ('det') lane slot — relabeled "Two-phase" for N=3 by
    // applyEngineLabels(), with the other two lanes hidden (they only run for 2×2).
    const KEYS = { deterministic:'det', beam:'beam', evolution:'evo', kociemba:'det', reduction:'det', rcube:'det', gullicube:'beam' };
    const origScramble = inst.scramble.bind(inst);
    const origReset = inst.resetSolved ? inst.resetSolved.bind(inst) : null;
    const origSetN = inst.setN ? inst.setN.bind(inst) : null;
    const origBuildCube = inst.buildCube ? inst.buildCube.bind(inst) : null;
    const origFinalizeMove = inst.finalizeMove ? inst.finalizeMove.bind(inst) : null;

    inst.scrambleDepth = 200;
    const sd = inst.root.querySelector('[data-scramble]'); if (sd) sd.value = 200;
    const sdv = inst.root.querySelector('[data-scramble-val]'); if (sdv) sdv.textContent = '200';

    function engineName(id){
      return ({
        gullicube:'Gullicube',
        rcube:'RCube',
        kociemba:'Two-phase (Kociemba)',
        deterministic:'Meet-in-the-middle',
        beam:'Beam search',
        evolution:'Island genetic',
        reduction:'N×N reduction'
      })[id] || 'Solver';
    }
    function isNativeWinner(w){ return w==='rcube'||w==='gullicube'; }
    function ensureFastestLoserStatus(self, result, elapsedMs){
      if (result.winner !== 'rcube' || selectedNativeSolver(self) !== 'competition_fastest') return;
      var lanes = Array.isArray(result.lanes) ? result.lanes : [];
      var gullicube = lanes.find(function(lane){ return lane.id === 'gullicube'; });
      if (gullicube && gullicube.solved) return;
      var stoppedState = self._stoppedLaneStates && self._stoppedLaneStates.beam;
      var pct = stoppedState
        ? stoppedState.percent
        : gullicube && Number.isFinite(Number(gullicube.pct))
        ? Math.max(0, Math.min(100, Math.round(Number(gullicube.pct))))
        : (self._laneSolveProgress && Number.isFinite(self._laneSolveProgress.beam)
          ? Math.max(0, Math.min(100, Math.round(self._laneSolveProgress.beam))) : 0);
      var resultElapsed = Number(result.elapsedMs);
      var stoppedMs = stoppedState
        ? stoppedState.elapsedMs
        : Number.isFinite(resultElapsed) && resultElapsed > 0 ? resultElapsed : elapsedMs;
      var stoppedLane = gullicube || { id:'gullicube', solved:false };
      stoppedLane.pct = pct;
      stoppedLane.elapsedMs = stoppedMs;
      stoppedLane.stopped = true;
      stoppedLane.label = 'Gullicube stopped at ' + pct + '% · elapsed ' + elapsedLabel(stoppedMs);
      if (!gullicube) lanes.push(stoppedLane);
      result.lanes = lanes;
    }
    function lanesUpdate(self, lanes, winnerKey, moves){
      ['det','beam','evo'].forEach(k=>{
        const el = self.root.querySelector('[data-lane="'+k+'"]'); if(!el) return;
        const st = el.querySelector('[data-star]'); if(st) st.style.display='none';
      });
      if (!self._frozenLaneElapsedMs) self._frozenLaneElapsedMs = {};
      (lanes||[]).forEach(L=>{
        const k = KEYS[L.id]; if(!k) return;
        const el = self.root.querySelector('[data-lane="'+k+'"]'); if(!el) return;
        const fill=el.querySelector('[data-fill]'), pct=el.querySelector('[data-pct2]'),
              stat=el.querySelector('[data-stat]'), star=el.querySelector('[data-star]');
        const isWin = (k===winnerKey);
        const p = isWin?100:Math.max(0,Math.min(100,(L.pct|0)));
        var laneLabel = L.label || 'solved';
        if (L.stopped && Number.isFinite(Number(L.elapsedMs))){
          laneLabel = engineName(L.id)+' stopped at '+p+'% · elapsed '+elapsedLabel(Number(L.elapsedMs));
        }
        if (L.solved && Number.isFinite(Number(L.moveCount))){
          laneLabel = laneLabel.replace(String(L.moveCount)+' moves', Number(L.moveCount).toLocaleString()+' moves');
        }
        if(fill) fill.style.width = p+'%';
        if(pct){ pct.textContent = p+'%'; pct.style.color = (L.solved||isWin)?'#1BA64B':''; }
        if (!isWin && L.solved && Number.isFinite(Number(L.elapsedMs)) && Number(L.elapsedMs) > 0){
          if (!Number.isFinite(Number(self._frozenLaneElapsedMs[k]))){
            self._frozenLaneElapsedMs[k] = Number(L.elapsedMs);
          }
        }
        var frozenElapsed = Number.isFinite(Number(self._frozenLaneElapsedMs[k]))
          ? Number(self._frozenLaneElapsedMs[k])
          : (Number.isFinite(Number(L.elapsedMs)) && Number(L.elapsedMs) > 0 ? Number(L.elapsedMs) : null);
        if (stat) stat.textContent = isWin
          ? (engineName(L.id)+' solved · '+Number(moves).toLocaleString()+' moves'+
             (Number.isFinite(Number(L.elapsedMs)) && Number(L.elapsedMs) > 0
               ? ' · elapsed '+elapsedLabel(Number(L.elapsedMs))
               : '') )
          : (L.stopped
              ? laneLabel
              : (L.solved
                  ? engineName(L.id)+' · '+Number(L.moveCount).toLocaleString()+' moves'+
                    (Number.isFinite(frozenElapsed) && frozenElapsed > 0
                      ? ' · elapsed '+elapsedLabel(frozenElapsed)+' — lost'
                      : ' — lost')
                  : (L.label||'searching…')));
        if (L.stopped) el.setAttribute('aria-valuetext', laneLabel);
        if(star) star.style.display = isWin ? 'inline' : 'none';
      });
    }

    if (origReset) inst.resetSolved = function(silent){
      this._nativeScrambleJob = (this._nativeScrambleJob || 0) + 1;
      abortPendingSolve(this);   // a pending solve must not land on a reset/rescrambled cube
      origReset(silent);
      if (this.lab){ this.lab.set_size(this.n); this.lab.reset(); }
      if (!silent){ clearScrambleHistory(this,true); if (this._refreshCustomScramble) this._refreshCustomScramble(this); }
    };
    if (origSetN) inst.setN = function(n){
      var cap = SOLVE_MAX_N || 11;
      n = Math.max(2, Math.min(cap, Math.round(Number(n)||2)));
      if (n===this.n) return;
      this._nativeScrambleJob = (this._nativeScrambleJob || 0) + 1;
      var previousN = this.n;
      var preserveDefaultDepth = this.scrambleDepth === defaultScrambleDepth(previousN);
      abortPendingSolve(this);   // changing N invalidates an in-flight solve's moves
      origSetN(n);
      if (preserveDefaultDepth){
        this.scrambleDepth = defaultScrambleDepth(this.n);
        var depthInput = this.root.querySelector('[data-scramble]');
        if (depthInput) depthInput.value = String(this.scrambleDepth);
        var depthValue = this.root.querySelector('[data-scramble-val]');
        if (depthValue) depthValue.textContent = String(this.scrambleDepth);
      }
      clearScrambleHistory(this,true);   // a new N invalidates every move and solution
      if (this.lab){ this.lab.set_size(this.n); this.lab.reset(); }
      if (this._refreshSolvability) this._refreshSolvability(this);
      if (this._refreshCustomScramble) this._refreshCustomScramble(this);
    };
    inst.replay = function(){
      if (this.busy||this._solvePending||!this.lastScramble.length||
          (!this.lastSolution.length && !(this.mode==='texture'&&this.hasSolution))) return;
      if (!rebuildFromScrambleHistory(this)) return;
      if (this.mode==='texture'){
        var laneSnapshot = [];
        if (isNativeWinner(this.realWinner)){
          ['det','beam','evo'].forEach(function(k){
            var el = this.root.querySelector('[data-lane="'+k+'"]'); if (!el) return;
            var fill = el.querySelector('[data-fill]'), pct = el.querySelector('[data-pct2]'),
                stat = el.querySelector('[data-stat]'), star = el.querySelector('[data-star]');
            laneSnapshot.push({el:el, fillStyle:fill&&fill.getAttribute('style'), pctText:pct&&pct.textContent,
              pctStyle:pct&&pct.getAttribute('style'), statText:stat&&stat.textContent,
              starStyle:star&&star.getAttribute('style'), ariaNow:el.getAttribute('aria-valuenow'),
              ariaText:el.getAttribute('aria-valuetext')});
          }, this);
        }
        this.scrambled=true;
        if (isNativeWinner(this.realWinner)&&this.lastSolution&&this.lastSolution.length){
          this._textureReplayMoves=Array.isArray(this.lastSolution)?this.lastSolution.map(function(m){
            return {axis:m.axis,layer:m.layer,turns:Number.isInteger(m.turns)?m.turns:m.dir};
          }):this.lastSolution;
        }
        this.solveTexture();
        laneSnapshot.forEach(function(s){
          var fill=s.el.querySelector('[data-fill]'), pct=s.el.querySelector('[data-pct2]'),
              stat=s.el.querySelector('[data-stat]'), star=s.el.querySelector('[data-star]');
          if (fill){ if (s.fillStyle===null) fill.removeAttribute('style'); else fill.setAttribute('style',s.fillStyle); }
          if (pct){ pct.textContent=s.pctText; if (s.pctStyle===null) pct.removeAttribute('style'); else pct.setAttribute('style',s.pctStyle); }
          if (stat) stat.textContent=s.statText;
          if (star){ if (s.starStyle===null) star.removeAttribute('style'); else star.setAttribute('style',s.starStyle); }
          if (s.ariaNow===null) s.el.removeAttribute('aria-valuenow'); else s.el.setAttribute('aria-valuenow',s.ariaNow);
          if (s.ariaText===null) s.el.removeAttribute('aria-valuetext'); else s.el.setAttribute('aria-valuetext',s.ariaText);
        });
        if(this.ui&&this.ui.status)this.ui.status.textContent=isTrustedResult(this)?'Replaying solution (replay check skipped)':'Replaying verified solution';
        return;
      }
      // Keep the Rust-side state at the replay target while the visible cube animates.
      this.lastSolution.forEach((function(m){ this.lab.apply_design_move(m.axis,m.layer,m.dir); }).bind(this));
      if (!this.lab.is_solved()){ if(this.ui&&this.ui.status)this.ui.status.textContent='Replay verification failed'; return; }
      this.queue=this.lastSolution.slice(); this.movesDone=0; this.totalMoves=this.queue.length;
      this.phase='solving'; this.busy=true; this.scrambled=true; this.hasSolution=false;
      if(this.ui&&this.ui.status)this.ui.status.textContent='Replaying verified solution';
      if(this.ui&&this.ui.count)this.ui.count.style.display='inline-block';
      if(this.syncControls)this.syncControls();
    };

    // ---- GPU memory: free three.js geometries/textures instead of leaking them ----
    // buildCube() rebuilt the cube and per-move slabs were dropped from the scene
    // without .dispose(), leaking ~6 MB per texture-cube rebuild — a size-slider
    // drag could leak 100 MB+ and crash the webview. Shared materials
    // (bodyMat / faceMats) are reused across builds, so they are never freed.
    function disposeCube(self){
      if (!window.THREE || !self.cubeGroup) return;
      var shared = new Set();
      if (self.bodyMat) shared.add(self.bodyMat);
      (self.faceMats || []).forEach(function(m){ shared.add(m); });
      var geos = new Set();
      (function scrub(o){
        if (!o) return;
        if (o.geometry) geos.add(o.geometry);
        var m = o.material;
        if (m) (Array.isArray(m) ? m : [m]).forEach(function(mm){
          if (mm && !shared.has(mm)){
            if (mm.map && mm.map.dispose) mm.map.dispose();
            if (mm.dispose) mm.dispose();
          }
        });
        if (o.children) o.children.slice().forEach(scrub);
      })(self.cubeGroup);
      geos.forEach(function(g){ if (g && g.dispose) g.dispose(); });
    }
    if (origBuildCube) inst.buildCube = function(n){
      try { disposeCube(this); } catch(e){}
      return origBuildCube(n);
    };
    if (origFinalizeMove) inst.finalizeMove = function(){
      var am = this.activeMove, slab = am && am.slab;
      origFinalizeMove();
      if (slab){ try {
        if (slab.geometry && slab.geometry.dispose) slab.geometry.dispose();
        var sm = slab.material;
        if (sm) (Array.isArray(sm) ? sm : [sm]).forEach(function(mm){ if (mm && mm.dispose) mm.dispose(); });
      } catch(e){} }
    };

    function secureBelow(limit){
      if (limit <= 1) return 0;
      if (globalThis.crypto && globalThis.crypto.getRandomValues){
        var buf = new Uint32Array(1);
        var ceiling = 0x100000000 - (0x100000000 % limit);
        do { globalThis.crypto.getRandomValues(buf); } while (buf[0] >= ceiling);
        return buf[0] % limit;
      }
      return Math.floor(Math.random() * limit); // legacy webview fallback
    }

    function formatFaceTurn(face, width, amount){
      var head = width <= 1 ? face : (width === 2 ? face+'w' : String(width)+face+'w');
      return head + (amount === 2 ? '2' : amount < 0 ? "'" : '');
    }
    function makeFaceTurn(face, width, amount, n){
      face=String(face||'').toUpperCase();
      var spec={R:[0,true,1],L:[0,false,-1],U:[1,true,1],D:[1,false,-1],F:[2,true,1],B:[2,false,-1]}[face];
      if (!spec) throw new Error('Use only the faces U, D, L, R, F, and B.');
      var maxWidth = n >= 4 ? n : 1; // pasted solutions can use widths beyond half the cube, up to a whole-cube turn
      width=Math.round(Number(width)||1);
      if (width < 1 || width > maxWidth){
        throw new Error(n < 4 ? 'Wide turns are available on 4×4 and larger cubes.' : 'Turn width must be between 1 and '+maxWidth+' for '+n+'×'+n+'.');
      }
      amount=Number(amount);
      if (amount !== 1 && amount !== -1 && amount !== 2) throw new Error('Turn amount must be 90°, −90°, or 180°.');
      var axis=spec[0], positive=spec[1], baseDir=spec[2];
      var start=positive ? n-width : 0, end=positive ? n-1 : width-1;
      var dir=amount === 2 ? baseDir : baseDir*amount;
      var repeats=amount === 2 ? 2 : 1, moves=[];
      for (var r=0;r<repeats;r++) for (var layer=start;layer<=end;layer++) moves.push({axis:axis,layer:layer,dir:dir});
      return { notation:formatFaceTurn(face,width,amount), face:face, width:width, amount:amount, moves:moves };
    }
    function parseCustomAlgorithm(text, n, solutionMoveCount){
      text=String(text||'').replace(/[’‘]/g,"'").replace(/,/g,' ').trim();
      if (!text) throw new Error('Enter at least one move, for example R U R\' U\'.');
      var tokens=text.split(/\s+/).filter(Boolean);
      var maxTokens=n===2 ? 9 : Math.max(n>=4 ? 30000 : 100, solutionMoveCount||0);
      if (tokens.length > maxTokens) throw new Error(n===2 ? '2×2 custom scrambles are limited to 9 moves so the exact solver can always search deeply enough.' : 'Custom scrambles are limited to '+maxTokens.toLocaleString()+' moves.');
      var groups=[];
      tokens.forEach(function(token,index){
        // Inner-slice moves as printed in solutions, e.g. X[2..=3]' (0-based inclusive layers).
        var slice=/^([XYZ])\[(\d+)\.\.=(\d+)\](2'?|'|)?$/.exec(token);
        if (slice){
          var first=Number(slice[2]), last=Number(slice[3]);
          if (first > last || last >= n) throw new Error('Move '+(index+1)+' ("'+token+'") is outside a '+n+'×'+n+' cube.');
          var sliceSuffix=slice[4]||'';
          var sliceAmount=sliceSuffix.indexOf('2')>=0 ? 2 : sliceSuffix.indexOf("'")>=0 ? -1 : 1;
          var sliceMoves=[], sliceAxis={X:0,Y:1,Z:2}[slice[1]];
          for (var rep=0; rep<(sliceAmount===2?2:1); rep++) for (var sl=first; sl<=last; sl++) sliceMoves.push({axis:sliceAxis,layer:sl,dir:sliceAmount===-1?-1:1});
          groups.push({ notation:slice[1]+'['+first+'..='+last+']'+(sliceAmount===2?'2':sliceAmount<0?"'":''), moves:sliceMoves });
          return;
        }
        var match=/^(\d+)?([UDLRFBudlrfb])([wW]?)(2'?|'|)?$/.exec(token);
        if (!match) throw new Error('Move '+(index+1)+' ("'+token+'") is not valid. Try R, R\', R2, Rw, or 3Rw2.');
        var rawFace=match[2], wideMark=!!match[3], prefix=match[1] ? Number(match[1]) : 0;
        var lower=rawFace === rawFace.toLowerCase();
        var width=prefix || ((wideMark||lower) ? 2 : 1);
        var suffix=match[4]||'';
        var amount=suffix.indexOf('2')>=0 ? 2 : suffix.indexOf("'")>=0 ? -1 : 1;
        groups.push(makeFaceTurn(rawFace.toUpperCase(),width,amount,n));
      });
      var moves=[];
      groups.forEach(function(g){ g.moves.forEach(function(move){ moves.push(move); }); });
      return { groups:groups, moves:moves };
    }
    function clearScrambleHistory(self, clearInput){
      self.lastScramble=[]; self.lastSolution=[]; self._manualGroups=[]; self._customBaseNotation='';
      self.scrambleMoveCount=0; self.realNotation=null; self.realMoveCount=null;
      self.realWinner=null; self.realLanes=[]; self.hasSolution=false; self._lastSolveTelemetry=null;
      if (clearInput){ var input=self.root&&self.root.querySelector('[data-alg-input]'); if(input)input.value=''; setCustomError(self,''); }
    }
    function rebuildFromScrambleHistory(self){
      if (!self.lab||!self.buildCube) return false;
      self.lab.set_size(self.n); self.lab.reset();
      if (self.mode === 'texture'){
        (self.lastScramble||[]).forEach(function(m){ self.lab.apply_design_move(m.axis,m.layer,m.dir); });
        syncTextureFromLab(self);
      } else {
        self.buildCube(self.n);
        (self.lastScramble||[]).forEach(function(m){ self.applyInstant(m); self.lab.apply_design_move(m.axis,m.layer,m.dir); });
      }
      self.scrambled=!self.lab.is_solved();
      return self.scrambled;
    }

    function syncTextureFromLab(self){
      if (!self.lab||!self.texFaces||self.texFaces.length!==6) return;
      self.renderTextureFromLab();
      for (var i=0;i<6;i++) self.drawFace(i,0);
    }

    inst.scramble = function(){
      if (this.busy || this._solvePending) return;
      const N = this.n;
      const core = nativeCore();
      if (core && N >= 4 && N <= SOLVE_MAX_N){
        const job = (this._nativeScrambleJob || 0) + 1;
        this._nativeScrambleJob = job;
        this.busy = true;
        this.phase = 'native-scramble-pending';
        if (this.ui && this.ui.status) this.ui.status.textContent = 'Scrambling with RCube…';
        if (this.syncControls) this.syncControls();
        core.invoke('scramble_rcube', { n:N, seed:secureBelow(0x7fffffff) }).then((raw)=>{
          if (this._nativeScrambleJob !== job || this.n !== N) return;
          const result = JSON.parse(raw);
          if (!result.moves || !result.moves.length) throw new Error('RCube returned no scramble moves');
          const nextScramble = result.moves.map((m)=>{
            const move = {axis:Number(m.axis),layer:Number(m.layer),dir:Number(m.dir)};
            if (!Number.isInteger(move.axis) || move.axis < 0 || move.axis > 2 ||
                !Number.isInteger(move.layer) || move.layer < 0 || move.layer >= N ||
                (move.dir !== 1 && move.dir !== -1)) throw new Error('RCube returned an invalid scramble move');
            return move;
          });
          this.phase='native-scramble-installing';
          if (this.mode === 'cubie') this.buildCube(N);
          clearScrambleHistory(this,true);
          this.lastScramble = nextScramble;
          this.lab.set_size(N);
          this.lab.reset();
          for (const m of this.lastScramble){
            if (this.mode === 'cubie') this.applyInstant(m);
            this.lab.apply_design_move(m.axis,m.layer,m.dir);
          }
          if (this.lab.is_solved()) throw new Error('RCube returned a solved scramble');
          if (this.mode === 'texture') syncTextureFromLab(this);
          this.scrambleMoveCount = Number(result.moveCount) || this.lastScramble.length;
          this.queue=[]; this.activeMove=null;
          this.movesDone=this.scrambleMoveCount; this.totalMoves=this.scrambleMoveCount;
          this.solveProgress=0; this.phase='idle'; this.busy=false; this.scrambled=true; this.hasSolution=false;
          if (this.setSolvedPct) this.setSolvedPct(0);
          if (this.resetLanes) this.resetLanes();
          if (this.ui && this.ui.status) this.ui.status.textContent='Scrambled with RCube — ready to solve';
          if (this.ui && this.count) this.ui.count.style.display='none';
          if (this.ui && this.move) this.ui.move.style.display='none';
          if (this.syncControls) this.syncControls();
          if (this._refreshCustomScramble) this._refreshCustomScramble(this);
        }).catch((error)=>{
          if (this._nativeScrambleJob !== job) return;
          if (this.phase !== 'native-scramble-pending'){
            this.resetSolved(true);
            clearScrambleHistory(this,true);
          }
          this.phase='idle'; this.busy=false;
          if (this.ui && this.ui.status) this.ui.status.textContent='RCube scramble failed: '+String(error);
          if (this.syncControls) this.syncControls();
        });
        return;
      }
      if (this.mode !== 'cubie') return origScramble();   // browser-only large cubes keep the design path
      this.resetSolved(true);
      clearScrambleHistory(this,true);
      // 2×2/3×3 use outer turns. Supported 4×4+ cubes use standard contiguous
      // wide turns from either face, mixing inner layers while staying inside the
      // replay corpus exercised by the deterministic reduction solver.
      const solvable = (N <= SOLVE_MAX_N) && !!this.lab;
      // Keep generated reduction scrambles within the tested 20 turns per layer.
      const depth = solvable
        ? Math.min(this.scrambleDepth, scrambleDepthLimit(N))
        : this.scrambleDepth;
      this.lastScramble = [];
      let prev = -1;
      for (let i=0;i<depth;i++){
        // Adjacent turns never share an axis, avoiding trivial cancellations and
        // making every generated challenge a stronger, independently random state.
        let axis = prev < 0 ? secureBelow(3) : secureBelow(2);
        if (prev >= 0 && axis >= prev) axis++;
        prev = axis;
        const dir = secureBelow(2) ? 1 : -1;
        if (solvable && N >= 4){
          const width = 1 + secureBelow(Math.max(1, Math.floor(N/2)));
          const start = secureBelow(2) ? N-width : 0;
          for (let layer=start; layer<start+width; layer++) this.lastScramble.push({axis, layer, dir});
        } else {
          const layer = (N <= 3) ? (secureBelow(2) ? N-1 : 0) : secureBelow(N);
          this.lastScramble.push({axis, layer, dir});
        }
      }
      this.scrambleMoveCount = depth;
      // Apply the whole scramble instantly — fast at any depth, no stuck queue.
      for (const m of this.lastScramble) this.applyInstant(m);
      // Mirror into the solver's cube only when it can actually solve it (N<=SOLVE_MAX_N).
      if (solvable){ this.lab.reset(); for (const m of this.lastScramble) this.lab.apply_design_move(m.axis, m.layer, m.dir); }
      this.queue = []; this.activeMove = null;
      this.movesDone = depth; this.totalMoves = depth; this.solveProgress = 0;
      this.phase = 'idle'; this.busy = false; this.scrambled = true; this.hasSolution = false;
      if (this.setSolvedPct) this.setSolvedPct(0);
      if (this.resetLanes) this.resetLanes();
      if (this.ui && this.ui.status) this.ui.status.textContent = 'Scrambled — ready to solve';
      if (this.ui && this.ui.count) this.ui.count.style.display = 'none';
      if (this.ui && this.ui.move) this.ui.move.style.display = 'none';
      if (this.syncControls) this.syncControls();
      if (this._refreshCustomScramble) this._refreshCustomScramble(this);
    };

    // A user can click Solve during the brief async WASM boot window, when the
    // authored scramble method is still installed. Reconstruct that exact target
    // state in CubeLab before any post-wire solve reads sticker colours.
    function syncLabFromVisibleScramble(self){
      if (!self.lab) return;
      self.lab.set_size(self.n);
      self.lab.reset();
      if (self.scrambled) (self.lastScramble||[]).forEach(function(m){ self.lab.apply_design_move(m.axis, m.layer, m.dir); });
    }
    syncLabFromVisibleScramble(inst);

    inst.finishLanes = function(){
      const winnerKey = KEYS[this.realWinner] || 'det';
      // Use the face-turn (HTM) count, not the half-turn-expanded animation list
      // length, so the lane agrees with the proof box and the README.
      var moves = (this.realMoveCount != null) ? this.realMoveCount : (this.lastSolution||[]).length;
      if (isNativeWinner(this.realWinner) && this.mode !== 'texture'){
        var laneKey = winnerKey;
        var lane = this.root.querySelector('[data-lane="'+laneKey+'"]');
        if (lane){
          var fill = lane.querySelector('[data-fill]');
          var pct = lane.querySelector('[data-pct2]');
          var stat = lane.querySelector('[data-stat]');
          var star = lane.querySelector('[data-star]');
          var verificationLabel = isTrustedResult(this) ? 'unverified' : 'verified';
          var replayDone = this.movesDone || this.totalMoves || 0;
          var replayTotal = this.totalMoves || replayDone;
          if (fill) fill.style.width = '100%';
          if (pct){ pct.textContent = '100%'; pct.style.color = '#1BA64B'; }
          if (stat) stat.textContent = verificationLabel+' · replay '+replayDone.toLocaleString()+' / '+replayTotal.toLocaleString();
          if (star) star.style.display = 'inline';
        }
        return;
      }
      lanesUpdate(this, this.realLanes || [], winnerKey, moves);
    };

    // The solution panel must show the standard face-turn notation (e.g. "U2",
    // "R'"), not the half-turn-expanded animation list ("U U", "R'"). The solver
    // returns that as res.notation; render the panel and clipboard from it so the
    // count and moves match the lane, the proof box and the README.
    var origShowSolution = inst.showSolution ? inst.showSolution.bind(inst) : null;
    if (origShowSolution) inst.showSolution = function(){
      if (this.mode !== 'texture' && this.realNotation && this.realNotation.length && this.ui && this.ui.solCount && this.ui.solChips){
        this.ui.solCount.textContent = this.realNotation.length;
        this.ui.solChips.innerHTML = '';
        this.realNotation.forEach((function(txt){
          var s = document.createElement('span');
          s.textContent = txt;
          s.style.cssText = "font-family:'JetBrains Mono',monospace;font-size:11.5px;padding:3px 7px;background:#F4F3EF;border-radius:6px;color:#3a3933;";
          this.ui.solChips.appendChild(s);
        }).bind(this));
      } else {
        origShowSolution();
      }
      var time = this.root.querySelector('[data-sol-time]');
      var winnerId = this.realWinner;
      var winnerResult = (this.realLanes || []).find(function(lane){ return lane.id === winnerId; });
      var solutionElapsed = winnerResult && Number.isFinite(Number(winnerResult.elapsedMs)) && Number(winnerResult.elapsedMs) > 0
        ? Number(winnerResult.elapsedMs)
        : (Number.isFinite(Number(this._resultElapsedMs)) && Number(this._resultElapsedMs) > 0
          ? Number(this._resultElapsedMs)
          : this._solveElapsedMs);
      if (time) time.textContent = solutionElapsed > 0 ? elapsedLabel(solutionElapsed) : '';
    };
    var origCopyPath = inst.copyPath ? inst.copyPath.bind(inst) : null;
    if (origCopyPath) inst.copyPath = function(){
      if (this.realNotation && this.realNotation.length){
        var txt = this.realNotation.join(' ');
        try { if (navigator.clipboard) navigator.clipboard.writeText(txt); } catch (e) {}
        var btn = this.q && this.q('[data-copy]');
        if (btn){ var o = btn.innerHTML; btn.innerHTML = '<span style="font-size:12px;color:#1BA64B;">Copied ✓</span>'; setTimeout(function(){ btn.innerHTML = o; }, 1400); }
        return;
      }
      if (this.mode==='texture'&&isNativeWinner(this.realWinner)&&this.hasSolution){
        if(this.ui&&this.ui.status)this.ui.status.textContent=(isTrustedResult(this)?'The move sequence was replayed without an independent check; ':'The verified move sequence was replayed; ')+'notation is omitted for this large cube.';
        return;
      }
      return origCopyPath();
    };

    function nativeCore(){
      return globalThis.__TAURI__ && globalThis.__TAURI__.core && globalThis.__TAURI__.core.invoke
        ? globalThis.__TAURI__.core : null;
    }
    function hasNativeReduction(self){ return !!nativeCore() && (self.n||0) >= 4 && (self.n||0) <= SOLVE_MAX_N; }
    function solveRequestToken(){
      if (globalThis.crypto && typeof globalThis.crypto.randomUUID === 'function') return globalThis.crypto.randomUUID();
      var parts=[]; for(var i=0;i<4;i++) parts.push(secureBelow(0x100000000).toString(16).padStart(8,'0'));
      return Date.now().toString(16)+'-'+parts.join('');
    }
    function elapsedLabel(ms){
      var totalSeconds = Math.max(0, ms / 1000);
      function formatSeconds(seconds){
        var decimals = seconds < 1 ? 2 : seconds < 10 ? 1 : 0;
        var rounded = Number(seconds.toFixed(decimals));
        return { value:rounded, text:rounded.toFixed(decimals) + 's' };
      }
      if (totalSeconds < 60){
        var shortTime = formatSeconds(totalSeconds);
        if (shortTime.value < 60) return shortTime.text;
      }
      var minutes = Math.floor(totalSeconds / 60);
      var remainingSeconds = Math.round(totalSeconds - minutes * 60);
      if (remainingSeconds >= 60){ minutes++; remainingSeconds = 0; }
      return minutes + 'm ' + remainingSeconds + 's';
    }
    function refreshSolveActivity(self){
      if (!self._solvePending) return;
      var elapsed = performance.now() - (self._solveStartedAt || performance.now());
      self._solveElapsedMs = elapsed;
      var streamedReady = !!(self._streamTextureSolve && self._textureMoveStream && self._textureMoveStream.ready);
      var pickedSolver = self._streamTextureSolve ? selectedNativeSolver(self) : self._solveDispatch === 'native' ? currentSolver(self) : '';
      var engine = self._solveDispatch === 'native' ?
                     (pickedSolver === 'gullicube' ? 'Gullicube' : pickedSolver === 'competition' || pickedSolver === 'competition_fastest' ? 'RCube + Gullicube' : 'RCube') :
                   self._solveDispatch === 'worker' ? 'WASM solver' : 'Solver';
      var streamedReady = !!(self._streamTextureSolve && self._textureMoveStream && self._textureMoveStream.ready);
      var estimatedProgress = !streamedReady && (self._solveDispatch === 'native' || self._solveDispatch === 'worker') &&
        Number.isFinite(self._nativeSolveProgress) ? self._nativeSolveProgress : null;
      var progressLabel = self.root.querySelector('[data-native-solve-progress]');
      if (streamedReady && progressLabel) progressLabel.textContent = 'Winner';
      var estimateName = self._solveDispatch === 'native' ? (pickedSolver === 'gullicube' ? 'Gullicube' : pickedSolver === 'competition' || pickedSolver === 'competition_fastest' ? 'RCube + Gullicube' : 'RCube') : 'WASM reduction';
      var statusKey = engine+':'+self.n+':'+(estimatedProgress === null ? 'active' : estimatedProgress);
      if (self.ui && self.ui.status && self._solveStatusKey !== statusKey){
        self._solveStatusKey = statusKey;
        var estimateLabel = estimatedProgress === null ? '' : ' · estimated ' + estimatedProgress + '%';
        self.ui.status.textContent = engine + ': ' + self.n + '×' + self.n + estimateLabel + ' · Cancel available';
      }
      var travel = self.reducedMotion ? 0 : ((Math.floor(elapsed/500)%4) * 80);
      solveLaneKeys(self).forEach(function(laneKey){
      var laneName = (pickedSolver === 'competition' || pickedSolver === 'competition_fastest')
        ? (laneKey === 'beam' ? 'Gullicube' : 'RCube')
        : estimateName;
      var estimatedProgress = (self._laneSolveProgress && Number.isFinite(self._laneSolveProgress[laneKey]))
        ? self._laneSolveProgress[laneKey]
        : ((self._solveDispatch === 'native' || self._solveDispatch === 'worker') && Number.isFinite(self._nativeSolveProgress) ? self._nativeSolveProgress : null);
      var laneElapsed = self._laneSolveElapsedMs && Number.isFinite(self._laneSolveElapsedMs[laneKey])
        ? self._laneSolveElapsedMs[laneKey] : elapsed;
      var lane = self.root.querySelector('[data-lane="'+laneKey+'"]');
      if (lane){
        var stat=lane.querySelector('[data-stat]'), fill=lane.querySelector('[data-fill]'), pct=lane.querySelector('[data-pct2]');
        if (streamedReady && laneKey === 'det'){
            lane.setAttribute('aria-valuenow','100'); lane.setAttribute('aria-valuetext','RCube winner; exact replay in progress');
            if (stat){
              stat.textContent = self._textureMoveStream.complete
                ? 'Replaying '+(isTrustedResult(self)?'unverified':'verified')+' solution · '+(self.movesDone||0).toLocaleString()+' / '+(self.totalMoves||0).toLocaleString()
                : 'RCube winner · replaying '+(self._textureMoveStream.count||0).toLocaleString()+' exact moves received';
            }
          if (pct){ pct.textContent='100%'; pct.style.color='#1BA64B'; }
          if (fill){ fill.style.width='100%'; fill.style.opacity='1'; fill.style.transform='none'; fill.style.transition='none'; }
          return;
        }
        if (streamedReady && laneKey === 'beam'){
          if (!self._stoppedLaneStates) self._stoppedLaneStates = {};
          if (!self._stoppedLaneStates.beam){
            self._stoppedLaneStates.beam = {
              percent: 0,
              elapsedMs: elapsed
            };
          }
        }
        var stoppedState = self._stoppedLaneStates && self._stoppedLaneStates[laneKey];
        if (stoppedState){
          var stoppedLabel = laneName + ' stopped at ' + stoppedState.percent + '% · elapsed ' + elapsedLabel(stoppedState.elapsedMs);
          lane.setAttribute('aria-valuenow', String(stoppedState.percent));
          lane.setAttribute('aria-valuetext', stoppedLabel);
          if (stat) stat.textContent = stoppedLabel;
          if (pct){ pct.textContent = stoppedState.percent + '%'; pct.style.color = ''; }
          if (fill){ fill.style.width = stoppedState.percent + '%'; fill.style.opacity='1'; fill.style.transform='none'; fill.style.transition='none'; }
          return;
        }
        if (estimatedProgress === null){
          lane.removeAttribute('aria-valuenow'); lane.setAttribute('aria-valuetext','Solver active');
          if (stat) stat.textContent = 'working from sticker state · ' + elapsedLabel(laneElapsed);
          if (pct){ pct.textContent = 'LIVE'; pct.style.color = '#1573E6'; }
          if (fill){ fill.style.width='28%'; fill.style.opacity='0.65'; fill.style.transform='translateX('+travel+'%)'; fill.style.transition='transform .5s linear'; }
        } else {
          lane.setAttribute('aria-valuenow', String(estimatedProgress));
          lane.setAttribute('aria-valuetext', laneName + ' estimated solve progress ' + estimatedProgress + '%');
          if (stat) stat.textContent = laneName + ' estimate · ' + estimatedProgress + '% · elapsed ' + elapsedLabel(laneElapsed);
          if (pct){ pct.textContent = estimatedProgress + '%'; pct.style.color = '#1573E6'; }
          if (fill){ fill.style.width=estimatedProgress+'%'; fill.style.opacity='1'; fill.style.transform='none'; fill.style.transition='width .25s linear'; }
        }
      }
      });
      var progress=self.root.querySelector('[data-progress]');
      if (progress){
        if (streamedReady){
          progress.setAttribute('aria-valuenow','100'); progress.setAttribute('aria-valuetext','RCube winner; exact replay in progress');
          progress.style.width='100%'; progress.style.transform='none'; progress.style.transition='width .12s linear';
        } else if (estimatedProgress === null){
          if (progress.parentElement) progress.parentElement.style.overflow='hidden';
          progress.removeAttribute('aria-valuenow'); progress.setAttribute('aria-valuetext','Solver active');
          progress.style.width='28%'; progress.style.transform='translateX('+travel+'%)'; progress.style.transition='transform .5s linear';
        } else {
          progress.setAttribute('aria-valuenow', String(estimatedProgress));
          progress.setAttribute('aria-valuetext', estimateName + ' estimated solve progress ' + estimatedProgress + '%');
          progress.style.width=estimatedProgress+'%'; progress.style.transform='none'; progress.style.transition='width .25s linear';
        }
      }
      if (self._textureMoveStream && self._textureMoveStream.ready &&
          self.ui && self.ui.status){
        if (!self._textureMoveStream.complete){
          self.ui.status.textContent = 'RCube is the winner — exact replay moves are being reconstructed';
        } else {
          self.ui.status.textContent = 'Replaying ' + (isTrustedResult(self)?'':'verified ') + 'RCube solution';
        }
      }
    }
    // Lanes that show live progress: the selected native engine(s) only.
    function solveLaneKeys(self){
      if (self._streamTextureSolve){
        var streamedPick = selectedNativeSolver(self);
        return streamedPick === 'competition' || streamedPick === 'competition_fastest' ? ['det','beam'] : ['det'];
      }
      var pick = self._solveDispatch === 'native' ? currentSolver(self) : 'rcube';
      return pick === 'gullicube' ? ['beam'] : pick === 'competition' ? ['det','beam'] : ['det'];
    }
    function updateNativeSolveProgress(self, requestToken, payload){
      if (!self._solvePending || (self._solveDispatch !== 'native' && self._solveDispatch !== 'worker') ||
          self._solveRequestToken !== requestToken || !payload ||
          !Number.isFinite(payload.percent)) return;
      if (Number.isFinite(payload.handoffElapsedMs)){
        self._handoffElapsedMs = Math.max(0, payload.handoffElapsedMs);
        var solutionTime = self.root.querySelector('[data-sol-time]');
        if (solutionTime) solutionTime.textContent = elapsedLabel(self._handoffElapsedMs);
      }
      if (!self._streamRcubeProgress) self._streamRcubeProgress = 0;
      if (self._textureMoveStream && self._textureMoveStream.ready){
        self._nativeSolveProgress = 100;
        self._streamRcubeProgress = 100;
        if (!self._laneSolveProgress) self._laneSolveProgress = {};
        self._laneSolveProgress.det = 100;
        return refreshSolveActivity(self);
      }
      var reportedProgress;
      if (self._textureMoveStream && Number.isFinite(payload.rcube)){
        reportedProgress = payload.rcube;
        if (reportedProgress <= 0 && self._streamRcubeProgress > 0) return;
      } else {
        reportedProgress = payload.percent;
      }
      reportedProgress = Math.max(0, Math.min(100, Math.round(reportedProgress * 10) / 10));
      self._streamRcubeProgress = self._textureMoveStream
        ? Math.max(self._streamRcubeProgress, reportedProgress)
        : reportedProgress;
      self._nativeSolveProgress = Number.isFinite(self._nativeSolveProgress)
        ? Math.max(self._nativeSolveProgress, self._streamRcubeProgress)
        : reportedProgress;
      if (!self._laneSolveProgress) self._laneSolveProgress = {};
      if (Number.isFinite(payload.rcube)) {
        var rcubeProgress = Math.max(0, Math.min(100, Math.round(payload.rcube * 10) / 10));
        self._laneSolveProgress.det = Number.isFinite(self._laneSolveProgress.det)
          ? Math.max(self._laneSolveProgress.det, rcubeProgress)
          : rcubeProgress;
      } else {
        self._laneSolveProgress.det = self._nativeSolveProgress;
      }
      if (Number.isFinite(payload.gullicube)) {
        self._laneSolveProgress.beam = Math.max(0, Math.min(100, Math.round(payload.gullicube * 10) / 10));
      } else if (selectedNativeSolver(self) === 'gullicube') {
        self._laneSolveProgress.beam = self._nativeSolveProgress;
      }
      if (!self._laneSolveElapsedMs) self._laneSolveElapsedMs = {};
      var elapsed = performance.now() - (self._solveStartedAt || performance.now());
      if (!self._frozenLaneElapsedMs) self._frozenLaneElapsedMs = {};
      if (!Number.isFinite(Number(self._frozenLaneElapsedMs.det)) &&
          ((payload.ready && Number.isFinite(payload.rcube)) ||
           (Number.isFinite(payload.rcube) && payload.rcube >= 100))){
        self._frozenLaneElapsedMs.det = elapsed;
      }
      if (!Number.isFinite(Number(self._frozenLaneElapsedMs.beam)) &&
          Number.isFinite(payload.gullicube) && payload.gullicube >= 100){
        self._frozenLaneElapsedMs.beam = elapsed;
      }
      if (payload.stopped && typeof payload.stopped.id === 'string') {
        var stoppedLaneKey = KEYS[payload.stopped.id];
        var stoppedPercent = Number(payload.stopped.percent);
        if (stoppedLaneKey && Number.isFinite(stoppedPercent)) {
          var stoppedElapsed = Number(payload.stopped.elapsedMs);
          if (!Number.isFinite(stoppedElapsed) || stoppedElapsed <= 0) stoppedElapsed = elapsed;
          stoppedPercent = Math.max(0, Math.min(100, Math.round(stoppedPercent)));
          if (!self._stoppedLaneStates) self._stoppedLaneStates = {};
          if (!self._stoppedLaneStates[stoppedLaneKey]){
            self._stoppedLaneStates[stoppedLaneKey] = {
              percent: stoppedPercent,
              elapsedMs: stoppedElapsed
            };
            self._laneSolveProgress[stoppedLaneKey] = stoppedPercent;
            self._laneSolveElapsedMs[stoppedLaneKey] = stoppedElapsed;
          }
        }
      }
      ['det','beam'].forEach(function(key){
        if (self._laneSolveProgress[key] >= 100 && !Number.isFinite(self._laneSolveElapsedMs[key])){
          self._laneSolveElapsedMs[key] = elapsed;
        }
      });
      var progressLabel = self.root.querySelector('[data-native-solve-progress]');
      if (progressLabel) progressLabel.textContent = self._textureMoveStream && self._textureMoveStream.ready
        ? 'Winner' : self._nativeSolveProgress + '%';
      if (self.setSolvedPct && !(self._textureMoveStream && self._textureMoveStream.ready))
        self.setSolvedPct(self._nativeSolveProgress / 100);
      refreshSolveActivity(self);
    }
    function startSolveActivity(self){
      self._solveStartedAt = performance.now();
      self._nativeSolveProgress = null;
      self._handoffElapsedMs = null;
      self._postprocessingScrollTriggered = false;
      self._streamRcubeProgress = 0;
      self._textureMoveStream = null;
      self._streamTextureSolve = null;
      self._laneSolveProgress = null;
      self._laneSolveElapsedMs = {};
      self._frozenLaneElapsedMs = {};
      self._stoppedLaneStates = {};
      clearInterval(self._solveHeartbeat);
      refreshSolveActivity(self);
      self._solveHeartbeat = setInterval(function(){ refreshSolveActivity(self); }, 500);
    }
    function refreshReplayActivity(self){
      if (self._replayStartedAt == null) return;
      if (!self.busy || self.phase !== 'solving' ||
          (self._solvePending && !(self._streamTextureSolve && self._textureMoveStream && self._textureMoveStream.started))){
        updateReplayActivity(self);
        return;
      }
      var elapsed = performance.now() - self._replayStartedAt;
      self._replayElapsedLabel = elapsedLabel(elapsed);
      if (self.mode === 'texture'){
        var stat = self.root.querySelector('[data-lane="' + (self.realWinner === 'gullicube' ? 'beam' : 'det') + '"] [data-stat]');
        if (stat) stat.textContent = self._streamTextureSolve && self._textureMoveStream && !self._textureMoveStream.complete
          ? 'postprocessing · replay ' + (self.movesDone||0).toLocaleString() + ' / ' + (self.totalMoves||0).toLocaleString()
          : 'Solved · '+(isTrustedResult(self)?'unverified':'verified')+' · replay '+(self.movesDone||0).toLocaleString()+' / '+(self.totalMoves||0).toLocaleString();
      } else {
        var laneKey = self.realWinner === 'gullicube' ? 'beam' : 'det';
        var lane = self.root.querySelector('[data-lane="'+laneKey+'"]');
        if (lane){
          var fill = lane.querySelector('[data-fill]');
          var pct = lane.querySelector('[data-pct2]');
          var stat = lane.querySelector('[data-stat]');
          var replayDone = self.movesDone || 0;
          var replayTotal = self.totalMoves || replayDone;
          // The lane stays frozen at the solved result; only the stat text tracks the replay.
          if (stat) stat.textContent = (isTrustedResult(self)?'unverified':'verified')+' · replay '+replayDone.toLocaleString()+' / '+replayTotal.toLocaleString();
        }
      }
    }
    function updateReplayActivity(self){
      var streamingReplay = self._streamTextureSolve && self._textureMoveStream && self._textureMoveStream.started;
      var replaying = self.busy && self.phase === 'solving' && (!self._solvePending || streamingReplay);
      if (replaying){
        if (self._replayStartedAt == null){
          self._replayStartedAt = performance.now();
          var st = self.ui && self.ui.status;
          if (st){
            var timer = self.root.querySelector('[data-replay-timer]');
            if (!timer){
              timer = document.createElement('span');
              timer.setAttribute('data-replay-timer', '');
              timer.setAttribute('aria-hidden', 'true');
              timer.style.cssText = 'font-size:12.5px;color:#6E6A61;margin-left:8px;font-variant-numeric:tabular-nums;';
              st.insertAdjacentElement('afterend', timer);
            }
            timer.style.display = '';
            clearInterval(self._replayTimerTick);
            var tick = function(){ if (self._replayStartedAt != null) timer.textContent = '· ' + elapsedLabel(performance.now() - self._replayStartedAt); };
            tick();
            self._replayTimerTick = setInterval(tick, 100);
          }
          clearInterval(self._replayHeartbeat);
          refreshReplayActivity(self);
          self._replayHeartbeat = setInterval(function(){ refreshReplayActivity(self); }, 500);
        }
      } else if (self._replayStartedAt != null){
        clearInterval(self._replayHeartbeat);
        clearInterval(self._replayTimerTick);
        var timerEl = self.root.querySelector('[data-replay-timer]');
        if (timerEl){ timerEl.textContent = ''; timerEl.style.display = 'none'; }
        self._replayHeartbeat = null;
        self._replayStartedAt = null;
        self._replayElapsedLabel = null;
      }
    }
    function stopSolveActivity(self){
      clearInterval(self._solveHeartbeat);
      self._solveHeartbeat = null;
      self._nativeSolveProgress = null;
      self._solveElapsedMs = self._solveStartedAt ? performance.now() - self._solveStartedAt : 0;
      if (!self._laneSolveElapsedMs) self._laneSolveElapsedMs = {};
      ['det','beam'].forEach(function(key){
        if (!Number.isFinite(self._laneSolveElapsedMs[key]) &&
            self._frozenLaneElapsedMs && Number.isFinite(Number(self._frozenLaneElapsedMs[key]))){
          self._laneSolveElapsedMs[key] = Number(self._frozenLaneElapsedMs[key]);
        }
      });
      self._solveStatusKey = null;
      ['det','beam'].forEach(function(k){
        var lane=self.root.querySelector('[data-lane="'+k+'"]');
        if (lane){ lane.removeAttribute('aria-valuetext'); var fill=lane.querySelector('[data-fill]'); if(fill){ fill.style.opacity='1'; fill.style.transform='none'; } }
      });
      var progress=self.root.querySelector('[data-progress]');
      if (progress){ progress.removeAttribute('aria-valuetext'); progress.style.transform='none'; progress.style.transition='width .12s linear'; progress.style.width='0%'; progress.setAttribute('aria-valuenow','0'); }
    }
    // The native solver returns raw bytes: tag 0 = UTF-8 JSON, tag 1 = packed
    // large-cube result (u32 moveCount, u32 packedCount, then packed u32 moves).
    // onSolveResult expects a JSON string or an already-built result object.
    function decodeNativeSolveResult(raw){
      var bytes = raw instanceof ArrayBuffer ? new Uint8Array(raw) : (ArrayBuffer.isView(raw) ? new Uint8Array(raw.buffer, raw.byteOffset, raw.byteLength) : null);
      if (!bytes) return raw;
      if (bytes[0] === 0) return new TextDecoder().decode(bytes.subarray(1));
      var view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
      var moveCount = view.getUint32(1, true), packedCount = view.getUint32(5, true);
      var packed = new Uint32Array(packedCount);
      new Uint8Array(packed.buffer).set(bytes.subarray(9, 9 + packedCount * 4));
      var meta = null, metaStart = 9 + packedCount * 4;
      if (bytes.length > metaStart){
        try { meta = JSON.parse(new TextDecoder().decode(bytes.subarray(metaStart))); } catch(e){ meta = null; }
      }
      var winner = (meta && meta.winner) || 'rcube';
      return {
        found:true, solvedByRcube:winner==='rcube', compactMoves:true, winner:winner, moveCount:moveCount,
        moves:packed, notation:[],
        elapsedMs: meta ? meta.elapsedMs : undefined,
        lanes:(meta&&meta.lanes)||[{id:'rcube',pct:100,moveCount:moveCount,label:'RCube center and edge reduction',solved:true}]
      };
    }
    function currentSolver(self){ var s=self.root.querySelector('[data-solver-select]'); return s&&s.value||'rcube'; }
    function selectedNativeSolver(self){
      if (currentSolver(self)!=='competition') return currentSolver(self);
      var selected=self.root.querySelector('[data-competition-mode]:checked');
      return selected&&selected.value==='fastest'?'competition_fastest':'competition';
    }
    function gullicubeFastMode(self){
      var selected=self.root.querySelector('[data-gullicube-fast]');
      return !!(selected && selected.checked);
    }
    function markStreamedRcubeWinner(self, stream, complete){
      self.realWinner = 'rcube';
      self.realMoveCount = stream.count;
      self.realLanes = [{id:'rcube',pct:100,moveCount:stream.count,
        label:complete?'RCube center and edge reduction':'exact replay in progress',solved:true}];
      var lane=self.root.querySelector('[data-lane="det"]');
      if (lane){
        var fill=lane.querySelector('[data-fill]'), pct=lane.querySelector('[data-pct2]'),
            stat=lane.querySelector('[data-stat]'), star=lane.querySelector('[data-star]');
        if(fill) fill.style.width='100%';
        if(pct){ pct.textContent='100%'; pct.style.color='#1BA64B'; }
        if(stat) stat.textContent=complete
          ? 'RCube solved · '+stream.count.toLocaleString()+' replay moves'
          : 'RCube winner · replaying '+stream.count.toLocaleString()+' exact moves received';
        if(star) star.style.display='inline';
      }
    }
    function startStreamedTextureReplay(self, stream){
      if (stream.started || !stream.ready) return;
      stream.started = true;
      if (!self._postprocessingScrollTriggered){
        self._postprocessingScrollTriggered = true;
        if (self.scrollToTopOnAndroid) self.scrollToTopOnAndroid();
      }
      self._textureReplayMoves = stream;
      self._textureReplayIndex = 0;
      self._textureReplayTurnsLeft = 0;
      self.movesDone = 0;
      self.totalMoves = stream.count;
      self.texProg = 0;
      self._textureDrawBucket = -1;
      self.phase = 'solving';
      self.busy = true;
      self.scrambled = true;
      if (self.setReplayPct) self.setReplayPct(0);
      markStreamedRcubeWinner(self, stream, false);
      if (self.ui && self.ui.status) self.ui.status.textContent = 'RCube is the winner — replaying while exact moves are reconstructed';
      if (self.ui && self.ui.count) self.ui.count.style.display = 'inline-block';
      if (self.syncControls) self.syncControls();
    }
    function failStreamedTextureSolve(self, requestToken, error){
      if (self._solveRequestToken !== requestToken) return;
      stopSolveActivity(self);
      self._solvePending = false;
      self._solveRequestToken = null;
      self._solveDispatch = null;
      self._streamTextureSolve = null;
      self._textureMoveStream = null;
      self._textureReplayMoves = null;
      self.movesDone = 0;
      self.totalMoves = 0;
      self.busy = false;
      self.phase = 'idle';
      try { rebuildFromScrambleHistory(self); } catch(e){}
      self._lastSolveTelemetry = { n:self.n, elapsedMs:self._solveElapsedMs||0, verified:false, error:error };
      showCancel(self, false);
      if (self.ui && self.ui.count) self.ui.count.style.display = 'none';
      if (self.ui && self.ui.status) self.ui.status.textContent = 'RCube streamed solve failed — ' + error;
      if (self.syncControls) self.syncControls();
    }
    function finishStreamedTextureSolve(self, requestToken, payload){
      if (self._solveRequestToken !== requestToken || !self._textureMoveStream) return;
      var stream = self._textureMoveStream;
      if (Number(payload.moveCount) !== stream.count){
        failStreamedTextureSolve(self, requestToken, 'move stream was incomplete');
        return;
      }
      stream.length = stream.count;
      stream.ready = true;
      stream.complete = true;
      if (!stream.count){
        failStreamedTextureSolve(self, requestToken, 'RCube returned no moves');
        return;
      }
      startStreamedTextureReplay(self, stream);
      self.totalMoves = stream.count;
      self.realMoveCount = Number(payload.moveCount);
      self.realNotation = null;
      markStreamedRcubeWinner(self, stream, true);
      self.lastSolution = stream;
      self._lastSolveTelemetry = { n:self.n, elapsedMs:Number(payload.elapsedMs)||0, verified:false, trusted:true,
        moveCount:self.realMoveCount, winner:'rcube' };
      updateProof(self, self.scrambleMoveCount || (self.lastScramble||[]).length, self.realMoveCount);
      if (self.showSolution) self.showSolution();
      self._solvePending = false;
      self._solveRequestToken = null;
      self._solveDispatch = null;
      stopSolveActivity(self);
      showCancel(self, false);
      if (self.ui && self.ui.status) self.ui.status.textContent = 'RCube solved — replaying streamed solution';
      if (self.syncControls) self.syncControls();
    }
    function postNativeSolve(self){
      var core = nativeCore();
      if (!core || !self._solvePending || self._solveDispatch) return false;
      self._solveDispatch = 'native';
      showCancel(self, true);
      startSolveActivity(self);
      var jobId = self._solveJobId, requestToken = self._solveRequestToken;
      var colors = Array.from(self.lab.face_colors(self.n));
      var coreApi = window.__TAURI__ && window.__TAURI__.core;
      if (!coreApi || typeof coreApi.Channel !== 'function'){
        onSolveResult(self, {
          type:'result', jobId:jobId, ok:false,
          error:'Native RCube progress channel is unavailable'
        });
        return true;
      }
      var progressChannel = new coreApi.Channel();
      progressChannel.onmessage = function(payload){
        if (payload && payload.ready && self._textureMoveStream){
          self._textureMoveStream.ready = true;
          startStreamedTextureReplay(self, self._textureMoveStream);
        }
        updateNativeSolveProgress(self, requestToken, payload);
      };
      var streamedSolver = selectedNativeSolver(self);
      if (self.mode === 'texture' && self.n > CUBIE_RENDER_MAX &&
          (streamedSolver === 'rcube' || streamedSolver === 'competition_fastest')){
        var stream = { streamed:true, chunks:[], count:0, length:0, ready:false, complete:false, started:false };
        self._textureMoveStream = stream;
        self._streamTextureSolve = true;
        var movesChannel = new coreApi.Channel();
        movesChannel.onmessage = function(payload){
          if (!self._solvePending || self._solveRequestToken !== requestToken || !payload) return;
          if (payload.moves){
            var chunk = new Uint32Array(payload.moves);
            stream.chunks.push(chunk);
            stream.count += chunk.length;
            stream.length = stream.count;
            if (stream.started) markStreamedRcubeWinner(self, stream, false);
          }
          if (payload.ready) stream.ready = true;
          startStreamedTextureReplay(self, stream);
          if (payload.done) finishStreamedTextureSolve(self, requestToken, payload);
        };
        core.invoke('solve_stickers_stream', {
          requestToken:requestToken, n:self.n, colors:colors,
          solver:streamedSolver, gullicubeFast:gullicubeFastMode(self),
          onProgress:progressChannel, onMoves:movesChannel
        }).catch(function(error){
          failStreamedTextureSolve(self, requestToken, String(error));
        });
        return true;
      }
      core.invoke('solve_stickers', {
        requestToken:requestToken, n:self.n, colors:colors, solver:selectedNativeSolver(self),
        gullicubeFast:gullicubeFastMode(self), onProgress:progressChannel
      }).then(function(result){
        onSolveResult(self, { type:'result', jobId:jobId, ok:true, result:decodeNativeSolveResult(result) });
      }).catch(function(error){
        onSolveResult(self, { type:'result', jobId:jobId, ok:false, error:String(error) });
      });
      return true;
    }

    inst.solve = function(){
      if (this.busy || this._solvePending) return;
      // Fail closed if state is ever forced outside the active platform's verified
      // range. The product no longer offers an inverse-playback "visual solve".
      if ((this.mode !== 'cubie' && !hasNativeReduction(this)) || this.n > SOLVE_MAX_N || !this.lab){
        if (this.ui && this.ui.status) this.ui.status.textContent = 'This cube size is not supported by the solver';
        return;
      }
      // Solve must always do something. On a fresh / already-solved cube
      // (scrambled=false) it used to silently no-op; scramble first, then solve.
      if (!this.scrambled){ if (this.scramble) this.scramble(); if (!this.scrambled) return; }
      // Clear the previous solve's data; the verified result repopulates it.
      this.realNotation = null; this.realMoveCount = null;
      this._solveElapsedMs = 0;
      this._resultElapsedMs = 0;
      this._handoffElapsedMs = null;
      if (this.ui && this.ui.solCount) this.ui.solCount.textContent = '—';
      if (this.ui && this.ui.solTime) this.ui.solTime.textContent = '';
      // Real solve for every supported size. _solvePending (not busy) blocks
      // re-entry without letting the animation loop finish an empty queue.
      this._solvePending = true;
      this._solveDispatch = null;
      this._solveJobId = (this._solveJobId || 0) + 1;
      this._solveRequestToken = solveRequestToken();
      var solveJobId = this._solveJobId;
      var _sw = this;
      if (this.ui && this.ui.status) this.ui.status.textContent = 'Starting solver…';
      if (this.startLanes) this.startLanes();
      if (this.scrollToSolverLanesOnAndroid) this.scrollToSolverLanesOnAndroid();
      if (this.syncControls) this.syncControls();
      if (hasNativeReduction(this)){
        postNativeSolve(this);
      } else {
        var worker = ensureWorker(this);
        if (this._workerReady && worker){
          postWorkerSolve(this);
        } else if (!worker) {
          handleWorkerFailure(this);
        } else {
          showCancel(this, true);
          if (this.ui && this.ui.status) this.ui.status.textContent = 'Loading solver worker…';
          clearTimeout(this._workerLoadTimer);
          this._workerLoadTimer = setTimeout(function(){
            if (!_sw._solvePending || _sw._workerReady) return;
            handleWorkerFailure(_sw);
          }, 1500);
        }
      }
    };

    // ---- Web Worker solve plumbing (responsive + cancellable) ----
    function postWorkerSolve(self){
      if (!self._solvePending || self._solveDispatch || !self._workerReady || !self._worker) return;
      self._solveDispatch = 'worker';
      clearTimeout(self._workerLoadTimer);
      showCancel(self, true);
      startSolveActivity(self);
      // Send only the visible sticker state. The worker never receives the
      // scramble sequence, so its verified path cannot be a hidden inverse.
      var colors = self.lab.face_colors(self.n);
      self._worker.postMessage({ type:'solve', jobId:self._solveJobId, n:self.n, depth:self.scrambleDepth||6, colors:colors });
    }

    function handleWorkerFailure(self){
      clearTimeout(self._workerLoadTimer);
      self._workerReady = false;
      self._workerBroken = true;
      if (self._worker){ try { self._worker.terminate(); } catch(e){} }
      self._worker = null;
      if (!self._solvePending) return;
      self._solveDispatch = null;
      stopSolveActivity(self);
      self._lastSolveTelemetry = { n:self.n, elapsedMs:self._solveElapsedMs||0, verified:false, error:'Solver worker unavailable' };
      self._solvePending = false;
      self._solveRequestToken = null;
      self._solveDispatch = null;
      showCancel(self, false);
      if (self.ui && self.ui.status) self.ui.status.textContent = 'Solver worker unavailable — reduction was not run on the UI thread';
      if (self.syncControls) self.syncControls();
    }

    function ensureWorker(self){
      if (self._workerBroken) return null;
      if (self._worker) return self._worker;
      try {
        var w = new Worker('./solver-worker.js', { type:'module' });
        w.onmessage = function(e){
          if (self._worker !== w) return;
          var d = e.data || {};
          if (d.type === 'ready'){
            self._workerReady = true;
            postWorkerSolve(self);
            return;
          }
          if (d.type === 'error'){ handleWorkerFailure(self); return; }
          if (d.type === 'progress'){ updateNativeSolveProgress(self, self._solveRequestToken, d); return; }
          if (d.type === 'result'){ onSolveResult(self, d); }
        };
        w.onerror = function(){ if (self._worker === w) handleWorkerFailure(self); };
        self._worker = w;
      } catch(e){
        self._worker = null;
        handleWorkerFailure(self);
      }
      return self._worker;
    }
    // Stop an in-flight worker or native solve. Returns true when an operation
    // was pending.
    function abortPendingSolve(self){
      if (!self._solvePending) return false;
      var dispatch = self._solveDispatch, requestToken = self._solveRequestToken;
      clearTimeout(self._workerLoadTimer);
      stopSolveActivity(self);
      if (dispatch === 'native' && nativeCore()){
        nativeCore().invoke('cancel_solve', { requestToken:requestToken }).catch(function(){});
      }
      self._solvePending = false;
      self._solveRequestToken = null;
      self._solveDispatch = null;
      self._textureMoveStream = null;
      self._streamTextureSolve = null;
      self._solveJobId = (self._solveJobId || 0) + 1;
      var terminatedWorker = false;
      if (dispatch !== 'native' && self._worker){
        try { self._worker.terminate(); } catch(e){}
        self._worker = null; self._workerReady = false; terminatedWorker = true;
      }
      showCancel(self, false);
      if (terminatedWorker) ensureWorker(self);
      return true;
    }
    function onSolveResult(self, data){
      if (!self._solvePending || !data || data.jobId !== self._solveJobId) return;
      clearTimeout(self._workerLoadTimer);
      var elapsedMs = self._solveElapsedMs || 0;
      stopSolveActivity(self);
      self._solvePending = false;
      self._solveRequestToken = null;
      self._solveDispatch = null;
      showCancel(self, false);
      var res = null;
      if (data && data.ok){
        if (typeof data.result === 'string'){ try { res = JSON.parse(data.result); } catch(e){} }
        else res = data.result;
      }
      var compactTextureMoveList=!!(res&&res.compactMoves&&self.mode==='texture');
      var compactNativeTextureResult=!!(res&&res.solvedByRcube&&res.compactMoves&&self.mode==='texture');
      if (!res || !res.found || !res.moves || !res.moves.length){
        self._lastSolveTelemetry = { n:self.n, elapsedMs:elapsedMs, verified:false, error:(data && data.error) || 'No solution within budget' };
        if (self.ui && self.ui.status) self.ui.status.textContent = data && data.error
          ? ('Solver stopped: ' + data.error)
          : 'No solution within budget — lower the scramble depth';
        lanesUpdate(self, (res && res.lanes) || [], null, 0);
        if (self.syncControls) self.syncControls();
        return;
      }
      // Packed large-cube paths skip the duplicate CubeLab solved-state check.
      var targetAccepted=false;
      try {
        if (compactTextureMoveList){
          targetAccepted=true;
        } else {
          res.moves.forEach(function(m){ self.lab.apply_design_move(m.axis,m.layer,m.dir); });
          targetAccepted=self.lab.is_solved();
        }
      } catch(e){}
      if (!targetAccepted){
        rebuildFromScrambleHistory(self);
        self._lastSolveTelemetry={n:self.n,elapsedMs:elapsedMs,verified:false,error:'Returned path did not match the active cube state'};
        if(self.ui&&self.ui.status)self.ui.status.textContent='Solver result rejected — active state mismatch';
        if(self.syncControls)self.syncControls();
        return;
      }
      var textureReplayMoves = null;
      if (self.mode === 'texture') {
        var texN=self.n, totalTurns=0, validTexturePath=true;
        if (compactTextureMoveList){
          textureReplayMoves = res.moves;
          var packedMoves = res.moves;
          for (var ti=0, tl=packedMoves.length; ti<tl; ti++){
            var pv=packedMoves[ti], tt=((pv>>18)&7)-2, pa=(pv>>16)&3, pl=pv&0xFFFF;
            if (!(pa<=2&&pl<texN&&(tt===1||tt===-1||tt===2))){ validTexturePath=false; break; }
            totalTurns+=1;
          }
        } else {
          textureReplayMoves = res.moves.map(function(m){
            return {axis:m.axis,layer:m.layer,turns:Number.isInteger(m.turns)?m.turns:m.dir};
          });
          validTexturePath=textureReplayMoves.every(function(m){
            return Number.isInteger(m.axis)&&m.axis>=0&&m.axis<=2&&
              Number.isInteger(m.layer)&&m.layer>=0&&m.layer<texN&&
              Number.isInteger(m.turns)&&[-2,-1,1,2].indexOf(m.turns)>=0;
          });
          totalTurns=textureReplayMoves.reduce(function(total, m){
            var amount=((m.turns%4)+4)%4;
            return total+(amount===0?0:1);
          },0);
        }
        if(!validTexturePath){
          rebuildFromScrambleHistory(self);
          self._lastSolveTelemetry={n:self.n,elapsedMs:elapsedMs,verified:false,error:engineName(res.winner)+' returned an invalid replay path'};
          if(self.ui&&self.ui.status)self.ui.status.textContent='Solver result rejected — '+engineName(res.winner)+' returned an invalid replay path';
          if(self.syncControls)self.syncControls();
          return;
        }
        if(!compactNativeTextureResult&&!rebuildFromScrambleHistory(self)){
          self._lastSolveTelemetry={n:self.n,elapsedMs:elapsedMs,verified:false,error:'Could not restore the texture cube before replay'};
          if(self.ui&&self.ui.status)self.ui.status.textContent='Solver result rejected — could not restore cube for replay';
          if(self.syncControls)self.syncControls();
          return;
        }
      }
      ensureFastestLoserStatus(self, res, elapsedMs);
      self._lastSolveTelemetry = {
        n:self.n, elapsedMs:elapsedMs,
        verified:!compactTextureMoveList,
        trusted:compactTextureMoveList,
        moveCount:res.moveCount, winner:res.winner
      };
      self._resultElapsedMs = Number(res.elapsedMs) > 0
        ? Number(res.elapsedMs)
        : (elapsedMs > 0 ? elapsedMs : 0);
      if (isNativeWinner(res.winner) && res.lanes &&
          (res.lanes.length > 1 || res.lanes.some(function(lane){ return lane.stopped; }))){
        lanesUpdate(self, res.lanes, KEYS[res.winner] || 'det', res.moveCount);
      }
      self.realWinner = res.winner; self.realLanes = res.lanes || [];
      var winnerResult = self.realLanes.find(function(lane){ return lane.id === res.winner; });
      var solutionElapsedMs = winnerResult && Number.isFinite(Number(winnerResult.elapsedMs)) && Number(winnerResult.elapsedMs) > 0
        ? Number(winnerResult.elapsedMs)
        : (Number(res.elapsedMs) > 0 ? Number(res.elapsedMs) : elapsedMs);
      self._resultElapsedMs = solutionElapsedMs;
      var solutionTime = self.root.querySelector('[data-sol-time]');
      if (solutionTime) solutionTime.textContent = solutionElapsedMs > 0 ? elapsedLabel(solutionElapsedMs) : '';
      if (isNativeWinner(res.winner)){
        var winnerKey = KEYS[res.winner] || 'det';
        var winnerLane = self.root.querySelector('[data-lane="'+winnerKey+'"]');
        if (winnerLane){
          var winnerFill = winnerLane.querySelector('[data-fill]'), winnerPct = winnerLane.querySelector('[data-pct2]'),
              winnerStat = winnerLane.querySelector('[data-stat]'), winnerStar = winnerLane.querySelector('[data-star]');
          var winnerResult = self.realLanes.find(function(lane){ return lane.id === res.winner; });
          if (winnerFill) winnerFill.style.width = '100%';
          if (winnerPct){ winnerPct.textContent = '100%'; winnerPct.style.color = '#1BA64B'; }
          // Do not stamp a replay-time intermediate here. lanesUpdate() uses
          // the per-engine elapsedMs and finishLanes() preserves live replay
          // counts until the animation actually completes.
          if (winnerStar) winnerStar.style.display = 'inline';
        }
      }
      self.lastSolution = res.moves;
      // res.moveCount is the face-turn (HTM) count; res.moves is the half-turn-
      // expanded animation list. Keep the HTM count + notation for the lane/proof/
      // solution panel so all three agree (the panel must show U2, not "U U").
      self.realMoveCount = res.moveCount;
      self.realNotation = res.notation || null;
      updateProof(self, self.scrambleMoveCount || (self.lastScramble||[]).length, res.moveCount);
      self.queue = self.mode === 'texture' ? [] : res.moves.slice();   // fill the queue BEFORE claiming busy
      self.movesDone = 0;
      if (self.mode === 'texture') {
        self._textureReplayMoves = textureReplayMoves;
        self._textureReplayIndex = 0;
        self._textureReplayTurnsLeft = 0;
        self.totalMoves = totalTurns;
        self.texProg = 0;
        self._textureDrawBucket = -1;
      } else {
        self.totalMoves = self.queue.length;
      }
      self.phase = 'solving'; self.busy = true;
      if (self.showSolution) self.showSolution();
      if (self.ui && self.ui.status) self.ui.status.textContent = engineName(res.winner) + ' reports solved in ' + elapsedLabel(elapsedMs) + ' — replaying solution';
      if (!self._streamTextureSolve && self.scrollToTopOnAndroid) self.scrollToTopOnAndroid();
      if (self.ui && self.ui.count) self.ui.count.style.display = 'inline-block';
      if (self.syncControls) self.syncControls();
    }
    // Stop an in-flight solution *replay* (the visible, multi-second animation) and
    // put the cube back to its scrambled state so a cancel cleanly returns to
    // "ready to solve". This is what the user is actually watching when they hit
    // Cancel — the search itself finishes in ~100ms.
    function stopReplay(self){
      var animating = (self.busy && self.phase === 'solving') || (self.queue && self.queue.length);
      if (!animating) return false;
      if (self.activeMove && self.finalizeMove){ try { self.finalizeMove(); } catch(e){} }
      self.activeMove = null;
      self.queue = []; self.movesDone = 0; self.totalMoves = 0;
      self.phase = 'idle'; self.busy = false;
      self._textureReplayMoves = null;
      self._textureMoveStream = null;
      self._streamTextureSolve = null;
      self._textureReplayIndex = 0;
      self._textureReplayTurnsLeft = 0;
      // Rebuild both representations from the same history; a half-played
      // solution must never leave the mesh and Rust cube on different states.
      try { rebuildFromScrambleHistory(self); } catch(e){}
      self.hasSolution=false;
      if (self.ui && self.ui.move) self.ui.move.style.display = 'none';
      if (self.ui && self.ui.count) self.ui.count.style.display = 'none';
      return true;
    }
    function cancelSolve(self){
      var hadSearch = abortPendingSolve(self);   // stop an off-thread search, if any
      var hadReplay = stopReplay(self);          // stop the visible replay, if any
      if (!hadSearch && !hadReplay) return;      // nothing to cancel
      if (hadSearch) self._lastSolveTelemetry = { n:self.n, elapsedMs:self._solveElapsedMs||0, verified:false, error:'Solve cancelled' };
      if (self.resetLanes) self.resetLanes();
      if (self.ui && self.ui.status) self.ui.status.textContent = 'Solve cancelled — scramble or solve again';
      if (self.syncControls) self.syncControls();
    }
    // Single place for "what is locked while a solve runs". Everything except Cancel
    // and the turn speed is locked for the whole solve (search + replay). The base
    // refreshers (design syncControls, refreshCustomScramble) restore the idle state
    // each time and know nothing about solving; this runs after them and only adds locks.
    var LOCK_ONLY = '[data-act-scramble],[data-act-replay],[data-act-reset],[data-inc],[data-dec],' +
      '[data-nslider],[data-n-input],[data-turn-width],[data-turn-face],[data-turn-amount],[data-turn-undo],' +
      '[data-alg-input],[data-alg-apply],[data-alg-clear],[data-alg-use-solution],[data-copy]';
    var LOCK_OWNED = '[data-scramble],[data-solver-select],[data-competition-mode],[data-gullicube-fast]';
    function updateSolveButtons(self){
      var solving = !!self._solvePending || (self.busy && self.phase === 'solving');
      var locked = !!self.busy || !!self._solvePending;
      var solveBtn = self.root.querySelector('[data-onclick="onSolve"]');
      // Solve is greyed ONLY while a solve is in progress. Otherwise it stays
      // clickable even on a solved/fresh cube (it scrambles first), so it never
      // silently does nothing. This overrides the design's 'grey when unscrambled'.
      if (solveBtn){
        solveBtn.disabled = solving;
        solveBtn.setAttribute('aria-disabled', String(solving));
        solveBtn.style.opacity = solving ? '0.45' : '1';
        solveBtn.style.cursor = solving ? '' : 'pointer';
      }
      if (locked){
        self.root.querySelectorAll(LOCK_ONLY).forEach(function(el){
          el.disabled = true; el.setAttribute('aria-disabled','true');
          if (el.hasAttribute('data-act-scramble') || el.hasAttribute('data-act-replay') || el.hasAttribute('data-act-reset') ||
              el.hasAttribute('data-inc') || el.hasAttribute('data-dec')){ el.style.opacity = '.4'; }
        });
      }
      self.root.querySelectorAll(LOCK_OWNED).forEach(function(el){ el.disabled = solving; });
      var cb = self.root.querySelector('[data-cancel-solve]');
      if (cb){
        cb.disabled = !solving;
        cb.setAttribute('aria-disabled', String(!solving));
        cb.style.display = solving ? 'block' : 'none';
        cb.style.opacity = solving ? '1' : '0';
        cb.style.pointerEvents = solving ? 'auto' : 'none';
        cb.style.cursor = solving ? 'pointer' : 'default';
      }
    }
    // Kept for existing call sites — state is derived from _solvePending/busy.
    function showCancel(self){ updateSolveButtons(self); }
    // Re-sync the Solve/Cancel buttons on every UI state change the design makes.
    if (inst.syncControls){
      var origSyncC = inst.syncControls.bind(inst);
      inst.syncControls = function(){ origSyncC(); updateSolveButtons(this); updateReplayActivity(this); };
    }
    var origPhaseComplete = inst.onPhaseComplete.bind(inst);
    inst.onPhaseComplete = function(){
      var wasSolving = this.phase === 'solving';
      var replayStart = this._replayStartedAt;
      origPhaseComplete();
      // Show how long the replay animation took.
      var label = replayStart != null ? elapsedLabel(performance.now() - replayStart) : '';
      if (wasSolving && this.phase === 'idle' && this.hasSolution && label && this.ui && this.ui.status &&
          this.ui.status.textContent === 'Solved ✓') this.ui.status.textContent = 'Solved ✓ · ' + label;
    };
    var origUnmount = inst.componentWillUnmount ? inst.componentWillUnmount.bind(inst) : null;
    inst.componentWillUnmount = function(){
      clearTimeout(this._workerLoadTimer);
      clearInterval(this._solveHeartbeat);
      clearInterval(this._replayHeartbeat);
      if (this._solvePending && this._solveDispatch === 'native' && nativeCore()){
        nativeCore().invoke('cancel_solve', { requestToken:this._solveRequestToken }).catch(function(){});
      }
      if (this._worker){ try { this._worker.terminate(); } catch(e){} this._worker=null; }
      if (origUnmount) origUnmount();
    };
    ensureWorker(inst);   // warm up the solver worker so it's ready before the first solve
    updateSolveButtons(inst);   // initial state: Solve enabled, Cancel hidden

    // Don't animate fabricated telemetry for dedicated solver paths.
    var origUpdateLanes = inst.updateLanes ? inst.updateLanes.bind(inst) : null;
    if (origUpdateLanes) inst.updateLanes = function(f){
      // The 3×3 two-phase solve finishes before the replay even starts, so don't
      // fabricate per-frame beam-search node/generation telemetry on its lane —
      // that would contradict the "two-phase" label. Show it as found; finishLanes
      // then stamps the verified move count.
      if (!this._solvePending && isNativeWinner(this.realWinner)) return;
      if ((this.n||3) === 3){
        var el = this.root.querySelector('[data-lane="det"]');
        if (el){
          var stat = el.querySelector('[data-stat]'), fill = el.querySelector('[data-fill]'), pct = el.querySelector('[data-pct2]');
          if (stat) stat.textContent = 'solution found — replaying';
          if (fill) fill.style.width = '100%';
          if (pct) pct.textContent = '100%';
        }
        return;
      }
      return origUpdateLanes(f);
    };

    function updateProof(self, scrambleLen, solutionLen){
      var p = self.root.querySelector('[data-proof]'); var body = self.root.querySelector('[data-proof-body]');
      if (!p || !body) return;
      var cmp = (solutionLen < scrambleLen)
        ? ('<b>'+solutionLen+' moves</b> — shorter than the '+scrambleLen+'-move scramble, so it cannot be replaying it.')
        : ('<b>'+solutionLen+' moves</b> from the state alone — a fresh'+(isTrustedResult(self)?'':', verified')+' path, not the scramble inverse.');
      var stickerCount = 6 * self.n * self.n;
      body.innerHTML = 'The scramble move history was withheld from the worker. It received only the cube state ('+stickerCount+' sticker colours) and searched for its own'+(isTrustedResult(self)?'':' verified')+' path: '+cmp;
      p.style.display='block';
    }

    function wireExplanations(self){
      var chips = self.root.querySelector('[data-sol-chips]');
      if (chips && !self.root.querySelector('[data-proof]')){
        var p = document.createElement('div'); p.setAttribute('data-proof','');
        p.style.cssText = 'display:none;margin:2px 0 12px;padding:11px 13px;background:#F4F8F3;border:1px solid #E0EBDB;border-radius:12px;';
        p.innerHTML = '<div style="display:flex;align-items:center;gap:7px;font-size:10px;font-weight:600;letter-spacing:.07em;color:#4E8A4A;margin-bottom:6px;"><svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="3" y="11" width="18" height="11" rx="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/></svg>SCRAMBLE HIDDEN FROM SOLVER</div><div data-proof-body style="font-size:12px;color:#5b5f54;line-height:1.5;"></div>';
        chips.parentNode.insertBefore(p, chips);
      }

      var DESC = { det:'Searches forward from the scrambled state and backward from solved until the paths meet — exact & shortest.',
                   beam:'Keeps the handful of partial solutions closest to solved at each step.',
                   evo:'Evolves a population of move sequences — fittest survive, recombine, and mutate.' };
      ['det','beam','evo'].forEach(function(k){
        var el = self.root.querySelector('[data-lane="'+k+'"]'); if(!el) return;
        if (!el.querySelector('[data-lane-desc]') && el.firstElementChild){
          var d = document.createElement('div'); d.setAttribute('data-lane-desc','');
          d.style.cssText='font-size:10px;color:#B7B3AA;margin:-2px 0 7px;line-height:1.35;';
          d.textContent = DESC[k];
          el.firstElementChild.insertAdjacentElement('afterend', d);
        }
      });
    }
    (function(self){
      // Scramble depth stays bounded so every offered challenge remains inside a
      // measured solver path. Cube size is capped later from the active platform.
      var sd = self.root.querySelector('[data-scramble]'); if (sd){ sd.max = 40; }
    })(inst);
    wireExplanations(inst);

    // ---------- Solvability guidance: always say what Solve will do ----------
    // SOLVE_MAX_DEPTH bounds the exact 2x2 search. Kociemba handles arbitrary 3x3
    // scrambles; larger cubes scale to 20 turns per layer, matching the tested
    // deterministic-reduction scramble range.
    // Native RCube supports cubes through 1001x1001; browser WASM through CUBIE_RENDER_MAX.
    var SOLVE_MAX_N = nativeCore() ? MAX_NATIVE_CUBE_SIZE : CUBIE_RENDER_MAX, SOLVE_MAX_DEPTH = 9,
        SOLVE_3X3_DEPTH = 200, SCRAMBLE_TURNS_PER_LAYER = 20;
    function scrambleDepthLimit(n){
      return n === 2 ? SOLVE_MAX_DEPTH : n === 3 ? SOLVE_3X3_DEPTH : n * SCRAMBLE_TURNS_PER_LAYER;
    }
    function defaultScrambleDepth(n){
      return n === 2 ? SOLVE_MAX_DEPTH : n === 3 ? SOLVE_3X3_DEPTH : scrambleDepthLimit(n);
    }

    function setCustomError(self, message){
      var error=self.root.querySelector('[data-alg-error]');
      if (!error) return;
      error.textContent=message||'';
      error.style.display=message ? 'block' : 'none';
    }
    // Idle-state conditions only; solve locking lives in updateSolveButtons().
    function refreshCustomScramble(self){
      var n=self.n||3;
      // Texture-mode cubes have no cubie model or solution notation, so custom scrambles don't apply.
      var panel=self.root.querySelector('[data-custom-scramble]');
      if (panel) panel.style.display=n>CUBIE_RENDER_MAX?'none':'';
      var copy=self.root.querySelector('[data-copy]');
      var useSolution=self.root.querySelector('[data-alg-use-solution]');
      var noNotation=!self.realNotation||!self.realNotation.length;
      if (copy) copy.disabled=noNotation;
      if (useSolution){
        useSolution.disabled=noNotation;
      }
      var width=self.root.querySelector('[data-turn-width]');
      if (width){
        var previous=Math.max(1,Math.min(Number(width.value)||1,n>=4?Math.floor(n/2):1));
        var maxWidth=n>=4?Math.floor(n/2):1;
        if (width.dataset.n !== String(n)){
          width.innerHTML='';
          for (var w=1;w<=maxWidth;w++){
            var option=document.createElement('option'); option.value=String(w);
            option.textContent=w===1?'Outer face':(w+' layers wide'); width.appendChild(option);
          }
          width.dataset.n=String(n); width.value=String(Math.min(previous,maxWidth));
        }
        width.disabled=false;
      }
      var atCap=n===2 && (self.scrambleMoveCount||0)>=SOLVE_MAX_DEPTH;
      self.root.querySelectorAll('[data-turn-face],[data-turn-amount],[data-alg-apply],[data-alg-clear]').forEach(function(el){ el.disabled=el.hasAttribute('data-turn-face')&&atCap; });
      var input=self.root.querySelector('[data-alg-input]'); if(input) input.disabled=false;
      var undo=self.root.querySelector('[data-turn-undo]'); if(undo) undo.disabled=!!self.hasSolution||!(self._manualGroups&&self._manualGroups.length);
      var replay=self.root.querySelector('[data-act-replay]');
      if(replay){
        var replayDisabled=!(self.lastSolution&&self.lastSolution.length);
        replay.disabled=replayDisabled; replay.setAttribute('aria-disabled',String(replayDisabled));
        replay.style.opacity=replayDisabled?'0.42':'1';
      }
      self.root.querySelectorAll('[data-turn-amount]').forEach(function(el){
        var on=Number(el.dataset.turnAmount)===(self._turnAmount||1);
        el.setAttribute('aria-pressed',String(on)); el.style.background=on?'#fff':'transparent'; el.style.color=on?'#161514':'#66635C';
        el.style.boxShadow=on?'0 1px 3px rgba(20,20,18,.1)':'none';
      });
      var count=self.root.querySelector('[data-custom-count]'); if(count){ var c=self.scrambleMoveCount||0; count.textContent=c+' move'+(c===1?'':'s'); }
      var slider=self.root.querySelector('[data-nslider]');
      if(slider){ slider.min='2'; slider.max=String(SOLVE_MAX_N); slider.step='1'; slider.value=String(n); slider.disabled=false; }
      var sizeInput=self.root.querySelector('[data-n-input]');
      if(sizeInput){ sizeInput.min='2'; sizeInput.max=String(SOLVE_MAX_N); sizeInput.step='1'; sizeInput.value=String(n); sizeInput.disabled=false; }
      var inc=self.root.querySelector('[data-inc]'); if(inc) inc.disabled=n>=SOLVE_MAX_N;
      var dec=self.root.querySelector('[data-dec]'); if(dec) dec.disabled=n<=2;
      updateSolveButtons(self);   // re-apply solve locks on top of the idle state
      if (copy) copy.setAttribute('aria-disabled',String(copy.disabled));
      if (panel) panel.querySelectorAll('button,input,textarea,select').forEach(function(el){
        el.setAttribute('aria-disabled',String(el.disabled));
      });
    }
    function commitCustomState(self, label){
      var solved=false;
      try { solved=!!(self.lab&&self.lab.is_solved()); } catch(e){}
      self.queue=[]; self.activeMove=null; self.phase='idle'; self.busy=false;
      self.scrambled=!solved; self.hasSolution=false; self._lastSolveTelemetry=null;
      self.lastSolution=[]; self.realNotation=null; self.realMoveCount=null;
      if (self.resetLanes) self.resetLanes();
      if (self.setSolvedPct) self.setSolvedPct(solved?1:0);
      if (self.ui&&self.ui.count) self.ui.count.style.display='none';
      if (self.ui&&self.ui.move) self.ui.move.style.display='none';
      if (self.ui&&self.ui.status) self.ui.status.textContent=solved?'Custom turns return to solved':(label||'Custom scramble ready to solve');
      if (self.ui&&self.ui.solCount) self.ui.solCount.textContent='—';
      var solutionTime=self.root.querySelector('[data-sol-time]'); if(solutionTime)solutionTime.textContent='';
      if (self.ui&&self.ui.solChips) self.ui.solChips.innerHTML='<span style="font-size:12.5px;color:#66635C;">Solve this custom scramble to see a solution path.</span>';
      if (self.syncControls) self.syncControls();
      refreshCustomScramble(self);
    }
    function applyCustomAlgorithm(self){
      if (self.busy||self._solvePending) return;
      var input=self.root.querySelector('[data-alg-input]'), parsed;
      var text=input?input.value:'';
      var solutionMoveCount=self.realNotation && text===self.realNotation.join(' ')
        ? self.realNotation.length : 0;
      try { parsed=parseCustomAlgorithm(text,self.n,solutionMoveCount); }
      catch(error){ setCustomError(self,String(error&&error.message||error)); return; }
      setCustomError(self,'');
      self.resetSolved(true);
      clearScrambleHistory(self,false);
      self._customBaseNotation=parsed.groups.map(function(g){return g.notation;}).join(' ');
      self.scrambleMoveCount=parsed.groups.length;
      parsed.moves.forEach(function(m){ self.applyInstant(m); self.lab.apply_design_move(m.axis,m.layer,m.dir); self.lastScramble.push(m); });
      if (self.n===2 && self.scrambleDepth<parsed.groups.length){
        self.scrambleDepth=parsed.groups.length;
        var depth=self.root.querySelector('[data-scramble]'); if(depth) depth.value=String(self.scrambleDepth);
        var value=self.root.querySelector('[data-scramble-val]'); if(value) value.textContent=String(self.scrambleDepth);
      }
      if (input) input.value=self._customBaseNotation;
      commitCustomState(self,'Custom notation applied — ready to solve');
    }
    function applyInteractiveTurn(self, face){
      if (self.busy||self._solvePending) return;
      if (self.n===2&&(self.scrambleMoveCount||0)>=SOLVE_MAX_DEPTH){ setCustomError(self,'2×2 custom scrambles stop at 9 moves so the exact solver remains complete for the entered sequence.'); return; }
      var width=self.root.querySelector('[data-turn-width]'), group;
      try { group=makeFaceTurn(face,width?Number(width.value):1,self._turnAmount||1,self.n); }
      catch(error){ setCustomError(self,String(error&&error.message||error)); return; }
      setCustomError(self,'');
      if (!self.scrambled&&self.hasSolution){ self.resetSolved(true); clearScrambleHistory(self,true); }
      self._manualGroups=self._manualGroups||[]; self._manualGroups.push(group);
      group.moves.forEach(function(m){ self.applyInstant(m); self.lab.apply_design_move(m.axis,m.layer,m.dir); self.lastScramble.push(m); });
      self.scrambleMoveCount=(self.scrambleMoveCount||0)+1;
      if (self.n===2&&self.scrambleDepth<self.scrambleMoveCount){
        self.scrambleDepth=self.scrambleMoveCount;
        var depth=self.root.querySelector('[data-scramble]'); if(depth) depth.value=String(self.scrambleDepth);
        var depthValue=self.root.querySelector('[data-scramble-val]'); if(depthValue) depthValue.textContent=String(self.scrambleDepth);
      }
      var input=self.root.querySelector('[data-alg-input]');
      if(input) input.value=[self._customBaseNotation,self._manualGroups.map(function(g){return g.notation;}).join(' ')].filter(Boolean).join(' ');
      commitCustomState(self,group.notation+' applied — ready to solve');
    }
    function undoInteractiveTurn(self){
      if (self.busy||self._solvePending||self.hasSolution||!self._manualGroups||!self._manualGroups.length) return;
      var group=self._manualGroups.pop();
      group.moves.slice().reverse().forEach(function(m){ var inv={axis:m.axis,layer:m.layer,dir:-m.dir}; self.applyInstant(inv); self.lab.apply_design_move(inv.axis,inv.layer,inv.dir); });
      self.lastScramble.splice(Math.max(0,self.lastScramble.length-group.moves.length),group.moves.length);
      self.scrambleMoveCount=Math.max(0,(self.scrambleMoveCount||0)-1);
      var input=self.root.querySelector('[data-alg-input]');
      if(input) input.value=[self._customBaseNotation,self._manualGroups.map(function(g){return g.notation;}).join(' ')].filter(Boolean).join(' ');
      setCustomError(self,''); commitCustomState(self,'Last manual turn removed');
    }
    function configureSupportedSizes(self){
      self.CUBIE_MAX=SOLVE_MAX_N;
      self.RENDER_CUBIE_MAX=Math.min(SOLVE_MAX_N,CUBIE_RENDER_MAX);
      self.sliderToN=function(value){ return Math.max(2,Math.min(SOLVE_MAX_N,Math.round(Number(value)||2))); };
      self.nToSlider=function(value){ return Math.max(2,Math.min(SOLVE_MAX_N,Math.round(Number(value)||2))); };
      var note=self.root.querySelector('[data-size-note]');
      if(note) note.innerHTML='Only supported sizes are offered. <b>'+(nativeCore()?'Desktop':'Browser')+': 2×2–'+SOLVE_MAX_N+'×'+SOLVE_MAX_N+'.</b> Larger cubes are hidden because their runtime and memory costs are not yet reliable enough for a product promise.';
      if (self.n>SOLVE_MAX_N) self.setN(SOLVE_MAX_N);
    }
    function wireCustomScramble(self){
      self._manualGroups=[]; self._customBaseNotation=''; self._turnAmount=1; self._refreshCustomScramble=refreshCustomScramble;
      var sizeInput=self.root.querySelector('[data-n-input]');
      if(sizeInput){
        var commitSize=function(){
          var value=sizeInput.value.trim();
          if(!/^\d+$/.test(value)){ sizeInput.value=String(self.n); return; }
          self.setN(self.sliderToN(Number(value)));
          sizeInput.value=String(self.n);
        };
        sizeInput.addEventListener('change',commitSize);
        sizeInput.addEventListener('keydown',function(event){
          if(event.key==='Enter'){ event.preventDefault(); commitSize(); sizeInput.blur(); }
        });
      }
      var apply=self.root.querySelector('[data-alg-apply]'); if(apply) apply.addEventListener('click',function(){applyCustomAlgorithm(self);});
      var clear=self.root.querySelector('[data-alg-clear]'); if(clear) clear.addEventListener('click',function(){ var input=self.root.querySelector('[data-alg-input]');if(input)input.value='';setCustomError(self,'');self.resetSolved(); });
      var useSolution=self.root.querySelector('[data-alg-use-solution]');
      if(useSolution) useSolution.addEventListener('click',function(){
        if (self.busy||self._solvePending||!self.realNotation||!self.realNotation.length) return;
        var input=self.root.querySelector('[data-alg-input]');
        if (input){ input.value=self.realNotation.join(' '); setCustomError(self,''); }
      });
      var input=self.root.querySelector('[data-alg-input]'); if(input) input.addEventListener('keydown',function(e){if(e.key==='Enter'&&(e.ctrlKey||e.metaKey)){e.preventDefault();applyCustomAlgorithm(self);}});
      self.root.querySelectorAll('[data-turn-amount]').forEach(function(button){button.addEventListener('click',function(){self._turnAmount=Number(button.dataset.turnAmount);refreshCustomScramble(self);});});
      self.root.querySelectorAll('[data-turn-face]').forEach(function(button){button.addEventListener('click',function(){applyInteractiveTurn(self,button.dataset.turnFace);});});
      var undo=self.root.querySelector('[data-turn-undo]'); if(undo) undo.addEventListener('click',function(){undoInteractiveTurn(self);});
      var previousSync=self.syncControls.bind(self);
      self.syncControls=function(){ previousSync(); refreshCustomScramble(this); };
      refreshCustomScramble(self);
    }
    configureSupportedSizes(inst);
    wireCustomScramble(inst);

    function guardTouchSliders(self){
      var lastScroll=-Infinity, gesture=null;
      document.addEventListener('scroll',function(){
        lastScroll=performance.now();
        if (gesture) gesture.blocked=true;
      },true);
      self.root.addEventListener('pointerdown',function(e){
        if (!e.isPrimary || gesture || !e.target.matches('[data-slider-touch]')) return;
        var slider=e.target.previousElementSibling;
        if (!slider || slider.disabled) return;
        var rect=slider.getBoundingClientRect(), min=Number(slider.min), max=Number(slider.max);
        var fraction=(Number(slider.value)-min)/(max-min);
        if (getComputedStyle(slider).direction==='rtl') fraction=1-fraction;
        var track=Math.max(1,rect.width-16), thumbX=rect.left+8+fraction*track;
        gesture={el:slider, id:e.pointerId, value:slider.value, x:e.clientX, y:e.clientY,
          thumb:Math.abs(e.clientX-thumbX)<=16,
          blocked:performance.now()-lastScroll<300, vertical:false};
      },true);
      document.addEventListener('pointermove',function(e){
        if (!gesture || e.pointerId!==gesture.id) return;
        var dx=Math.abs(e.clientX-gesture.x), dy=Math.abs(e.clientY-gesture.y);
        if (dy>10 && dy>dx) gesture.vertical=true;
      },true);
      document.addEventListener('pointerup',function(e){
        if (!gesture || e.pointerId!==gesture.id) return;
        var g=gesture; gesture=null;
        var dx=Math.abs(e.clientX-g.x), dy=Math.abs(e.clientY-g.y);
        if (g.blocked || g.vertical || (dy>10 && dy>dx) || g.el.disabled) return;
        var rect=g.el.getBoundingClientRect();
        if (rect.width<=0) return;
        var min=Number(g.el.min), max=Number(g.el.max), step=Number(g.el.step) || 1;
        var rtl=getComputedStyle(g.el).direction==='rtl', track=Math.max(1,rect.width-16);
        var fraction=g.thumb
          ? (Number(g.value)-min)/(max-min)+(e.clientX-g.x)/track*(rtl?-1:1)
          : (e.clientX-rect.left-8)/track;
        if (!g.thumb && rtl) fraction=1-fraction;
        fraction=Math.max(0,Math.min(1,fraction));
        var value=Math.max(min,Math.min(max,min+Math.round((fraction*(max-min))/step)*step));
        g.el.value=String(value);
        if (g.el.value!==g.value){
          g.el.dispatchEvent(new Event('input',{bubbles:true}));
          g.el.dispatchEvent(new Event('change',{bubbles:true}));
        }
      },true);
      document.addEventListener('pointercancel',function(e){
        if (gesture && e.pointerId===gesture.id) gesture=null;
      },true);
    }
    guardTouchSliders(inst);

    // Make the "Solver Race" panel honest about which engine actually runs:
    //   • 2×2 — three real engines race (meet-in-the-middle, beam, island genetic);
    //   • 3×3 — the two-phase (Kociemba) solver, shown as one near-optimal lane with
    //           the other two hidden (they don't run for the 3×3);
    //   • 4×4 and larger — one reduction lane (centers → edges → 3×3 + parity).
    function laneLabelEl(el){ return (el && el.firstElementChild) ? el.firstElementChild.children[1] : null; }
    function applyEngineLabels(self){
      var n = self.n || 3;
      if (!self._origLane){
        self._origLane = {};
        ['det','beam','evo'].forEach(function(k){
          var el = self.root.querySelector('[data-lane="'+k+'"]');
          var lab = laneLabelEl(el);
          var st = el && el.querySelector('[data-stat]');
          self._origLane[k] = { label: lab ? lab.textContent : '', stat: st ? st.textContent : '' };
        });
      }
      var twoPhase = (n === 3);
      var reduction = (n >= 4 && n <= SOLVE_MAX_N);
      var nativeRcube = reduction && hasNativeReduction(self);
      var singleEngine = twoPhase || reduction;
      var solverSel = self.root.querySelector('[data-solver-select]');
      if (solverSel && solverSel._wrap) solverSel._wrap.style.display = nativeRcube ? '' : 'none';
      var pick = nativeRcube && solverSel ? solverSel.value : 'rcube';
      var compMode = self.root.querySelector('[data-competition-choice]');
      if (compMode) compMode.style.display = nativeRcube && pick === 'competition' ? 'flex' : 'none';
      var fastMode = self.root.querySelector('[data-gullicube-fast-wrap]');
      if (fastMode) fastMode.style.display = nativeRcube && pick !== 'rcube' ? 'flex' : 'none';
      var showDet = !(nativeRcube && pick === 'gullicube');
      var showBeam = nativeRcube && pick !== 'rcube';
      // Hide non-running lanes whenever a dedicated complete solver owns the size.
      var detLane = self.root.querySelector('[data-lane="det"]'); if (detLane) detLane.style.display = showDet ? '' : 'none';
      var beamLane = self.root.querySelector('[data-lane="beam"]'); if (beamLane) beamLane.style.display = showBeam ? '' : (singleEngine ? 'none' : '');
      var evoLane = self.root.querySelector('[data-lane="evo"]'); if (evoLane) evoLane.style.display = singleEngine ? 'none' : '';
      var beamLab = laneLabelEl(beamLane);
      if (beamLab && showBeam) beamLab.textContent = 'Gullicube large-cube engine';
      else if (beamLab && self._origLane) beamLab.textContent = self._origLane.beam.label;
      var detEl = self.root.querySelector('[data-lane="det"]');
      var detLab = laneLabelEl(detEl);
      var detDesc = detEl && detEl.querySelector('[data-lane-desc]');
      if (detLab) detLab.textContent = twoPhase
        ? 'Two-phase (Kociemba)'
        : reduction ? (nativeRcube ? 'RCube large-cube engine' : 'N×N reduction') : (self._origLane.det.label || 'Meet-in-the-middle');
      if (detDesc) detDesc.textContent = twoPhase
        ? 'Orients corners and edges into the UD-slice subgroup, then solves the permutation within it — a near-optimal solution for any 3×3 scramble.'
        : reduction
          ? nativeRcube
            ? 'Uses RCube center, corner, and edge solving; trusts RCube’s solved-state check and replays its returned path in the UI.'
            : 'Solves centers, pairs wing orbits, resolves parity, then finishes the reduced 3×3; every returned path is replay-verified.'
          : 'Searches forward from the scrambled state and backward from solved until the paths meet — exact & shortest.';
      var head = self.root.querySelector('[data-race-head]');
      var sub = self.root.querySelector('[data-race-sub]');
      if (head) head.textContent = twoPhase ? 'BEST-PATH SOLVER' : reduction ? (nativeRcube ? (pick==='competition' ? 'SOLVER COMPETITION' : pick==='gullicube' ? 'GULLICUBE SOLVER' : 'RCUBE SOLVER') : 'REDUCTION SOLVER') : 'SOLVER RACE';
      if (sub) sub.textContent = twoPhase
        ? 'two-phase solver — near-optimal, never the scramble inverse'
        : reduction
          ? nativeRcube
            ? 'RCube engine · centers → corners → edges · RCube solved-state check'
            : 'centers → wing pairing → reduced 3×3 + parity'
          : '3 strategies on the cube state — none see the scramble';
      // Clear any stale per-lane result (e.g. when switching N) so a previous
      // solve's "verified · N moves ★" doesn't linger. Never touch lanes mid-solve.
      if (!self.busy){
        ['det','beam','evo'].forEach(function(k){
          var el = self.root.querySelector('[data-lane="'+k+'"]'); if (!el) return;
          var st = el.querySelector('[data-stat]'), fl = el.querySelector('[data-fill]'),
              pc = el.querySelector('[data-pct2]'), sr = el.querySelector('[data-star]');
          if (st) st.textContent = self._origLane[k].stat;
          if (fl) fl.style.width = '0%';
          if (pc) pc.textContent = '0%';
          if (sr) sr.style.display = 'none';
        });
      }
    }
    inst._applyEngineLabels = applyEngineLabels;

    function refreshSolvability(self){
      applyEngineLabels(self);
      var ban = self.root.querySelector('[data-solvability]'); if(!ban) return;
      var n = self.n||3, d = self.scrambleDepth||6;
      // Scale larger-cube scrambles with N while keeping 2x2 inside exact-search
      // reach and 3x3 at the requested 200-turn maximum.
      var sd = self.root.querySelector('[data-scramble]');
      if (sd){
        var cap = (n > SOLVE_MAX_N) ? n * SCRAMBLE_TURNS_PER_LAYER : scrambleDepthLimit(n);
        if (+sd.max !== cap){
          sd.max = cap;
          if (+sd.value > cap){ sd.value = cap; sd.dispatchEvent(new Event('input', { bubbles: true })); d = self.scrambleDepth || cap; }
        }
      }
      if (n > SOLVE_MAX_N){
        ban.style.cssText = ban._base + 'background:#FCEEEE;color:#973B3B;border-color:#EDCACA;';
        ban.innerHTML = '<b>Unsupported size.</b> Choose 2×2 through '+SOLVE_MAX_N+'×'+SOLVE_MAX_N+' so Solve results stay within the tested range.';
      } else if (n === 2 && d > SOLVE_MAX_DEPTH){
        ban.style.cssText = ban._base + 'background:#FBF4E8;color:#9A6A1E;border-color:#F0E0C2;';
        ban.innerHTML = '<b>Deep scramble (depth '+d+').</b> The exact solver may run out of budget. Keep depth ≤ '+SOLVE_MAX_DEPTH+' for a guaranteed solve.';
      } else {
        ban.style.cssText = ban._base + 'background:#F1F8F0;color:#3F7A3A;border-color:#D9EAD5;';
        ban.innerHTML = '<b>Ready to solve.</b> Press <b>Scramble</b>, then <b>Solve</b> — the engines below find a solution and play it back.';
      }
    }
    inst._refreshSolvability = refreshSolvability;
    (function(self){
      var solveBtn = self.root.querySelector('[data-onclick="onSolve"]');
      if (solveBtn && solveBtn.parentNode && !self.root.querySelector('[data-solvability]')){
        var ban = document.createElement('div'); ban.setAttribute('data-solvability','');
        ban._base = 'font-size:12px;line-height:1.5;border:1px solid;border-radius:12px;padding:10px 12px;margin:0 0 12px;';
        solveBtn.parentNode.insertBefore(ban, solveBtn);
      }
      // Cancel button (shown only while a solve is running in the worker).
      if (solveBtn && solveBtn.parentNode && !self.root.querySelector('[data-cancel-solve]')){
        var cb = document.createElement('button'); cb.setAttribute('data-cancel-solve',''); cb.type='button';
        cb.textContent = '✕  Cancel solve';
        cb.style.cssText = 'display:none;width:100%;height:42px;margin-top:10px;border-radius:13px;border:1px solid #E6C9C9;background:#FCF1F1;color:#A23B3B;font-size:13px;font-weight:600;cursor:pointer;';
        cb.addEventListener('click', function(){ cancelSolve(self); });
        solveBtn.parentNode.insertBefore(cb, solveBtn.nextSibling);
      }
      if (solveBtn && solveBtn.parentNode && !self.root.querySelector('[data-solver-select]')){
        var wrap = document.createElement('label');
        wrap.style.cssText = 'display:none;margin:0 0 12px;font-size:12px;color:#6B675E;';
        wrap.appendChild(document.createTextNode('Solver '));
        var sel = document.createElement('select'); sel.setAttribute('data-solver-select','');
        sel.style.cssText = 'width:100%;height:38px;margin-top:6px;border-radius:12px;border:1px solid #E4E0D6;background:#fff;padding:0 10px;font-size:13px;';
        [['rcube','RCube'],['gullicube','Gullicube'],['competition','Competition']].forEach(function(o){
          var op = document.createElement('option'); op.value = o[0]; op.textContent = o[1]; sel.appendChild(op);
        });
        sel.value = 'competition';
        wrap.appendChild(sel); sel._wrap = wrap;
        sel.addEventListener('change', function(){
          if (!self.busy && !self._solvePending){
            self._textureMoveStream = null;
            self._streamTextureSolve = null;
            self.resetLanes();
          }
          applyEngineLabels(self);
        });
        var choice=document.createElement('div'); choice.setAttribute('data-competition-choice','');
        choice.style.cssText='display:none;align-items:center;gap:14px;margin-top:9px;';
        [['shortest','Shortest'],['fastest','Fastest']].forEach(function(option,index){
          var label=document.createElement('label'); label.style.cssText='display:flex;align-items:center;gap:5px;cursor:pointer;';
          var radio=document.createElement('input'); radio.type='radio'; radio.name='competition-mode'; radio.value=option[0]; radio.setAttribute('data-competition-mode',''); radio.checked=index===0;
          radio.addEventListener('change',function(){
            if(!self.busy&&!self._solvePending){
              self._textureMoveStream = null;
              self._streamTextureSolve = null;
              self.resetLanes();
            }
            applyEngineLabels(self);
          });
          label.appendChild(radio); label.appendChild(document.createTextNode(option[1])); choice.appendChild(label);
        });
        wrap.appendChild(choice);
        var fastWrap=document.createElement('label');
        fastWrap.setAttribute('data-gullicube-fast-wrap','');
        fastWrap.style.cssText='display:none;align-items:center;gap:5px;margin-top:9px;cursor:pointer;';
        var fast=document.createElement('input');
        fast.type='checkbox';
        fast.setAttribute('data-gullicube-fast','');
        fastWrap.appendChild(fast);
        fastWrap.appendChild(document.createTextNode('Gullicube fast mode (less optimal)'));
        wrap.appendChild(fastWrap);
        solveBtn.parentNode.insertBefore(wrap, solveBtn);
        var tc = nativeCore();
        if (tc && tc.invoke) tc.invoke('available_solvers').then(function(a){
          if (a && !a.gullicube) Array.prototype.forEach.call(sel.options, function(op){ if (op.value !== 'rcube') { op.disabled = true; op.textContent += ' (not installed)'; } });
        }).catch(function(){});
      }
      var sd2 = self.root.querySelector('[data-scramble]');
      if (sd2) sd2.addEventListener('input', function(){ setTimeout(function(){ refreshSolvability(self); }, 0); });
      refreshSolvability(self);
    })(inst);

    function ensureAnimationLoop(self){
      if (self._raf || !window.THREE || !self.loop) return;
      if (!self.clock) self.clock = new window.THREE.Clock();
      self.loop();
    }
    ensureAnimationLoop(inst);
  }

  function markLive(){}


'''

BOOT = r'''  function bindAndMount(){
    const props = { autoSpin: true, accent: '#161514', palette: 'Classic' };
    const inst = new Component(props);
    const vals = inst.renderVals ? inst.renderVals() : {};
    document.querySelectorAll('[data-dcref]').forEach(el => {
      const fn = vals[el.getAttribute('data-dcref')];
      if (typeof fn === 'function') fn(el);
    });
    const evmap = { 'data-onclick':'click', 'data-onchange':'input' };
    Object.keys(evmap).forEach(attr => {
      document.querySelectorAll('['+attr+']').forEach(el => {
        const fn = vals[el.getAttribute(attr)];
        if (typeof fn === 'function') el.addEventListener(evmap[attr], fn);
      });
    });
    // Some webviews (esp. WebKitGTK on Linux VMs/headless) can't create a WebGL
    // context. Without this guard the thrown error aborts mount and the WHOLE app
    // is dead. Catch it, stub the renderer, and keep the solver UI usable.
    if (typeof inst.initThree === 'function'){
      const origInitThree = inst.initThree.bind(inst);
      inst.initThree = function(){
        try { origInitThree(); }
        catch(e){
          console.warn('WebGL unavailable — 3D view disabled; the solver still works.', e);
          const T = window.THREE; this._noWebGL = true;
          this.renderer = this.renderer || { render:function(){}, setSize:function(){}, setPixelRatio:function(){}, domElement: document.createElement('canvas') };
          if (T){ this.scene = this.scene || new T.Scene(); this.camera = this.camera || new T.PerspectiveCamera(50,1,0.1,100); this.cubeGroup = this.cubeGroup || new T.Group(); this.clock = this.clock || new T.Clock(); }
          const stage = this.root && this.root.querySelector('[data-stage]');
          if (stage){ const m=document.createElement('div'); m.style.cssText='position:absolute;inset:0;display:flex;align-items:center;justify-content:center;text-align:center;color:#8C887F;font-size:13px;padding:24px;'; m.innerHTML='3D view unavailable (no WebGL on this system).<br>Scramble &amp; Solve still work.'; stage.appendChild(m); }
        }
      };
    }
    // componentDidMount calls buildCube immediately after initThree. If renderer
    // creation failed, the authored materials do not exist yet; skip only the 3D
    // build so mount, WASM loading, controls, and solving can still complete.
    function recoverNoWebGLBuild(self, n){
      self.N = n; self.mode = 'cubie';
      self.cubies = []; self.activeMove = null;
      if (self.updateBadges) self.updateBadges();
    }
    function useTextureBuildWithoutWebGL(self, n){ return n > (self.RENDER_CUBIE_MAX || self.CUBIE_MAX || 11); }
    if (typeof inst.buildCube === 'function'){
      const origMountBuildCube = inst.buildCube.bind(inst);
      inst.buildCube = function(n){
        // The texture path is renderer-independent and initializes texFaces,
        // which scrambleTexture/advanceTexture require even when rendering is stubbed.
        if (!this._noWebGL || useTextureBuildWithoutWebGL(this, n)) return origMountBuildCube(n);
        recoverNoWebGLBuild(this, n);
      };
    }
    if (typeof inst.componentDidMount === 'function') inst.componentDidMount();
    return inst;
  }
  function lockUntilSolverReady(inst){
    const originals={solve:inst.solve,scramble:inst.scramble,replay:inst.replay,setN:inst.setN};
    inst._solverReady=false; inst._solverLoadMessage='Loading solver…';
    const blocked=function(){ if(inst.ui&&inst.ui.status)inst.ui.status.textContent=inst._solverLoadMessage; };
    inst.solve=blocked; inst.scramble=blocked; inst.replay=blocked; inst.setN=blocked;
    const selector='[data-act-solve],[data-act-scramble],[data-act-replay],[data-inc],[data-dec],[data-nslider],[data-n-input],[data-alg-input],[data-alg-apply],[data-alg-clear],[data-alg-use-solution],[data-turn-width],[data-turn-amount],[data-turn-face],[data-turn-undo]';
    inst.root.querySelectorAll(selector).forEach(function(el){el.disabled=true;el.setAttribute('aria-disabled','true');});
    blocked();
    return {
      restoreMethods:function(){inst.solve=originals.solve;inst.scramble=originals.scramble;inst.replay=originals.replay;inst.setN=originals.setN;},
      lockMethods:function(){inst.solve=blocked;inst.scramble=blocked;inst.replay=blocked;inst.setN=blocked;},
      enableControls:function(){inst.root.querySelectorAll(selector).forEach(function(el){el.disabled=false;el.removeAttribute('aria-disabled');});}
    };
  }
  // Wrapped HUD text keeps its container at the full available width; shrink it to the widest line.
  function installHudFit(inst){
    var pill = inst.ui && inst.ui.status && inst.ui.status.parentElement;
    if (!pill || !window.MutationObserver) return;
    var queued = false;
    function fit(){
      queued = false;
      var android = document.documentElement.classList.contains('android');
      pill.querySelectorAll('[data-hud-text],[data-replay-timer]').forEach(function(el){
        el.style.width = '';
        if (!android || !el.offsetParent) return;
        var range = document.createRange();
        range.selectNodeContents(el);
        var rects = range.getClientRects(), left = Infinity, right = -Infinity;
        for (var i = 0; i < rects.length; i++){ left = Math.min(left, rects[i].left); right = Math.max(right, rects[i].right); }
        var lh = parseFloat(getComputedStyle(el).lineHeight) || 16;
        if (right > left && el.getBoundingClientRect().height > lh * 1.5) el.style.width = Math.ceil(right - left) + 'px';
      });
    }
    new MutationObserver(function(){ if (!queued){ queued = true; requestAnimationFrame(fit); } })
      .observe(pill, {childList:true, characterData:true, subtree:true});
    window.addEventListener('resize', function(){ if (!queued){ queued = true; requestAnimationFrame(fit); } });
  }
  async function boot(){
    const inst = bindAndMount();
    window.__cubeLab = inst;
    installHudFit(inst);
    const gate=lockUntilSolverReady(inst);
    try {
      await init();
      gate.restoreMethods();
      inst.lab = new CubeLab(inst.n);
      wireRealSolver(inst);
      inst._solverReady=true;
      gate.enableControls();
      if(inst.syncControls)inst.syncControls();
      markLive();
    } catch (e){
      gate.lockMethods();
      inst._solverLoadMessage='Solver failed to load — reload the app';
      console.warn('WASM failed to load — solver unavailable.', e);
      const status = inst.ui && inst.ui.status;
      if (status) status.textContent = inst._solverLoadMessage;
    }
  }
  boot();
'''

html = ('<!DOCTYPE html>\n<html lang="en">\n<head>\n'
        '<meta charset="utf-8">\n<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        '<title>Solvaus-hybridi — N×N Solver Studio</title>\n'
        + helmet + '\n</head>\n<body>\n' + body + '\n'
        '<script type="module">\n'
        "import init, { CubeLab } from './pkg/cube_wasm.js';\n"
        + SHIM + '\n' + js + '\n' + WIRE + '\n' + BOOT + '\n</script>\n</body>\n</html>\n')

out = os.path.join(_ROOT, 'web', 'index.html')
if '--check' in sys.argv:
    current = open(out, encoding='utf-8').read() if os.path.exists(out) else None
    if current != html:
        print(f"stale generated frontend: run python3 tools/gen-index.py", file=sys.stderr)
        raise SystemExit(1)
    print("frontend is current:", out)
else:
    open(out, 'w', encoding='utf-8').write(html)
    print("wrote", out, len(html), "bytes")
