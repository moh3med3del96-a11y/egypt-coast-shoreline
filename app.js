'use strict';
const $=id=>document.getElementById(id);
const COLORS={current:'#14507a',comparison:'#c2512c',latest:'#a87b00',uploaded:'#7b2d8b',pink:'#d6336c',gap:'#6b7280',red:'#c0392b',green:'#2e7d4f'};
const state={index:null,current:null,comparison:null,latest:null,transects:null,comparisonId:null,sectorId:'',uploaded:null,uploadTarget:'current',uploadTransects:[],drawMode:false,reportBbox:null,reportTransects:[],reportHidden:new Set(),reportHits:[],reportKey:'',reportComputedKey:'',reportRenderSeq:0,reportImgCache:new Map(),tileCache:new Map(),view:{lon:29.7,lat:31.25,zoom:7}};
const canvas=$('mapCanvas'),ctx=canvas.getContext('2d');
let raf=0,drag=null,pointers=new Map(),pinch=null,drawRect=null;

function esc(s){return String(s??'—').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))}
function fmt(v,d=1){return v==null||Number.isNaN(+v)?'—':Number(v).toFixed(d)}
function statusAr(s){return s==='valid'?'صالحة':s==='invalid'?'غير صالحة للمقارنة':'تحذير'}
async function loadJson(path){const r=await fetch(path,{cache:'no-cache'});if(!r.ok)throw new Error(path+' '+r.status);return r.json()}
function decodeLine(a){const out=[];let x=0,y=0;for(let i=0;i<a.length;i+=2){x+=a[i];y+=a[i+1];out.push([x/100000,y/100000])}return out}
function decodeDataset(ds){if(!ds||ds._decoded)return ds;for(const sec of Object.values(ds.sectors||{})){sec._lines=(sec.lines||[]).map(decodeLine);for(const g of sec.gaps||[])g._line=decodeLine(g.line||[]);for(const f of sec.filledSegments||[])f._line=decodeLine(f.line||[])}ds._decoded=true;return ds}
function allLines(ds){const out=[];if(!ds)return out;for(const [sid,sec] of Object.entries(ds.sectors||{}))for(const line of sec._lines||[])out.push({sectorId:sid,line});return out}
function merc(lon,lat,z){const s=256*Math.pow(2,z),x=(lon+180)/360*s,sin=Math.sin(lat*Math.PI/180),y=(.5-Math.log((1+sin)/(1-sin))/(4*Math.PI))*s;return[x,y]}
function unmerc(x,y,z){const s=256*Math.pow(2,z),lon=x/s*360-180,n=Math.PI-2*Math.PI*y/s,lat=180/Math.PI*Math.atan(.5*(Math.exp(n)-Math.exp(-n)));return[lon,lat]}
function resize(){const r=canvas.getBoundingClientRect(),d=Math.min(devicePixelRatio||1,2);canvas.width=Math.max(1,Math.round(r.width*d));canvas.height=Math.max(1,Math.round(r.height*d));ctx.setTransform(d,0,0,d,0,0);draw()}
function viewSize(){const r=canvas.getBoundingClientRect();return[r.width,r.height]}
function project(lon,lat){const[w,h]=viewSize(),z=state.view.zoom,c=merc(state.view.lon,state.view.lat,z),p=merc(lon,lat,z);return[p[0]-c[0]+w/2,p[1]-c[1]+h/2]}
function unproject(x,y){const[w,h]=viewSize(),z=state.view.zoom,c=merc(state.view.lon,state.view.lat,z);return unmerc(c[0]+x-w/2,c[1]+y-h/2,z)}
function fitBbox(b,pad=30){const[w,h]=viewSize();let z=12;for(;z>=5;z--){const a=merc(b[0],b[3],z),c=merc(b[2],b[1],z);if(c[0]-a[0]<=w-pad*2&&c[1]-a[1]<=h-pad*2)break}state.view.zoom=Math.max(5,Math.min(14,z));state.view.lon=(b[0]+b[2])/2;state.view.lat=(b[1]+b[3])/2;scheduleDraw()}
function fullCoast(){fitBbox([25.05,30.75,34.3,31.75],18)}
function scheduleDraw(){if(!raf)raf=requestAnimationFrame(()=>{raf=0;draw()})}
function tileUrl(z,x,y){return `https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/${z}/${y}/${x}`}
function drawTiles(w,h){const z=Math.max(0,Math.min(18,Math.round(state.view.zoom))),scale=Math.pow(2,state.view.zoom-z),c=merc(state.view.lon,state.view.lat,z),x0=Math.floor((c[0]-w/(2*scale))/256),x1=Math.floor((c[0]+w/(2*scale))/256),y0=Math.floor((c[1]-h/(2*scale))/256),y1=Math.floor((c[1]+h/(2*scale))/256),max=Math.pow(2,z);
 ctx.fillStyle='#b9cbd2';ctx.fillRect(0,0,w,h);
 for(let x=x0;x<=x1;x++)for(let y=y0;y<=y1;y++){if(y<0||y>=max)continue;const xx=((x%max)+max)%max,key=`${z}/${xx}/${y}`;let img=state.tileCache.get(key);if(!img){img=new Image();img.crossOrigin='anonymous';img.onload=scheduleDraw;img.src=tileUrl(z,xx,y);state.tileCache.set(key,img);if(state.tileCache.size>260)state.tileCache.delete(state.tileCache.keys().next().value)}
  const dx=(x*256-c[0])*scale+w/2,dy=(y*256-c[1])*scale+h/2;if(img.complete&&img.naturalWidth)ctx.drawImage(img,dx,dy,256*scale+1,256*scale+1)}}
function drawLine(line,color,width=2.5,dash=[]){if(!line||line.length<2)return;const[w,h]=viewSize();ctx.save();ctx.strokeStyle=color;ctx.lineWidth=width;ctx.setLineDash(dash);ctx.lineJoin='round';ctx.lineCap='round';ctx.beginPath();let started=false,last=null;
 for(const p of line){const q=project(p[0],p[1]);if(q[0]<-80||q[1]<-80||q[0]>w+80||q[1]>h+80){if(started&&last&&Math.hypot(q[0]-last[0],q[1]-last[1])<400)ctx.lineTo(q[0],q[1]);started=false;last=q;continue}
  if(!started){ctx.moveTo(q[0],q[1]);started=true;last=q}else if(Math.hypot(q[0]-last[0],q[1]-last[1])>=1.6||state.view.zoom>=12){ctx.lineTo(q[0],q[1]);last=q}}
 ctx.stroke();ctx.restore()}
function drawDataset(ds,color,width,dash){for(const item of allLines(ds))drawLine(item.line,color,width,dash)}
function seaNormal(tangent){let[tx,ty]=tangent;const m=Math.hypot(tx,ty)||1;tx/=m;ty/=m;if(tx<0||(Math.abs(tx)<.15&&ty>0)){tx=-tx;ty=-ty}return[-ty,tx]}
function metersPerDeg(lat){return[111320*Math.cos(lat*Math.PI/180),110540]}
function transectSeaVector(t,arr,i){const prev=arr[Math.max(0,i-2)],next=arr[Math.min(arr.length-1,i+2)];let tx=next.mid[0]-prev.mid[0],ty=next.mid[1]-prev.mid[1];const[mx,my]=metersPerDeg(t.mid[1]);return seaNormal([tx*mx,ty*my])}
function drawTransects(list,colorBySign=true){if(!list?.length)return;const bySector={};for(const t of list)(bySector[t.sectorId]??=[]).push(t);
 for(const arr of Object.values(bySector)){arr.sort((a,b)=>a.chainM-b.chainM);const step=state.view.zoom<8?8:state.view.zoom<10?3:1;
  arr.forEach((t,i)=>{if(i%step)return;const p=project(t.mid[0],t.mid[1]),[w,h]=viewSize();if(p[0]<-30||p[1]<-30||p[0]>w+30||p[1]>h+30)return;const n=transectSeaVector(t,arr,i),len=state.view.zoom<8?9:15;
   ctx.save();ctx.strokeStyle=colorBySign?(t.nsmM<0?COLORS.red:COLORS.green):COLORS.uploaded;ctx.lineWidth=2;ctx.beginPath();ctx.moveTo(p[0],p[1]);ctx.lineTo(p[0]+n[0]*len,p[1]-n[1]*len);ctx.stroke();ctx.restore()})}}
function drawMarkers(){if(!state.index)return;ctx.save();ctx.font='12px Tahoma,Arial';ctx.textAlign='center';
 for(const s of state.index.sectors){const p=project(s.mid[0],s.mid[1]),[w,h]=viewSize();if(p[0]<-60||p[1]<-30||p[0]>w+60||p[1]>h+30)continue;const sel=s.id===state.sectorId;
  ctx.beginPath();ctx.arc(p[0],p[1],sel?7:5,0,7);ctx.fillStyle=sel?'#175d7d':'#fff';ctx.fill();ctx.strokeStyle='#175d7d';ctx.lineWidth=2;ctx.stroke();
  if(state.view.zoom>=8||sel){const label=s.name;ctx.lineWidth=4;ctx.strokeStyle='rgba(255,255,255,.9)';ctx.strokeText(label,p[0],p[1]-12);ctx.fillStyle='#123f57';ctx.fillText(label,p[0],p[1]-12)}}
 ctx.restore()}
function draw(){if(!canvas.width)return;const[w,h]=viewSize();drawTiles(w,h);
 if($('layerComparison').checked)drawDataset(state.comparison,COLORS.comparison,2.6);
 if($('layerCurrent').checked)drawDataset(state.current,COLORS.current,2.8);
 if($('layerLatest').checked&&state.latest){drawDataset(state.latest,COLORS.latest,2.4,[9,6]);
  if($('layerGaps').checked)for(const sec of Object.values(state.latest.sectors)){for(const f of sec.filledSegments||[])drawLine(f._line,f.sourceType==='monthly_composite'?COLORS.pink:'#e67e22',2.6,[5,4]);for(const g of sec.gaps||[])if(!g.filled)drawLine(g._line,COLORS.gap,2.2,[3,5])}}
 if($('layerGaps').checked){for(const ds of [state.current,state.comparison])if(ds)for(const sec of Object.values(ds.sectors))for(const g of sec.gaps||[])if(!g.filled)drawLine(g._line,COLORS.gap,1.8,[3,5])}
 if(state.uploaded)for(const line of state.uploaded.lines)drawLine(line,COLORS.uploaded,2.6,[12,4,3,4]);
 if($('layerChange').checked&&state.transects)drawTransects(state.transects);
 if(state.uploadTransects.length)drawTransects(state.uploadTransects,false);
 drawMarkers();
 if(drawRect){ctx.save();ctx.strokeStyle='#175d7d';ctx.fillStyle='rgba(23,93,125,.12)';ctx.setLineDash([7,5]);ctx.lineWidth=2;ctx.fillRect(drawRect.x,drawRect.y,drawRect.w,drawRect.h);ctx.strokeRect(drawRect.x,drawRect.y,drawRect.w,drawRect.h);ctx.restore()}
 updateLegend()}
function updateLegend(){const el=$('mapLegend');if(!el)return;const rows=[];
 if($('layerCurrent').checked)rows.push([COLORS.current,'Composite الشهر الحالي','solid']);
 if($('layerComparison').checked)rows.push([COLORS.comparison,'Composite '+monthName(state.comparisonId),'solid']);
 if($('layerLatest').checked)rows.push([COLORS.latest,'آخر استخراج','dash']);
 if($('layerChange').checked)rows.push([COLORS.red,'نحر','solid'],[COLORS.green,'ترسيب','solid']);
 if(state.uploaded)rows.push([COLORS.uploaded,'الخط المرفوع','dash']);
 el.innerHTML=rows.map(r=>`<div><i style="border-top-color:${r[0]};border-top-style:${r[2]==='dash'?'dashed':'solid'}"></i>${esc(r[1])}</div>`).join('');el.hidden=!rows.length}
function monthName(id){const m=state.index?.months.find(x=>x.id===id);return m?m.labelAr:id||'شهر المقارنة'}

function lineLengthM(line){let s=0;for(let i=1;i<line.length;i++){const[mx,my]=metersPerDeg(line[i][1]);s+=Math.hypot((line[i][0]-line[i-1][0])*mx,(line[i][1]-line[i-1][1])*my)}return s}
function resampleLines(lines,spacing){const pts=[];for(const line of lines){let acc=0,next=0;for(let i=1;i<line.length;i++){const a=line[i-1],b=line[i],[mx,my]=metersPerDeg(a[1]),dx=(b[0]-a[0])*mx,dy=(b[1]-a[1])*my,len=Math.hypot(dx,dy);if(!len)continue;
 while(next<=acc+len){const t=(next-acc)/len;pts.push({p:[a[0]+(b[0]-a[0])*t,a[1]+(b[1]-a[1])*t],tangent:[dx,dy],chainM:next});next+=spacing}acc+=len}}return pts}
function segmentGrid(lines,cell=.01){const grid=new Map();for(const line of lines)for(let i=1;i<line.length;i++){const a=line[i-1],b=line[i],x0=Math.floor(Math.min(a[0],b[0])/cell),x1=Math.floor(Math.max(a[0],b[0])/cell),y0=Math.floor(Math.min(a[1],b[1])/cell),y1=Math.floor(Math.max(a[1],b[1])/cell);
 for(let x=x0;x<=x1;x++)for(let y=y0;y<=y1;y++){const k=x+','+y;if(!grid.has(k))grid.set(k,[]);grid.get(k).push([a,b])}}return{grid,cell}}
function rayIntersect(p,dirM,gridObj,maxM=700){const[mx,my]=metersPerDeg(p[1]),dir=[dirM[0]/mx,dirM[1]/my],seen=new Set(),hits=[];
 for(let d=-maxM;d<=maxM;d+=100){const q=[p[0]+dir[0]*d,p[1]+dir[1]*d],k=Math.floor(q[0]/gridObj.cell)+','+Math.floor(q[1]/gridObj.cell);
  for(const[a,b]of gridObj.grid.get(k)||[]){const id=a.join(',')+'|'+b.join(',');if(seen.has(id))continue;seen.add(id);
   const vx=b[0]-a[0],vy=b[1]-a[1],den=dir[0]*vy-dir[1]*vx;if(Math.abs(den)<1e-14)continue;const t=((a[0]-p[0])*vy-(a[1]-p[1])*vx)/den,u=((a[0]-p[0])*dir[1]-(a[1]-p[1])*dir[0])/den;
   if(u>=0&&u<=1&&Math.abs(t)<=maxM)hits.push(t)}}
 if(!hits.length)return null;hits.sort((a,b)=>Math.abs(a)-Math.abs(b));return hits[0]}
function computeTransects(baseLines,otherLines,spacing=200,bbox=null){const grid=segmentGrid(allLines(otherLines).map(x=>x.line)),out=[];
 for(const item of allLines(baseLines)){const samples=resampleLines([item.line],spacing);
  for(const s of samples){if(bbox&&(s.p[0]<bbox[0]||s.p[0]>bbox[2]||s.p[1]<bbox[1]||s.p[1]>bbox[3]))continue;const n=seaNormal(s.tangent),hit=rayIntersect(s.p,n,grid,200);if(hit==null)continue;
   // hit is signed distance from base to other along sea normal; NSM = base relative to other = -hit
   out.push({sectorId:item.sectorId||'uploaded',chainM:Math.round(s.chainM),mid:s.p,base:s.p,other:[s.p[0]+n[0]/metersPerDeg(s.p[1])[0]*hit,s.p[1]+n[1]/metersPerDeg(s.p[1])[1]*hit],nsmM:Math.round(-hit*10)/10,seaNormal:n})}}
 return out}
function stats(list){if(!list.length)return null;const v=list.map(x=>x.nsmM).sort((a,b)=>a-b),med=v.length%2?v[(v.length-1)/2]:(v[v.length/2-1]+v[v.length/2])/2;return{count:v.length,median:med,min:v[0],max:v[v.length-1],mean:v.reduce((a,b)=>a+b,0)/v.length}}
async function ensureLatest(){if(!state.latest){$('mapStatus').textContent='جارٍ تحميل آخر استخراج…';state.latest=decodeDataset(await loadJson(state.index.latest.file));$('mapStatus').textContent='آخر استخراج محمّل'}return state.latest}
async function ensureTransects(){const key=`${state.index.currentMonth}__${state.comparisonId}`;const file=state.index.transects?.[key];
 if(file){const d=await loadJson(file);state.transects=d.transects.map(a=>({sectorId:state.index.sectors[a[0]].id,chainM:a[1],a:[a[2]/100000,a[3]/100000],b:[a[4]/100000,a[5]/100000],mid:[(a[2]+a[4])/200000,(a[3]+a[5])/200000],nsmM:a[6]}))}
 else state.transects=computeTransects(state.current,state.comparison,200);
 return state.transects}
function sectorMeta(ds,sid){return ds?.sectors?.[sid]}
function renderSectorDetails(){const sid=state.sectorId,el=$('sectorDetails');if(!sid){el.textContent='اختر قطاعًا من الخريطة أو القائمة.';return}
 const s=state.index.sectors.find(x=>x.id===sid),cur=sectorMeta(state.current,sid),comp=sectorMeta(state.comparison,sid),lat=sectorMeta(state.latest,sid),latIdx=state.index.latest.sectors[sid];
 const nsm=cur?.nsm;const rows=[
  ['القطاع',s.name],['طول القطاع',fmt(s.km,1)+' كم'],
  ['Composite الحالي',`${state.current.labelAr}<br>مشاهد: ${cur?.meta.sceneCount??'—'}، وسيط مشاهد صالحة: ${cur?.meta.medianValidObs??'—'}، تغطية: ${fmt(cur?.meta.validCoveragePct,1)}٪`],
  ['Composite المقارنة',`${state.comparison.labelAr}<br>مشاهد: ${comp?.meta.sceneCount??'—'}، وسيط مشاهد صالحة: ${comp?.meta.medianValidObs??'—'}، تغطية: ${fmt(comp?.meta.validCoveragePct,1)}٪`],
  ['NSM الوسيط',nsm?`${fmt(nsm.medianM,1)} م (داخل عدم يقين ±${cur.uncertaintyM??cur.meta.uncertaintyM} م)`:'—'],
  ['قطاعات القياس',nsm?.transects??'—'],['عدم اليقين','±'+(cur?.uncertaintyM??cur?.meta.uncertaintyM??'—')+' م'],
  ['الحالة',`<span class="badge ${cur?.status||''}">${statusAr(cur?.status)}</span>`],
  ['آخر استخراج',lat?`${lat.meta.date}، ${statusAr(lat.status)}، سحب/ظلال بالممر ${fmt(lat.meta.cloudShadowPct,1)}٪، فجوات غير مملوءة ${fmt((lat.meta.unfilledGapLengthM||0)/1000,2)} كم`:(latIdx?`${latIdx.date}، ${statusAr(latIdx.status)}`:'—')],
  ['فجوات الشهر الحالي',`${cur?.meta.gapCount??'—'} (${fmt((cur?.meta.unfilledGapLengthM||0)/1000,2)} كم غير مملوءة)`]];
 el.innerHTML='<table>'+rows.map(r=>`<tr><th>${esc(r[0])}</th><td>${r[1]}</td></tr>`).join('')+'</table>'+
  (cur?.statusReasonsAr?.length?'<div>'+cur.statusReasonsAr.map(x=>'• '+esc(x)).join('<br>')+'</div>':'')+
  (lat?.substitutionsAr?.length?'<div>'+lat.substitutionsAr.map(x=>'• '+esc(x)).join('<br>')+'</div>':'')}
function selectSector(sid,zoom=false){state.sectorId=sid;$('sectorSelect').value=sid;const s=state.index.sectors.find(x=>x.id===sid);if(s&&zoom)fitBbox(s.bbox,35);renderSectorDetails();scheduleDraw()}
function extractGeoLines(obj){const lines=[];function addCoords(c){if(Array.isArray(c)&&c.length>=2&&typeof c[0]==='number')return;if(Array.isArray(c)&&c.length&&typeof c[0][0]==='number'){const line=c.filter(p=>Array.isArray(p)&&p.length>=2).map(p=>[+p[0],+p[1]]);if(line.length>=2)lines.push(line);return}if(Array.isArray(c))c.forEach(addCoords)}
 function walk(o){if(!o)return;if(o.type==='FeatureCollection')o.features.forEach(walk);else if(o.type==='Feature')walk(o.geometry);else if(o.type==='GeometryCollection')o.geometries.forEach(walk);else if(['LineString','MultiLineString','Polygon','MultiPolygon'].includes(o.type))addCoords(o.coordinates)}
 walk(obj);return lines}
async function updateUploadComparison(){if(!state.uploaded)return;let base;
 if(state.uploadTarget==='latest'){await ensureLatest();base=state.latest}else base=state.current;
 state.uploadTransects=computeTransects(base,{sectors:{uploaded:{_lines:state.uploaded.lines}}},200);
 const st=stats(state.uploadTransects);$('uploadSummary').innerHTML=st?`قطاعات قياس: ${st.count}<br>الوسيط: ${fmt(st.median,1)} م، الأقل: ${fmt(st.min,1)} م، الأعلى: ${fmt(st.max,1)} م`:'لا توجد تقاطعات كافية للمقارنة.';
 scheduleDraw()}
function download(name,text,type='application/geo+json'){const a=document.createElement('a');a.href=URL.createObjectURL(new Blob([text],{type}));a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(a.href),2000)}
function datasetFeatures(ds,kind,label){const features=[];if(!ds)return features;for(const[sid,sec]of Object.entries(ds.sectors)){for(const line of sec._lines||[])features.push({type:'Feature',properties:{sector:sid,layer:kind,period:label,date:sec.meta?.date||null,period_start:sec.meta?.periodStart||null,period_end:sec.meta?.periodEnd||null,source_type:sec.meta?.sourceType||kind,scene_ids:sec.meta?.sceneIds||[],uncertainty_m:sec.meta?.uncertaintyM??null,DSAS_date:sec.meta?.periodEnd||sec.meta?.date||null,DSAS_uncy:sec.meta?.uncertaintyM??null},geometry:{type:'LineString',coordinates:line}});
 for(const f of sec.filledSegments||[])features.push({type:'Feature',properties:{sector:sid,layer:kind,source_type:f.sourceType,date:f.date,period_start:f.periodStart,period_end:f.periodEnd,scene_ids:f.sceneIds,included_in_stats:f.includedInStats},geometry:{type:'LineString',coordinates:f._line}});
 for(const g of sec.gaps||[])if(!g.filled)features.push({type:'Feature',properties:{sector:sid,layer:'gap',length_m:g.lengthM,cause:g.cause,reason_ar:g.reasonAr},geometry:{type:'LineString',coordinates:g._line}})}return features}
async function downloadGeo(){let features=[...datasetFeatures(state.current,'current_composite',state.current.labelAr),...datasetFeatures(state.comparison,'comparison_composite',state.comparison.labelAr)];
 if($('layerLatest').checked){await ensureLatest();features.push(...datasetFeatures(state.latest,'latest_extraction','آخر استخراج Sentinel-2'))}
 if(state.uploaded)for(const line of state.uploaded.lines)features.push({type:'Feature',properties:{layer:'uploaded',date:$('uploadDate').value||null},geometry:{type:'LineString',coordinates:line}});
 download('egypt-coast-shoreline.geojson',JSON.stringify({type:'FeatureCollection',features}))}

function loadImage(url){if(state.reportImgCache.has(url))return state.reportImgCache.get(url);const pr=new Promise((res,rej)=>{const i=new Image();i.crossOrigin='anonymous';i.onload=()=>res(i);i.onerror=rej;i.src=url});state.reportImgCache.set(url,pr);return pr}
async function drawReportTiles(c,rect,bbox){const z=Math.max(5,Math.min(16,Math.floor(Math.log2(rect.w*360/(256*(bbox[2]-bbox[0]))))));const a=merc(bbox[0],bbox[3],z),b=merc(bbox[2],bbox[1],z),sx=rect.w/(b[0]-a[0]),sy=rect.h/(b[1]-a[1]),s=Math.max(sx,sy),ox=rect.x+(rect.w-(b[0]-a[0])*s)/2,oy=rect.y+(rect.h-(b[1]-a[1])*s)/2;
 c.save();c.beginPath();c.rect(rect.x,rect.y,rect.w,rect.h);c.clip();c.fillStyle='#cfdee6';c.fillRect(rect.x,rect.y,rect.w,rect.h);
 const x0=Math.floor(a[0]/256),x1=Math.floor(b[0]/256),y0=Math.floor(a[1]/256),y1=Math.floor(b[1]/256),jobs=[];
 for(let x=x0;x<=x1;x++)for(let y=y0;y<=y1;y++)jobs.push(loadImage(tileUrl(z,x,y)).then(img=>c.drawImage(img,ox+(x*256-a[0])*s,oy+(y*256-a[1])*s,256*s+1,256*s+1)).catch(()=>{}));
 await Promise.all(jobs);c.restore();return{project:(lon,lat)=>{const p=merc(lon,lat,z);return[ox+(p[0]-a[0])*s,oy+(p[1]-a[1])*s]},metersPerPixel:156543.03392*Math.cos((bbox[1]+bbox[3])/2*Math.PI/180)/Math.pow(2,z)/s,zoom:z}}
function reportLine(c,proj,line,color,width,dash=[]){c.save();c.strokeStyle=color;c.lineWidth=width;c.setLineDash(dash);c.lineJoin='round';c.beginPath();let started=false;for(const p of line){const q=proj(p[0],p[1]);if(!started){c.moveTo(q[0],q[1]);started=true}else c.lineTo(q[0],q[1])}c.stroke();c.restore()}
function wrapText(c,text,x,y,maxW,lineH,maxLines=3){const words=String(text||'—').split(/\s+/);let line='',lines=[];for(const w of words){const t=line?line+' '+w:w;if(c.measureText(t).width>maxW&&line){lines.push(line);line=w}else line=t}if(line)lines.push(line);lines=lines.slice(0,maxLines);lines.forEach((l,i)=>c.fillText(l,x,y+i*lineH));return lines.length}
function transectKey(t){return t.sectorId+'|'+t.chainM+'|'+t.mid[0].toFixed(5)+','+t.mid[1].toFixed(5)}
function updateReportCounts(visible,total){$('transectCount').textContent=`ظاهر ${visible} من ${total} قطاعًا`;
 $('reportStatus').textContent=total?(visible<total?`المخفي ${total-visible} قطاعًا، لا يظهر في التقرير ولا يدخل ملخصه.`:'كل قطاعات القياس داخل المربع ظاهرة في التقرير.'):'لا توجد قطاعات قياس كافية داخل المربع.'}
async function renderReport(final=false){const bbox=state.reportBbox;if(!bbox)return;const spacing=Math.max(50,Math.min(2000,+$('reportSpacing').value||200));
 const seq=++state.reportRenderSeq;
 const key=bbox.map(v=>v.toFixed(5)).join(',')+'|'+spacing+'|'+state.comparisonId;if(key!==state.reportKey){state.reportKey=key;state.reportHidden=new Set();state.reportComputedKey=''}
 if($('reportLatest').checked)await ensureLatest();
 if(seq!==state.reportRenderSeq)return;
 if(state.reportComputedKey!==key)state.reportTransects=computeTransects(state.current,state.comparison,spacing,bbox);
 let visibleTransects=state.reportTransects.filter(t=>!state.reportHidden.has(transectKey(t)));
 updateReportCounts(visibleTransects.length,state.reportTransects.length);
 let st=stats(visibleTransects);const cv=$('reportCanvas'),c=cv.getContext('2d'),W=cv.width,H=cv.height;
 c.fillStyle='#fff';c.fillRect(0,0,W,H);c.strokeStyle='#33505e';c.lineWidth=3;c.strokeRect(18,18,W-36,H-36);c.lineWidth=1;c.strokeRect(28,28,W-56,H-56);
 const cart={x:W-520,y:42,w:478,h:H-84},map={x:42,y:42,w:W-520-58,h:H-84};
 const tp=await drawReportTiles(c,map,bbox);
 if(seq!==state.reportRenderSeq)return;
 if(state.reportComputedKey!==key){state.reportTransects=state.reportTransects.filter(t=>{const q=tp.project(t.mid[0],t.mid[1]),n=t.seaNormal||[0,1],lx=q[0]+n[0]*74,ly=q[1]-n[1]*74;return q[0]>=map.x&&q[0]<=map.x+map.w&&q[1]>=map.y&&q[1]<=map.y+map.h&&lx>=map.x+4&&lx<=map.x+map.w-4&&ly>=map.y+4&&ly<=map.y+map.h-4});state.reportComputedKey=key}
 visibleTransects=state.reportTransects.filter(t=>!state.reportHidden.has(transectKey(t)));st=stats(visibleTransects);updateReportCounts(visibleTransects.length,state.reportTransects.length);
 c.strokeStyle='#33505e';c.lineWidth=2;c.strokeRect(map.x,map.y,map.w,map.h);
 c.save();c.beginPath();c.rect(map.x,map.y,map.w,map.h);c.clip();
 for(const item of allLines(state.comparison))reportLine(c,tp.project,item.line,COLORS.comparison,3.2);
 for(const item of allLines(state.current))reportLine(c,tp.project,item.line,COLORS.current,3.4);
 if($('reportLatest').checked&&state.latest){for(const item of allLines(state.latest))reportLine(c,tp.project,item.line,COLORS.latest,2.8,[10,7]);
  for(const sec of Object.values(state.latest.sectors))for(const f of sec.filledSegments||[])if(f.sourceType==='monthly_composite')reportLine(c,tp.project,f._line,COLORS.pink,2.8,[6,5])}
 if($('reportUploaded').checked&&state.uploaded)for(const line of state.uploaded.lines)reportLine(c,tp.project,line,COLORS.uploaded,3,[14,5,4,5]);
 const labelFont=visibleTransects.length>140?12:visibleTransects.length>70?15:19;let visibleIndex=0;state.reportHits=[];
 state.reportTransects.forEach(t=>{const p=tp.project(t.mid[0],t.mid[1]);if(p[0]<map.x||p[0]>map.x+map.w||p[1]<map.y||p[1]>map.y+map.h)return;const n=t.seaNormal||[0,1],len=54,end=[p[0]+n[0]*len,p[1]-n[1]*len],hidden=state.reportHidden.has(transectKey(t)),color=t.nsmM<0?COLORS.red:COLORS.green;
  const labelOff=visibleTransects.length>46?(visibleIndex%2?46:20):20;
  if(!final)state.reportHits.push({key:transectKey(t),x1:p[0],y1:p[1],x2:end[0]+n[0]*labelOff,y2:end[1]-n[1]*labelOff});
  if(hidden){if(final)return;c.save();c.strokeStyle='rgba(107,114,128,.55)';c.lineWidth=2;c.setLineDash([5,5]);c.beginPath();c.moveTo(p[0],p[1]);c.lineTo(end[0],end[1]);c.stroke();c.setLineDash([]);c.strokeStyle='rgba(107,114,128,.8)';c.lineWidth=2.4;c.beginPath();c.moveTo(end[0]-7,end[1]-7);c.lineTo(end[0]+7,end[1]+7);c.moveTo(end[0]+7,end[1]-7);c.lineTo(end[0]-7,end[1]+7);c.stroke();c.restore();return}
  visibleIndex++;
  c.save();c.strokeStyle=color;c.lineWidth=3;c.beginPath();c.moveTo(p[0],p[1]);c.lineTo(end[0],end[1]);c.stroke();
  c.font='bold '+labelFont+'px Tahoma,Arial';c.textAlign='center';c.lineWidth=5;c.strokeStyle='rgba(255,255,255,.92)';const label=fmt(t.nsmM,1)+' م';c.strokeText(label,end[0]+n[0]*labelOff,end[1]-n[1]*labelOff);c.fillStyle=color;c.fillText(label,end[0]+n[0]*labelOff,end[1]-n[1]*labelOff);c.restore()});
 c.restore();
 // north arrow
 c.save();c.fillStyle='rgba(255,255,255,.92)';c.strokeStyle='#33505e';c.fillRect(map.x+16,map.y+16,58,72);c.strokeRect(map.x+16,map.y+16,58,72);c.fillStyle='#123f57';c.font='bold 24px Tahoma';c.textAlign='center';c.fillText('↑',map.x+45,map.y+48);c.font='bold 17px Tahoma';c.fillText('شمال',map.x+45,map.y+76);c.restore();
 // legend
 const legend=[[COLORS.current,'Composite الشهر الحالي','solid'],[COLORS.comparison,'Composite شهر المقارنة','solid']];
 if($('reportLatest').checked)legend.push([COLORS.latest,'آخر استخراج','dash'],[COLORS.pink,'مملوء من Composite الشهر الحالي','dash']);
 if($('reportUploaded').checked&&state.uploaded)legend.push([COLORS.uploaded,'الخط المرفوع','dash']);
 legend.push([COLORS.red,'نحر','solid'],[COLORS.green,'ترسيب','solid']);
 const lw=330,lh=44+legend.length*34,lx=map.x+map.w-lw-16,ly=map.y+map.h-lh-16;
 c.save();c.fillStyle='rgba(255,255,255,.94)';c.strokeStyle='#33505e';c.fillRect(lx,ly,lw,lh);c.strokeRect(lx,ly,lw,lh);c.fillStyle='#123f57';c.font='bold 20px Tahoma';c.textAlign='right';c.fillText('مفتاح الخريطة',lx+lw-14,ly+30);
 legend.forEach((r,i)=>{const y=ly+58+i*34;c.strokeStyle=r[0];c.lineWidth=4;c.setLineDash(r[2]==='dash'?[9,6]:[]);c.beginPath();c.moveTo(lx+lw-58,y-6);c.lineTo(lx+lw-14,y-6);c.stroke();c.setLineDash([]);c.fillStyle='#17212b';c.font='17px Tahoma';c.fillText(r[1],lx+lw-68,y)});c.restore();
 // scale bar
 const targetM=tp.metersPerPixel*220,steps=[100,200,500,1000,2000,5000,10000,20000,50000];let scaleM=steps[0];for(const s of steps)if(s<=targetM)scaleM=s;const scalePx=scaleM/tp.metersPerPixel,sx=map.x+22,sy=map.y+map.h-48;
 c.save();c.fillStyle='rgba(255,255,255,.92)';c.fillRect(sx-8,sy-30,scalePx+16,58);for(let i=0;i<4;i++){c.fillStyle=i%2?'#fff':'#33505e';c.strokeStyle='#33505e';c.fillRect(sx+i*scalePx/4,sy,scalePx/4,12);c.strokeRect(sx+i*scalePx/4,sy,scalePx/4,12)}
 c.fillStyle='#17212b';c.font='16px Tahoma';c.textAlign='center';c.fillText(scaleM>=1000?fmt(scaleM/1000,scaleM%1000?1:0)+' كم':scaleM+' م',sx+scalePx/2,sy+34);c.restore();
 // cartouche
 c.save();c.strokeStyle='#33505e';c.lineWidth=2;c.strokeRect(cart.x,cart.y,cart.w,cart.h);c.fillStyle='#175d7d';c.fillRect(cart.x,cart.y,cart.w,62);c.fillStyle='#fff';c.font='bold 27px Tahoma';c.textAlign='center';c.fillText('تقرير مقارنة خط الشاطئ',cart.x+cart.w/2,cart.y+42);
 const sectorsIn=[...new Set(visibleTransects.map(t=>t.sectorId))],unc=Math.max(0,...sectorsIn.map(id=>sectorMeta(state.current,id)?.uncertaintyM||sectorMeta(state.current,id)?.meta.uncertaintyM||0));
 const rows=[['عنوان التقرير',$('reportTitle').value||'مقارنة خط الشاطئ'],['اسم المنطقة',$('reportArea').value||'—'],['الجهة',$('reportAuthority').value||'—'],['الشهر الحالي',state.current.labelAr],['شهر المقارنة',state.comparison.labelAr],['آخر استخراج',$('reportLatest').checked?'مُظهر على الخريطة':'غير مُظهر'],['عدد قطاعات القياس الظاهرة',visibleTransects.length+' من '+state.reportTransects.length],['الملخص محسوب من',state.reportHidden.size?'القطاعات الظاهرة فقط':'كل القطاعات داخل المربع'],['متوسط التغير',st?fmt(st.mean,1)+' م':'—'],['الوسيط',st?fmt(st.median,1)+' م':'—'],['أكبر نحر',st?fmt(st.min,1)+' م':'—'],['أكبر ترسيب',st?fmt(st.max,1)+' م':'—'],['عدم اليقين','± '+unc+' م'],['تاريخ الإصدار',new Date().toISOString().slice(0,10)],['إعداد','—'],['اعتماد','—']];
 let y=cart.y+62;const rowH=(cart.h-62)/rows.length;
 rows.forEach((r,i)=>{c.fillStyle=i%2?'#fff':'#eef3f5';c.fillRect(cart.x,y,cart.w,rowH);c.strokeStyle='#b9c6cd';c.lineWidth=1;c.strokeRect(cart.x,y,cart.w,rowH);c.strokeRect(cart.x+cart.w*.56,y,cart.w*.44,rowH);
  c.fillStyle='#123f57';c.font='bold 19px Tahoma';c.textAlign='right';wrapText(c,r[0],cart.x+cart.w-12,y+rowH/2+7,cart.w*.4,22,2);
  c.fillStyle='#17212b';c.font='18px Tahoma';wrapText(c,r[1],cart.x+cart.w*.54,y+rowH/2+7,cart.w*.5,22,2);y+=rowH});
 c.restore();
 updateReportCounts(visibleTransects.length,state.reportTransects.length)}
function canvasPdfBlob(cv){const data=cv.toDataURL('image/jpeg',.92),bin=atob(data.split(',')[1]),bytes=new Uint8Array(bin.length);for(let i=0;i<bin.length;i++)bytes[i]=bin.charCodeAt(i);
 const enc=new TextEncoder(),parts=[],offsets=[];let len=0;const add=x=>{const b=typeof x==='string'?enc.encode(x):x;parts.push(b);len+=b.length};
 add('%PDF-1.4\n');const obj=(n,body)=>{offsets[n]=len;add(`${n} 0 obj\n`);add(body);add('\nendobj\n')};
 obj(1,'<< /Type /Catalog /Pages 2 0 R >>');obj(2,'<< /Type /Pages /Kids [3 0 R] /Count 1 >>');
 obj(3,'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 841.89 595.28] /Resources << /XObject << /Im1 4 0 R >> >> /Contents 5 0 R >>');
 offsets[4]=len;add(`4 0 obj\n<< /Type /XObject /Subtype /Image /Width ${cv.width} /Height ${cv.height} /ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode /Length ${bytes.length} >>\nstream\n`);add(bytes);add('\nendstream\nendobj\n');
 const content='q 841.89 0 0 595.28 0 0 cm /Im1 Do Q';obj(5,`<< /Length ${content.length} >>\nstream\n${content}\nendstream`);
 const xref=len;add('xref\n0 6\n0000000000 65535 f \n');for(let i=1;i<=5;i++)add(String(offsets[i]).padStart(10,'0')+' 00000 n \n');add(`trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n${xref}\n%%EOF`);
 return new Blob(parts,{type:'application/pdf'})}
async function openReport(bbox){state.reportBbox=bbox;const s=state.index.sectors.find(x=>x.id===state.sectorId);$('reportArea').value=s?s.name:'منطقة محددة على الخريطة';$('reportTitle').value='مقارنة خط الشاطئ – '+$('reportArea').value;$('reportLatest').checked=$('layerLatest').checked;$('reportUploaded').checked=!!state.uploaded;$('reportModal').hidden=false;await renderReport()}

function pointerPos(e){const r=canvas.getBoundingClientRect();return[e.clientX-r.left,e.clientY-r.top]}
canvas.addEventListener('pointerdown',e=>{canvas.setPointerCapture(e.pointerId);const[x,y]=pointerPos(e);pointers.set(e.pointerId,{x,y});
 if(state.drawMode){drawRect={x,y,w:0,h:0,startX:x,startY:y};return}
 drag={x,y,lon:state.view.lon,lat:state.view.lat,moved:false};
 if(pointers.size===2){const p=[...pointers.values()];pinch={d:Math.hypot(p[0].x-p[1].x,p[0].y-p[1].y),zoom:state.view.zoom}}});
canvas.addEventListener('pointermove',e=>{if(!pointers.has(e.pointerId))return;const[x,y]=pointerPos(e);pointers.set(e.pointerId,{x,y});
 if(state.drawMode&&drawRect){drawRect.x=Math.min(drawRect.startX,x);drawRect.y=Math.min(drawRect.startY,y);drawRect.w=Math.abs(x-drawRect.startX);drawRect.h=Math.abs(y-drawRect.startY);scheduleDraw();return}
 if(pointers.size===2&&pinch){const p=[...pointers.values()],d=Math.hypot(p[0].x-p[1].x,p[0].y-p[1].y);state.view.zoom=Math.max(5,Math.min(15,pinch.zoom+Math.log2(d/pinch.d)));scheduleDraw();return}
 if(drag){const dx=x-drag.x,dy=y-drag.y;if(Math.abs(dx)+Math.abs(dy)>3)drag.moved=true;const c=merc(drag.lon,drag.lat,state.view.zoom),ll=unmerc(c[0]-dx,c[1]-dy,state.view.zoom);state.view.lon=ll[0];state.view.lat=ll[1];scheduleDraw()}});
async function endPointer(e){const[x,y]=pointerPos(e);pointers.delete(e.pointerId);
 if(state.drawMode&&drawRect){const r=drawRect;drawRect=null;state.drawMode=false;$('drawHint').hidden=true;$('drawReportBtn').classList.remove('active');scheduleDraw();
  if(r.w>25&&r.h>25){const a=unproject(r.x,r.y+r.h),b=unproject(r.x+r.w,r.y);await openReport([Math.min(a[0],b[0]),Math.min(a[1],b[1]),Math.max(a[0],b[0]),Math.max(a[1],b[1])])}return}
 if(drag&&!drag.moved){let best=null,bd=28;for(const s of state.index.sectors){const p=project(s.mid[0],s.mid[1]),d=Math.hypot(p[0]-x,p[1]-y);if(d<bd){bd=d;best=s}}
  if(best)selectSector(best.id,false);else{const ll=unproject(x,y),s=state.index.sectors.find(s=>ll[0]>=s.bbox[0]&&ll[0]<=s.bbox[2]&&ll[1]>=s.bbox[1]&&ll[1]<=s.bbox[3]);if(s)selectSector(s.id,false)}}
 drag=null;pinch=null}
canvas.addEventListener('pointerup',endPointer);canvas.addEventListener('pointercancel',endPointer);
canvas.addEventListener('wheel',e=>{e.preventDefault();const[x,y]=pointerPos(e),before=unproject(x,y);state.view.zoom=Math.max(5,Math.min(15,state.view.zoom+(e.deltaY<0?.55:-.55)));const after=project(before[0],before[1]),c=merc(state.view.lon,state.view.lat,state.view.zoom),ll=unmerc(c[0]+after[0]-x,c[1]+after[1]-y,state.view.zoom);state.view.lon=ll[0];state.view.lat=ll[1];scheduleDraw()},{passive:false});
canvas.addEventListener('dblclick',e=>{const[x,y]=pointerPos(e),before=unproject(x,y);state.view.zoom=Math.min(15,state.view.zoom+1);const after=project(before[0],before[1]),c=merc(state.view.lon,state.view.lat,state.view.zoom),ll=unmerc(c[0]+after[0]-x,c[1]+after[1]-y,state.view.zoom);state.view.lon=ll[0];state.view.lat=ll[1];scheduleDraw()});
$('zoomInBtn').onclick=()=>{state.view.zoom=Math.min(15,state.view.zoom+1);scheduleDraw()};
$('zoomOutBtn').onclick=()=>{state.view.zoom=Math.max(5,state.view.zoom-1);scheduleDraw()};
$('fullCoastBtn').onclick=fullCoast;
$('drawReportBtn').onclick=()=>{state.drawMode=!state.drawMode;$('drawHint').hidden=!state.drawMode;$('drawReportBtn').classList.toggle('active',state.drawMode);canvas.style.cursor=state.drawMode?'crosshair':'grab'};
$('downloadGeoBtn').onclick=()=>downloadGeo().catch(err=>alert(err.message));
$('sectorSelect').onchange=e=>selectSector(e.target.value,true);
$('comparisonMonth').onchange=async e=>{state.comparisonId=e.target.value;const m=state.index.months.find(x=>x.id===state.comparisonId);$('mapStatus').textContent='جارٍ تحميل شهر المقارنة…';state.comparison=decodeDataset(await loadJson(m.file));state.transects=null;if($('layerChange').checked)await ensureTransects();$('mapStatus').textContent=state.comparison.labelAr;renderSectorDetails();scheduleDraw()};
for(const id of['layerCurrent','layerComparison','layerGaps'])$(id).onchange=scheduleDraw;
$('layerLatest').onchange=async e=>{if(e.target.checked)await ensureLatest();renderSectorDetails();scheduleDraw()};
$('layerChange').onchange=async e=>{if(e.target.checked&&!state.transects)await ensureTransects();scheduleDraw()};
$('uploadGeo').onchange=async e=>{const f=e.target.files[0];if(!f)return;try{const obj=JSON.parse(await f.text()),lines=extractGeoLines(obj);if(!lines.length)throw new Error('لا توجد خطوط صالحة في الملف');
 state.uploaded={name:f.name,lines};$('uploadName').textContent=f.name;$('removeUploadBtn').disabled=false;
 const feat=obj.type==='FeatureCollection'?obj.features?.[0]:obj.type==='Feature'?obj:null;const d=feat?.properties?.DSAS_date||feat?.properties?.date;if(d&&/^\d{4}-\d{2}-\d{2}/.test(d))$('uploadDate').value=d.slice(0,10);
 await updateUploadComparison()}catch(err){alert('تعذر قراءة الملف: '+err.message)}};
function setUploadTarget(t){state.uploadTarget=t;$('compareCurrentBtn').classList.toggle('active',t==='current');$('compareLatestBtn').classList.toggle('active',t==='latest');if(state.uploaded)updateUploadComparison()}
$('compareCurrentBtn').onclick=()=>setUploadTarget('current');$('compareLatestBtn').onclick=()=>setUploadTarget('latest');
$('removeUploadBtn').onclick=()=>{state.uploaded=null;state.uploadTransects=[];$('uploadGeo').value='';$('uploadName').textContent='لم يتم اختيار ملف';$('uploadDate').value='';$('uploadSummary').textContent='';$('removeUploadBtn').disabled=true;scheduleDraw()};
$('previewReportBtn').onclick=()=>{const s=state.index.sectors.find(x=>x.id===state.sectorId);openReport(s?s.bbox:[29.7,31.05,31.0,31.65])};
$('closeReportBtn').onclick=()=>$('reportModal').hidden=true;
$('renderReportBtn').onclick=()=>renderReport();
$('downloadPdfBtn').onclick=async()=>{await renderReport(true);const a=document.createElement('a');a.href=URL.createObjectURL(canvasPdfBlob($('reportCanvas')));a.download='shoreline-report.pdf';a.click();setTimeout(()=>URL.revokeObjectURL(a.href),2000);await renderReport()};
function segDist(px,py,h){const dx=h.x2-h.x1,dy=h.y2-h.y1,l2=dx*dx+dy*dy||1;let t=((px-h.x1)*dx+(py-h.y1)*dy)/l2;t=Math.max(0,Math.min(1,t));return Math.hypot(px-(h.x1+t*dx),py-(h.y1+t*dy))}
$('reportCanvas').addEventListener('click',e=>{const cv=$('reportCanvas'),r=cv.getBoundingClientRect(),x=(e.clientX-r.left)*cv.width/r.width,y=(e.clientY-r.top)*cv.height/r.height;let best=null,bd=46;for(const h of state.reportHits){const d=segDist(x,y,h);if(d<bd){bd=d;best=h}}if(!best)return;if(state.reportHidden.has(best.key))state.reportHidden.delete(best.key);else state.reportHidden.add(best.key);renderReport()});
$('showAllTransectsBtn').onclick=()=>{state.reportHidden.clear();renderReport()};
$('hideAllTransectsBtn').onclick=()=>{state.reportHidden=new Set(state.reportTransects.map(transectKey));renderReport()};
$('invertTransectsBtn').onclick=()=>{const next=new Set();for(const t of state.reportTransects){const k=transectKey(t);if(!state.reportHidden.has(k))next.add(k)}state.reportHidden=next;renderReport()};
document.addEventListener('keydown',e=>{if(e.key==='Escape'){$('reportModal').hidden=true;state.drawMode=false;$('drawHint').hidden=true}});
window.addEventListener('resize',resize);
async function init(){try{state.index=await loadJson('data/index.json');const cur=state.index.months.find(m=>m.id===state.index.currentMonth),comp=state.index.months.find(m=>m.id!==state.index.currentMonth);
 state.comparisonId=comp.id;$('currentMonthLabel').textContent=cur.labelAr;
 $('comparisonMonth').innerHTML=state.index.months.filter(m=>m.id!==cur.id).map(m=>`<option value="${m.id}">${esc(m.labelAr)}</option>`).join('');$('comparisonMonth').value=comp.id;
 $('sectorSelect').innerHTML='<option value="">اختر قطاعًا</option>'+state.index.sectors.map(s=>`<option value="${s.id}">${esc(s.name)}</option>`).join('');
 [state.current,state.comparison]=await Promise.all([loadJson(cur.file),loadJson(comp.file)]);decodeDataset(state.current);decodeDataset(state.comparison);
 $('mapStatus').textContent=cur.labelAr+' × '+comp.labelAr;resize();fullCoast();renderSectorDetails()}catch(err){$('mapStatus').textContent='تعذر تحميل البيانات';console.error(err)}}
init();
