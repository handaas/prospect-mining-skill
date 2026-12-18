#!/usr/bin/env python3
"""Static-first offline ECharts SVG pre-rendering for prospect-mining-skill HTML reports.

Uses the local Apache ECharts bundle and system Node.js in one subprocess per report so
every chart (including the China tactical battle map) renders immediately as crisp embedded
SVG even with JavaScript disabled or printed to PDF, while sharing the exact same
handaasChartOption(spec, isInteractive) factory with the progressive browser ECharts layer.
Fails loudly on any missing dependency, missing GeoJSON, or render error — never produces
blank chart placeholders.
"""

from __future__ import annotations

import html
import json
import pathlib
import re
import shutil
import subprocess
from typing import Any, Dict, List, Sequence

from common import CHINA_GEO_PATH

__all__ = ["CHART_OPTIONS_JS", "embed_static_charts"]

CHART_OPTIONS_JS = r"""function handaasChartOption(spec, isInteractive){
  var TYPES=['bar','pie','line','china_map'];
  if(!spec || TYPES.indexOf(spec.type)<0){return null;}
  var isDark=spec.theme!=='light';
  var PALETTE=(Array.isArray(spec.palette) && spec.palette.length)
    ? spec.palette
    : (isDark
      ? ['#ff9224','#d8e2ec','#ff2a3a','#8fd14f','#9aa7b6','#ffb868','#6b7787','#c7a35a']
      : ['#0b3768','#0b5ca8','#0284c7','#d97706','#059669','#7c3aed','#0891b2','#64748b']);
  var FONTS="-apple-system,BlinkMacSystemFont,'Segoe UI','PingFang SC','Microsoft YaHei',sans-serif";
  var UNIT=spec.value_unit?String(spec.value_unit):'';
  var TEXT_COLOR=isDark?'#aeb8c4':'#334155';
  var LABEL_COLOR=isDark?'#e4e9ef':'#0f172a';
  var AXIS_LINE_COLOR=isDark?'rgba(195,210,226,0.28)':'#cbd5e1';
  var AXIS_MUTED_COLOR=isDark?'#94a3b8':'#64748b';
  var SPLIT_LINE_COLOR=isDark?'rgba(195,210,226,0.09)':'#e2e8f0';
  var TOOLTIP_BASE=isDark
    ? {backgroundColor:'rgba(8,12,18,0.95)',borderColor:'rgba(216,221,227,0.45)',borderWidth:1,textStyle:{color:'#e4e9ef',fontSize:12}}
    : {backgroundColor:'rgba(255,255,255,0.96)',borderColor:'#cbd5e1',borderWidth:1,textStyle:{color:'#0f172a',fontSize:12}};
  function txt(v){return v===null||v===undefined?'':String(v);}
  function escH(v){return txt(v).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');}
  function labelWidth(names,min,max){
    var longest=0;
    if(names){for(var i=0;i<names.length;i++){longest=Math.max(longest,txt(names[i]).length);}}
    return Math.min(max,Math.max(min,longest*12+18));
  }
  var opt={
    animation:false,
    color:PALETTE,
    textStyle:{fontFamily:FONTS,fontSize:11,color:TEXT_COLOR},
    tooltip:Object.assign({trigger: (spec.type==='pie'||spec.type==='china_map')?'item':'axis'}, TOOLTIP_BASE)
  };
  if(spec.type==='bar'){
    var horiz=spec.orient==='h';
    var cats=spec.names||[], vals=spec.values||[];
    var barColors=spec.colors||null;
    var dataItems=vals.map(function(v,idx){
      return barColors && barColors[idx] ? {value:v,itemStyle:{color:barColors[idx]}} : v;
    });
    if(horiz){
      var left=labelWidth(cats,spec.compact?84:96,spec.compact?132:210);
      opt.yAxis={
        type:'category',
        data:cats,
        inverse:spec.inverse!==false,
        axisLine:{lineStyle:{color:AXIS_LINE_COLOR}},
        axisTick:{show:false},
        axisLabel:{fontSize:spec.compact?10.5:11,color:TEXT_COLOR,width:Math.max(66,left-10),overflow:'truncate'}
      };
      opt.xAxis={
        type:'value',
        minInterval:1,
        splitNumber:spec.compact?2:5,
        axisLine:{show:false},
        splitLine:{lineStyle:{color:SPLIT_LINE_COLOR}},
        axisLabel:{fontSize:10,color:AXIS_MUTED_COLOR}
      };
      opt.grid={left:left,right:spec.compact?42:54,top:10,bottom:22};
    }else{
      opt.xAxis={
        type:'category',
        data:cats,
        axisLine:{lineStyle:{color:AXIS_LINE_COLOR}},
        axisLabel:{fontSize:11,color:TEXT_COLOR,interval:0,rotate:cats.length>5?25:0}
      };
      opt.yAxis={
        type:'value',
        minInterval:1,
        splitLine:{lineStyle:{color:SPLIT_LINE_COLOR}},
        axisLabel:{fontSize:10,color:AXIS_MUTED_COLOR}
      };
      opt.grid={left:48,right:20,top:24,bottom:cats.length>5?54:34};
    }
    var lbl={show:true,position:horiz?'right':'top',fontSize:10.5,color:LABEL_COLOR,fontWeight:isDark?600:400};
    if(UNIT){lbl.formatter=function(p){return p.value===null||p.value===undefined?'':String(p.value)+UNIT;};}
    opt.series=[{
      type:'bar',
      data:dataItems,
      itemStyle:{color:PALETTE[0],borderRadius:horiz?[0,4,4,0]:[4,4,0,0]},
      label:lbl,
      barMaxWidth:spec.compact?18:32
    }];
  }else if(spec.type==='pie'){
    var compactPie=Boolean(spec.compact);
    opt.series=[{
      type:'pie',
      radius: spec.donut?(compactPie?['30%','48%']:['42%','68%']):(compactPie?'50%':'66%'),
      center:compactPie?['50%','52%']:['50%','52%'],
      data:spec.data||[],
      itemStyle:{borderColor:isDark?'#0a0e14':'#fff',borderWidth:2},
      label:{
        fontSize:compactPie?10:11,
        color:LABEL_COLOR,
        formatter:compactPie?'{b}\n{c} ({d}%)':'{b}: {c} ({d}%)'
      },
      labelLine:{
        length:compactPie?5:10,
        length2:compactPie?5:8,
        lineStyle:isDark?{color:'rgba(195,210,226,0.45)'}:undefined
      },
      avoidLabelOverlap:true
    }];
    opt.legend={show:false};
    opt.tooltip=Object.assign({trigger:'item',formatter:'{b}: {c} ({d}%)'}, TOOLTIP_BASE);
  }else if(spec.type==='line'){
    var lx=spec.x||[];
    opt.xAxis={type:'category',data:lx,axisLine:{lineStyle:{color:AXIS_LINE_COLOR}},axisLabel:{fontSize:11,color:TEXT_COLOR}};
    opt.yAxis={type:'value',splitLine:{lineStyle:{color:SPLIT_LINE_COLOR}},axisLabel:{fontSize:10,color:'#94a3b8'}};
    opt.grid={left:48,right:24,top:28,bottom:34};
    opt.series=(spec.series||[]).map(function(s){
      return {name:s.name,type:'line',smooth:true,data:s.data,label:{show:true,position:'top',fontSize:10,color:LABEL_COLOR}};
    });
  }else if(spec.type==='china_map'){
    var MT=(spec.map_theme && typeof spec.map_theme==='object')?spec.map_theme:{};
    var regions=(spec.province_regions||[]).map(function(rg){
      return {
        name:rg.name,
        itemStyle:{
          areaColor:MT.active_land||rg.areaColor||'#3a4250',
          borderColor:MT.active_border||rg.borderColor||'#ffb868',
          borderWidth:rg.borderWidth||1.4
        }
      };
    });
    opt.geo={
      map:'china',
      center:spec.center||[104.5,35.8],
      zoom:spec.zoom||1.22,
      roam:Boolean(isInteractive),
      scaleLimit:{min:0.8,max:24},
      layoutCenter:['50%','53%'],
      layoutSize:'96%',
      itemStyle:{
        areaColor:MT.land||'#2b3440',
        borderColor:MT.land_border||'rgba(195,212,232,0.42)',
        borderWidth:1
      },
      emphasis:{
        label:{show:true,color:MT.emphasis_label||'#eef3f8',fontSize:11},
        itemStyle:{areaColor:MT.hover||'#3a4554',borderColor:MT.active_border||'#ffb868',borderWidth:1.6}
      },
      regions:regions
    };
    function resolveBeaconColor(b){
      if(MT.beacon_map && b.color && MT.beacon_map[b.color]){return MT.beacon_map[b.color];}
      return b.color||'#ff9224';
    }
    var beacons=(spec.beacons||[]).map(function(b){
      var bc=resolveBeaconColor(b);
      var item={
        name:b.name,
        value:b.value,
        city:b.city||b.name,
        province:b.province||'',
        symbolSize:b.symbolSize||18,
        total_core:b.total_core||0,
        tier_a:b.tier_a||0,
        tier_b:b.tier_b||0,
        isolated:b.isolated||0,
        companies:b.companies||[],
        label_text:b.label_text||b.name,
        itemStyle:{
          color:bc,
          borderColor:MT.beacon_ring||'#fff3e0',
          borderWidth:1.8,
          shadowBlur:14,
          shadowColor:bc
        }
      };
      if(b.label_pos){
        item.label={position:b.label_pos};
      }
      return item;
    });
    var halos=(spec.beacons||[]).map(function(b){
      var bc=resolveBeaconColor(b);
      return {
        name:b.name,
        value:b.value,
        symbolSize:(b.symbolSize||18)+15,
        itemStyle:{
          color:MT.halo_fill||'rgba(255,146,36,0.05)',
          borderColor:bc,
          borderWidth:1.4,
          opacity:0.58
        }
      };
    });
    var arcItems=(spec.arcs||[]).map(function(a){
      return {
        coords:a.coords,
        fromName:a.fromName||'',
        toName:a.toName||'',
        lineStyle:{
          color:MT.arc_color||a.color||'#d8e2ec',
          width:a.width||1.6,
          opacity:0.55,
          curveness:a.curveness!==undefined?a.curveness:0.22
        }
      };
    });
    var linesSeries={
      name:'作战联动走廊',
      type:'lines',
      coordinateSystem:'geo',
      zlevel:2,
      silent:true,
      lineStyle:{color:MT.arc_color||'#d8e2ec',width:1.4,opacity:0.45,curveness:0.22},
      data:arcItems
    };
    if(isInteractive && arcItems.length){
      linesSeries.effect={
        show:true,
        period:4.5,
        trailLength:0.35,
        symbol:'circle',
        symbolSize:5,
        color:MT.arc_effect||'#ffd296'
      };
    }
    var beaconSeries={
      name:'城市潜客信标',
      type:isInteractive?'effectScatter':'scatter',
      coordinateSystem:'geo',
      zlevel:4,
      data:beacons,
      label:{
        show:true,
        position:'right',
        distance:8,
        formatter:function(p){return (p.data && p.data.label_text) || p.name;},
        color:MT.beacon_text||'#eef3f8',
        fontSize:11,
        fontWeight:600,
        backgroundColor:MT.beacon_bg||'rgba(8,12,18,0.9)',
        borderColor:MT.beacon_border||'rgba(255,160,56,0.55)',
        borderWidth:1,
        borderRadius:4,
        padding:[4,7]
      },
      labelLayout:{hideOverlap:true},
      emphasis:{scale:1.2},
      tooltip:Object.assign({
        trigger:'item',
        formatter:function(p){
          var d=p.data||{};
          var head='<div style="font-weight:700;color:#ffb868;margin-bottom:4px;">'+escH(d.city||p.name)
            +(d.province?'（'+escH(d.province)+'）':'')+'</div>';
          var stat='<div>核心潜客 <b>'+escH(d.total_core||0)+'</b> 家（A级 '
            +escH(d.tier_a||0)+' / B级 '+escH(d.tier_b||0)+' / 同行隔离 '+escH(d.isolated||0)+'）</div>';
          var comps=d.companies||[];
          var lines='';
          for(var idx=0;idx<Math.min(comps.length,6);idx++){
            var c=comps[idx];
            lines+='<div style="margin-top:3px;color:#cbd5e1;">• ['+escH(c.priority||c.tier)+'] '+escH(c.name)+'</div>';
          }
          if(comps.length>6){
            lines+='<div style="margin-top:3px;color:#94a3b8;">… 等共 '+escH(comps.length)+' 家，点击信标联动筛选</div>';
          }
          return head+stat+lines;
        }
      }, TOOLTIP_BASE)
    };
    if(isInteractive){
      beaconSeries.showEffectOn='render';
      beaconSeries.rippleEffect={brushType:'stroke',scale:3.0,period:4};
    }
    opt.series=[
      {
        name:'省级分布',
        type:'map',
        geoIndex:0,
        data:spec.province_data||[],
        tooltip:Object.assign({
          trigger:'item',
          formatter:function(p){
            var d=p.data;
            if(!d){return escH(p.name)+'：暂无本批命中心标';}
            return '<div style="font-weight:700;color:#ffb868;">'+escH(p.name)+'</div>'
              +'<div>核心潜客 <b>'+escH(d.value||0)+'</b> 家（A级 '+escH(d.tier_a||0)+' / 隔离 '+escH(d.isolated||0)+'）</div>'
              +(d.cities_text?'<div style="color:#94a3b8;margin-top:2px;">分布城市：'+escH(d.cities_text)+'</div>':'');
          }
        }, TOOLTIP_BASE)
      },
      linesSeries,
      {
        name:'战术雷达外环',
        type:'scatter',
        coordinateSystem:'geo',
        zlevel:3,
        silent:true,
        tooltip:{show:false},
        data:halos
      },
      beaconSeries
    ];
  }
  return opt;
}
"""

_FRAME_CSS = """<style>
.chart-frame{position:relative;width:100%;height:var(--chart-height,300px);}
.chart-static{position:absolute;top:0;left:0;width:100%;height:100%;overflow:hidden;}
.chart-static svg{display:block;width:100%;height:100%;}
.chart-frame .chart-canvas{position:absolute;top:0;left:0;width:100%;height:100% !important;visibility:hidden;z-index:1;}
.chart-frame[data-chart-state="ready"] .chart-canvas{visibility:visible;}
.chart-frame[data-chart-state="ready"] .chart-static{visibility:hidden;}
.chart-frame .chart-status{position:absolute;left:0;right:0;bottom:0;margin:0;padding:2px 8px;font-size:11px;color:#aeb8c4;text-align:center;background:rgba(8,12,18,.86);z-index:2;}
.chart-frame .chart-status:empty{display:none;}
@media print{
  .chart-frame{height:auto;overflow:visible;}
  .chart-frame .chart-canvas{display:none !important;visibility:hidden;}
  .chart-frame .chart-static{position:static;display:block !important;visibility:visible !important;}
  .chart-frame .chart-status{display:none;}
  .chart-static svg{height:auto;}
}
</style>"""

_NODE_SSR_JS = (
    r"""
var fs=require('fs');
var vendorPath=process.argv[1];
var geoPath=process.argv[2]||'';
var echarts;
try{echarts=require(vendorPath);}catch(e){process.stderr.write('load');process.exit(3);}
if(!echarts||typeof echarts.init!=='function'){process.stderr.write('load');process.exit(3);}
if(geoPath){
  try{
    var geoBundle=JSON.parse(fs.readFileSync(geoPath,'utf8'));
    var chinaGeo=geoBundle.china||geoBundle;
    if(!chinaGeo||!Array.isArray(chinaGeo.features)){throw new Error('bad geo');}
    echarts.registerMap('china',chinaGeo);
  }catch(e){
    process.stderr.write('geo');
    process.exit(3);
  }
}
"""
    + CHART_OPTIONS_JS
    + r"""
var input='';
process.stdin.setEncoding('utf8');
process.stdin.on('data',function(chunk){input+=chunk;});
process.stdin.on('end',function(){
  var jobs=null;
  try{jobs=JSON.parse(input);}catch(e){process.stderr.write('parse');process.exit(3);}
  if(!Array.isArray(jobs)){process.stderr.write('parse');process.exit(3);}
  var out=[];
  try{
    for(var i=0;i<jobs.length;i++){
      var job=jobs[i];
      var chart=echarts.init(null,null,{renderer:'svg',ssr:true,width:job.width,height:job.height});
      try{
        var opt=handaasChartOption(job.spec, false);
        if(!opt||typeof opt!=='object'){throw new Error('unsupported chart type');}
        chart.setOption(opt);
        var svg=chart.renderToSVGString();
        if(!svg||String(svg).indexOf('<svg')<0){throw new Error('empty svg');}
        out.push(svg);
      }finally{
        try{chart.dispose();}catch(ignored){}
      }
    }
  }catch(e){
    process.stderr.write('render:' + (e && e.message ? e.message : ''));
    process.exit(3);
  }
  process.stdout.write(JSON.stringify(out));
});
"""
)

_CANVAS_RE = re.compile(r'<div class="chart-canvas" data-chart="([^"]+)" data-spec="([^"]*)"(?:\s+data-role="([^"]*)")?\s*></div>')
_ID_ATTR_RE = re.compile(r'(?<![\w-])id="([^"]*)"')
_URL_REF_RE = re.compile(r'(url\(["\']?)#([^"\')]+)')
_HREF_REF_RE = re.compile(r'(xlink:href|href)="#([^"]+)"')
_FIRST_SCRIPT_RE = re.compile(r"<script\b")

_NODE_FAILURE_DETAIL = {
    "load": "本地 ECharts 图表库无法被渲染进程加载",
    "geo": "离线中国地图 GeoJSON 无法加载或格式无效",
    "parse": "图表渲染任务数据无法被渲染进程解析",
    "render": "静态图表 SVG 渲染失败",
}


def _prefix_svg_ids(svg: str, prefix: str) -> str:
    def rewrite_tag(match: re.Match[str]) -> str:
        tag = _ID_ATTR_RE.sub(lambda m: f'id="{prefix}{m.group(1)}"', match.group(0))
        tag = _URL_REF_RE.sub(lambda m: f"{m.group(1)}#{prefix}{m.group(2)}", tag)
        return _HREF_REF_RE.sub(lambda m: f'{m.group(1)}="#{prefix}{m.group(2)}"', tag)

    return re.sub(r"<[^>]+>", rewrite_tag, svg)


def _validate_china_geo(china_geo_path: pathlib.Path | None) -> tuple[pathlib.Path, str]:
    geo_file = pathlib.Path(china_geo_path) if china_geo_path else CHINA_GEO_PATH
    if not geo_file.is_file():
        raise RuntimeError(f"缺少离线中国地图地理数据：{geo_file}；无法渲染区域分布地图。")
    try:
        geo_bundle = json.loads(geo_file.read_text(encoding="utf-8"))
        china_fc = geo_bundle.get("china") if isinstance(geo_bundle, dict) else None
        if not isinstance(china_fc, dict) or not china_fc.get("features"):
            raise ValueError("missing china FeatureCollection")
    except Exception as exc:
        raise RuntimeError(f"离线中国地图地理数据无效：{geo_file}（{exc}）。") from exc
    china_json_safe = json.dumps(china_fc, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    return geo_file.resolve(), china_json_safe


def _render_svg_batch(
    jobs: Sequence[Dict[str, Any]],
    vendor_path: pathlib.Path,
    china_geo_path: pathlib.Path | None = None,
) -> tuple[List[str], str]:
    vendor = vendor_path.resolve()
    if not vendor.is_file():
        raise RuntimeError(f"缺少本地 ECharts 图表库：{vendor}；请先运行 python scripts/install_charts.py。")
    node = shutil.which("node")
    if not node:
        raise RuntimeError("生成静态图表需要 Node.js，但当前环境中找不到 node 可执行文件。")

    needs_china = any((j.get("spec") or {}).get("type") == "china_map" for j in jobs)
    geo_arg = ""
    china_json_safe = ""
    if needs_china:
        geo_resolved, china_json_safe = _validate_china_geo(china_geo_path)
        geo_arg = str(geo_resolved)

    payload = json.dumps(jobs, ensure_ascii=False, separators=(",", ":"))
    try:
        result = subprocess.run(
            [node, "-e", _NODE_SSR_JS, str(vendor), geo_arg],
            input=payload,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=120,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("静态图表渲染超时，无法生成图表报告。") from exc
    if result.returncode != 0:
        err_lines = (result.stderr or "").strip().splitlines()
        raw_code = err_lines[0].strip() if err_lines else ""
        code = raw_code.split(":", 1)[0]
        detail = _NODE_FAILURE_DETAIL.get(code, raw_code or "未知原因")
        raise RuntimeError(f"静态图表渲染失败（node 退出码 {result.returncode}）：{detail}。")
    try:
        svgs = json.loads(result.stdout or "")
    except Exception as exc:
        raise RuntimeError("静态图表渲染返回了无法解析的结果。") from exc
    if not isinstance(svgs, list) or len(svgs) != len(jobs) or not all(isinstance(s, str) and "<svg" in s for s in svgs):
        raise RuntimeError("静态图表渲染结果不完整或为空，禁止输出空白图表。")
    from chart_evidence import describe_svg
    svgs = [describe_svg(svg, job["spec"]) for svg, job in zip(svgs, jobs)]
    return svgs, china_json_safe


def _inject_shared_head(document: str, china_json_safe: str = "") -> str:
    geo_script = f"\n<script>var HANDAAS_CHINA_GEO={china_json_safe};</script>" if china_json_safe else ""
    inject = _FRAME_CSS + geo_script + "\n<script>" + CHART_OPTIONS_JS + "</script>"
    match = _FIRST_SCRIPT_RE.search(document)
    if match:
        return document[: match.start()] + inject + "\n" + document[match.start() :]
    for anchor in ("</head>", "</body>"):
        pos = document.find(anchor)
        if pos != -1:
            return document[:pos] + inject + "\n" + document[pos:]
    return document + "\n" + inject


def embed_static_charts(
    document: str,
    vendor_path: pathlib.Path | str,
    *,
    china_geo_path: pathlib.Path | str | None = None,
) -> str:
    """Wrap each empty .chart-canvas in a static-SVG-first chart frame; raises RuntimeError on failure."""
    if 'class="chart-frame"' in document:
        raise RuntimeError("报告已包含静态图表框架，不能重复嵌入。")
    total = document.count('<div class="chart-canvas"')
    if total == 0:
        return document
    matches = list(_CANVAS_RE.finditer(document))
    if total != len(matches):
        raise RuntimeError(f"报告包含 {total} 个图表容器，但仅 {len(matches)} 个为空占位，无法生成静态图表。")

    jobs: List[Dict[str, Any]] = []
    for ordinal, match in enumerate(matches):
        chart_type = match.group(1)
        try:
            spec = json.loads(html.unescape(match.group(2)))
        except Exception as exc:
            raise RuntimeError(f"第 {ordinal + 1} 个图表 data-spec 无法解析。") from exc
        if not isinstance(spec, dict) or spec.get("type") != chart_type:
            raise RuntimeError(f"第 {ordinal + 1} 个图表的 data-spec 与 data-chart 不一致。")
        width = int(spec.get("width") or 860)
        height = int(spec.get("height") or 300)
        jobs.append({"spec": spec, "width": width, "height": height, "prefix": f"static-chart-{ordinal}-"})

    geo_path_obj = pathlib.Path(china_geo_path) if china_geo_path else None
    svgs, china_json_safe = _render_svg_batch(jobs, pathlib.Path(vendor_path), geo_path_obj)
    chunks: List[str] = []
    last = 0
    for match, job, raw_svg in zip(matches, jobs, svgs):
        chunks.append(document[last : match.start()])
        svg = _prefix_svg_ids(raw_svg, job["prefix"])
        chunks.append(
            f'<div class="chart-frame" data-chart-state="static" style="--chart-height:{job["height"]}px">'
            f'<div class="chart-static">{svg}</div>'
            f'{match.group(0)}'
            f'<p class="chart-status" aria-live="polite"></p></div>'
        )
        last = match.end()
    chunks.append(document[last:])
    return _inject_shared_head("".join(chunks), china_json_safe)
