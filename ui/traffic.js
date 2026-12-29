const serviceNames={proxy:'通用代理',telegram:'Telegram',whatsapp:'WhatsApp'};
const amount=row=>row.upload+row.download;
let trafficData=null,trafficSerial=0,trafficRequest='';
function graphScale(values,width,height){
  const W=Math.max(230,Math.floor(width||500)),H=height;
  const peak=Math.max(1,...values);
  let unit=0;
  while(peak/Math.pow(1024,unit)>=1024&&unit<4)unit++;
  const size=Math.pow(1024,unit),name=['B','KiB','MiB','GiB','TiB'][unit];
  const raw=peak/size/3,base=10**Math.floor(Math.log10(raw));
  const step=Math.max(unit?0:1,([1,1.25,1.5,2,2.5,3,4,5,6,8,10].find(n=>n*base>raw)||10)*base);
  const max=step*3*size;
  const labels=[0,1,2,3].map(n=>n?Number((n*step).toFixed(2))+' '+name:'0');
  const L=Math.max(...labels.map(t=>t.length))*7+12,R=W-5,T=12,B=H-27;
  const y=n=>B-n/max*(B-T);
  const grid=labels.map((t,i)=>{
    const pos=T+(3-i)*(B-T)/3;
    return '<path d="M'+L+' '+pos+'H'+R+'" stroke="var(--line-2)"/><text x="'+(L-8)+'" y="'+(pos+4)+'" text-anchor="end">'+t+'</text>';
  }).join('');
  return {W,H,L,R,B,y,grid};
}
function linePlot(points,width){
  const {W,H,L,R,B,y,grid}=graphScale(points.map(p=>p.down),width,166);
  const span=points.at(-1).t-points[0].t;
  if(span<=0)return '';
  const x=t=>L+(t-points[0].t)*(R-L)/span;
  const d=points.map((p,i)=>(i?'L':'M')+x(p.t)+','+y(p.down)).join('');
  const count=W<380?2:4;
  const ticks=Array.from({length:count+1},(_,i)=>{
    const t=points[0].t+i*span/count;
    return '<text x="'+x(t)+'" y="'+(B+19)+'" text-anchor="'+(i===0?'start':i===count?'end':'middle')+'">'+new Date(t).toLocaleTimeString('zh-CN',{hour12:false})+'</text>';
  }).join('');
  return '<svg class="stats-plot" role="img" aria-label="下载速率，每秒" viewBox="0 0 '+W+' '+H+'">'+grid+
    '<path d="'+d+'" fill="none" stroke="var(--accent)" stroke-width="2"/>'+ticks+'</svg>';
}
function barPlot(rows,width,compact=false){
  if(!rows.length||!rows.some(r=>r.upload!=null))return '<div class="trend-empty">所选时段暂无传输记录。</div>';
  const {W,H,L,R,B,y,grid}=graphScale(rows.map(amount),width,compact?166:206);
  const step=(R-L)/rows.length,bw=Math.min(step*.72,compact?34:42);
  const stride=Math.max(1,Math.ceil((compact?43:40)/step));
  const marks=rows.map((r,i)=>{
    const x=L+step*(i+.5),base=x-bw/2,v=amount(r),missing=r.upload==null;
    const label=compact?r.bucket.slice(5).replace('-','/'):r.bucket.length===4?r.bucket:r.bucket.slice(-2);
    const tick=i%stride===0?'<text text-anchor="middle" x="'+Math.min(R-label.length*3.5,x)+'" y="'+(B+19)+'">'+esc(label)+'</text>':'';
    if(missing)return tick+'<text text-anchor="middle" x="'+x+'" y="'+(B-5)+'">·</text>';
    const title=r.bucket+'  下载 '+featureBytes(r.download)+'  上传 '+featureBytes(r.upload);
    const bar=(a,b,c)=>'<rect x="'+base+'" y="'+y(b)+'" width="'+bw+'" height="'+(y(a)-y(b))+'" fill="'+c+'"/>';
    return tick+'<g><title>'+esc(title)+'</title>'+bar(0,compact?v:r.download,'var(--accent)')+
      (compact?'':bar(r.download,v,'#9aabb8'))+'<rect fill="transparent" x="'+base+'" y="0" width="'+bw+'" height="'+B+'"/></g>';
  }).join('');
  return '<svg class="stats-plot" role="img" aria-label="流量趋势" viewBox="0 0 '+W+' '+H+'">'+grid+marks+'</svg>'+
    '<ul class="sr-only">'+rows.map(r=>'<li>'+esc(r.bucket)+' '+(r.upload==null?'无记录':esc(featureBytes(amount(r))))+'</li>').join('')+'</ul>';
}
function periodRows(data){
  if(data.granularity==='year')return data.series;
  const p=data.period;
  const n=data.granularity==='month'?12:new Date(Date.UTC(+p.slice(0,4),+p.slice(5),0)).getUTCDate();
  const records=new Map(data.series.map(r=>[r.bucket,r]));
  return Array.from({length:n},(_,index)=>{
    const bucket=p+'-'+String(index+1).padStart(2,'0');
    return records.get(bucket)||{bucket,upload:null,download:null};
  });
}
function drawTraffic(){
  if(!trafficData||$('view-traffic').hidden)return;
  const el=$('traffic-chart');
  el.className='';el.innerHTML=barPlot(periodRows(trafficData),el.clientWidth);
}
new ResizeObserver(drawTraffic).observe($('traffic-chart'));
function renderTraffic(data){
  trafficData=data;
  for(const k of ['today','month','year']){
    const row=data.cards[k];
    $('traffic-'+k).textContent=featureBytes(amount(row));
    $('traffic-'+k+'-detail').textContent='下载 '+featureBytes(row.download)+' · 上传 '+featureBytes(row.upload);
  }
  const p=data.period||'',range=data.granularity==='day'?p+' 每日用量':data.granularity==='month'?p+' 年每月用量':'历年用量';
  const service=serviceNames[data.service]||'全部服务';
  $('traffic-chart-title').textContent=range;
  $('traffic-scope-hint').textContent=service+' · '+(featureClient||'全部客户端')+' · 下方趋势、明细与导出按此筛选。全站数字保持不变。';
  $('traffic-range-total').textContent=featureBytes(amount(data.totals));
  drawTraffic();
  const errors=Object.values(data.collector.errors||{});
  $('traffic-collected').textContent='最近采集 '+featureDate(data.collector.lastCollectedAt)+' · '+(errors.join('，')||'点号表示无记录，按上海时间统计');
  const total=amount(data.totals);
  $('traffic-services').className='';
  $('traffic-services').innerHTML=Object.keys(serviceNames).filter(n=>!data.service||n===data.service).map(name=>{
    const row=data.services.find(x=>x.service===name),v=row?amount(row):0;
    return '<div class="feature-service"><span>'+serviceNames[name]+'</span><span class="bar"><i style="width:'+(total?v/total*100:0)+'%"></i></span><span>'+featureBytes(v)+'</span></div>';
  }).join('')+'<p class="hint">下载 '+featureBytes(data.totals.download)+' · 上传 '+featureBytes(data.totals.upload)+'</p>';
  $('traffic-client-scope').textContent=service+' · '+data.clients.length+' 个客户端 · 选择名称查看趋势';
  $('traffic-clients').innerHTML=data.clients.length?data.clients.map(c=>
    '<tr><td><button type="button" class="feature-client" data-client="'+esc(c.id)+'">'+esc(c.label||c.id)+'</button>'+
    (c.label?'<span class="feature-subline">'+esc(c.id)+'</span>':'')+'</td>'+
    ['upload','download','total'].map(k=>'<td class="num" data-label="'+({upload:'上传',download:'下载',total:'合计'}[k])+'">'+featureBytes(k==='total'?amount(c):c[k])+'</td>').join('')+
    '<td class="num"><button class="feature-edit" type="button" data-alias="'+esc(c.id)+'">备注</button></td></tr>'
  ).join(''):'<tr><td colspan="5" class="hint">所选时段暂无客户端流量。</td></tr>';
  $('traffic-clear-client').hidden=!featureClient;
}
async function featureRefreshTraffic(force=false){
  const query=String(featureQuery());
  if(force!==true&&trafficRequest===query)return;
  const request=++trafficSerial;
  trafficRequest=query;
  $('traffic-chart').setAttribute('aria-busy','true');
  try{
    const data=await featureApi('traffic/status?'+query);
    if(request!==trafficSerial||query!==String(featureQuery()))return;
    featureError('traffic-error',null);renderTraffic(data);
  }catch(e){if(request===trafficSerial)featureError('traffic-error','读取失败，保留上次结果。'+e.message)}
  finally{if(request===trafficSerial){trafficRequest='';$('traffic-chart').removeAttribute('aria-busy')}}
}
$('traffic-clients').onclick=async e=>{
  const b=e.target.closest('button');if(!b)return;
  if(b.dataset.client){featureClient=b.dataset.client;featureRefreshTraffic();return}
  const c=trafficData?.clients.find(x=>x.id===b.dataset.alias);if(!c)return;
  const label=prompt('客户端备注（最多 60 字）',c.label||'');if(label===null)return;
  try{await featureApi('traffic/alias',{client:c.id,label});await featureRefreshTraffic(true)}
  catch(error){featureError('traffic-error',error)}
};
function setPeriod(g,period){
  $('traffic-granularity').value=g;
  const input=$('traffic-period'),year=shanghaiDay().slice(0,4);
  $('traffic-period-label').hidden=g==='year';
  $('traffic-period-caption').textContent=g==='day'?'月份':'年份';
  input.setAttribute('aria-label',g==='day'?'统计月份':'统计年份');
  input.type=g==='day'?'month':'number';
  input.min=g==='day'?'2020-01':'2020';input.max=g==='day'?shanghaiDay().slice(0,7):year;
  input.value=period||input.max;
}
setPeriod('day',featureYM);
$('traffic-granularity').onchange=()=>{
  const g=$('traffic-granularity').value,old=$('traffic-period').value;
  setPeriod(g,g==='month'?old.slice(0,4):g==='day'&&old&&old!==shanghaiDay().slice(0,4)?old.slice(0,4)+'-01':null);
  featureRefreshTraffic();
};
$('traffic-service').onchange=()=>featureRefreshTraffic();
$('traffic-period').onchange=()=>{if(!$('traffic-period').value||!$('traffic-period').checkValidity())return;featureRefreshTraffic()};
$('traffic-refresh').onclick=()=>featureRefreshTraffic(true);
$('traffic-clear-client').onclick=()=>{featureClient='';featureRefreshTraffic()};
