/* Browser DOM smoke with deterministic API fixtures; no external network. */
const fs = require('fs');
const path = require('path');
const { JSDOM } = require(process.env.JSDOM_PATH || 'jsdom');
const root = path.dirname(__dirname);
const html = fs.readFileSync(path.join(root, 'reloc', 'index.html'), 'utf8');
const dom = new JSDOM(html, {url: 'http://127.0.0.1/reloc/', runScripts: 'dangerously', pretendToBeVisual: true});
const w = dom.window;
const calls = [];
const task = {id:'P4-01',phase:'P4',title:'退租通知',status:'todo',owner:'海波',due:'2026-12-15',depends_on:'',risk:'high',human_gate:1,notes:'付款红线'};
const decision = {id:task.id,item:task.title,title:task.title,due:task.due,deadline:task.due,owner:task.owner,status:task.status,categories:['cliff','red_line','payment'],downstream:0,days:5,red_line:true,key:'k',recommend:'人工确认',why:'租约截止'};
const schemes = ['Business Bay','Creek Harbour','Town Square / JVT'].map((x,i)=>({scheme:x,label:x,score:80+i,coverage:70,partial:true,facts:{annual_rent:i?'未核实':'AED 132,716/年'},missing:['年租金'],evidence:'P3-01'}));
function payload(url) {
  if (url === '/api/reloc/bootstrap') return {ok:true,token:'test'};
  if (url.endsWith('/summary')) return {ok:true,tasks:[task],counts:{todo:1},meta:{version:'1'},digest:{mail:{pending:1,suggestions:[{id:'mail-5',mail_id:5,status:'pending',category:'学校正式回复',school:'DBS Emirates Hills',signal:'满员',subject:'FS1 full',action:'关闭该校',received:'2026-12-09'}]}}};
  if (url.endsWith('/findings')) return {ok:true,findings:[]};
  if (url.endsWith('/health')) return {ok:true,status:'green',reasons:[],dead_letters:0,sections:{daily:{by:'test'},ai:{by:'test'},mail:{by:'test'},review:{by:'test'}},ages_hours:{daily:1,ai:2,mail:3,review:4}};
  if (url.endsWith('/decisions')) return {ok:true,items:[decision],total:1,counts:{cliff:1,red_line:1,payment:1,blocked:0,leverage:0}};
  if (url.includes('/housing/compare')) return {ok:true,weights:{commute:30,school:30,cost:25,life:15},schemes,warning:'缺项不按0分',unstable:false,top_gap:1};
  if (url.endsWith('/schools/matrix')) return {ok:true,schools:[{school:'DIS',stage:'FS1',status:'申请中',fee:'525',next:'补件',evidence:'邮件',evidence_date:'2026-12-08'}]};
  if (url.endsWith('/findings/stale')) return {ok:true,stale_count:73,queue:[{id:1,priority:'金额',topic:'租金',task_id:'P3',checked:'2026-11-01',age_days:39,confidence:'低'}]};
  if (url.endsWith('/timebox')) return {ok:true,linked_rate:24,actual_min:120,planned_min:240,meeting_min:50};
  if (url.endsWith('/governance')) return {ok:true,missing_phase:[],status_note_mismatches:[],duplicates:[],orphan_dependencies:[]};
  if (url.endsWith('/mail/parse')) return {ok:true,total:31};
  if (url.endsWith('/run')) return {ok:true,run_id:'2026-12-10:daily'};
  if (url.endsWith('/task') || url.endsWith('/confirm') || url.endsWith('/mail/apply') || url.endsWith('/findings/recheck') || url.endsWith('/housing/lock')) return {ok:true,version:2};
  throw new Error('unmocked URL '+url);
}
w.fetch = async (url, options) => {
  calls.push({url,options});
  return {ok:true,status:200,json:async()=>payload(url)};
};
w.confirm = () => true;
w.prompt = () => '2026-12-22';
w.navigator.clipboard = {writeText:async()=>{}};
function wait(ms){return new Promise(r=>setTimeout(r,ms));}
(async()=>{
  await wait(250);
  const text = w.document.body.textContent;
  ['系统健康 GREEN','今天要你定的事','选址决策矩阵','Creek Harbour','学校矩阵与邮件建议','结论复核队列','73 条过期','搬迁时间盒','执行任务图'].forEach(x=>{
    if(!text.includes(x)) throw new Error('missing rendered text: '+x);
  });
  await w.runSegment('daily'); await wait(20);
  await w.protectTimebox(); await wait(20);
  await w.closeDecision({getAttribute:k=>k==='data-id'?'P4-01':'1'}); await wait(30);
  await w.applyMail({getAttribute:()=> 'mail-5'}); await wait(30);
  const bodies = calls.filter(x=>x.options && x.options.method==='POST').map(x=>JSON.parse(x.options.body||'{}'));
  if(!bodies.some(x=>x.kind==='daily'&&x.force===true)) throw new Error('daily force trigger missing');
  if(!bodies.some(x=>x.id==='P4-01'&&x.status==='done'&&x.confirm===true)) throw new Error('manual close gate missing');
  if(!bodies.some(x=>x.id==='mail-5'&&x.confirm===true)) throw new Error('mail adoption gate missing');
  console.log('reloc frontend smoke: ALL OK; fetch calls='+calls.length);
  w.close();
})().catch(e=>{console.error(e);w.close();process.exit(1);});
