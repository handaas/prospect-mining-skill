#!/usr/bin/env python3
"""HUD perspective battle-map engine (Canvas 2D + CSS 3D, fully offline, no WebGL).

Injected into the report bootstrap script at the ``/*HUD_MAP_ENGINE*/`` placeholder. It relies on
helpers defined by the bootstrap closure (``el``, ``state``, ``clamp``, ``mapChart``,
``selectCityFromMap``) and on ``HANDAAS_CHINA_GEO`` (provinces) plus optional ``HANDAAS_HUD_GEO``
(neighbouring countries + China national outline). The static ECharts SVG stays underneath and the
HUD layer only takes over after its first frame has been drawn successfully.
"""

from __future__ import annotations

__all__ = ["HUD_MAP_JS"]

HUD_MAP_JS = r"""
  // =========================================================================
  // HUD Perspective Battle Map (Canvas 2D + CSS 3D perspective, offline)
  // =========================================================================
  var hudCtrl=null;
  var REDUCED_MOTION=!!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);

  function initHudMap(initialGeo, initialRecs){
    var viewport=el('map-viewport');
    var stage=el('hud-map-stage');
    var camEl=el('hud-camera');
    var plane=el('hud-plane');
    var mapCv=el('hud-map-canvas');
    var fxCv=el('hud-fx-canvas');
    var colsEl=el('hud-cols');
    var labelsEl=el('hud-labels');
    var ovCv=el('hud-overlay');
    var tipEl=el('hud-tooltip');
    if(!viewport||!stage||!camEl||!plane||!mapCv||!fxCv||!colsEl||!labelsEl||!ovCv){return null;}
    if(typeof HANDAAS_CHINA_GEO==='undefined' || !HANDAAS_CHINA_GEO || !HANDAAS_CHINA_GEO.features){return null;}
    var prevMode=viewport.getAttribute('data-map-mode')||'2d';
    try{
      viewport.setAttribute('data-map-mode','hud');
      var mctx=mapCv.getContext('2d');
      var fctx=fxCv.getContext('2d');
      var octx=ovCv.getContext('2d');
      if(!mctx||!fctx||!octx){throw new Error('canvas2d unavailable');}

      var DEG=Math.PI/180;
      var MONO='"SF Mono", Menlo, Monaco, Consolas, monospace';
      var SANS='"PingFang SC", "Microsoft YaHei", "SF Mono", sans-serif';
      function mercY(lat){var l=Math.max(-80,Math.min(80,lat));return Math.log(Math.tan(Math.PI/4+l*DEG/2));}
      function invMercY(y){return (2*Math.atan(Math.exp(y))-Math.PI/2)/DEG;}
      function lerp(a,b,t){return a+(b-a)*t;}
      function clamp01(v){return v<0?0:(v>1?1:v);}
      function easeInOut(t){t=clamp01(t);return t<0.5?2*t*t:1-Math.pow(-2*t+2,2)/2;}
      function easeOutCubic(t){return 1-Math.pow(1-clamp01(t),3);}
      function easeOutBack(t){var x=clamp01(t),c1=1.70158,c3=c1+1;return 1+c3*Math.pow(x-1,3)+c1*Math.pow(x-1,2);}
      function hash(n){var s=Math.sin(n*127.1+311.7)*43758.5453123;return s-Math.floor(s);}
      function smoothNoise(t, seed){var i=Math.floor(t),f=t-i,u=f*f*(3-2*f);return lerp(hash(i+seed*57.3),hash(i+1+seed*57.3),u);}
      var SCR='ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789#$%';
      function scramble(text, p, seed){
        if(p>=1){return text;} if(p<=0){return '';}
        var out='';
        for(var i=0;i<text.length;i++){
          var ch=text.charAt(i);
          if(ch===' '||ch==='·'){out+=ch;continue;}
          if(p>=(i+1)/(text.length+1)+0.15){out+=ch;}
          else{out+=SCR.charAt(Math.floor(hash(seed*19+i*7+Math.floor(p*30))*SCR.length));}
        }
        return out;
      }

      // ---------------- Geometry pre-processing (radian x / mercator y) ----------------
      function prepPoly(rings){
        var out={rings:[],minX:1e9,maxX:-1e9,minY:1e9,maxY:-1e9};
        for(var r=0;r<(rings||[]).length;r++){
          var ring=rings[r];
          if(!ring||ring.length<3){continue;}
          var arr=new Float64Array(ring.length*2);
          for(var i=0;i<ring.length;i++){
            var x=ring[i][0]*DEG, y=mercY(ring[i][1]);
            arr[i*2]=x; arr[i*2+1]=y;
            if(x<out.minX){out.minX=x;} if(x>out.maxX){out.maxX=x;}
            if(y<out.minY){out.minY=y;} if(y>out.maxY){out.maxY=y;}
          }
          out.rings.push(arr);
        }
        return out.rings.length?out:null;
      }
      var provPolys=[], dashPolys=[];
      var feats=HANDAAS_CHINA_GEO.features;
      for(var fi=0;fi<feats.length;fi++){
        var f=feats[fi], props=f.properties||{}, g=f.geometry||{};
        var polys=g.type==='Polygon'?[g.coordinates]:(g.type==='MultiPolygon'?g.coordinates:[]);
        var pname=String(props.name||'').trim();
        var isDash=(!pname || props.adcode==='100000_JD' || props.adchar==='JD');
        for(var pi=0;pi<polys.length;pi++){
          var pp=prepPoly(polys[pi]);
          if(!pp){continue;}
          if(isDash){dashPolys.push(pp);}else{pp.name=pname;provPolys.push(pp);}
        }
      }
      var worldPolys=[], outlinePolys=[];
      if(typeof HANDAAS_HUD_GEO!=='undefined' && HANDAAS_HUD_GEO){
        var wl=HANDAAS_HUD_GEO.world||[], ol=HANDAAS_HUD_GEO.china_outline||[];
        for(var wi=0;wi<wl.length;wi++){var wp=prepPoly(wl[wi]); if(wp){worldPolys.push(wp);}}
        for(var oi=0;oi<ol.length;oi++){var op=prepPoly(ol[oi]); if(op){outlinePolys.push(op);}}
      }
      if(!outlinePolys.length){outlinePolys=provPolys;}

      // ---------------- Layout & camera ----------------
      var W=0,H=0,PW=0,PH=0,PERS=0,DPR=1,S_MIN=1,S_MAX=1;
      var safe={top:0,right:0,bottom:0,left:0,uw:760,uh:540,ux:380,uy:270,isHud:false};
      var cam={cx:104*DEG, cy:mercY(35), s:1, tilt:40, rz:-2};
      var goal={cx:cam.cx, cy:cam.cy, s:1, tilt:40, rz:-2};
      var drawn={cx:NaN, cy:NaN, s:NaN};
      var baseDirty=true;
      function getSafeInsets(){
        var cw=W||stage.clientWidth||760, ch=H||stage.clientHeight||540;
        if(!document.body || document.body.getAttribute('data-view-layout')!=='hud-screen'){
          return {top:0,right:0,bottom:0,left:0,uw:cw,uh:ch,ux:cw/2,uy:ch/2,isHud:false};
        }
        var sr=stage.getBoundingClientRect();
        function visRect(sel){
          var n=document.querySelector(sel);
          if(!n){return null;}
          var cr=n.getClientRects();
          if(!cr || !cr.length){return null;}
          var rc=n.getBoundingClientRect();
          return (rc.width>0 && rc.height>0)?rc:null;
        }
        var top=12, bottom=14, left=16, right=16;
        var topSels=['.cmd-header','.kpi-strip','#sec-filter-bar','.map-stage > .panel-head'];
        for(var i=0;i<topSels.length;i++){
          var rt=visRect(topSels[i]);
          if(rt && rt.bottom<sr.top+ch*0.58){
            top=Math.max(top, Math.round(rt.bottom-sr.top+8));
          }
        }
        var rl=visRect('.rail-left');
        if(rl){left=Math.max(left, Math.round(rl.right-sr.left+10));}
        var rr=visRect('.rail-right');
        if(rr){right=Math.max(right, Math.round(sr.right-rr.left+10));}
        var rb=visRect('.map-stage > .map-footer');
        if(rb && rb.top>sr.top+ch*0.45){
          bottom=Math.max(bottom, Math.round(sr.bottom-rb.top+8));
        }
        if(cw-left-right<260){left=16; right=16;}
        if(ch-top-bottom<190){
          top=Math.min(top, Math.max(12, Math.round(ch*0.26)));
          bottom=Math.min(bottom, Math.max(14, Math.round(ch*0.14)));
        }
        var uw=Math.max(260, cw-left-right), uh=Math.max(190, ch-top-bottom);
        return {top:top,right:right,bottom:bottom,left:left,uw:uw,uh:uh,ux:left+uw/2,uy:top+uh/2,isHud:true};
      }
      function refreshSafe(){safe=getSafeInsets();}
      function layout(){
        W=stage.clientWidth||760; H=stage.clientHeight||540;
        refreshSafe();
        PW=Math.round(W*2.4); PH=Math.round(H*2.8);
        PERS=Math.round(Math.max(W, H*1.5)*1.1);
        DPR=Math.min(window.devicePixelRatio||1, 1.5);
        S_MIN=Math.max(140, Math.min(W, safe.uw||W)*0.35)/(75*DEG); S_MAX=W/(0.3*DEG);
        camEl.style.perspective=PERS+'px';
        plane.style.width=PW+'px'; plane.style.height=PH+'px';
        var cvs=[mapCv,fxCv];
        for(var i=0;i<cvs.length;i++){
          cvs[i].width=Math.round(PW*DPR); cvs[i].height=Math.round(PH*DPR);
          cvs[i].style.width=PW+'px'; cvs[i].style.height=PH+'px';
        }
        colsEl.style.width=PW+'px'; colsEl.style.height=PH+'px';
        ovCv.width=Math.round(W*DPR); ovCv.height=Math.round(H*DPR);
        ovCv.style.width=W+'px'; ovCv.style.height=H+'px';
        rebuildSprites();
        baseDirty=true;
      }
      function applyPlane(){
        plane.style.transform='translate(-50%,-50%) rotateX('+cam.tilt.toFixed(3)+'deg) rotateZ('+cam.rz.toFixed(3)+'deg)';
      }
      function planeX(x){return PW/2+(x-cam.cx)*cam.s;}
      function planeY(y){return PH/2-(y-cam.cy)*cam.s;}
      // Exact match of the CSS transform chain: rotateZ -> rotateX -> perspective (origin = stage centre)
      function project(px, py, z){
        var dx=px-PW/2, dy=py-PH/2, b=cam.rz*DEG, a=cam.tilt*DEG, zz=z||0;
        var x1=dx*Math.cos(b)-dy*Math.sin(b);
        var y1=dx*Math.sin(b)+dy*Math.cos(b);
        var y2=y1*Math.cos(a)-zz*Math.sin(a);
        var z2=y1*Math.sin(a)+zz*Math.cos(a);
        var k=PERS/Math.max(1, PERS-z2);
        return {x:W/2+x1*k, y:H/2+y2*k, k:k};
      }

      // ---------------- Theme palette & sprites ----------------
      var T={
        isLight:false,
        ocean:'#06080b', oceanInner:'rgba(30,42,56,0.32)', oceanMid:'rgba(14,20,28,0.14)', oceanOuter:'rgba(3,5,8,0.7)',
        grid:'rgba(140,170,205,0.08)', dotRGB:'218,232,248',
        worldGrad:['#222830','#2b333d','#20262e'], worldStroke:'rgba(170,190,210,0.40)',
        chinaGrad:['#2b3440','#364150','#2c3542'], provStroke:'rgba(195,212,232,0.34)',
        activeRGB:'255,146,36', activeStrokeRGB:'255,170,80',
        outlineOuter:'rgba(160,195,228,0.25)', outlineInner:'rgba(215,230,245,0.78)',
        dashFill:'rgba(205,224,242,0.75)', dashStroke:'rgba(215,232,248,0.85)',
        primaryRGB:'255,148,42', primarySoftRGB:'255,185,95', accentHex:'#ff9224', accentSoft:'#ffd296',
        alertRGB:'255,42,58', alertSoftHex:'#ff8a96', alertHex:'#ff2a3a',
        silverRGB:'216,226,236', arcColor:'rgba(216,226,236,0.38)',
        tabBg:'rgba(18,24,32,0.72)', tabBorder:'rgba(190,206,224,0.45)', tabText:'#d8e2ec', tabSub:'rgba(180,195,212,0.78)',
        bracketStroke:'rgba(222,232,242,0.82)', rulerColor:'rgba(220,232,244,0.78)', rulerMuted:'rgba(205,220,235,0.75)',
        boxBg:'rgba(12,18,24,0.88)', boxStroke:'rgba(220,232,244,0.65)', boxText:'#eef4fa',
        hintColor:'rgba(174,184,196,0.62)', gaugeTrack:'rgba(170,188,206,0.22)',
        gaugeText:'#e8eef5', gaugeSub:'rgba(180,194,210,0.82)', pingText:'rgba(255,196,202,0.85)',
        selBracket:'#eef4fa', dotCenter:'#ffb868'
      };
      var dotWorld=null, dotChina=null;
      function makeDots(ctx, alpha, rgb){
        var tile=document.createElement('canvas'); tile.width=10; tile.height=10;
        var t=tile.getContext('2d');
        t.fillStyle='rgba('+(rgb||T.dotRGB)+','+alpha+')';
        t.beginPath(); t.arc(2.5,2.5,1.05,0,Math.PI*2); t.arc(7.5,7.5,0.85,0,Math.PI*2); t.fill();
        return ctx.createPattern(tile,'repeat');
      }
      function glowSprite(rgbStr){
        var c=document.createElement('canvas'); c.width=128; c.height=128;
        var x=c.getContext('2d'), gr=x.createRadialGradient(64,64,0,64,64,64);
        gr.addColorStop(0,'rgba('+rgbStr+',0.85)');
        gr.addColorStop(0.35,'rgba('+rgbStr+',0.35)');
        gr.addColorStop(0.7,'rgba('+rgbStr+',0.08)');
        gr.addColorStop(1,'rgba('+rgbStr+',0)');
        x.fillStyle=gr; x.fillRect(0,0,128,128);
        return c;
      }
      function tickRingSprite(rgbStr, softRgb){
        var size=560, cx=280, r=210, c=document.createElement('canvas'); c.width=size; c.height=size;
        var x=c.getContext('2d'), pr=rgbStr||T.primaryRGB, sr=softRgb||T.primarySoftRGB;
        var halo=x.createRadialGradient(cx,cx,r-28,cx,cx,r+32);
        halo.addColorStop(0,'rgba('+pr+',0)'); halo.addColorStop(0.45,'rgba('+pr+',0.28)');
        halo.addColorStop(0.55,'rgba('+sr+',0.36)'); halo.addColorStop(1,'rgba('+pr+',0)');
        x.fillStyle=halo; x.beginPath(); x.arc(cx,cx,r+32,0,Math.PI*2); x.fill();
        x.strokeStyle='rgba('+sr+',0.72)'; x.lineWidth=1.6; x.beginPath(); x.arc(cx,cx,r+10,0,Math.PI*2); x.stroke();
        x.strokeStyle='rgba('+pr+',0.55)'; x.lineWidth=1.2; x.beginPath(); x.arc(cx,cx,r-10,0,Math.PI*2); x.stroke();
        for(var i=0;i<108;i++){
          var ang=i/108*Math.PI*2, maj=(i%9===0);
          x.strokeStyle=maj?'rgba('+sr+',0.95)':'rgba('+pr+',0.78)';
          x.lineWidth=maj?3.2:2.1;
          x.beginPath();
          x.moveTo(cx+Math.cos(ang)*(r-(maj?9:6)), cx+Math.sin(ang)*(r-(maj?9:6)));
          x.lineTo(cx+Math.cos(ang)*(r+(maj?9:6)), cx+Math.sin(ang)*(r+(maj?9:6)));
          x.stroke();
        }
        return c;
      }
      var orangeGlow=glowSprite(T.primaryRGB), redGlow=glowSprite(T.alertRGB), silverGlow=glowSprite(T.silverRGB);
      var ringSprite=tickRingSprite(T.primaryRGB, T.primarySoftRGB);
      function rebuildSprites(){
        dotWorld=makeDots(mctx, T.isLight?0.055:0.085, T.dotRGB);
        dotChina=makeDots(mctx, T.isLight?0.08:0.125, T.dotRGB);
        orangeGlow=glowSprite(T.primaryRGB);
        redGlow=glowSprite(T.alertRGB);
        silverGlow=glowSprite(T.silverRGB);
        ringSprite=tickRingSprite(T.primaryRGB, T.primarySoftRGB);
      }

      // ---------------- Data model ----------------
      var targets=[], arcs=[], provTint={}, stats={a:0,cross:0,enrich:0,iso:0,total:0};
      var theaterLabel=(stage.getAttribute('data-theater')||'覆盖地区');

      function computeStats(recs){
        var core=0,a=0,cross=0,rich=0,iso=0;
        for(var i=0;i<recs.length;i++){
          var r=recs[i];
          if(r.iso){iso++;}else{core++; if(r.tier==='A'){a++;}}
          if(Number(r.hits_count||0)>=2){cross++;}
          if(r.enrich!=='recall_only'){rich++;}
        }
        var n=Math.max(1,recs.length);
        return {a:core?a/core*100:0, cross:cross/n*100, enrich:rich/n*100, iso:iso/n*100, total:recs.length};
      }

      function rebuild(geo, recs, nowT){
        var prev={};
        for(var i=0;i<targets.length;i++){prev[targets[i].city]=targets[i];}
        var beacons=(geo&&geo.beacons)||[];
        var rankA=beacons.slice().sort(function(p,q){return (q.tier_a||0)-(p.tier_a||0);});
        var primarySet={};
        for(var ra=0;ra<rankA.length && ra<3;ra++){if((rankA[ra].tier_a||0)>0){primarySet[rankA[ra].city]=true;}}
        var next=[], appearIdx=0;
        for(var bi=0;bi<beacons.length;bi++){
          var b=beacons[bi];
          var kind=(b.total_core||0)>0?(primarySet[b.city]?'primary':'normal'):'iso';
          var old=prev[b.city];
          next.push({
            city:b.city, province:b.province||'', x:b.value[0]*DEG, y:mercY(b.value[1]), lon:b.value[0], lat:b.value[1],
            total:(b.total_all||b.value[2]||1), total_core:b.total_core||0, tier_a:b.tier_a||0, tier_b:b.tier_b||0,
            isolated:b.isolated||0, companies:b.companies||[], kind:kind,
            appear: old?old.appear:(nowT+0.06*(appearIdx++)), px:0, py:0, r:0, seed:bi*0.37
          });
        }
        targets=next;
        arcs=(geo&&geo.arcs)||[];
        provTint=(geo&&geo.prov_map)||{};
        stats=computeStats(recs||[]);
        buildDom();
        baseDirty=true;
      }

      // ---------------- DOM: stacked 3D rings + upright labels ----------------
      var domCols=[], domLabels=[];
      function ringBorderColor(kind, k){
        var oc=kind==='iso'?T.alertRGB:T.primaryRGB;
        var sc=kind==='iso'?T.alertRGB:T.primarySoftRGB;
        return k===0?'rgba('+oc+',0.92)':(k===1?'rgba('+sc+',0.72)':'rgba('+T.silverRGB+','+(0.62-k*0.1).toFixed(2)+')');
      }
      function buildDom(){
        while(colsEl.firstChild){colsEl.removeChild(colsEl.firstChild);}
        while(labelsEl.firstChild){labelsEl.removeChild(labelsEl.firstChild);}
        domCols=[]; domLabels=[];
        var ranked=targets.slice().sort(function(p,q){return q.total-p.total;});
        var labelSet={};
        for(var i=0;i<ranked.length && i<14;i++){labelSet[ranked[i].city]=true;}
        if(state.city!=='all'){labelSet[state.city]=true;}
        for(var ti=0;ti<targets.length;ti++){
          var t=targets[ti];
          if(!labelSet[t.city]){continue;}
          var col=document.createElement('div'); col.className='hud-col';
          var rings=[];
          for(var k=0;k<5;k++){
            var rEl=document.createElement('div'); rEl.className='hud-ring';
            var sz=84-k*4;
            rEl.style.width=sz+'px'; rEl.style.height=sz+'px';
            rEl.style.marginLeft=(-sz/2)+'px'; rEl.style.marginTop=(-sz/2)+'px';
            rEl.style.borderWidth=k===0?'2px':'1.4px';
            rEl.style.borderColor=ringBorderColor(t.kind, k);
            col.appendChild(rEl); rings.push({el:rEl, z:(k+1)*13});
          }
          colsEl.appendChild(col);
          domCols.push({t:t, col:col, rings:rings});

          var lab=document.createElement('button'); lab.type='button';
          lab.className='hud-label '+t.kind+(state.city===t.city?' selected':'');
          var tt=document.createElement('div'); tt.className='hud-label-t';
          tt.textContent=t.kind==='primary'?'重点攻坚集群':(t.kind==='iso'?'同业隔离区':'客户覆盖区');
          var ss=document.createElement('div'); ss.className='hud-label-s';
          ss.textContent=t.city+' · 核心 '+t.total_core+' 家'+(t.tier_a?' · A级 '+t.tier_a:'')+(t.isolated?' · 隔离 '+t.isolated:'');
          lab.appendChild(tt); lab.appendChild(ss);
          lab.addEventListener('click',(function(c){return function(ev){ev.stopPropagation(); introDone=true; selectCityFromMap(c);};})(t.city));
          labelsEl.appendChild(lab);
          domLabels.push({t:t, el:lab, x:0, y:0});
        }
      }

      // ---------------- View goals ----------------
      var CHINA_BOX={minX:73.5*DEG,maxX:135*DEG,minY:mercY(18),maxY:mercY(53.5)};
      function offsetGoalForSafe(g){
        var offX=safe.ux-W/2, offY=safe.uy-H/2;
        if(Math.abs(offX)<=1 && Math.abs(offY)<=1){return g;}
        var b=g.rz*DEG, a=g.tilt*DEG, ca=Math.max(0.3, Math.cos(a)), sa=Math.sin(a);
        var denom=Math.max(120, PERS*ca+offY*sa);
        var y1=offY*PERS/denom;
        var k0=PERS/Math.max(1, PERS-y1*sa);
        var x1=offX/k0;
        var dxT=x1*Math.cos(b)+y1*Math.sin(b);
        var dyT=-x1*Math.sin(b)+y1*Math.cos(b);
        return {cx:g.cx-dxT/g.s, cy:g.cy+dyT/g.s, s:g.s, tilt:g.tilt, rz:g.rz};
      }
      function fitBox(minX,maxX,minY,maxY,fw,fh,tilt){
        var bw=Math.max(maxX-minX,1e-4), bh=Math.max(maxY-minY,1e-4);
        var uw=safe.isHud?safe.uw:W;
        var uh=safe.isHud?Math.max(180, safe.uh-96):H;
        return {cx:(minX+maxX)/2, cy:(minY+maxY)/2, s:Math.min(uw*fw/bw, uh*fh/(bh*Math.cos(tilt*DEG)))};
      }
      function computeGoal(view, city){
        refreshSafe();
        var uw=safe.isHud?safe.uw:W;
        if(view==='national' || !targets.length){
          var n=fitBox(CHINA_BOX.minX,CHINA_BOX.maxX,CHINA_BOX.minY,CHINA_BOX.maxY,0.92,0.84,38);
          return offsetGoalForSafe({cx:n.cx, cy:n.cy+0.025, s:Math.max(S_MIN,n.s), tilt:38, rz:-2});
        }
        var list=targets;
        if(city && city!=='all'){
          var sel=[]; for(var i=0;i<targets.length;i++){if(targets[i].city===city){sel.push(targets[i]);}}
          if(sel.length){list=sel;}
        }
        var minX=1e9,maxX=-1e9,minY=1e9,maxY=-1e9;
        for(var j=0;j<list.length;j++){
          if(list[j].x<minX){minX=list[j].x;} if(list[j].x>maxX){maxX=list[j].x;}
          if(list[j].y<minY){minY=list[j].y;} if(list[j].y>maxY){maxY=list[j].y;}
        }
        if(list.length===1){
          return offsetGoalForSafe({cx:minX, cy:minY+0.0016, s:Math.min(S_MAX, uw*0.46/(1.3*DEG)), tilt:48, rz:-4});
        }
        if(maxX-minX>26*DEG){return computeGoal('national', 'all');}
        var pad=0.18*DEG;
        var fb=fitBox(minX-pad,maxX+pad,minY-pad,maxY+pad,safe.isHud?0.42:0.34,safe.isHud?0.38:0.28,46);
        return offsetGoalForSafe({cx:fb.cx, cy:fb.cy+(maxY-minY)*0.12, s:Math.max(S_MIN,Math.min(S_MAX,fb.s)), tilt:46, rz:-4});
      }
      function setGoal(g){goal.cx=g.cx; goal.cy=g.cy; goal.s=g.s; goal.tilt=g.tilt; goal.rz=g.rz;}

      // ---------------- Base map (redrawn only when the camera moves) ----------------
      function tracePolys(ctx, polys){
        var hx=PW/2, hy=PH/2, s=cam.s, cx=cam.cx, cy=cam.cy;
        for(var p=0;p<polys.length;p++){
          var P=polys[p];
          var l=hx+(P.minX-cx)*s, r=hx+(P.maxX-cx)*s, t=hy-(P.maxY-cy)*s, b=hy-(P.minY-cy)*s;
          if(r<0||l>PW||b<0||t>PH){continue;}
          for(var q=0;q<P.rings.length;q++){
            var A=P.rings[q];
            ctx.moveTo(hx+(A[0]-cx)*s, hy-(A[1]-cy)*s);
            for(var i=2;i<A.length;i+=2){ctx.lineTo(hx+(A[i]-cx)*s, hy-(A[i+1]-cy)*s);}
            ctx.closePath();
          }
        }
      }
      function drawBase(){
        var ctx=mctx;
        ctx.setTransform(DPR,0,0,DPR,0,0);
        ctx.fillStyle=T.ocean; ctx.fillRect(0,0,PW,PH);
        var og=ctx.createRadialGradient(PW/2,PH/2,PW*0.06,PW/2,PH/2,PW*0.62);
        og.addColorStop(0,T.oceanInner); og.addColorStop(0.6,T.oceanMid); og.addColorStop(1,T.oceanOuter);
        ctx.fillStyle=og; ctx.fillRect(0,0,PW,PH);

        // Graticule (adaptive step)
        var steps=[0.25,0.5,1,2,5,10], step=10;
        for(var si=0;si<steps.length;si++){if(steps[si]*DEG*cam.s>=110){step=steps[si];break;}}
        var lonL=(cam.cx-(PW/2)/cam.s)/DEG, lonR=(cam.cx+(PW/2)/cam.s)/DEG;
        var latB=invMercY(cam.cy-(PH/2)/cam.s), latT=invMercY(cam.cy+(PH/2)/cam.s);
        ctx.strokeStyle=T.grid; ctx.lineWidth=1; ctx.beginPath();
        for(var lo=Math.ceil(lonL/step)*step; lo<=lonR; lo+=step){var gx=planeX(lo*DEG); ctx.moveTo(gx,0); ctx.lineTo(gx,PH);}
        for(var la=Math.ceil(latB/step)*step; la<=latT; la+=step){var gy=planeY(mercY(la)); ctx.moveTo(0,gy); ctx.lineTo(PW,gy);}
        ctx.stroke();

        // Neighbouring countries
        if(worldPolys.length){
          var wf=ctx.createLinearGradient(0,0,PW,PH);
          wf.addColorStop(0,T.worldGrad[0]); wf.addColorStop(0.5,T.worldGrad[1]); wf.addColorStop(1,T.worldGrad[2]);
          ctx.beginPath(); tracePolys(ctx, worldPolys);
          ctx.fillStyle=wf; ctx.fill('evenodd');
          ctx.save(); ctx.clip('evenodd'); ctx.fillStyle=dotWorld; ctx.fillRect(0,0,PW,PH); ctx.restore();
          ctx.strokeStyle=T.worldStroke; ctx.lineWidth=0.85; ctx.stroke();
        }

        // China provinces
        var cf=ctx.createLinearGradient(PW*0.2,PH*0.2,PW*0.8,PH*0.8);
        cf.addColorStop(0,T.chinaGrad[0]); cf.addColorStop(0.5,T.chinaGrad[1]); cf.addColorStop(1,T.chinaGrad[2]);
        ctx.beginPath(); tracePolys(ctx, provPolys);
        ctx.fillStyle=cf; ctx.fill('evenodd');
        ctx.save(); ctx.clip('evenodd'); ctx.fillStyle=dotChina; ctx.fillRect(0,0,PW,PH); ctx.restore();
        ctx.strokeStyle=T.provStroke; ctx.lineWidth=0.8; ctx.stroke();

        // Active provinces tint (lead density)
        for(var pi2=0;pi2<provPolys.length;pi2++){
          var pv=provPolys[pi2], st=provTint[pv.name];
          if(!st){continue;}
          ctx.beginPath(); tracePolys(ctx, [pv]);
          ctx.fillStyle='rgba('+T.activeRGB+','+((T.isLight?0.06:0.025)+(T.isLight?0.08:0.05)*(st.ratio||0)).toFixed(3)+')';
          ctx.fill('evenodd');
          ctx.strokeStyle='rgba('+T.activeStrokeRGB+','+(0.38+0.32*(st.ratio||0)).toFixed(3)+')';
          ctx.lineWidth=1.15; ctx.stroke();
        }

        // National outline double stroke
        ctx.save(); ctx.lineJoin='round'; ctx.lineCap='round';
        ctx.beginPath(); tracePolys(ctx, outlinePolys);
        ctx.strokeStyle=T.outlineOuter; ctx.lineWidth=3.4; ctx.stroke();
        ctx.strokeStyle=T.outlineInner; ctx.lineWidth=1.25; ctx.stroke();
        ctx.restore();

        // South China Sea dash line
        if(dashPolys.length){
          ctx.beginPath(); tracePolys(ctx, dashPolys);
          ctx.fillStyle=T.dashFill; ctx.fill();
          ctx.strokeStyle=T.dashStroke; ctx.lineWidth=1; ctx.stroke();
        }
        drawn.cx=cam.cx; drawn.cy=cam.cy; drawn.s=cam.s;
        baseDirty=false;
      }

      // ---------------- Coverage radii ----------------
      function computeRadii(){
        var maxTot=1, base=Math.max(0.75, Math.min(1.35, W/820));
        for(var i=0;i<targets.length;i++){
          var t=targets[i];
          t.px=planeX(t.x); t.py=planeY(t.y);
          if(t.total>maxTot){maxTot=t.total;}
        }
        for(var a=0;a<targets.length;a++){
          var ta=targets[a], d=1e9;
          for(var b=0;b<targets.length;b++){
            if(a===b){continue;}
            var ddx=targets[b].px-ta.px, ddy=targets[b].py-ta.py, dd=Math.sqrt(ddx*ddx+ddy*ddy);
            if(dd<d){d=dd;}
          }
          var want=(30+96*Math.sqrt(ta.total/maxTot))*base;
          ta.r=Math.max(10, Math.min(want, d*0.47));
        }
      }

      // ---------------- FX layer (per frame) ----------------
      var introStart=performance.now(), introDone=REDUCED_MOTION, INTRO_END=3.0;
      var introFrom=null, introTo=null;
      function drawFx(t){
        var ctx=fctx;
        ctx.setTransform(DPR,0,0,DPR,0,0);
        ctx.clearRect(0,0,PW,PH);
        var hub=targets.length?targets.slice().sort(function(p,q){return q.total-p.total;})[0]:null;

        // Corridors between hub and peers
        for(var ai=0;ai<arcs.length;ai++){
          var ac=arcs[ai];
          var x0=planeX(ac.coords[0][0]*DEG), y0=planeY(mercY(ac.coords[0][1]));
          var x2=planeX(ac.coords[1][0]*DEG), y2=planeY(mercY(ac.coords[1][1]));
          var mx=(x0+x2)/2, my=(y0+y2)/2, ddx=x2-x0, ddy=y2-y0, len=Math.sqrt(ddx*ddx+ddy*ddy)||1;
          var cx1=mx-ddy/len*len*0.22, cy1=my+ddx/len*len*0.22;
          var vis=clamp01((t-2.2)/0.6);
          if(vis<=0){continue;}
          ctx.save(); ctx.globalAlpha=vis;
          ctx.strokeStyle=T.arcColor; ctx.lineWidth=1.3; ctx.setLineDash([7,6]);
          ctx.beginPath(); ctx.moveTo(x0,y0); ctx.quadraticCurveTo(cx1,cy1,x2,y2); ctx.stroke(); ctx.setLineDash([]);
          var u=(t*0.22+ai*0.17)%1, iu=1-u;
          var dxp=iu*iu*x0+2*iu*u*cx1+u*u*x2, dyp=iu*iu*y0+2*iu*u*cy1+u*u*y2;
          ctx.drawImage(orangeGlow, dxp-12, dyp-12, 24, 24);
          ctx.fillStyle=T.accentSoft; ctx.beginPath(); ctx.arc(dxp,dyp,2.4,0,Math.PI*2); ctx.fill();
          ctx.restore();
        }

        // Coverage circles
        for(var i=0;i<targets.length;i++){
          var tg=targets[i], dt=t-tg.appear;
          if(dt<0){continue;}
          var pop=easeOutBack(dt/0.5), r=tg.r*pop, alpha=clamp01(dt/0.25);
          var selected=(state.city!=='all' && state.city===tg.city);
          var dim=(state.city!=='all' && !selected)?0.45:1;
          ctx.save(); ctx.globalAlpha=alpha*dim;
          var fg=ctx.createRadialGradient(tg.px,tg.py,0,tg.px,tg.py,Math.max(1,r));
          if(tg.kind==='primary'){fg.addColorStop(0,'rgba('+T.primaryRGB+',0.22)'); fg.addColorStop(0.55,'rgba('+T.primaryRGB+',0.08)'); fg.addColorStop(1,'rgba('+T.primaryRGB+',0.02)');}
          else if(tg.kind==='iso'){fg.addColorStop(0,'rgba('+T.alertRGB+',0.18)'); fg.addColorStop(1,'rgba('+T.alertRGB+',0.02)');}
          else{fg.addColorStop(0,'rgba('+T.silverRGB+',0.14)'); fg.addColorStop(0.7,'rgba('+T.silverRGB+',0.05)'); fg.addColorStop(1,'rgba('+T.silverRGB+',0.01)');}
          ctx.fillStyle=fg; ctx.beginPath(); ctx.arc(tg.px,tg.py,Math.max(1,r),0,Math.PI*2); ctx.fill();

          if(tg.kind==='primary' && r>18){
            ctx.save(); ctx.translate(tg.px,tg.py); ctx.rotate(t*0.14+i*0.8);
            var dr=r*(280/210); ctx.drawImage(ringSprite,-dr,-dr,dr*2,dr*2); ctx.restore();
            ctx.save(); ctx.translate(tg.px,tg.py); ctx.rotate(-t*0.22);
            ctx.strokeStyle='rgba('+T.primarySoftRGB+',0.65)'; ctx.lineWidth=1.5; ctx.setLineDash([12,8]);
            ctx.beginPath(); ctx.arc(0,0,r*0.74,0,Math.PI*2); ctx.stroke(); ctx.restore();
            ctx.strokeStyle='rgba('+T.silverRGB+',0.42)'; ctx.lineWidth=1.1;
            ctx.beginPath(); ctx.arc(tg.px,tg.py,r*1.09,0,Math.PI*2); ctx.stroke();
          }else{
            var rc=tg.kind==='iso'?'rgba('+T.alertRGB+',0.78)':(tg.kind==='primary'?'rgba('+T.primarySoftRGB+',0.85)':'rgba('+T.silverRGB+',0.72)');
            ctx.strokeStyle=rc; ctx.lineWidth=1.5;
            if(tg.kind==='iso'){ctx.setLineDash([6,5]);}
            ctx.beginPath(); ctx.arc(tg.px,tg.py,r,0,Math.PI*2); ctx.stroke(); ctx.setLineDash([]);
            if(r>22){
              ctx.save(); ctx.strokeStyle='rgba('+T.silverRGB+',0.25)'; ctx.lineWidth=1; ctx.setLineDash([6,8]);
              ctx.beginPath(); ctx.arc(tg.px,tg.py,r*0.66,0,Math.PI*2); ctx.stroke(); ctx.restore();
              ctx.strokeStyle='rgba('+T.silverRGB+',0.72)'; ctx.lineWidth=1.4; ctx.beginPath();
              ctx.moveTo(tg.px-r-6,tg.py); ctx.lineTo(tg.px-r+4,tg.py);
              ctx.moveTo(tg.px+r-4,tg.py); ctx.lineTo(tg.px+r+6,tg.py);
              ctx.moveTo(tg.px,tg.py-r-6); ctx.lineTo(tg.px,tg.py-r+4);
              ctx.moveTo(tg.px,tg.py+r-4); ctx.lineTo(tg.px,tg.py+r+6);
              ctx.stroke();
            }
          }

          var coreScale=Math.max(0.35, Math.min(1, r/70));
          var glow=tg.kind==='iso'?redGlow:orangeGlow, gs=110*coreScale;
          ctx.drawImage(glow, tg.px-gs/2, tg.py-gs/2, gs, gs);
          var pulse=(t*0.7+i*0.19)%1;
          ctx.strokeStyle=tg.kind==='iso'?'rgba('+T.alertRGB+','+((1-pulse)*0.75).toFixed(3)+')':'rgba('+T.primaryRGB+','+((1-pulse)*0.75).toFixed(3)+')';
          ctx.lineWidth=1.7; ctx.beginPath(); ctx.arc(tg.px,tg.py,10+pulse*r*0.5,0,Math.PI*2); ctx.stroke();
          ctx.strokeStyle=tg.kind==='iso'?'rgba('+T.alertRGB+',0.9)':'rgba('+T.primaryRGB+',0.9)'; ctx.lineWidth=2;
          ctx.beginPath(); ctx.arc(tg.px,tg.py,26*coreScale,0,Math.PI*2); ctx.stroke();
          ctx.strokeStyle='rgba('+(tg.kind==='iso'?T.alertRGB:T.primarySoftRGB)+',0.85)'; ctx.lineWidth=1.5;
          ctx.beginPath(); ctx.arc(tg.px,tg.py,13*coreScale,0,Math.PI*2); ctx.stroke();
          ctx.fillStyle=tg.kind==='iso'?T.alertSoftHex:T.dotCenter; ctx.beginPath(); ctx.arc(tg.px,tg.py,3.2,0,Math.PI*2); ctx.fill();

          if(selected){
            ctx.strokeStyle=T.selBracket; ctx.lineWidth=2.2;
            for(var cq=0;cq<4;cq++){
              var ang=cq*Math.PI/2+Math.PI/4+t*0.9;
              ctx.beginPath(); ctx.arc(tg.px,tg.py,r+16,ang-0.16,ang+0.16); ctx.stroke();
            }
          }
          ctx.restore();

          // Peer / channel red pings offset from the cluster centre
          if(tg.isolated>0 && tg.kind!=='iso'){
            var cyc=(t*0.45+tg.seed)%1;
            if(cyc<0.6){
              var bl=Math.sin(cyc/0.6*Math.PI);
              var rx=tg.px+r*0.62, ry=tg.py-r*0.38;
              ctx.save(); ctx.globalAlpha=bl*0.9*alpha*dim;
              ctx.drawImage(redGlow, rx-16, ry-16, 32, 32);
              ctx.fillStyle=T.alertHex; ctx.beginPath(); ctx.arc(rx,ry,3,0,Math.PI*2); ctx.fill();
              ctx.strokeStyle='rgba('+T.alertRGB+',0.7)'; ctx.lineWidth=1;
              ctx.beginPath(); ctx.arc(rx,ry,7+cyc*14,0,Math.PI*2); ctx.stroke();
              ctx.font='10px '+MONO; ctx.fillStyle=T.pingText;
              ctx.fillText('同业 ×'+tg.isolated, rx+10, ry+3);
              ctx.restore();
            }
          }
        }

        // Intro target lock on the hub cluster
        if(!REDUCED_MOTION && hub && t>=1.1 && t<=2.35){
          var lp=clamp01((t-1.1)/0.75), fo=t>2.15?1-clamp01((t-2.15)/0.2):1;
          var lockR=lerp(Math.max(120,hub.r*2.2), Math.max(40,hub.r*0.7), easeOutCubic(lp));
          ctx.save(); ctx.globalAlpha=clamp01((t-1.1)/0.15)*fo;
          ctx.strokeStyle='rgba('+T.primarySoftRGB+',0.45)'; ctx.lineWidth=1.2; ctx.setLineDash([8,6]);
          ctx.beginPath();
          ctx.moveTo(hub.px-lockR*1.6,hub.py); ctx.lineTo(hub.px+lockR*1.6,hub.py);
          ctx.moveTo(hub.px,hub.py-lockR*1.6); ctx.lineTo(hub.px,hub.py+lockR*1.6);
          ctx.stroke(); ctx.setLineDash([]);
          ctx.strokeStyle=T.accentHex; ctx.lineWidth=2.4; ctx.beginPath(); ctx.arc(hub.px,hub.py,lockR,0,Math.PI*2); ctx.stroke();
          ctx.strokeStyle='rgba('+T.alertRGB+',0.85)'; ctx.lineWidth=1.5; ctx.beginPath(); ctx.arc(hub.px,hub.py,lockR*0.62,0,Math.PI*2); ctx.stroke();
          ctx.strokeStyle=T.selBracket; ctx.lineWidth=2;
          for(var lq=0;lq<4;lq++){
            var la2=lq*Math.PI/2+Math.PI/4+t*0.9;
            ctx.beginPath(); ctx.arc(hub.px,hub.py,lockR+16,la2-0.16,la2+0.16); ctx.stroke();
          }
          ctx.restore();
        }
      }

      // ---------------- DOM markers per frame ----------------
      function updateDom(t){
        for(var i=0;i<domCols.length;i++){
          var dc=domCols[i], tg=dc.t, dt=t-tg.appear;
          if(dt<0 || tg.r<16){dc.col.style.display='none'; continue;}
          dc.col.style.display='block';
          dc.col.style.transform='translate3d('+tg.px.toFixed(1)+'px,'+tg.py.toFixed(1)+'px,0px)';
          var sc=Math.max(0.4, Math.min(1.15, tg.r/72));
          for(var k=0;k<dc.rings.length;k++){
            var rg=dc.rings[k], rp=easeOutCubic((dt-k*0.06)/0.45);
            var z=rg.z*rp*sc+Math.sin(t*2.2-k*0.65+i)*2.2;
            rg.el.style.transform='translate3d(0,0,'+z.toFixed(2)+'px) scale('+(lerp(0.55,1,rp)*sc).toFixed(3)+')';
            rg.el.style.opacity=(rp*(k===0?0.92:Math.max(0.16,0.78-k*0.13))).toFixed(3);
          }
        }
        var placed=[];
        var shownPts=[];
        var minLX=safe.isHud?Math.min(W-84, safe.left+94):84;
        var maxLX=Math.max(minLX, safe.isHud?(W-safe.right-94):(W-84));
        var minLY=safe.isHud?Math.min(H-96, safe.top+74):64;
        var maxLY=Math.max(minLY, safe.isHud?(H-safe.bottom-92):(H-96));
        var minVisX=safe.isHud?(safe.left-24):-80, maxVisX=safe.isHud?(W-safe.right+24):(W+80);
        var minVisY=safe.isHud?(safe.top-10):-20, maxVisY=safe.isHud?(H-safe.bottom+10):(H+20);
        var order=domLabels.slice().sort(function(p,q){return (state.city===q.t.city)-(state.city===p.t.city) || q.t.total-p.t.total;});
        for(var j=0;j<order.length;j++){
          var dl=order[j], tl=dl.t, dtl=t-tl.appear-0.1;
          if(dtl<0){dl.el.style.display='none'; continue;}
          var cp=project(tl.px, tl.py, 0);
          var crowded=false;
          for(var c=0;c<shownPts.length;c++){
            var ex=cp.x-shownPts[c].x, ey=cp.y-shownPts[c].y;
            if(tl.r<22 && ex*ex+ey*ey<70*70){crowded=true;break;}
          }
          if(crowded){dl.el.style.display='none'; continue;}
          var sp=project(tl.px, tl.py+tl.r*0.42, 0);
          if(sp.x<minVisX||sp.x>maxVisX||sp.y<minVisY||sp.y>maxVisY){dl.el.style.display='none'; continue;}
          shownPts.push(cp);
          dl.x=Math.max(minLX, Math.min(maxLX, sp.x)); dl.y=Math.max(minLY, Math.min(maxLY, sp.y));
          dl.el.style.opacity=easeOutCubic(dtl/0.35).toFixed(3);
          dl.el.classList.toggle('selected', state.city===tl.city);
          placed.push(dl);
        }
        for(var it=0;it<6;it++){
          for(var a=0;a<placed.length;a++){
            for(var b=a+1;b<placed.length;b++){
              var dx=placed[a].x-placed[b].x, dy=placed[a].y-placed[b].y;
              if(Math.abs(dx)<170 && Math.abs(dy)<36){
                var push=(dy>=0?1:-1)*(38-Math.abs(dy))*0.5;
                placed[a].y=Math.max(minLY, Math.min(maxLY, placed[a].y+push));
                placed[b].y=Math.max(minLY, Math.min(maxLY, placed[b].y-push));
              }
            }
          }
        }
        for(var pl=0;pl<placed.length;pl++){
          placed[pl].el.style.display='block';
          placed[pl].el.style.left=placed[pl].x.toFixed(1)+'px';
          placed[pl].el.style.top=placed[pl].y.toFixed(1)+'px';
        }
      }

      // ---------------- Screen-space HUD overlay ----------------
      function drawTab(ctx, x, y, w, label, sub, p, seed, alignRight){
        var h=18;
        ctx.save();
        if(alignRight){x=x-w;}
        ctx.beginPath(); ctx.moveTo(x,y); ctx.lineTo(x+w,y); ctx.lineTo(x+w-9,y+h); ctx.lineTo(x,y+h); ctx.closePath();
        ctx.fillStyle=T.tabBg; ctx.fill();
        ctx.strokeStyle=T.tabBorder; ctx.lineWidth=1; ctx.stroke();
        ctx.fillStyle=T.alertHex; ctx.beginPath(); ctx.moveTo(x+4,y+5); ctx.lineTo(x+9,y+9); ctx.lineTo(x+4,y+13); ctx.closePath(); ctx.fill();
        ctx.fillStyle=T.tabText; ctx.font='bold 10px '+SANS; ctx.textAlign='left';
        ctx.fillText(scramble(label,p,seed), x+14, y+12.5);
        if(sub){ctx.fillStyle=T.tabSub; ctx.font='9.5px '+MONO; ctx.fillText(scramble(sub,p,seed+3), x+14, y+h+12);}
        ctx.restore();
      }
      function drawGauge(ctx, cx, cy, r, val, label){
        ctx.save();
        ctx.strokeStyle=T.gaugeTrack; ctx.lineWidth=4; ctx.beginPath(); ctx.arc(cx,cy,r,0,Math.PI*2); ctx.stroke();
        var st=-Math.PI*0.75, en=st+clamp01(val/100)*Math.PI*1.75;
        ctx.strokeStyle=T.accentHex; ctx.lineWidth=4.5; ctx.beginPath(); ctx.arc(cx,cy,r,st,en); ctx.stroke();
        ctx.strokeStyle=T.accentSoft; ctx.lineWidth=1.6; ctx.beginPath(); ctx.arc(cx,cy,r+3.5,st,st+0.35); ctx.stroke();
        ctx.fillStyle=T.gaugeText; ctx.font='bold 11px '+MONO; ctx.textAlign='center'; ctx.fillText(String(Math.round(val)), cx, cy+4);
        ctx.fillStyle=T.gaugeSub; ctx.font='9px '+SANS; ctx.fillText(label, cx, cy+r+12);
        ctx.restore();
      }
      function drawOverlay(t){
        var ctx=octx;
        ctx.setTransform(DPR,0,0,DPR,0,0);
        ctx.clearRect(0,0,W,H);
        var p=clamp01(t/1.1), lineP=easeOutCubic(clamp01(t/1.15));
        var isHud=safe.isHud;
        var L=isHud?safe.left:0, R=isHud?(W-safe.right):W;
        var Tt=isHud?safe.top:0, B=isHud?(H-safe.bottom):H;
        var OW=Math.max(240, R-L), OH=Math.max(180, B-Tt), OCX=(L+R)/2;
        ctx.save(); ctx.globalAlpha=clamp01(t/0.35);

        ctx.strokeStyle=T.bracketStroke; ctx.lineWidth=2;
        var m=isHud?6:10, bl=isHud?18:20; ctx.beginPath();
        ctx.moveTo(L+m,Tt+m+bl); ctx.lineTo(L+m,Tt+m); ctx.lineTo(L+m+bl,Tt+m);
        ctx.moveTo(R-m-bl,Tt+m); ctx.lineTo(R-m,Tt+m); ctx.lineTo(R-m,Tt+m+bl);
        ctx.moveTo(L+m,B-m-bl); ctx.lineTo(L+m,B-m); ctx.lineTo(L+m+bl,B-m);
        ctx.moveTo(R-m-bl,B-m); ctx.lineTo(R-m,B-m); ctx.lineTo(R-m,B-m-bl);
        ctx.stroke();
        ctx.fillStyle=T.bracketStroke;
        ctx.fillRect(L+m+1,Tt+OH*0.32,2,14); ctx.fillRect(R-m-3,Tt+OH*0.32,2,14);

        var cLat=invMercY(cam.cy).toFixed(2), cLon=(cam.cx/DEG).toFixed(2);
        var shown=0; for(var i=0;i<targets.length;i++){if(t>=targets[i].appear){shown++;}}
        var ty=Tt+(isHud?12:16), tx=L+(isHud?16:22), trX=R-(isHud?16:22);
        drawTab(ctx, tx, ty, 148, '地图坐标', cLat+'°N '+cLon+'°E', p, 11, false);
        if(OW>=520){
          drawTab(ctx, tx+158, ty, Math.min(320, OW-(isHud?360:380)), '覆盖地区', theaterLabel+'  ·  地图标记 '+shown+'/'+targets.length, p, 17, false);
        }
        var baseZoomRef=(safe.isHud?safe.uw:W)*0.45/(75*DEG);
        var zoomX=(cam.s/Math.max(1e-4, baseZoomRef)).toFixed(1);
        drawTab(ctx, trX, ty, 172, '视角参数', '缩放 ×'+zoomX+'  倾角 '+Math.round(cam.tilt)+'°', p, 23, true);

        var half=Math.min(OW*0.35, 300)*lineP, ry=Tt+(isHud?52:58);
        ctx.strokeStyle=T.rulerColor; ctx.lineWidth=1.2; ctx.beginPath();
        ctx.moveTo(OCX-40,ry); ctx.lineTo(OCX-40-half,ry); ctx.moveTo(OCX-40,ry+4); ctx.lineTo(OCX-40-half,ry+4);
        ctx.moveTo(OCX+40,ry); ctx.lineTo(OCX+40+half,ry); ctx.moveTo(OCX+40,ry+4); ctx.lineTo(OCX+40+half,ry+4);
        ctx.stroke();
        for(var sq=0;sq<5;sq++){ctx.fillStyle=(sq===Math.floor(t*3)%5)?T.accentHex:T.tabText; ctx.fillRect(OCX-30+sq*13,ry-1,6,6);}

        // Bottom heading ruler: centre box shows live matched leads
        var maxSpan=Math.max(64, Math.min(OW/2-172, 320));
        var by=B-(isHud?48:50), span=maxSpan*lineP;
        ctx.strokeStyle=T.rulerColor; ctx.lineWidth=1.4; ctx.beginPath();
        ctx.moveTo(OCX-52,by); ctx.lineTo(OCX-52-span,by); ctx.moveTo(OCX+52,by); ctx.lineTo(OCX+52+span,by); ctx.stroke();
        if(lineP>0.35){
          ctx.save(); ctx.globalAlpha*=clamp01((lineP-0.35)/0.4);
          var stepX=maxSpan/6;
          for(var k=-6;k<=6;k++){
            if(k===0){continue;}
            var txx=OCX+k*stepX;
            ctx.strokeStyle=T.rulerColor; ctx.lineWidth=1.2; ctx.beginPath(); ctx.moveTo(txx,by-5); ctx.lineTo(txx,by+5); ctx.stroke();
            if(stepX>=26 || k%2===0){
              ctx.fillStyle=T.rulerMuted; ctx.font='9px '+MONO; ctx.textAlign='center';
              ctx.fillText(k<0?'-0'+Math.abs(k):'0'+k, txx, by+16);
            }
          }
          ctx.strokeStyle=T.rulerMuted; ctx.lineWidth=1; ctx.beginPath();
          for(var fx=OCX-stepX*6; fx<=OCX+stepX*6; fx+=10){
            if(Math.abs(fx-OCX)<56){continue;}
            ctx.moveTo(fx,by-8); ctx.lineTo(fx+(fx<OCX?4:-4),by-13);
          }
          ctx.stroke();
          ctx.fillStyle=T.boxBg; ctx.strokeStyle=T.boxStroke;
          ctx.fillRect(OCX-44,by-13,88,22); ctx.strokeRect(OCX-44,by-13,88,22);
          ctx.fillStyle=T.boxText; ctx.font='bold 13px '+MONO; ctx.textAlign='center';
          ctx.fillText(scramble(String(stats.total),p,41), OCX, by+3);
          ctx.fillStyle=T.gaugeSub; ctx.font='9px '+SANS; ctx.fillText('当前命中客户', OCX, by+30);
          ctx.restore();
        }

        var gr=isHud?14:15, gy=B-(isHud?40:42);
        drawGauge(ctx, L+34, gy, gr, stats.a, 'A级占比');
        drawGauge(ctx, L+80, gy, gr, stats.cross, '交叉验证');
        drawGauge(ctx, R-80, gy, gr, stats.enrich, '深度画像');
        drawGauge(ctx, R-34, gy, gr, stats.iso, '同业占比');

        if(OW>=460){
          ctx.fillStyle=T.hintColor; ctx.font='9.5px '+SANS; ctx.textAlign='left';
          ctx.fillText(isHud?'拖拽平移 · 滚轮缩放 · 右键旋转倾角 · 点击光圈锁定城市 · 双击复位 · 按 Esc 缩小报告':'拖拽平移 · 滚轮缩放 · 右键旋转倾角 · 点击光圈锁定城市 · 双击复位', tx, Tt+(isHud?72:80));
        }
        ctx.restore();
      }

      // ---------------- Interaction ----------------
      function hitTest(clientX, clientY){
        var rect=stage.getBoundingClientRect(), mx=clientX-rect.left, my=clientY-rect.top;
        var best=null, bestScore=1e9, ca=Math.cos(cam.tilt*DEG);
        for(var i=0;i<targets.length;i++){
          var tg=targets[i];
          var sp=project(tg.px,tg.py,0), rx=Math.max(14, tg.r*sp.k), ry2=Math.max(10, tg.r*sp.k*ca);
          var nx=(mx-sp.x)/rx, ny=(my-sp.y)/ry2, d=nx*nx+ny*ny;
          if(d<=1 && d*rx<bestScore){bestScore=d*rx; best=tg;}
        }
        return best;
      }
      function showTip(tg, clientX, clientY){
        if(!tipEl||!tg){return;}
        var rect=stage.getBoundingClientRect();
        while(tipEl.firstChild){tipEl.removeChild(tipEl.firstChild);}
        var hd=document.createElement('div'); hd.className='hud-tip-h';
        hd.textContent=tg.city+(tg.province?'（'+tg.province+'）':''); tipEl.appendChild(hd);
        var st=document.createElement('div'); st.className='hud-tip-s';
        st.textContent='核心 '+tg.total_core+' 家 · A级 '+tg.tier_a+' · B级 '+tg.tier_b+' · 同业隔离 '+tg.isolated;
        tipEl.appendChild(st);
        var cs=tg.companies||[];
        for(var i=0;i<Math.min(5,cs.length);i++){
          var ln=document.createElement('div'); ln.className='hud-tip-l';
          ln.textContent='['+(cs[i].priority||cs[i].tier||'-')+'] '+cs[i].name+(cs[i].scale_cap && cs[i].scale_cap!=='-'?'（'+cs[i].scale_cap+'）':'');
          tipEl.appendChild(ln);
        }
        tipEl.style.left=Math.max(safe.left+8, Math.min(rect.width-safe.right-330, clientX-rect.left+14))+'px';
        tipEl.style.top=Math.max(safe.top+8, Math.min(rect.height-safe.bottom-150, clientY-rect.top-10))+'px';
        tipEl.classList.remove('is-hidden');
      }
      function hideTip(){if(tipEl){tipEl.classList.add('is-hidden');}}
      var drag={on:false, btn:0, x:0, y:0, moved:0};
      stage.addEventListener('contextmenu', function(e){e.preventDefault();});
      stage.addEventListener('pointerdown', function(e){
        if(e.target && e.target.closest && e.target.closest('.hud-label')){return;}
        drag.on=true; drag.btn=e.button; drag.x=e.clientX; drag.y=e.clientY; drag.moved=0;
        stage.classList.add('is-dragging');
        if(stage.setPointerCapture){try{stage.setPointerCapture(e.pointerId);}catch(_){}}
      });
      stage.addEventListener('pointermove', function(e){
        if(drag.on){
          var dx=e.clientX-drag.x, dy=e.clientY-drag.y;
          drag.x=e.clientX; drag.y=e.clientY; drag.moved+=Math.abs(dx)+Math.abs(dy);
          if(drag.moved<4){return;}
          introDone=true;
          if(drag.btn===2 || e.shiftKey){
            cam.rz=goal.rz=cam.rz+dx*0.15;
            cam.tilt=goal.tilt=Math.max(18, Math.min(62, cam.tilt-dy*0.15));
          }else{
            var b=cam.rz*DEG, dyp=dy/Math.max(0.3,Math.cos(cam.tilt*DEG));
            var pdx=dx*Math.cos(b)+dyp*Math.sin(b), pdy=-dx*Math.sin(b)+dyp*Math.cos(b);
            cam.cx=goal.cx=cam.cx-pdx/cam.s; cam.cy=goal.cy=cam.cy+pdy/cam.s;
            goal.s=cam.s;
          }
          hideTip(); return;
        }
        var hit=hitTest(e.clientX,e.clientY);
        stage.style.cursor=hit?'pointer':'grab';
        if(hit){showTip(hit,e.clientX,e.clientY);}else{hideTip();}
      });
      stage.addEventListener('pointerleave', hideTip);
      stage.addEventListener('pointerup', function(e){
        var click=drag.on && drag.moved<5 && drag.btn===0;
        drag.on=false; stage.classList.remove('is-dragging');
        if(click){
          var hit=hitTest(e.clientX,e.clientY);
          if(hit){introDone=true; selectCityFromMap(hit.city);}
        }
      });
      stage.addEventListener('dblclick', function(){introDone=true; setGoal(computeGoal(state.view, state.city));});
      stage.addEventListener('wheel', function(e){
        e.preventDefault(); introDone=true;
        goal.s=Math.max(S_MIN, Math.min(S_MAX, goal.s*(e.deltaY>0?0.86:1.16)));
      }, {passive:false});

      // ---------------- Frame loop ----------------
      function currentT(){return REDUCED_MOTION?INTRO_END+1:(performance.now()-introStart)/1000;}
      function stepCamera(t){
        if(!introDone && introFrom && introTo){
          var e=easeInOut((t-0.2)/2.2), ec=easeInOut((t-0.15)/1.35);
          cam.cx=lerp(introFrom.cx,introTo.cx,ec); cam.cy=lerp(introFrom.cy,introTo.cy,ec);
          cam.s=Math.exp(lerp(Math.log(introFrom.s),Math.log(introTo.s),e));
          cam.tilt=lerp(introFrom.tilt,introTo.tilt,e); cam.rz=lerp(introFrom.rz,introTo.rz,e);
          if(t>=2.45){introDone=true; setGoal(introTo);}
        }else{
          var kf=0.14;
          cam.cx+=(goal.cx-cam.cx)*kf; cam.cy+=(goal.cy-cam.cy)*kf;
          cam.s=Math.exp(Math.log(cam.s)+(Math.log(goal.s)-Math.log(cam.s))*kf);
          cam.tilt+=(goal.tilt-cam.tilt)*kf; cam.rz+=(goal.rz-cam.rz)*kf;
        }
        if(Math.abs(cam.cx-drawn.cx)*cam.s>0.25 || Math.abs(cam.cy-drawn.cy)*cam.s>0.25 || Math.abs(cam.s-drawn.s)/cam.s>0.0015){baseDirty=true;}
      }
      function frame(t){
        stepCamera(t);
        applyPlane();
        if(baseDirty){drawBase();}
        computeRadii();
        drawFx(t);
        updateDom(t);
        drawOverlay(t);
      }

      // ---------------- First frame (synchronous) ----------------
      layout();
      rebuild(initialGeo, initialRecs, REDUCED_MOTION?0:1.95);
      introTo=computeGoal(state.view, state.city);
      introFrom=REDUCED_MOTION?introTo:computeGoal('national','all');
      cam.cx=introFrom.cx; cam.cy=introFrom.cy; cam.s=introFrom.s; cam.tilt=introFrom.tilt; cam.rz=introFrom.rz;
      setGoal(introTo);
      if(REDUCED_MOTION){cam.cx=introTo.cx; cam.cy=introTo.cy; cam.s=introTo.s; cam.tilt=introTo.tilt; cam.rz=introTo.rz;}
      frame(currentT());
      viewport.setAttribute('data-hud-state','ready');

      function loop(){
        requestAnimationFrame(loop);
        if(state.dim!=='hud' || document.hidden){return;}
        frame(currentT());
      }
      requestAnimationFrame(loop);

      return {
        updateData:function(geo, recs){
          rebuild(geo, recs, currentT());
          var g=computeGoal(state.view, state.city);
          if(!introDone){introTo=g;}else{setGoal(g);}
        },
        fly:function(view, city){introDone=true; setGoal(computeGoal(view, city));},
        reframe:function(){
          if(viewport.getAttribute('data-map-mode')!=='hud'){return;}
          layout();
          var g=computeGoal(state.view, state.city);
          if(!introDone){introTo=g; introFrom=REDUCED_MOTION?g:computeGoal('national','all');}
          else{setGoal(g);}
        },
        resize:function(){
          if(viewport.getAttribute('data-map-mode')!=='hud'){return;}
          layout();
          var g=computeGoal(state.view, state.city);
          if(!introDone){introTo=g;}else{setGoal(g);}
        },
        setTheme:function(nextTheme){
          if(!nextTheme || typeof nextTheme!=='object'){return;}
          for(var tk in nextTheme){
            if(Object.prototype.hasOwnProperty.call(nextTheme, tk)){T[tk]=nextTheme[tk];}
          }
          rebuildSprites();
          for(var ci=0;ci<domCols.length;ci++){
            var dc=domCols[ci];
            for(var rk=0;rk<dc.rings.length;rk++){
              dc.rings[rk].el.style.borderColor=ringBorderColor(dc.t.kind, rk);
            }
          }
          baseDirty=true;
          frame(currentT());
        }
      };
    }catch(err){
      viewport.setAttribute('data-map-mode', prevMode);
      viewport.setAttribute('data-hud-state', 'fallback');
      return null;
    }
  }

  function setMapDimension(dim){
    var viewport=el('map-viewport');
    var dimBtns=document.querySelectorAll('[data-dim-btn]');
    var resetCamBtn=el('map-reset-cam');
    if(dim==='hud' && hudCtrl && viewport){
      state.dim='hud';
      viewport.setAttribute('data-map-mode','hud');
      hudCtrl.resize();
      if(resetCamBtn){resetCamBtn.classList.remove('is-hidden');}
    }else{
      state.dim='2d';
      if(viewport){viewport.setAttribute('data-map-mode','2d');}
      if(resetCamBtn){resetCamBtn.classList.add('is-hidden');}
      if(mapChart){try{mapChart.resize();}catch(_){}}
    }
    for(var i=0;i<dimBtns.length;i++){
      dimBtns[i].classList.toggle('is-active', dimBtns[i].getAttribute('data-dim-btn')===state.dim);
    }
  }
"""
