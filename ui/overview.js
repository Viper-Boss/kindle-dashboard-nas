/* Overview uses the same controller state as the node list. Never probe on paint. */
let activeGroup=null,last=null,lastSeen=0,points=[],latestProxy=null,stats=null,liveRates=false,overviewRequest=false;
const isGlobal=g=>g.name==='GLOBAL';
const info_=g=>window.kindleGroupInfo?window.kindleGroupInfo(g):{title:g.name,desc:''};
function groupVisibility(){for(const g of $('proxy-groups').children)g.hidden=g.dataset.group!==activeGroup}
new MutationObserver(groupVisibility).observe($('proxy-groups'),{childList:true});
const atTime=t=>new Date(t).toLocaleTimeString('zh-CN',{hour12:false,hour:'2-digit',minute:'2-digit',timeZone:'Asia/Shanghai'});
const readableBytes=v=>v==null?'—':featureBytes(v);
const gib=b=>(b/1073741824).toFixed(2);
const canBuild=s=>s?.availableBytes!=null&&s.availableBytes>=s.buildBytes;
function capacity(data){
  if(data?.availableBytes==null||!data.totalBytes)return '<p class="issue">暂时无法读取数据卷容量，升级已暂停。</p>';
  const free=data.availableBytes,used=(1-free/data.totalBytes)*100;
  const warning=free<data.warningBytes,blocked=!canBuild(data);
  const note=blocked?'升级已暂停，构建至少需要 '+Number(gib(data.buildBytes))+' GiB。请检查回收站和旧缓存。':
    warning?'可用空间低于 '+Number(gib(data.warningBytes))+' GiB，请尽快检查 NAS 回收站。':
    '构建至少需要 '+Number(gib(data.buildBytes))+' GiB，低于 '+Number(gib(data.warningBytes))+' GiB 时预警。';
  return '<div class="volume '+(blocked?'critical':warning?'warning':'')+'">'+
   '<div class="volume-number"><strong>'+gib(free)+'</strong> GiB 可用</div>'+
   '<div class="capacity-bar" role="meter" aria-label="数据卷使用率" aria-valuemin="0" aria-valuemax="100" aria-valuenow="'+used.toFixed(2)+'"><i style="width:'+used+'%"></i></div>'+
   '<div class="volume-scale"><span>已用 '+used.toFixed(1)+'%</span><span>共 '+Number(gib(data.totalBytes))+' GiB</span></div>'+
   '<p class="volume-tip">'+note+'</p></div>';
}
function snapshotText(s){
  if(!s?.createdAt)return '暂无已校验快照记录';
  return (s.kind==='manual'?'手动备份':'升级前备份')+' · '+featureDate(s.createdAt);
}
let snapshotJob='',snapshotSubmitting=false;
function renderUpkeep(data){
  const w=data.worker,d=data.storage,bk=w.trafficBackup;
  $('volume-info').innerHTML='<h2>数据卷容量</h2>'+capacity(d);
  $('snapshot-info').textContent=snapshotText(bk)+(bk?' · 已校验 '+bk.days+' 天 / '+bk.rows+' 条 · '+featureBytes(bk.sizeBytes):'');
  const current=data.jobs.find(j=>j.id===snapshotJob);
  if(current){
    $('snapshot-result').textContent=current.state==='failed'?current.error||'备份失败，原快照保留':
      current.state==='success'?'已完成备份并通过完整性检查。':current.stage||'已排队，等待校验…';
    if(['success','failed'].includes(current.state))snapshotJob='';
  }
  const blocked=d?.availableBytes==null||d.availableBytes<d.snapshotBytes;
  $('snapshot-create').disabled=blocked||!w.connected||w.busy||!!snapshotJob||snapshotSubmitting||data.jobs.some(j=>['queued','running'].includes(j.state));
  if(blocked)$('snapshot-result').textContent='可用空间不足或容量未知，手动备份至少需要 128 MiB。';
  if(!w.connected)$('snapshot-result').textContent='维护服务未连接，无法发起备份。';
  if(data.settings.autoSync&&w.nextCheckAt){
    const time=w.nextCheckAt*1000;
    $('updates-release').insertAdjacentHTML('beforeend','<p class="feature-note">'+
      (time<Date.now()?'等待维护服务检查更新':'下次检查约 '+atTime(time))+'</p>');
  }
}
$('snapshot-create').onclick=async()=>{
  if(snapshotSubmitting||snapshotJob)return;
  snapshotSubmitting=true;$('snapshot-create').disabled=true;
  $('snapshot-result').textContent='正在提交备份…';
  try{
    snapshotJob=(await featureApi('maintenance/job',{kind:'snapshot'})).id;
    $('snapshot-result').textContent='备份已排队，正在等待校验结果…';
  }catch(e){$('snapshot-result').textContent='提交失败，'+e.message}
  finally{snapshotSubmitting=false;await featureRefreshMaintenance()}
};
setInterval(()=>{if(snapshotJob&&!document.hidden&&!$('view-updates').hidden)featureRefreshMaintenance()},2000);
function notifyOverview(){
  if($('view-overview').hidden)return;
  const storage=stats?.storage;
  const phase=latestProxy?.serviceHealth;
  let text='通用代理与独立服务线路 · 数据按上海时间统计';
  if(lastSeen&&Date.now()-lastSeen>30000)text='代理状态已过期，最后更新于 '+atTime(lastSeen);
  else if(storage&&storage.level!=='ok')text=storage.level==='critical'?'数据卷空间不足，已暂停构建。':storage.level==='unknown'?'无法读取数据卷空间。':'可用空间不足 20 GiB，请留意 NAS 回收站。';
  else if(phase?.engineError)text=phase.engineError;
  else if(latestProxy){
    const alerts=Object.entries(phase?.services||{}).filter(([,v])=>['retry','unavailable','cooldown','error','relay-error'].includes(v.phase));
    const auto=latestProxy.autoSelection;
    if(alerts.length)text=alerts.map(([k])=>k==='whatsapp'?'WhatsApp':'Telegram').join('、')+' 最近检测异常，请查看服务详情。';
    else if(latestProxy.mode!=='rule')text='当前为'+(latestProxy.mode==='direct'?'全部直连':'全局代理')+'，独立出口暂不生效。';
    else if(auto?.total&&auto.generalFollowsAuto)text='通用代理每 '+Number(auto.interval)/60+' 分钟测速，Telegram 和 WhatsApp 独立检测。';
  }
  $('desk-sub').textContent=text;
}
function selectGroup(name){
  activeGroup=name;
  for(const b of $('desk-group-tabs').children)b.setAttribute('aria-selected',String(b.dataset.name===name));
  groupVisibility();
  location.hash='nodes';
}
document.addEventListener('click',e=>{
  const link=e.target.closest('[data-route-group]');
  if(link){e.preventDefault();selectGroup(link.dataset.routeGroup)}
});
function miniSamples(samples){
  const recent=samples.slice(-24);
  return '<span class="probe-strip" aria-hidden="true">'+
    '<i></i>'.repeat(24-recent.length)+recent.map(s=>'<i class="'+(s.ok?'pass':'miss')+'" title="'+
      esc(featureDate(s.at*1000)+' · '+(s.ok?'通过':'失败')+(s.ms!=null?' · '+s.ms+' ms':''))+'"></i>').join('')+'</span>';
}
function renderRoutes(s){
  const h=s.serviceHealth||{},a=s.autoSelection||{},rule=s.mode==='rule';
  const group=name=>s.groups.find(g=>g.name===name);
  const general=group(rule?'数据屏代理':'GLOBAL');
  const auto=rule&&a.generalFollowsAuto;
  const name=s.mode==='direct'?'不经过代理':auto?a.current:general?.now;
  const delay=auto?a.currentDelay:general?.nodes.find(n=>n.selected)?.delay;
  const mode=rule?(auto?'自动选择':'固定节点'):s.mode==='direct'?'直连':'全局';
  const speed=delay>0?delay+' ms':delay===0?'测速失败':'暂无测速';
  const stale=Date.now()-lastSeen>30000;
  const label=(t,cls='')=>'<span class="route-status '+cls+'">'+esc(t)+'</span>';
  const routeLink=(title,groupName,node)=>'<a class="route-identity" href="#nodes" data-route-group="'+esc(groupName)+'"><strong>'+title+'</strong><span>'+esc(node||'未配置')+'</span></a>';
  let html='<div class="route-row">'+routeLink('通用代理',rule?'数据屏代理':'GLOBAL',name)+
    '<div class="route-detail"><strong>'+esc(mode)+'</strong><span>'+esc(a.tested?a.available+' / '+a.total+' 节点可用':'等待测速')+'</span></div>'+
    label(stale?'数据过期':s.mode==='direct'?'直连':speed,stale?'':delay===0?'fault':'')+'</div>';
  for(const [key,title] of [['telegram','Telegram'],['whatsapp','WhatsApp']]){
    const v=h.services?.[key]||{},g=title+'代理',list=(v.history||[]).slice(-24);
    const late=v.lastCheckAt&&Date.now()/1000-v.lastCheckAt>Math.max(180,3*h.interval);
    const status=stale?'数据过期':!rule?'已暂停':h.engineError||!h.running?'检测暂缓':!h.enabled?.[key]?'已关闭':
      v.phase==='checking'?'正在检测':late?'检测过期':({healthy:'通过',disabled:'已关闭',paused:'已暂停',retry:'待复测',cooldown:'冷却中',unavailable:'无可用节点','relay-error':'转发异常',error:'检测异常'}[v.phase]||'等待检测');
    const healthy=status==='通过';
    const bad=['待复测','冷却中','无可用节点','转发异常','检测异常','检测过期'].includes(status);
    const counts=list.filter(r=>r.ok).length;
    const checks=v.relayResult?.checks;
    const summary=key==='whatsapp'&&checks?.length===2&&bad?['聊天','媒体'].filter((_,i)=>!checks[i].ok).join('、')+'未通过':'';
    const detail=summary||(list.length?'最近 '+counts+' / '+list.length+' 次通过':'尚无检测样本');
    html+='<div class="route-row">'+routeLink(title,g,group(g)?.now)+
      '<div class="route-detail">'+miniSamples(list)+'<span>'+esc(detail)+'</span></div>'+
      '<a href="#services" title="查看'+title+'检测详情">'+label(status,healthy?'fine':bad?'fault':'')+'</a></div>';
  }
  const root=$('overview-routes');
  if(root.innerHTML!==html)root.innerHTML=html;
  root.setAttribute('aria-busy','false');
  $('route-clock').textContent='最近测速 '+(a.latestSampleAt?atTime(a.latestSampleAt):'—')+' · 右侧为较新样本';
}
function renderOverviewProxy(s){
  const now=Date.now(),dt=last?(now-last.at)/1000:0;
  if(last&&dt>0.25&&dt<30&&last.down<=s.download&&last.up<=s.upload){
    points.push({t:now,down:(s.download-last.down)/dt,up:(s.upload-last.up)/dt});
    points=points.slice(-36);
  }else if(dt>=30||last&&(s.download<last.down||s.upload<last.up))points=[];
  last={at:now,down:s.download,up:s.upload};lastSeen=now;latestProxy=s;
  $('route-notice').hidden=true;
  $('desk-live').textContent='Mihomo '+s.version;
  $('desk-live-box').className='desk-live ok';
  $('metric-connections').textContent=s.connectionCount==null?'—':s.connectionCount.toLocaleString('zh-CN');
  renderRoutes(s);notifyOverview();
  if(liveRates)renderTrend();
}
function offline(message){
  $('desk-live').textContent='内核暂不可用';$('desk-live-box').className='desk-live bad';
  $('route-notice').textContent=message;$('route-notice').hidden=false;
  if(latestProxy)renderRoutes(latestProxy);
  $('metric-connections').textContent='—';
  notifyOverview();
}
window.addEventListener('kindle:proxy-error',()=>offline('刷新失败。'+(lastSeen?'上次成功读取于 '+atTime(lastSeen)+'。':'请检查代理内核或稍后重试。')));
setInterval(()=>{if(lastSeen&&Date.now()-lastSeen>30000)offline('超过 30 秒未更新，线路状态可能已过期。')},5000);

function renderTrend(){
  const days=stats?.traffic?.days||[],today=days.at(-1),sample=points.at(-1);
  $('down-title').textContent=liveRates?'下载速率':'今日下载';
  $('up-title').textContent=liveRates?'上传速率':'今日上传';
  $('metric-download').textContent=liveRates?(sample?featureBytes(sample.down)+'/s':'—'):readableBytes(today?.download);
  $('metric-upload').textContent=liveRates?(sample?featureBytes(sample.up)+'/s':'—'):readableBytes(today?.upload);
  $('range-live').setAttribute('aria-pressed',String(liveRates));
  $('range-week').setAttribute('aria-pressed',String(!liveRates));
  const root=$('week-plot');
  if(liveRates){
    root.innerHTML=points.length<2?'<div class="trend-empty">等待两次连续的速率采样…</div>':linePlot(points,root.clientWidth);
    $('traffic-caption').textContent='本次访问 · 代理内核下载速率';
  }else{
    root.innerHTML=days.length?barPlot(days.map(d=>({...d,bucket:d.day})),root.clientWidth,true):'<div class="trend-empty">暂无可用的历史数据</div>';
    $('traffic-caption').textContent='每天上传和下载合计 · 空缺表示无记录';
  }
}
$('range-live').onclick=()=>{liveRates=true;renderTrend()};
$('range-week').onclick=()=>{liveRates=false;renderTrend()};
function renderOverviewData(data){
  stats=data;
  const w=data.worker,bk=w.trafficBackup;
  $('overview-disk').innerHTML=capacity(data.storage);
  $('overview-maintenance').innerHTML='<div><span>流量快照</span><b>'+esc(bk?featureDate(bk.createdAt):'暂无校验记录')+'</b></div>'+
    '<div><span>版本回退</span><b>'+(!w.connected?'待确认':w.rollbackAvailable?'可用':'暂无回退点')+'</b></div>';
  $('overview-version').textContent='版本 '+(data.commit?.slice(0,8)||'未记录');
  $('overview-agent').textContent=w.connected?(w.busy?w.stage:'维护服务在线'):'维护服务离线';
  const leaders=data.traffic?.leaders||[],max=leaders[0]?.total||1;
  $('overview-leaders').innerHTML=leaders.length?leaders.map(c=>
    '<button type="button" class="leader" data-client-id="'+esc(c.id)+'"><span>'+esc(c.label||c.id)+
    '</span><b>'+esc(featureBytes(c.total))+'</b><i style="width:'+(100*c.total/max)+'%"></i></button>').join(''):
    '<div class="trend-empty">'+(data.traffic?'今日暂无客户端流量':'读取统计失败，稍后重试')+'</div>';
  $('leaders-scope').textContent=leaders.length?'按总流量 · 前 '+leaders.length+' 位':'按总流量';
  const collector=data.traffic?.collector;
  const stale=collector?.lastCollectedAt&&Date.now()-Date.parse(collector.lastCollectedAt)>60000;
  $('collector-state').textContent=Object.keys(collector?.errors||{}).length?'采集异常，请检查统计页':stale?'采集数据已过期':collector?.lastCollectedAt?'采集于 '+atTime(collector.lastCollectedAt):'等待采集';
  renderTrend();notifyOverview();
}
$('overview-leaders').onclick=e=>{
  const button=e.target.closest('[data-client-id]');
  if(!button)return;
  featureClient=button.dataset.clientId;
  $('traffic-service').value='';
  setPeriod('day',shanghaiDay().slice(0,7));
  location.hash='traffic';
};
async function refreshOverview(){
  if(overviewRequest)return;
  overviewRequest=true;
  try{
    const data=await featureApi('maintenance/overview');
    renderOverviewData(data);
    $('overview-error').textContent=data.traffic?'':'流量库暂不可读，磁盘和维护状态仍可查看。';
    $('overview-error').hidden=!!data.traffic;
  }catch(e){featureError('overview-error','数据卷和统计刷新失败，请重试。'+e.message)}
  finally{overviewRequest=false}
}
new ResizeObserver(()=>{if(!$('view-overview').hidden)renderTrend()}).observe($('week-plot'));
