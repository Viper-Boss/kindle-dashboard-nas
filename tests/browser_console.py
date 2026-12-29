"""Optional smoke test. Use a local Chromium install and Playwright. No live admin access."""
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
from unittest.mock import patch
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import app

OUT = ROOT/'test-artifacts'
OUT.mkdir(exist_ok=True)
now = datetime.now(timezone(timedelta(hours=8)))
day = now.date()
mb = 1024**2
gb = mb*1024
iso = now.isoformat()
ts = int(now.timestamp())
unit = ['新加坡 01', '日本东京 03', '美国洛杉矶 02', '英国伦敦 01', '德国法兰克福 01', '中国香港 02']
names = ['数据屏代理','自动选择','Telegram代理','WhatsApp代理','GLOBAL']
def group(key, selected):
    subset = ([] if key=='自动选择' else ['自动选择']) + unit
    return dict(name=key, type='URLTest' if key=='自动选择' else 'Selector', now=selected,
                nodes=[dict(name=n, delay=([86,131,213,246,297,0][unit.index(n)] if n in unit else None),
                            selected=n==selected, type='Hysteria2' if n in unit else 'URLTest') for n in subset])

def checks(service):
    is_wa=service=='whatsapp'
    sample=[dict(at=ts-60*i,ok=i!=6 or not is_wa,node=unit[2 if is_wa else 3],
                 ms=540,checks=[True,i!=6] if is_wa else [True]) for i in reversed(range(24))]
    return dict(phase='healthy',lastCheckAt=ts,nextCheckAt=ts+60,history=sample,node=sample[-1]['node'],
                result=dict(checks=[dict(ok=True,detail=t) for t in (['聊天 Noise · 已验证','媒体 TLS · 已验证'] if is_wa else ['MTProto DC2 · 已验证'])]))

services=['telegram','whatsapp']
proxy=dict(version='v1.19.36-security.1',mode='rule',upload=13456722,download=936472810,connectionCount=2,
           groups=[group(k,s) for k,s in zip(names,['自动选择',unit[0],unit[3],unit[2],unit[0]])],
           providers=[dict(name='airport',updatedAt=iso,count=6)],
           telegram=dict(server='192.0.2.200',port=8443,secret='示例已隐藏',link='https://example.invalid/telegram'),
           whatsapp=dict(server='192.0.2.200',chatPort=5222,mediaPort=7777,running=True,status={}),
           access={s:dict(wan=False) for s in services},
           connections=[dict(source='192.0.2.'+str(20+i),id=str(i),host='device'+str(i)+'.example.com',network='tcp',
                             chains=[unit[i],'数据屏代理'],upload=i*41,download=i*342) for i in (1,2)],
           serviceHealth=dict(running=True,enabled={s:True for s in services},services={k:checks(k) for k in services},interval=60,events=[]),
           autoSelection=dict(generalFollowsAuto=True,current=unit[0],currentDelay=86,total=6,tested=6,available=5,interval=3600,
                              latestSampleAt=iso,timeout=5000,tolerance=0,expectedStatus=204,url='https://www.gstatic.com/generate_204',
                              fastest=[dict(node=unit[i],ms=t) for i,t in enumerate([86,131,213])]))
storage=dict(totalBytes=447*gb,availableBytes=21*gb,warningBytes=20*gb,buildBytes=12*gb,snapshotBytes=128*mb,level='ok')
worker=dict(connected=True,rollbackAvailable=True,busy=False,nextCheckAt=ts+1200,
            trafficBackup=dict(createdAt=iso,kind='upgrade',sizeBytes=143360,days=56,rows=329))
collector=dict(errors={},lastCollectedAt=iso)
clients=[dict(id='192.0.2.'+str(i+20),label=label,download=v*mb,upload=round(v*mb/5))
         for i,(label,v) in enumerate([('书房电脑',654),('客厅电视',433),('主力手机',208),('阅读器',54)])]
def total(rows):
    return {k:sum(row[k] for row in rows) for k in ('upload','download')}
week=[dict(day=(day-timedelta(days=6-i)).isoformat(),download=v*mb,upload=v*mb//5)
      for i,v in enumerate([1461,2038,890,1760,2702,2130])]
week.append(dict(day=day.isoformat(),**total(clients)))
leaders=[dict(id=c['id'],label=c['label'],total=c['upload']+c['download']) for c in clients]
assert sum(c['total'] for c in leaders)==sum(total(clients).values())
overview=dict(storage=storage,worker=worker,commit='0e7d2c13'+'0'*32,traffic=dict(collector=collector,days=week,leaders=leaders))
maintenance=dict(**overview,components={'Python':'3.15.3','Pillow':'13.0.0','Mihomo':proxy['version'],'PyCryptodome':'4.8.1','Telegram / WhatsApp 转发':'1.2.2'},
                 current={'commit':overview['commit']},latest=dict(commit=overview['commit'],message='流量历史与组件更新',ready=True,url='https://example.invalid/'),
                 settings=dict(autoSync=True),jobs=[dict(kind='upgrade',id='a'*32,state='success',stage='已完成',requestedAt=iso)],logSettings=dict(enabled=True,maxMB=500))
data={'/admin/proxy/status':proxy,'/admin/maintenance/status':maintenance,'/admin/maintenance/overview':overview,'/auth/session':{'username':'admin'}}
with patch.dict(os.environ,{},clear=True),patch.object(app,'load_runtime_config',return_value={}):
    page_html=app.admin_page().decode()
mock=r'''<script>
const qa=__FIXTURES__;
window.actions=[];
window.fetch=async(url,options={})=>{
 const u=new URL(url,location.href),path=u.pathname,q=u.searchParams;
 if(options.body)actions.push([path,JSON.parse(options.body)]);
 let value=qa[path];
 if(path==='/admin/traffic/status'){
  const rows=qa.clients.filter(c=>!q.get('client')||q.get('client')===c.id);
  const totals=rows.reduce((s,c)=>({upload:s.upload+c.upload,download:s.download+c.download}),{upload:0,download:0});
  const granularity=q.get('granularity'),period=q.get('period'),service=q.get('service')||'proxy';
  value={granularity,period,service:q.get('service'),cards:qa.cards,collector:qa.collector,clients:rows,totals,
    series:[{bucket:granularity==='year'?qa.day.slice(0,4):period+'-01',...totals}],services:[{service,...totals}]};
 }
 if(path==='/admin/maintenance/job')value={id:'b'.repeat(32)};
 if(path==='/admin/proxy/action')value={ok:true};
 if(!value)throw Error('Unexpected endpoint '+path);
 return new Response(JSON.stringify(value),{status:200});
};
</script>'''.replace('__FIXTURES__',json.dumps(dict(data,clients=clients,collector=collector,day=day.isoformat(),
                                       cards=dict(today=total(clients),month=total(week),year=total(week))),ensure_ascii=False))
page_html=page_html.replace('</head>',mock+'</head>',1)
(OUT/'console.html').write_text(page_html,encoding='utf8')
def run():
    with sync_playwright() as pw:
        browser=pw.chromium.launch(channel=os.getenv('BROWSER_CHANNEL','chrome'),headless=True)
        page=browser.new_page(locale='zh-CN',timezone_id='Asia/Shanghai')
        page.set_default_timeout(4500)
        errors=[]
        page.on('pageerror',lambda error: errors.append(str(error)))
        page.route('**/*',lambda route: route.fulfill(status=200,content_type='text/html',body=page_html) if route.request.url.endswith('/admin') else route.abort())
        page.goto('http://192.0.2.10/admin')
        page.wait_for_timeout(350)
        assert not errors,errors
        assert page.locator('h1').count()==1 and page.locator('h1').is_visible()
        assert page.locator('.route-row').count()==3
        for w,h in [(1440,900),(768,1024),(390,844),(1024,800),(320,720)]:
            page.set_viewport_size({'width':w,'height':h})
            for key in ['overview','nodes','services','connections','traffic','updates','settings']:
                page.evaluate('(key)=>location.hash=key',key)
                page.wait_for_selector('#view-'+key)
                page.wait_for_timeout(95)
                assert not errors,errors
                diff=page.evaluate('document.documentElement.scrollWidth-innerWidth')
                print(w,key,'overflow',diff,flush=True)
                if w in (1440,768,390) or diff:
                    page.screenshot(path=OUT/f'{key}-{w}.png',full_page=True)
                if diff>1:errors.append(f'{w} {key}: {diff}px overflow')
        page.click('#desk-mobile-menu')
        page.get_by_role('dialog').get_by_text('运行概览').click()
        page.click('#overview-leaders button:first-child')
        page.wait_for_selector('#traffic-clear-client')
        assert page.locator('#traffic-clients [data-client]').count()==1
        page.select_option('#traffic-service','whatsapp')
        page.wait_for_function("document.querySelector('#traffic-scope-hint').textContent.includes('WhatsApp')")
        page.click('#traffic-clear-client')
        page.select_option('#traffic-granularity','month')
        page.select_option('#traffic-granularity','day')
        assert page.locator('#traffic-period').evaluate('e=>e.checkValidity()')
        page.set_viewport_size({'width':1440,'height':900})
        page.click('[data-view=overview]')
        page.click('[data-route-group="WhatsApp代理"]')
        assert page.locator('#desk-group-tabs [aria-selected=true]').inner_text()=='WhatsApp 出口'
        page.click('[data-view=connections]')
        page.fill('#connection-search','device2')
        assert page.locator('#proxy-connections tr').count()==1
        page.click('[data-view=updates]')
        page.click('#snapshot-create')
        assert page.evaluate('actions')==[['/admin/maintenance/job',{'kind':'snapshot'}]]
        page.click('[data-view=services]')
        assert page.locator('#tg-value').is_hidden()
        page.click('#tg-reveal')
        assert page.locator('#tg-value').is_visible()
        page.click('#tg-reveal')
        page.locator('#proxy-whatsapp > details > summary').click()
        page.fill('#wa-host','draft.example.invalid')
        page.evaluate('''() => {
            qa['/admin/proxy/status'].whatsapp.status.active=43;
            qa['/admin/proxy/status'].telegram.server='192.0.2.42';
            document.getElementById('proxy-refresh').click();
        }''')
        page.wait_for_function("document.getElementById('proxy-whatsapp').textContent.includes('活动连接 43')")
        assert '192.0.2.42' in page.locator('#proxy-telegram').text_content()
        assert page.locator('#wa-host').input_value()=='draft.example.invalid'
        assert page.evaluate('document.activeElement.id')=='wa-host'
        page.click('#wa-host-save')
        page.wait_for_function("!document.querySelector('#proxy-whatsapp > details').open")
        assert page.evaluate('actions.at(-1)')==['/admin/proxy/action',{'action':'whatsapp-settings','publicHost':'draft.example.invalid'}]
        page.wait_for_function("document.querySelector('#view-services .proxy-feedback').textContent==='操作成功'")
        assert page.locator('#proxy-whatsapp .service-health').count()==1
        page.evaluate('''() => {
            for(const path of ['overview','status'])
                Object.assign(qa['/admin/maintenance/'+path].storage,{availableBytes:380*1024*1024,level:'critical'});
            qa['/admin/maintenance/status'].latest.commit='f'.repeat(40)
        }''')
        page.click('[data-view=overview]')
        page.wait_for_selector('.volume.critical')
        page.screenshot(path=OUT/'low-space.png')
        page.evaluate('''() => {
            window.workingFetch=window.fetch;
            window.fetch=(url, options)=>url==='/admin/proxy/status'?Promise.reject(new Error('模拟离线')):workingFetch(url,options);
            document.getElementById('proxy-refresh').click();
        }''')
        page.wait_for_selector('#route-notice')
        assert page.inner_text('#metric-connections')=='—'
        assert page.locator('.volume.critical').is_visible()
        page.evaluate("window.fetch=window.workingFetch;document.getElementById('proxy-refresh').click()")
        page.wait_for_selector('#route-notice',state='hidden')
        assert page.inner_text('#metric-connections')=='2'
        page.click('[data-view=updates]')
        page.wait_for_selector('#volume-info .volume.critical')
        assert page.is_disabled('#updates-upgrade')
        page.evaluate("Object.assign(qa['/admin/maintenance/status'].storage,{availableBytes:21*1024**3,level:'ok'})")
        page.click('#desk-refresh')
        page.wait_for_selector('#updates-upgrade:enabled')
        assert not errors,errors
        browser.close()
        print('Browser checks passed')

if __name__=='__main__':
    run()
