import {h,button,notice,permissionButton,table,formFields,openDialog} from './ui.js';
import {promotionPanel} from './promotions.js';
import {renderCommerce} from './commerce.js';
/** 商品运营只调用管理API；Portal用户始终使用独立登录与客户端。 */
export async function renderMarket(ctx) {
  ctx.heading('API市场运营','上架商品必须引用已发布、节点已应用的V12私有计量API。SKU额度不可改写，请创建新SKU。');
  const ready=await ctx.api.request('/admin/market/readiness');
  if(ready.status!=='READY')return h('section',{class:'card'},messageEvents(ctx),notice(ready.message),h('a',{href:'/console/guide.html'},'查看隔离启用指南'));
  const [categories,firstListings] = await Promise.all([ctx.api.request('/admin/market/categories'),ctx.api.request('/admin/market/listings?limit=20')]);
  const category = () => { const f=formFields([{name:'code',label:'分类标识'},{name:'name',label:'分类名称'}]);openDialog('创建分类',f.node,async()=>{await ctx.api.request('/admin/market/categories',{method:'POST',body:f.values()});await ctx.saved('分类已创建。');},{submitLabel:'创建分类'}); };
  const edit = row => {const f=formFields([{name:'apiId',label:'关联API',value:row?.api_id,options:(ctx.data.apis||[]).map(a=>({value:a.id,label:a.method+' '+a.publicPath})),disabled:!!row},{name:'categoryId',label:'分类',value:row?.category_id,options:categories.map(c=>({value:c.id,label:c.name}))},{name:'title',label:'商品标题',value:row?.title},{name:'summary',label:'简介',value:row?.summary},{name:'docText',label:'公开文档（纯文本）',value:row?.doc_text,required:false}]);openDialog(row?'编辑商品':'创建商品',f.node,async()=>{const values=f.values();await ctx.api.request('/admin/market/listings'+(row?'/'+row.id:''),{method:row?'PATCH':'POST',body:{...values,apiId:Number(values.apiId),categoryId:Number(values.categoryId),...(row?{revision:row.revision}:{})}});await ctx.saved('商品信息已保存；上架不改变API路由。');});};
  const sku = row => {const f=formFields([{name:'code',label:'SKU标识'},{name:'kind',label:'权益类型',options:[{value:'FREE_BASE',label:'免费BASE'},{value:'PAID_BASE',label:'付费BASE（模拟）'}]},{name:'quotaUnits',label:'授权单位',type:'number',value:5,min:1,max:1000000},{name:'priceCents',label:'价格（整数分；免费填0）',type:'number',value:0,min:0,max:100000000},{name:'periodPolicy',label:'生效UTC月份',options:[{value:'CURRENT_MONTH',label:'本月'},{value:'NEXT_MONTH',label:'下月（仅付费）'}]}]);openDialog('新增 '+row.title+' SKU',h('div',{},notice('报价创建后不可修改。付费BASE仅模拟结算，无真实扣款。'),f.node),async()=>{const b=f.values();await ctx.api.request('/admin/market/listings/'+row.id+'/skus',{method:'POST',body:{...b,quotaUnits:Number(b.quotaUnits),priceCents:Number(b.priceCents)}});await ctx.saved('不可变SKU已创建。');},{submitLabel:'创建SKU'});};
  const change = async (row,publish) => {await ctx.api.request('/admin/market/listings/'+row.id+(publish?'/publish':''),{method:publish?'POST':'PATCH',body:publish?{}:{status:'OFFLINE',revision:row.revision}});await ctx.saved(publish?'商品已上架；领取时仍会实时核验。':'商品已下架；已开通权益保持原有效期。');};
  const report=h('div'), day=h('input',{type:'date','aria-label':'V12对账UTC日期',value:new Date(Date.now()-86400000).toISOString().slice(0,10)});
  const messagingReport=h('div');const messagingPanel=h('section',{class:'card'},h('h2',{},'消息与业务消费'),notice('四条独立链分别核对。发送确认、Broker待投递和数据库已消费是不同状态。'),button('读取四链消息',async()=>{try{const data=await ctx.api.request('/admin/messaging/diagnostics');messagingReport.replaceChildren(notice(data.note+' · '+data.sampledAtUtc),table(['消息链','数据库投递状态','已消费','队列待投递','重试','死信','消费者','重试耗尽'],data.chains.map(c=>[c.chain,c.outbox?c.outbox.map(s=>s.status+':'+s.amount).join(' / '):c.state,c.consumed??'未知',c.broker?.ready??'未知',c.broker?.retry??'未知',c.broker?.poison??'未知',c.broker?.consumers??'未知',c.retryExhausted??'—'])));}catch(e){messagingReport.replaceChildren(notice(e.message,'error'));}}),messagingReport);
  const cacheReport=h('div');const cachePanel=h('section',{class:'card'},h('h2',{},'公开套餐读缓存'),notice('仅加速公开展示，订单价格和权益资格始终由数据库核验。'),button('读取缓存状态',async()=>{try{const data=await ctx.api.request('/admin/market/cache');cacheReport.replaceChildren(notice(data.enabled?'已开启；以下为本实例实际累计计数':'默认关闭，公开查询直接读取数据库'),table(['命中','未命中','公开投影回源','失效失败'],[[data.counters.HIT,data.counters.MISS,data.counters.DB_LOAD,data.counters.INVALIDATION_FAILED]]));}catch(e){cacheReport.replaceChildren(notice(e.message,'error'));}}),cacheReport);
  const listingPage = h('div');
  const pages = [];
  let cursor = 0, moving = false;
  const draw = rows => listingPage.replaceChildren(promotionPanel(ctx,rows),
    h('section',{class:'card'},h('h2',{},'分类与商品'),
      h('div',{class:'actions'},permissionButton('创建分类',category,ctx.role,true),
        permissionButton('创建商品',()=>edit(),ctx.role,true),
        h('a',{href:'/portal/',target:'_blank',rel:'noopener'},'打开用户Portal')),
      table(['商品','API','分类','状态','操作'],rows.map(row=>[row.title,row.method+' '+row.public_path,row.category_name,row.status,h('div',{class:'actions'},permissionButton('编辑',()=>edit(row),ctx.role,true),permissionButton('新增SKU',()=>sku(row),ctx.role,true),permissionButton('上架',()=>change(row,true),ctx.role,true),permissionButton('下架',()=>change(row,false),ctx.role,true))]),'暂无市场商品。先创建分类和商品，再配置免费SKU并上架。'),
      h('div',{class:'actions'},pages.length ? button('上一批商品',()=>move(pages.at(-1),true)) : null,
        rows.length===20 ? button('下一批商品',()=>move(rows.at(-1).id,false)) : null)));
  const move = async (next, back) => {
    if (moving) return;
    moving = true;
    try {
      const rows = await ctx.api.request('/admin/market/listings?limit=20&afterId='+next);
      if (back) pages.pop(); else pages.push(cursor);
      cursor = next;
      draw(rows);
    } catch (error) { listingPage.append(notice(error.message,'error')); }
    finally { moving = false; }
  };
  draw(firstListings);
  return h('div',{},messagingPanel,messageEvents(ctx),cachePanel,listingPage,h('section',{class:'card'},h('h2',{},'V12独立用量对账'),notice('今日为暂定统计，待消费不是不一致。V11原对账入口保持独立。'),day,button('读取对账',async()=>{try{const r=await ctx.api.request('/admin/market/reconciliation?day='+day.value);report.replaceChildren(...(r.reason?[notice(r.reason)]:[]),table(['状态','快照时间','已检查','权威笔数','已消费笔数','完整性缺口'],[[r.status,r.asOfUtc??'—',r.checked??'—',r.ledgerGrants??'未取得',r.consumedGrants??'未取得',r.integrityGaps??'未取得']]));}catch(e){report.replaceChildren(notice(e.message,'error'));}}),report),await renderCommerce(ctx));
}


// 四链统一浏览，写操作仍复用各链自己的审计和冷却守卫。
function messageEvents(ctx) {
  const filters = formFields([
    {name:'chain',label:'消息链',options:[
      {value:'legacy',label:'V11 用量'},{value:'usage',label:'V12 API 用量'},
      {value:'commerce',label:'付款权益'},{value:'promotion',label:'促销意向'}]},
    {name:'eventId',label:'事件 UUID',required:false},
    {name:'businessId',label:'业务标识（chargeId／订单 ID／意向 ID）',required:false},
    {name:'state',label:'状态',options:[
      {value:'',label:'全部'},...['NEW','LEASED','IN_FLIGHT','SENT','FAILED','FAILED_PERMANENT',
        'RETRY_EXHAUSTED','REPLAY_CANDIDATE','CONSUMED'].map(value=>({value,label:value}))]}
  ]);
  const result = h('div',{'aria-live':'polite'});
  const paths = {
    legacy:row=>'/admin/async-events/'+row.id+'/replay',
    usage:row=>'/admin/market/events/'+row.event_id+'/replay',
    commerce:row=>'/admin/commerce/events/'+row.event_id+'/replay',
    promotion:row=>'/admin/promotions/events/'+row.event_id+'/replay'
  };
  let loadVersion = 0;
  const load = async (afterId = 0) => {
    const version = ++loadVersion;
    const values = filters.values(), params = new URLSearchParams({afterId,limit:20});
    for (const [key,value] of Object.entries(values)) if (String(value).trim()) params.set(key,String(value).trim());
    result.replaceChildren(notice('正在查询事件…'));
    try {
      const rows = await ctx.api.request('/admin/messaging/events?'+params);
      if (version!==loadVersion) return;
      result.replaceChildren(table(['事件','业务标识','Outbox','消费结果','可补投 UTC','操作'],
        rows.map(row=>[row.event_id,row.business_id,row.status+(row.last_error_code?' · '+row.last_error_code:''),
          row.consumed_at?(row.consumer_result||'已消费')+' · '+row.consumed_at:'待消费',
          row.replay_available_at,row.replay_candidate
            ? permissionButton('补投原事件',()=>openDialog('确认补投',notice(row.event_id),async()=>{
                await ctx.api.request(paths[values.chain](row),{method:'POST',body:{}});
                await load(afterId);
                result.prepend(notice('原事件已进入重排队列。'));
              }),ctx.role,true)
            : values.chain==='legacy'&&row.raw_status==='FAILED'&&!row.consumed_at
              ? permissionButton('恢复失败事件',()=>openDialog('确认恢复',notice(row.event_id),async()=>{
                  await ctx.api.request('/admin/async-events/'+row.id+'/retry',{method:'POST',body:{}});
                  await load(afterId);
                  result.prepend(notice('原事件已进入重排队列。'));
                }),ctx.role,true)
              : '—']), '没有符合条件的事件。'),
        h('div',{class:'actions'},afterId?button('返回首批',()=>load()):null,
          rows.length===20?button('下一批事件',()=>load(rows.at(-1).id)):null));
    } catch (error) { if (version===loadVersion) result.replaceChildren(notice(error.message,'error')); }
  };
  return h('section',{class:'card'},h('h2',{},'查找与恢复原事件'),filters.node,button('查询事件',()=>load()),result);
}
