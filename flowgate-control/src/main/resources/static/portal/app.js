import {createPortalApi} from './api.js';
import {orderStatus, money, skuPeriod} from './commerce.js';
const el = (tag, attrs = {}, ...children) => { const node = document.createElement(tag); for (const [key, value] of Object.entries(attrs)) { if (key.startsWith('on')) node.addEventListener(key.slice(2), value); else if (key === 'class') node.className = value; else if (key === 'disabled') node.disabled = value; else node.setAttribute(key, value); } for (const child of children.flat(Infinity)) if (child != null) node.append(child instanceof Node ? child : document.createTextNode(String(child))); return node; };
const page = document.getElementById('page'), account = document.getElementById('account');
let user = null, epoch = 0, marketAfter = 0, query = '', category = '', appAfter = 0;
const api = createPortalApi(undefined, () => { user = null; epoch++; accountView(); location.hash = '#login'; render(); });
const message = (text, tone = '') => el('div', {class: 'notice ' + tone, role: tone === 'error' ? 'alert' : 'status'}, text);
const link = (label, href) => el('a', {href, class: 'button'}, label);
const heading = (title, description) => el('div', {class: 'lead'}, el('h1', {}, title), el('p', {}, description));
function field(name, label, type = 'text', options) { const input = options ? el('select', {name, required: ''}, options.map(([value, text]) => el('option', {value}, text))) : el('input', {name, type, required: '', maxlength: name === 'password' ? 72 : 100, autocomplete: name === 'password' ? 'current-password' : 'off'}); return {input, node: el('label', {}, el('span', {}, label), input)}; }
function action(label, fn, primary = false) { const button = el('button', {type: 'button', class: primary ? 'primary' : ''}, label);button.onclick = async () => { if (button.disabled) return;button.disabled = true;try { await fn(); } catch (error) { if (button.isConnected) button.parentElement.append(message(error.message, 'error')); } finally { button.disabled = false; } };return button; }
function form(fields, label, save) { const errors = el('div', {'aria-live': 'polite'}), submit = el('button', {type: 'submit', class: 'primary'}, label), node = el('form', {}, fields.map(f => f.node), errors, submit);node.onsubmit = async event => {event.preventDefault();if (submit.disabled || fields.some(f => f.input.disabled)) return;submit.disabled = true;errors.replaceChildren();const ticket = epoch;try {await save(Object.fromEntries(fields.map(f => [f.input.name, f.input.value])), ticket);}catch(error){if(ticket === epoch && errors.isConnected) errors.replaceChildren(message(error.message, 'error'));}finally{submit.disabled=false;for(const f of fields)if(f.input.type==='password')f.input.value='';}};return node; }
function pagedSelect(name, label, first, requestPage, format = row => row.name) {
  const selection = field(name, label, 'text', []);
  const status = el('div', {role:'status'});
  const controls = el('div', {class:'toolbar'});
  const previous = [];
  let cursor = 0, busy = false;
  function show(rows) {
    selection.input.replaceChildren(...rows.map(row => el('option', {value:row.id}, format(row))));
    selection.input.disabled = rows.length === 0;
    status.textContent = rows.length ? '' : '本批没有可选记录。';
    controls.replaceChildren(
      previous.length ? action('上一批', () => move(previous.at(-1), true)) : null,
      rows.length === 20 ? action('下一批', () => move(rows.at(-1).id, false)) : null);
  }
  async function move(next, back) {
    if (busy) return;
    busy = true;
    selection.input.disabled = true;
    status.textContent = '正在读取选项…';
    try {
      const rows = await requestPage(next);
      if (back) previous.pop(); else previous.push(cursor);
      cursor = next;
      show(rows);
      selection.input.dispatchEvent(new Event('change'));
    } catch (error) {
      status.textContent = error.message;
      selection.input.disabled = !selection.input.options.length;
    } finally { busy = false; }
  }
  show(first);
  return {input:selection.input, node:el('div',{},selection.node,status,controls)};
}
const appPage = after => api.request('/apps?limit=20&afterId='+after);
function accountView() { account.replaceChildren(...(user ? [el('span', {}, user.displayName), action('退出', async () => {try {await api.logout();}finally{user=null;epoch++;accountView();location.hash='#market';await render();}})] : [link('登录', '#login')])); }
function table(headers, rows) { return rows.length ? el('div', {class:'scroll',tabindex:'0'},el('table',{},el('thead',{},el('tr',{},headers.map(v=>el('th',{},v)))),el('tbody',{},rows.map(row=>el('tr',{},row.map(v=>el('td',{},v??'—'))))))) : message('尚无记录。未统计不代表零使用量。'); }
function needLogin() { return el('section', {class:'card'},heading('登录开发者中心','登录后可以创建应用、领取免费权益并管理调用凭证。'),link('登录','#login'), ' ',link('注册','#register')); }
async function auth(register) { const login=field('loginName','用户名'), password=field('password','密码','password'); password.input.minLength=8; if(register)password.input.autocomplete='new-password'; const fields=[login,password];if(register)fields.push(field('displayName','显示名称'));return el('section',{class:'card auth'},heading(register?'创建账号':'登录','会话仅保存在当前页面内存；刷新后需要重新登录。'),form(fields,register?'注册':'登录',async (values,ticket)=>{if(register){await api.request('/auth/register',{body:values});if(ticket===epoch){location.hash='#login';await render();page.prepend(message('注册成功，请登录。','success'));}}else{await api.login(values.loginName,values.password);const me=await api.request('/me');if(ticket===epoch){user=me;accountView();location.hash='#apps';await render();}}}),el('p',{},register?link('已有账号，去登录','#login'):link('注册新账号','#register'))); }
async function market() { const categories=await api.request('/catalog/categories');const search=field('q','搜索API','search'), selector=field('category','分类','text',[['','全部分类'],...categories.map(c=>[c.id,c.name])]);search.input.required=false;search.input.value=query;selector.input.required=false;selector.input.value=category;
  const results=await api.request('/catalog/apis?'+new URLSearchParams({q:query,categoryId:category||'',afterId:marketAfter,limit:20}));
  const filters=el('form',{class:'toolbar'},search.node,selector.node,el('button',{class:'primary',type:'submit'},'搜索'));filters.onsubmit=e=>{e.preventDefault();query=search.input.value;category=selector.input.value;marketAfter=0;render();};
  return el('div',{},heading('API市场','查找平台实际发布的API。免费权益在当前 UTC 月内有效，每个用户对同一API终身限领一次。'),filters,results.length?el('div',{class:'grid'},results.map(row=>el('article',{class:'card'},el('span',{class:'tag'},row.category_name),el('h2',{},el('a',{href:'#api/'+row.id},row.title)),el('p',{},row.summary),el('div',{class:'path'},row.method+' '+row.public_path),el('p',{},link('查看文档与报价','#api/'+row.id))))):el('div',{class:'empty'},'暂无符合条件的已上架API。'),el('div',{class:'toolbar'},marketAfter?action('返回第一页',async()=>{marketAfter=0;await render();}):null,results.length===20?action('下一页',async()=>{marketAfter=results.at(-1).id;await render();}):null)); }
async function detail(id) {
  const [item,offers]=await Promise.all([api.request('/catalog/apis/'+id),api.request('/catalog/apis/'+id+'/offers')]);const apps=user?await appPage(0):[];
  return el('div',{},heading(item.title,item.summary),el('section',{class:'card'},el('div',{class:'path'},item.method+' '+item.public_path),el('h2',{},'调用文档'),el('div',{class:'doc'},item.doc_text||'暂无补充文档')),el('section',{class:'card'},el('h2',{},'API月度权益'),message(item.reason,item.claimable?'':'error'),offers.length?offers.map(offer=>{
    const paid=offer.kind==='PAID_BASE', selected=pagedSelect('applicationId',paid?'购买至应用':'领取至应用',apps,appPage);const period=offer.periodUtc||skuPeriod(offer.period_policy);let requestId=crypto.randomUUID();
    return el('article',{},el('h3',{},offer.quota_units+' 单位 · '+money(offer.price_cents)+(paid?' · 模拟结算':'')),el('p',{},'UTC月份 '+period+'；自然月结束时到期。'+(paid?'订单15分钟内付款，本月距月末15分钟停止出售。':'每个用户对本API终身限领一次。')),!user?link('登录后办理','#login'):!apps.length?link('先创建应用','#apps'):(paid?offer.purchasable:item.claimable)?form([selected],paid?'确认报价并创建订单':'领取免费权益',async(values,ticket)=>{
      if(paid){const order=await api.request('/orders',{body:{applicationId:Number(values.applicationId),skuId:offer.id,clientRequestId:requestId}});if(ticket===epoch){location.hash='#order/'+order.orderNo;await render();}}
      else{await api.request('/free-grants',{body:{applicationId:Number(values.applicationId),skuId:offer.id}});if(ticket===epoch){location.hash='#usage';await render();}}
    }):message(offer.reason||'当前不可办理，请稍后刷新。'));
  }):message('当前没有可售SKU。')));
}
const promoStatus = status => ({DRAFT:'草稿',READY:'即将开始',RUNNING:'进行中',PAUSED:'已暂停',REBUILDING:'正在恢复',ENDED:'已结束',ACCEPTED:'已受理，等待创建订单',ORDER_READY:'订单已生成，等待付款',PAID:'已模拟付款',CLOSED:'订单已关闭',EXPIRED:'创单已超时',REFUNDED:'已模拟退款',NOT_ACCEPTED:'尚未受理'})[status] || status;
async function promotionsPage() {
  const sections = [];
  // 按展示顺序首次读取，避免冷缓存时同一页面占满 Control 的回源许可。
  for (const [group,label] of [['live','进行中'],['upcoming','即将开始'],['history','其他已发布活动']]) {
      const body = el('div');
      const load = async (before = '') => {
        try {
          const rows = await api.request('/promotions?group='+group+(before?'&beforeId='+before:''));
          body.replaceChildren(rows.length ? el('div',{class:'grid'},rows.map(p=>el('article',{class:'card'},
            el('span',{class:'tag'},promoStatus(p.status)),el('h2',{},p.name),el('p',{},p.title+' · '+p.quota_units+' 单位 · UTC月 '+p.period_yyyymm),
            el('p',{},money(p.promo_price_cents)+'（原价 '+money(p.sku_price_cents)+'）'),
            el('p',{},p.begins_at+' 至 '+p.ends_at),link('查看活动','#promotion/'+p.id)))) : message('本批没有活动。'),
            el('div',{class:'toolbar'},before?action('返回首批',()=>load()):null,
              rows.length===20?action('下一批',()=>load(rows.at(-1).id)):null));
        } catch (error) {
          body.replaceChildren(message(error.message,'error'), action('重试',()=>load(before)));
        }
      };
      await load();
      sections.push(el('section',{},el('h2',{},label),body));
  }
  return el('div',{},heading('限时套餐','活动价按固定 UTC 月生效。'), sections, action('刷新活动',render));
}
async function promotionPage(id,ticket){const p=await api.request('/promotions/'+id),apps=user?await appPage(0):[],mine=user?await api.request('/promotions/'+id+'/my-claim'):null;const content=el('div',{},heading(p.name,p.title),el('section',{class:'card'},el('p',{},promoStatus(p.status)+' · UTC月 '+p.period_yyyymm),el('h2',{},money(p.promo_price_cents)+' · '+p.quota_units+' 单位'),el('p',{},'原价 '+money(p.sku_price_cents)+'；活动总名额 '+p.total_stock+'，总名额不代表实时余量。'),el('p',{},'UTC '+p.begins_at+' 至 '+p.ends_at),message('每人每场限受理一次；同一应用/API/月不能同时持有免费权益、普通订单或其他活动名额。'),!user?link('登录后抢购','#login'):null));
 if(user){const accepted=mine.status!=='NOT_ACCEPTED';if(accepted){content.append(el('section',{class:'card'},el('h2',{},'我的抢购'),message(promoStatus(mine.status)),el('p',{},'受理金额 '+money(mine.amountCents)+' · 创单截止 UTC '+mine.creationDeadlineAt),mine.order?link('查看订单并模拟支付','#order/'+mine.order.orderNo):message('已排队不代表购买成功。无需重新抢购，请刷新查询。')));if(mine.status==='ACCEPTED')setTimeout(()=>{if(ticket===epoch&&content.isConnected)render();},2500);}else if(!apps.length)content.append(link('先创建应用','#apps'));else if(p.status==='RUNNING'){const selected=pagedSelect('applicationId','购买至我的应用',apps,appPage);const requestId=crypto.randomUUID();content.append(el('section',{class:'card'},form([selected],'提交抢购',async(values,version)=>{try{await api.request('/promotions/'+id+'/claim',{body:{applicationId:Number(values.applicationId),clientRequestId:requestId}});}catch(error){const known=await api.request('/promotions/'+id+'/my-claim');if(known.status==='NOT_ACCEPTED')throw error;}if(version===epoch)await render();})));}}
 content.append(el('div',{class:'toolbar'},action('查询最新状态',render),link('返回活动','#promotions'),link('我的订单','#orders')));return content;}
let orderAfter=0;
async function ordersPage(){if(!user)return needLogin();const rows=await api.request('/orders?afterId='+orderAfter+'&limit=20');return el('div',{},heading('我的订单','仅模拟结算，不产生真实扣款。付款与权益开通是两个独立步骤。'),rows.length?table(['订单','UTC月份','快照金额','状态'],rows.map(o=>[link(o.orderNo,'#order/'+o.orderNo),o.periodUtc,money(o.amountCents),orderStatus(o.status)])):message('尚无订单，可前往市场选择付费SKU。'),link('浏览市场','#market'),el('div',{class:'toolbar'},action('刷新',render),orderAfter?action('返回首批',async()=>{orderAfter=0;await render();}):null,rows.length===20?action('下一批',async()=>{orderAfter=rows.at(-1).id;await render();}):null));}
async function orderPage(id,ticket){if(!user)return needLogin();const o=await api.request('/orders/'+id);const pending=['PAID_PENDING_FULFILLMENT','FULFILLMENT_RETRY'].includes(o.status);const report=el('div',{},heading('订单详情',orderStatus(o.status)),el('section',{class:'card'},el('h2',{},o.orderNo),el('p',{},o.applicationSummary.name+' · '+o.apiSummary.title+' · UTC月 '+o.periodUtc),el('p',{},money(o.amountCents)+' · '+o.quotaUnits+' 单位'),el('p',{},'付款截止（UTC）：'+o.payDeadlineAt+'；权益有效期 '+o.effectiveAt+' 至 '+o.expiresAt),message(o.status==='FULFILLED'?'权益已写入数据库；下月订单须到生效月份才可调用。':pending?'模拟付款已确认，权益等待异步开通。可刷新查看；暂时不能据此判定可调用。':o.status==='FULFILLMENT_REVIEW'?'权益月份已结束，订单等待运营检查；没有自动改为下月。':'只有待付款且未过截止的订单可模拟支付。'),el('div',{class:'toolbar'},o.status==='PENDING_PAYMENT'?action('模拟支付（不扣真钱）',async()=>{await api.request('/orders/'+id+'/simulate-pay',{body:{}});if(ticket===epoch)await render();},true):null,o.status==='PENDING_PAYMENT'?action('取消未付款订单',async()=>{await api.request('/orders/'+id+'/cancel',{body:{}});if(ticket===epoch)await render();}):null,o.canRefund?action('模拟退款（仅限未用）',async()=>{await api.request('/orders/'+id+'/simulate-refund',{body:{}});if(ticket===epoch)await render();}):null,action('刷新状态',render),link('我的应用与凭证','#apps'),link('权益与用量','#usage'),link('返回订单','#orders')),table(['原状态','新状态','原因','UTC时间'],o.transitions.map(t=>[orderStatus(t.from_status),orderStatus(t.to_status),t.reason_code,t.created_at])),message('仅未使用权益可模拟退款，无真实资金划转；已使用额度不会回滚。'),o.payment?message('模拟收据已确认 · '+money(o.payment.amount_cents)):null,o.refund?message('模拟退款已确认 · '+money(o.refund.amount_cents)):null));
  if(pending)setTimeout(()=>{if(ticket===epoch&&report.isConnected)render();},3000);return report;
}
async function appsPage(ticket) { if(!user)return needLogin();const [apps,developers]=await Promise.all([api.request('/apps?afterId='+appAfter+'&limit=20'),api.request('/my-developers')]);const developer=field('developerId','工作区','text',developers.map(d=>[d.id,d.name]));const create=form([developer,field('code','应用标识（字母、数字、横线、下划线）'),field('name','应用名称')],'创建应用',async(values,version)=>{await api.request('/apps',{body:{...values,developerId:Number(values.developerId)}});if(version===epoch)await render();});
  return el('div',{},heading('我的应用','先领取或购买API权益，再签发短期调用凭证。Token有效期3600秒，离开页面即清除明文。'),el('section',{class:'card'},el('h2',{},'创建应用'),create),...apps.map(app=>{const secret=el('div'),status=el('div',{class:'meta'});const credential=async actionName=>{const receipt=await api.request('/apps/'+app.id+'/credentials/'+actionName,{body:{}});if(ticket!==epoch||!secret.isConnected)return;if(actionName==='revoke'){secret.replaceChildren();status.textContent='凭证已撤销';return;}secret.replaceChildren(message('仅展示本次凭证。请立即复制并安全保存；离页清除。'),el('p',{class:'secret'},receipt.token),action('复制Token',async()=>{await navigator.clipboard.writeText(receipt.token);}),action('清除明文',async()=>secret.replaceChildren()));status.textContent='有效期 '+receipt.expiresInSeconds+' 秒';};return el('section',{class:'card'},el('h2',{},app.name),el('p',{class:'meta'},app.code+' · '+app.status),status,el('div',{class:'actions'},action('凭证状态',async()=>{const data=await api.request('/apps/'+app.id+'/credentials/status');if(ticket===epoch&&status.isConnected)status.textContent=({ACTIVE:'有效',REVOKED:'已撤销',NOT_ISSUED:'尚未签发'})[data.status]||data.status;}),action('签发凭证',()=>credential('issue'),true),action('轮换凭证',()=>credential('rotate')),action('撤销凭证',()=>credential('revoke'))),secret);}),el('div',{class:'toolbar'},appAfter?action('返回第一页',async()=>{appAfter=0;await render();}):null,apps.length===20?action('下一页',async()=>{appAfter=apps.at(-1).id;await render();}):null)); }
async function usagePage(ticket) {if(!user)return needLogin();const apps=await appPage(0);if(!apps.length)return el('div',{},heading('权益与用量','请选择自己的应用查看。'),link('先创建应用','#apps'));const app=pagedSelect('applicationId','应用',apps,appPage),subscriptionSlot=el('div'),report=el('div');let subscription;let subscriptions=[];let ledgerAfter=0;let reportVersion=0;let selectionEpoch=0;
  const loadReport=async()=>{const version=++reportVersion;const selectedApp=app.input.value;const sub=subscriptions.find(s=>String(s.id)===subscription.input.value);if(!sub){report.replaceChildren(message('此应用尚无API权益。'),link('浏览API市场','#market'));return;}const params=new URLSearchParams({applicationId:app.input.value,apiId:sub.api_id,period:sub.period_yyyymm});const [quota,ledger,usage]=await Promise.all([api.request('/quota?'+params),api.request('/ledger?'+params+'&afterId='+ledgerAfter),api.request('/usage?'+params)]);if(ticket!==epoch||version!==reportVersion||selectedApp!==app.input.value||!report.isConnected)return;report.replaceChildren(el('section',{class:'card'},el('h2',{},'权威月度额度'),sub.sourceOrderNo?link('查看来源订单','#order/'+sub.sourceOrderNo):null,el('dl',{},el('dt',{},'UTC月份'),el('dd',{},quota.period_yyyymm),el('dt',{},'总单位'),el('dd',{},quota.total_units),el('dt',{},'剩余单位'),el('dd',{},quota.actualRemainingUnits ?? '实时余额未知'),el('dt',{},'已结算用量'),el('dd',{},quota.settledUsed),el('dt',{},'计量状态'),el('dd',{},quota.meteringStatus)),message('下游失败不返还已授权单位。'),el('h3',{},'授权流水'),table(['时间','路由','消耗单位','授权后余额'],ledger.map(l=>[l.created_at,l.route_id,l.units,l.remaining_units_after])),el('div',{class:'toolbar'},ledgerAfter?action('返回首批',async()=>{ledgerAfter=0;await loadReport();}):null,ledger.length===20?action('更多流水',async()=>{ledgerAfter=ledger.at(-1).id;await loadReport();}):null)),el('section',{class:'card'},el('h2',{},'异步授权日报'),message(usage.message+(usage.pending==null?'。':'；待消费 '+usage.pending+' 笔。')),table(['UTC日期','已统计授权单位','已统计笔数'],usage.daily.map(d=>[d.day_utc,d.authorized_units,d.grant_count]))));};
  const loadSubscriptions = async () => {
    const selectedApp = app.input.value;
    const generation = ++selectionEpoch;
    reportVersion++;
    subscriptionSlot.replaceChildren();
    report.replaceChildren(message('正在读取权益…'));
    if (!selectedApp) { report.replaceChildren(message('请选择应用。')); return; }
    const fetchPage = async after => {
      const rows = await api.request('/subscriptions?applicationId='+selectedApp+'&limit=20&afterId='+after);
      if (generation===selectionEpoch && selectedApp===app.input.value && ticket===epoch) subscriptions=rows;
      return rows;
    };
    const first = await fetchPage(0);
    if (generation!==selectionEpoch || selectedApp!==app.input.value || ticket!==epoch) return;
    subscriptions=first;
    subscription = pagedSelect('subscription','API权益',first,fetchPage,
      row => row.method+' '+row.public_path+' · '+row.period_yyyymm);
    subscriptionSlot.replaceChildren(subscription.node);
    subscription.input.onchange = () => {
      if (generation!==selectionEpoch || ticket!==epoch) return;
      ledgerAfter=0;
      loadReport().catch(e=>report.replaceChildren(message(e.message,'error')));
    };
    ledgerAfter=0;
    await loadReport();
  };
  app.input.onchange=()=>loadSubscriptions().catch(e=>report.replaceChildren(message(e.message,'error')));
  const container=el('div',{},heading('权益与用量','按应用、API和UTC月份查看。'),
    el('div',{class:'toolbar'},app.node,subscriptionSlot,action('刷新',loadSubscriptions)),report);
  setTimeout(()=>{if(ticket===epoch&&report.isConnected)loadSubscriptions().catch(e=>report.replaceChildren(message(e.message,'error')));},0);
  return container;
}
async function render() {const ticket=++epoch;page.replaceChildren(message('正在读取…'));const route=location.hash.slice(1)||'market';for(const a of document.querySelectorAll('nav a')){if(a.hash==='#'+route.split('/')[0])a.setAttribute('aria-current','page');else a.removeAttribute('aria-current');}try{const content=route==='login'||route==='register'?await auth(route==='register'):route==='promotions'?await promotionsPage():/^promotion\/[1-9]\d*$/.test(route)?await promotionPage(route.split('/')[1],ticket):route==='apps'?await appsPage(ticket):route==='usage'?await usagePage(ticket):route==='orders'?await ordersPage():/^order\/[a-f0-9-]{36}$/.test(route)?await orderPage(route.split('/')[1],ticket):/^api\/[1-9]\d*$/.test(route)?await detail(route.split('/')[1]):await market();if(ticket===epoch){page.replaceChildren(content);document.getElementById('main').focus({preventScroll:true});}}catch(error){if(ticket===epoch)page.replaceChildren(message(error.message,'error'),action('重新读取',render));}}
window.addEventListener('hashchange',render);window.addEventListener('pagehide',()=>{api.clear();user=null;epoch++;page.replaceChildren();account.replaceChildren();});accountView();render();
