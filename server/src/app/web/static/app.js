'use strict';

const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
const categoryNames = {person:'人物记忆', event:'事件经历', creature:'生物与宠物', knowledge:'知识与概念', relationship:'关联记忆', conversation_excerpt:'对话摘录', conversation:'对话记录', temporary:'临时条目'};
const tabNames = {person:'人物',event:'事件',creature:'生物',knowledge:'知识',relationship:'关系',conversation_excerpt:'摘录',conversation:'对话',temporary:'临时'};
const statusNames = {approved:'已审核', pending:'待审核', quarantined:'已隔离'};
const visibilityNames = {private:'私密', session:'仅指定会话', public:'允许群聊使用'};
const sourceNames = {v1:'v1 导入', manual:'手动记录', proposed:'对话提议', daily_memory:'每日长期记忆整理', conversation:'渠道消息', conversation_silent:'未回复记录', conversation_summary:'群聊短期摘要'};
const collectionNames = {long:'长期记忆', short:'短期记忆'};
const filters = Object.fromEntries(['long','short'].map(key => [key, {category:key==='long'?'event':'temporary', q:'', subject_id:'', date_from:'', date_to:'', status:'', lifecycle:key==='short'?'active':'all', session_id:'', offset:0}]));
const longPageNames={event:'长期事件',knowledge:'长期知识'};
const longPageFilters=Object.fromEntries(Object.keys(longPageNames).map(category=>[category,{...filters.long,category}]));
function setLongPage(category){if(longPageFilters[category])filters.long=longPageFilters[category];}
function memoryPageName(){return collection==='long'?(longPageNames[filters.long.category]||'长期记忆'):'短期记忆';}
let people = [], relationships = [], overview = null, runtimeStatus = null;
let selectedPeopleGroup='';
let selfProfile=null,selfRequest=0,selfEventsOffset=0,selfEventRequest=0;
let selfSection='info',selfRuleEditing=false,selfRuleSaving=false;
const selfSections=['info','rules','tools','mood','relations','events','prompts','preview'];
let selfPromptModule='chat-context',selfPreviewScene='message',selfPreviewRequest='planner';
let activeView = 'avatar', collection = 'long', currentMemory = null, currentPerson = null, currentRelation = null;
let editingCollection = 'long', editingKind = 'long', socket = null, toastTimer, searchTimer;
let memoryController = null, memoryRequest = 0, confirmResolver = null;
let showMemoryPerson = true;
let editingProfile = false;
let rebuildingIndex = false;
let selectedConversation = '', conversationRequest = 0, behaviorRequest = 0, behaviorBefore = null;
const channelLabels=new Map();
const expandedProfiles = new Set();
const expandedEvents = new Set();
let selectedParticipants = new Set(), eventReturnPerson = null;
const pageSize = 25;

function node(tag, text = '', className = '') {
  const element = document.createElement(tag);
  if (text !== null) element.textContent = text;
  if (className) element.className = className;
  return element;
}
function button(text, handler, className = '') {
  const element = node('button', text, className);
  element.type = 'button'; element.onclick = handler;
  return element;
}
function memoryAction(label, handler, className = '') {
  const element=button('',handler,'row-action '+className);
  element.setAttribute('aria-label',label);element.title=label;
  const svg=document.createElementNS('http://www.w3.org/2000/svg','svg');
  svg.setAttribute('viewBox','0 0 24 24');svg.setAttribute('aria-hidden','true');
  const path=document.createElementNS('http://www.w3.org/2000/svg','path');
  path.setAttribute('d',label==='删除'?'M4 6h16M9 6V3h6v3M6 6l1 15h10l1-15M10 10v7M14 10v7':label==='查看'?'M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12m7 0a3 3 0 1 0 6 0 3 3 0 1 0-6 0':'M14 5l5 5M4 20l5-1L21 7a2 2 0 0 0-5-5L4 14v6');
  svg.append(path);element.append(svg);return element;
}
function nameOf(id) { return people.find(p => (p.id === id||p.legacy_ids?.includes(id)))?.names[0] || (id ? '未命名人物' : '未关联人物'); }
function sortPeople(items) {
  const ranks={bot:0,owner:1,admin:2,user:3};
  const names=new Intl.Collator('zh-CN',{numeric:true,sensitivity:'base'});
  return items.sort((a,b)=>(ranks[a.role]??6)-(ranks[b.role]??6)||Number(!a.names.length)-Number(!b.names.length)||names.compare(a.names[0]||a.id,b.names[0]||b.id));
}
function date(value) { return value ? new Date(value).toLocaleString('zh-CN', {hour12:false}) : '—'; }
function categoryOf(memory) { return memory.display_category || memory.category; }
function toast(message) {
  $('#toast').textContent = message; $('#toast').classList.remove('hidden');
  clearTimeout(toastTimer); toastTimer = setTimeout(() => $('#toast').classList.add('hidden'), 5000);
}
function formError(id, error = '') { $(id).textContent = error; $(id).classList.toggle('hidden', !error); }
function showLogin() {
  setNavigationOpen(false);
  $('#app').classList.add('hidden'); $('#login').classList.remove('hidden');
  if (socket) { socket.close(); socket = null; }
  $$('dialog[open]').forEach(dialog => dialog.close());
}
async function api(path, options = {}) {
  const response = await fetch('/api' + path, {...options, headers:{'Content-Type':'application/json','X-Phoeyain-Client':'web',...options.headers}});
  const data = await response.json();
  if (!response.ok) {
    if (response.status === 401) showLogin();
    throw new Error(typeof data.detail === 'string' ? data.detail : '请检查输入内容是否完整。');
  }
  return data;
}
function hasFilters() {
  const f = filters[collection];
  return Boolean(f.q || f.date_from || f.date_to || f.subject_id || f.status || f.session_id || f.lifecycle !== (collection === 'short' ? 'active' : 'all'));
}
function updateHash() { history.replaceState(null, '', '#' + activeView + (activeView === 'memories' ? '/' + collection + '/' + filters[collection].category : activeView==='self'&&selfSection!=='info'?'/'+selfSection:'')); }
function readHash() {
  const parts = location.hash.slice(1).split('/');
  if (['memories','people','self','state','avatar','settings','conversations','behavior','groups','emotions','diaries','memory-images','notebook','expressions'].includes(parts[0])) activeView = parts[0];
  if(parts[0]==='self'&&selfSections.includes(parts[1]))selfSection=parts[1];
  if (['long','short'].includes(parts[1])) {
    collection = parts[1];
    if (parts[2] && /^[\w-]{1,60}$/.test(parts[2]) && !['legacy_document','archive'].includes(parts[2])) {if(collection==='long')setLongPage(parts[2]);else filters[collection].category=parts[2];}
  }
  if(parts[0]==='memories'&&parts[1]==='long'&&['person','creature','relationship'].includes(parts[2]))activeView='people';
  if(parts[0]==='memories'&&parts[1]==='short'&&parts[2]==='conversation')activeView='conversations';
  if(parts[0]==='memories'&&parts[1]==='short')activeView='conversations';
}
async function load() {
  try {
    const auth = await api('/auth');
    if (!auth.authenticated) { showLogin(); $('#token-label').classList.toggle('hidden', !auth.token_required); return; }
    $('#login').classList.add('hidden'); $('#app').classList.remove('hidden');
    people = sortPeople(await api('/people'));
    await Promise.all([loadOverview(), loadStatus(), loadState()]);
    await changeView(activeView); connectState();
  } catch (error) { toast(error.message); }
}
async function loadOverview() {
  const [memorySummary, emotionSummary, channelList, diaryList, imageList] = await Promise.all([
    api('/memories/summary'), api('/emotion-memories?limit=1'),
    api('/conversation-channels'), api('/diaries?limit=1'), api('/memory-images?limit=1'),
  ]);
  overview = memorySummary;
  $('#count-emotions').textContent = emotionSummary.total;
  $('#count-channels').textContent = channelList.items.length;
  $('#count-diaries').textContent = diaryList.total;
  $('#count-images').textContent = imageList.total;
  for (const key of ['long','short']) $('#count-' + key).textContent = key==='short'?(overview.collections.short.categories.temporary||0):overview.collections[key].total;
  if(runtimeStatus)await loadStatus();
  $('#count-events').textContent=overview.collections.long.categories.event||0;
  $('#count-knowledge').textContent=overview.collections.long.categories.knowledge||0;
}
async function loadStatus() {
  runtimeStatus = await api('/status');
  $('#count-people').textContent = visiblePeople().length;
  renderIndexHealth();
  $('#actor').textContent = runtimeStatus.actor.names[0] || '本机管理者';
  $('#runtime-facts').replaceChildren();
  const currentModel = runtimeStatus.model_config_error || (runtimeStatus.models||[]).find(model=>model.configured&&model.model)?.model || runtimeStatus.model || '未配置';
  for (const [key, value] of [['首选模型',currentModel], ['版本',runtimeStatus.version]]) $('#runtime-facts').append(node('dt',key),node('dd',value));
  if(activeView==='self')renderSelfModels(runtimeStatus.recent_models);
  renderConnections();
}
function renderConnections() {
  const channels=runtimeStatus?.channels||{};
  const items=[['服务端',Boolean(runtimeStatus)],['本机网关',Boolean(channels.desktop)],['QQ',Boolean(channels.onebot)],['微信',Boolean(channels.wechat)]];
  $('#home-connections').replaceChildren();
  for(const [label,connected] of items){
    const row=node('li'),status=node('span',connected?'已连接':'未连接','connection-status');
    status.dataset.connected=String(connected);
    row.append(node('span',label),status);$('#home-connections').append(row);
  }
  $('#home-connection-summary').textContent=items.filter(item=>item[1]).length+' / '+items.length;
}
function renderNavigation() {
  $$('.sidebar nav [data-view]').forEach(b => {
    const active = b.dataset.view === activeView && (activeView !== 'memories' || b.dataset.collection === collection && (!b.dataset.category || b.dataset.category===filters[collection].category));
    b.classList.toggle('active', active);
    if (active) b.setAttribute('aria-current','page');
    else b.removeAttribute('aria-current');
  });
  document.title = activeView === 'memories' ? memoryPageName() : {expressions:'表达库',notebook:'今日记事本',emotions:'情绪记忆',diaries:'日记','memory-images':'图片',groups:'频道',self:'人格设定 · Phoeyain',people:'人物',state:'状态概览',avatar:'Phoeyain 总览',conversations:'聊天记录',behavior:'行为日志'}[activeView];
  $('#view-memories').setAttribute('aria-label',memoryPageName());
  $('#memory-page-title').textContent=collection==='long'&&filters.long.category==='knowledge'?'知识':collection==='long'?'事件':'短期记忆';
  $('#add-memory').classList.toggle('hidden',activeView!=='memories');
  $('#add-person').classList.toggle('hidden',activeView!=='people');
}
async function changeView(view, memoryCollection = collection, category = null) {
  if(memoryCollection==='long'&&category)setLongPage(category);
  if(memoryCollection==='short'&&category)filters.short.category=category;
  if (view==='state'||view==='settings') view='avatar';
  setNavigationOpen(false);
  clearTimeout(searchTimer);
  $('#memory-filters').open=false;
  if (view === 'memories') collection = memoryCollection;
  activeView = view; updateHash(); renderNavigation();
  $$('.view').forEach(v => v.classList.toggle('active', v.id === 'view-' + view));
  try {
    if (view === 'memories') await selectCollection(collection);
    if (view === 'people') await loadPeople();
    if (view === 'groups') await loadQQGroups();
    if (view === 'self') await loadSelf();
    if (view === 'conversations') await loadConversations();
    if (view === 'behavior') await loadBehavior();
    if (view === 'emotions') await loadEmotions();
    if (view === 'diaries') await loadDiaries();
    if (view === 'memory-images') await loadMemoryImages();
    if (view === 'notebook') await loadNotebook();
    if (view === 'expressions') await loadExpressions();
    if (view === 'avatar') {
      await Promise.all([loadState(), loadStatus()]);
    }
  } catch (error) { toast(error.message); }
}
function categoryKeys(key) {
  const base = key === 'long' ? ['event','knowledge'] : ['temporary'];
  return [...new Set([...base, ...Object.keys(overview?.collections[key].categories || {})])].filter(category=>category!=='conversation_excerpt' && (key==='long'?!['person','creature','relationship'].includes(category):category!=='conversation'));
}
function renderCategories() {
  const f = filters[collection];
  $('#category-tabs').classList.toggle('hidden',true);
  if(collection==='long'){$('#category-tabs').replaceChildren();return;}
  const all = categoryKeys(collection);
  const populated = all.filter(key=>['deleted','expired'].includes(f.lifecycle) || key===f.category || (overview?.collections[collection].categories[key] || 0)>0);
  const keys = populated.length?populated:all;
  if (!keys.includes(f.category)) f.category = keys[0];
  $('#category-tabs').replaceChildren();
  for (const key of keys) {
    const tab = button('', () => { f.category = key; f.offset = 0; renderCategories(); updateHash(); loadMemories(); });
    tab.append(node('span',tabNames[key] || categoryNames[key] || key), node('small',overview?.collections[collection].categories[key] || 0));
    const pending=overview?.collections[collection].category_pending[key] || 0;
    if(pending) {const dot=node('i',null,'review-dot');dot.title=`${pending} 条待审核`;tab.append(dot);}
    tab.dataset.category = key; tab.setAttribute('role','tab'); tab.setAttribute('aria-controls','memory-results');
    tab.setAttribute('aria-selected',String(key === f.category)); tab.classList.toggle('selected',key === f.category);
    $('#category-tabs').append(tab);
  }
}
function fillPeople(select, empty = '所有人物', selected = '') {
  select.replaceChildren(); const blank = node('option',empty); blank.value = ''; select.append(blank);
  for (const person of people) { const item = node('option',nameOf(person.id)); item.value = person.id; select.append(item); }
  select.value = selected;
}
function sessionName(id) {
  if (id?.startsWith('voice:private:test:')) return '语音测试频道';
  if (!id) return '未指定会话';
  if(channelLabels.has(id))return channelLabels.get(id);
  if (id.startsWith('daily:')) return '全部会话 · '+id.slice(6)+' 每日整理';
  if (id === 'qqofficial:private:owner') return 'QQBot · 与主人的私聊';
  if (id === 'qqofficial:private:secondary') return 'QQBot · 与第二联系人的私聊';
  const [channel, scene, ...rest] = id.split(':');
  const channelName = {onebot:'QQ',wechat:'微信',web:'网页历史'}[channel];
  if (!channelName) return id;
  const target = rest.join(':');
  if (scene === 'private') {
    const person = people.find(p => p.id === target || p.identities.some(i => i.external_id === target));
    return channelName + ' · 与' + (person?.names[0] || '某人的') + '私聊';
  }
  return channelName + ' · 群聊 ' + target;
}
function fillSessions(select, empty = '所有会话', selected = '') {
  select.replaceChildren(); const blank = node('option',empty); blank.value = ''; select.append(blank);
  for (const session of overview?.sessions || []) { const item=node('option',sessionName(session.session_id)); item.value=session.session_id; select.append(item); }
  if (selected && ![...select.options].some(o => o.value === selected)) { const item=node('option',sessionName(selected)); item.value=selected; select.append(item); }
  select.value=selected;
}

async function loadConversations() {
  const request=++conversationRequest;
  const [result,channels]=await Promise.all([api('/conversations'),api('/conversation-channels')]);
  if(activeView!=='conversations'||request!==conversationRequest)return;
  rememberChannelLabels(channels.items);
  const list=$('#conversation-sessions');list.replaceChildren();
  if(!result.items.some(item=>item.session_id===selectedConversation))selectedConversation=result.items[0]?.session_id || '';
  for(const item of result.items){
    const b=button('',()=>loadConversationContext(item.session_id),'conversation-session');
    b.dataset.session=item.session_id;b.classList.toggle('selected',item.session_id===selectedConversation);
    b.append(node('strong',sessionName(item.session_id)),node('small',`${item.history_count} 条原文${item.summary_count?' · '+item.summary_count+' 段摘要':''}`));
    list.append(b);
  }
  if(!selectedConversation){
    list.append(node('p','暂无有效会话。','muted'));
    const panel=node('article',null,'panel');panel.append(node('h2','还没有聊天记录'),node('p','收到群聊或 QQBot 消息后，会在这里展示当前上下文。','muted'));
    $('#conversation-context').replaceChildren(panel);return;
  }
  await loadConversationContext(selectedConversation);
}

function appendForwardedMessages(parent,entries){
  if(!entries?.length)return;
  const details=node('details',null,'forwarded-messages');
  details.open=true;
  details.append(node('summary','QQ 合并转发'));
  const list=node('ol',null,'forwarded-message-list');
  for(const entry of entries){
    const item=node('li',null,'forwarded-message');
    item.style.marginInlineStart=`${entry.depth*14}px`;
    const meta=node('div',null,'message-meta');
    meta.append(node('strong',entry.name));
    if(entry.time)meta.append(node('time',date(entry.time)));
    item.append(meta,node('p',entry.content,'context-paragraph'));
    list.append(item);
  }
  details.append(list);
  parent.append(details);
}

async function loadConversationContext(session) {
  selectedConversation=session;
  const request=++conversationRequest;
  $$('#conversation-sessions [data-session]').forEach(b=>b.classList.toggle('selected',b.dataset.session===session));
  const root=$('#conversation-context');
  const heading=node('article',null,'panel conversation-heading');
  const status=node('p','正在加载聊天记录…','muted');
  heading.append(node('h2',sessionName(session)),status);
  root.replaceChildren(heading);
  try{
    const result=await api('/conversations/context?'+new URLSearchParams({session_id:session}));
    if(activeView!=='conversations'||request!==conversationRequest)return;
    status.textContent=`${result.history.length} 条消息 · 按时间正序`;
    for(const item of result.summaries||[]){
      const summary=node('article',null,'panel context-summary');summary.dataset.summaryId=item.id;
      summary.append(node('h3','频道摘要'),node('p',item.content,'context-paragraph'),node('small',`原文 #${item.source_start_sequence??'?'}–#${item.source_end_sequence??'?'} · ${item.long_checkpoint?'已整理长期记忆':'待整理长期记忆'}`,'muted'));
      const originals=node('details',null,'summary-originals');originals.append(node('summary','展开对应原文'));
      const list=node('div',null,'summary-original-list');originals.append(list);let loaded=false;
      originals.addEventListener('toggle',async()=>{if(!originals.open||loaded)return;loaded=true;try{const source=await api('/conversations/summaries/'+encodeURIComponent(item.id)+'/originals');for(const row of source.items){const message=node('div',null,'context-original');message.append(node('small',nameOf(row.subject_id)+' · '+date(row.created_at),'muted'),node('p',row.content,'context-paragraph'));appendForwardedMessages(message,row.forwarded_messages);list.append(message);}if(source.total>source.items.length)list.append(node('p',`显示前 ${source.items.length} / ${source.total} 条。`,'muted'));}catch(error){loaded=false;list.replaceChildren(node('p',error.message,'form-error'));}});
      summary.append(originals);root.append(summary);
    }
    const panel=node('article',null,'panel context-history');panel.append(node('h3','对话历史'));
    const timeline=node('ol',null,'context-messages');
    for(const row of result.history){
      const li=node('li',null,'context-message'+(row.message_role==='assistant'?' bot-message':''));
      const meta=node('div',null,'message-meta');
      meta.append(node('strong',nameOf(row.subject_id)),node('time',date(row.created_at)));
      if(row.source==='conversation_silent')meta.append(node('span','未发送记录','badge'));
      li.append(meta);
      if(row.quoted_message){
        const quote=row.quoted_message;
        const block=node('blockquote',null,'context-paragraph');
        if(quote.verified)block.append(node('small',nameOf(quote.author_id)+' · '+date(quote.time),'muted'),node('p',quote.content));
        else block.append(node('span','引用的原消息暂时无法获取','muted'));
        li.append(block);
      }
      if(row.content)li.append(node('p',row.content,'context-paragraph'));
      appendForwardedMessages(li,row.forwarded_messages);
      for(const image of row.images||[]){
        const kind={photo:'照片',screenshot:'截图',sticker:'表情包',other:'图片'}[image.kind]||'图片';
        const details=[image.reaction,image.description].filter(Boolean).join(' · ')||image.recognition_notice;
        const label=[`${kind} #${image.image_id}`,image.source_label,details].filter(Boolean).join(' · ');
        li.append(node('p',label,'context-paragraph muted'));
      }
      timeline.append(li);
    }
    if(!result.history.length)panel.append(node('p','当前没有有效对话历史。','muted'));
    panel.append(timeline);root.append(panel);
  }catch(error){
    if(activeView!=='conversations'||request!==conversationRequest)return;
    status.textContent='无法加载聊天记录。'+error.message;
    status.className='form-error';
    heading.append(button('重试',()=>loadConversationContext(session)));
    root.replaceChildren(heading);
  }
}

const behaviorFailures={'channel.reply_failed':'会话回复失败','qqofficial.send_failed':'QQBot 发送失败'};
const behaviorKinds={daily_memory:'每日长期整理',channel_batch:'频道触发',group_batch:'频道触发',group_message:'频道触发',group_compaction:'群聊摘要',qqofficial_private:'频道触发',private_message:'私聊触发',initiative:'主动聊天',wake_review:'睡醒回看',qq_disconnected:'QQ 断线',desktop_recovery:'断线重连',new_channel_history:'新频道补收'};
const toolNames={recall:'查询记忆',web_search:'联网搜索',summarize_conversation:'整理短期摘要',remember:'提取长期记忆',save_long_term:'提取长期记忆',reply_message:'回复当前会话',stay_silent:'保持沉默',notify_owner:'私聊主人',get_connection_status:'查询自身连接',express_emotion:'表达情绪',find_images:'查找图片',view_image:'回看原图',choose_qq_group:'选择频道',choose_channel:'选择频道',invalid:'无效工具'};
const behaviorTerminalTools=new Set(['reply_message','stay_silent','plan_silence','summarize_conversation','remember','save_long_term']);
toolNames.write_today_note='今日记事';
toolNames.write_diary='写日记';
toolNames.recall_all='跨组回忆';
toolNames.plan_reply='规划回复';
toolNames.plan_silence='规划决定沉默';
toolNames.reject_reply_plan='驳回规划';
const behaviorEmotionLabels={happy:'开心',angry:'生气',unhappy:'不开心'};
const behaviorReasoningFields=['reasoning_content','reasoning_details','thinking','reasoning'];
let behaviorDetailController=null;

function behaviorOutcome(run){
  const reply=run.reply?.content;
  if(reply)return run.decision==='silent'?reply.replace(/^\[本轮未回复\]\s*/,''):reply;
  if(run.decision==='long_term')return `${run.saved_memories.length} 条记忆、${run.saved_people.length} 份资料`;
  return run.reason||({running:'正在处理…',failed:'调用失败',cancelled:'处理已中断'})[run.status]||'本轮未回复。';
}
function behaviorShortText(text,limit){
  return Array.from(text.trim().replace(/\s+/g,' ')).slice(0,limit).join('');
}
function loggedToolName(name,row){
  if(name==='remember'&&row.details.long_term_tool!=='remember'){
    return 'summarize_conversation';
  }
  return name;
}
function behaviorToolLabel(tool,row){
  const name=loggedToolName(tool.name,row);
  let label=toolNames[name]||name;
  const count=Number.isInteger(tool.result_count)?`${tool.result_count} 条结果`:'';
  let detail='';
  switch(tool.name){
    case 'write_today_note':detail=tool.content||'';break;
    case 'express_emotion':{
      const target=tool.target==='self'?'自己':people.find(p=>p.ref===tool.target||p.legacy_refs?.includes(tool.target))?.names[0];
      detail=behaviorEmotionLabels[tool.emotion]||tool.emotion||'';
      if(tool.emotion==='unhappy'&&tool.target&&tool.target!=='self')detail='生气';
      if(detail&&tool.target)detail+='（'+(target||'发言者')+'）';
      if(tool.reason)detail+=' '+tool.reason;
      break;
    }
    case 'recall':
    case 'recall_all':
    case 'find_images':
      if(tool.query)label+=`「${behaviorShortText(tool.query,20)}」`;
      detail=count;break;
    case 'web_search':
      if(tool.url)label='读取网页';
      detail=tool.query||tool.title||tool.url||'';break;
    case 'view_image':detail=(tool.image_ids||[]).map(id=>`#${id}`).join('、');break;
    case 'notify_owner':detail=tool.text||'';break;
    case 'choose_qq_group':detail=tool.group_ref?.replace(/^group-(\d+)$/,'候选频道 $1')||'';break;
    case 'choose_channel':detail=tool.channel_ref?.replace(/^channel-(\d+)$/,'候选频道 $1')||'';break;
  }
  if(!tool.success)label+='（失败）';
  return detail?`${label}：${behaviorShortText(detail,28)}`:label;
}
function behaviorPayload(label,value){
  const part=node('details',null,'behavior-payload');
  part.append(node('summary',label),node('pre',typeof value==='string'?value:JSON.stringify(value,null,2)));
  return part;
}
function behaviorSteps(events,row){
  const steps=[],tools=new Map(),models=new Map();
  let lastModel;
  for(const event of events){
    const kind=event.event;
    if(['model.request','model.response','model.error'].includes(kind)){
      const field=kind==='model.request'?'request':'result';
      let step=event.call_id?models.get(event.call_id):lastModel;
      if(!step||step.name!==event.model||step[field]||(field==='request'&&step.result)){
        step={kind:'model',name:event.model,time:event.time};
        steps.push(step);
        if(event.call_id)models.set(event.call_id,step);
      }
      step[field]=event;
      lastModel=step;
    }else if(kind==='model.fallback'&&lastModel){
      lastModel.fallback=event.next_model;
    }else if(kind==='bot.model_response_invalid'&&lastModel){
      lastModel.invalid=event.reason;
    }else if(kind==='chat.reply_plan_review'&&lastModel){
      lastModel.planReview=event;
    }else if(kind==='chat.recall_output_check'&&lastModel){
      lastModel.recallOutputCheck=event;
    }else if(kind==='chat.reply_evidence_check'&&lastModel){
      lastModel.replyEvidenceCheck=event;
    }else if(kind==='chat.reply_update'&&lastModel?.request?.purpose==='reply_update'){
      lastModel.replyUpdate=event;
    }else if(['tool.request','tool.result','bot.tool_used'].includes(kind)){
      const name=typeof event.tool==='string'?loggedToolName(event.tool,row):'invalid';
      const field=kind==='tool.request'?'request':kind==='tool.result'?'result':'status';
      let step=tools.get(name);
      if(kind==='tool.result'&&event.error_type&&!event.tool_call_id&&(!step?.request||step.result))continue;
      if(!step||field==='request'||step[field]||(event.tool_call_id&&step.id&&step.id!==event.tool_call_id)){
        step={kind:'tool',name,time:event.time,id:event.tool_call_id};
        steps.push(step);tools.set(name,step);
      }
      step[field]=event;
    }else if(behaviorFailures[kind]){
      steps.push({kind:'failure',name:behaviorFailures[kind],time:event.time,result:event});
    }
  }
  return steps;
}
function behaviorBlock(body,label,value,reasoning=false){
  body.append(node('strong',label,'behavior-payload-label'),
    node('pre',typeof value==='string'?value:JSON.stringify(value,null,2),reasoning?'behavior-reasoning':''));
}
function behaviorStep(step){
  const {kind,name,request,result}=step;
  const detail=node('details',null,'behavior-detail-event');
  detail.dataset.kind=kind;
  const summary=node('summary');
  const time=node('time',step.time?new Date(step.time).toLocaleTimeString('zh-CN',{hour12:false}):'—','behavior-step-time');
  time.dateTime=step.time||'';time.title=date(step.time);
  const label=node('span',null,'behavior-step-label');
  label.append(node('span',({model:'模型',tool:'工具',failure:'送达'})[kind],'behavior-step-kind'),
    node('strong',kind==='tool'?(toolNames[name]||name):(name||'模型调用')));
  const meta=node('span',null,'behavior-step-meta');
  summary.append(time,label,meta);
  const body=node('div',null,'behavior-step-body');
  let parts=[];
  if(kind==='model'){
    const response=result?.response||{};
    if(request?.purpose==='reply_update'){
      const edit=step.replyUpdate;
      parts.push(edit?.status==='unavailable'?'发送前校对未完成':edit?.changed===true?'按新消息改写':edit?.changed===false?'保留原文':'发送前校对');
    }
    if(step.recallOutputCheck||request?.purpose==='recall_output_check'){
      const check=step.recallOutputCheck;
      parts.push(check?.approved===true?'跨组输出通过':check?.approved===false?'跨组输出已拦截':'跨组输出检查');
      if(check?.approved===false||check?.status==='unavailable')meta.dataset.state='failed';
      if(check?.reason)behaviorBlock(body,'驳回理由',check.reason);
    }
    if(step.replyEvidenceCheck||request?.purpose==='reply_evidence_check'){
      const check=step.replyEvidenceCheck;
      parts.push(check?.approved===true?'语境检查通过':check?.approved===false?'正文需重写':'记忆语境检查');
      if(check?.approved===false||check?.status==='unavailable')meta.dataset.state='failed';
      if(check?.reason)behaviorBlock(body,'驳回理由',check.reason);
    }
    if(step.planReview||request?.purpose==='reply_plan_review'){
      const review=step.planReview;
      parts.push(review?.approved===true?'规划通过':review?.approved===false?'规划需重做':'规划校验');
      if(review?.approved===false||review?.status==='unavailable')meta.dataset.state='failed';
      if(review?.reason)behaviorBlock(body,'校验结果',review.reason);
    }
    const reasoning=behaviorReasoningFields.filter(key=>response[key]&&
      (typeof response[key]!=='string'||response[key].trim()));
    if(result?.event==='model.error'){
      parts.push('失败');meta.dataset.state='failed';
      behaviorBlock(body,'错误信息',result);
    }else if(step.invalid){
      parts.push(step.invalid==='missing_tool_call'?'未调用工具':'响应校验失败');meta.dataset.state='failed';
    }else if(!result){
      parts.push('等待结果');
    }
    if(typeof result?.elapsed_seconds==='number')parts.push(`${result.elapsed_seconds.toFixed(1)} 秒`);
    if(reasoning.length)parts.push('有推理');
    if(step.fallback)parts.push('切换备用模型');
    for(const key of reasoning)behaviorBlock(body,reasoning.length===1?'模型推理':`模型推理 · ${key}`,response[key],true);
    if(step.fallback)body.append(node('p',`备用模型 · ${step.fallback}`,'muted'));
    if(request)body.append(behaviorPayload('模型请求',request.request??request));
    if(result?.event==='model.response'){
      const output=Object.fromEntries(Object.entries(response).filter(([key])=>!behaviorReasoningFields.includes(key)));
      body.append(behaviorPayload('响应正文与用量',{response:output,usage:result.usage,finish_reason:result.finish_reason}));
    }
  }else if(kind==='tool'){
    const success=step.status?.success??result?.success;
    const failed=success===false||Boolean(result?.error||result?.error_type||result?.result?.error)||result?.result?.sent===false;
    parts.push(failed?'失败':success||result?'完成':'等待结果');
    if(failed)meta.dataset.state='failed';
    if(request)behaviorBlock(body,'调用参数',request.arguments??request.calls??request);
    if(result)behaviorBlock(body,'返回结果',result.result??result);
    if(!request&&!result)body.append(node('p','这次调用只记录了状态。','muted'));
  }else{
    parts.push('失败');meta.dataset.state='failed';
    behaviorBlock(body,'错误信息',result);
  }
  meta.textContent=parts.join(' · ');
  detail.append(summary,body);
  return detail;
}
const behaviorPercent = new Intl.NumberFormat('zh-CN',{maximumFractionDigits:2});
function behaviorParticipation(run){
  const stats=run.group_participation;
  if(!stats)return '';
  const percent=value=>Number.isFinite(value)?behaviorPercent.format(value)+'%':'—';
  const target=percent(stats.target_share_percent ?? stats.equal_share_percent);
  const members=stats.channel_member_count;
  return `当前 ${percent(stats.self_share_percent)} · 目标 ${target}${members?`（频道 ${members} 人）`:''}`;
}
function renderBehaviorDetails(body,record){
  const run=record.run;
  const result=node('section',null,'behavior-detail-result');
  const heading=node('div',null,'behavior-result-heading');
  const submitted=run.deliveries.filter(item=>item.type==='bot.reply_submitted').length;
  const delivery=run.deliveries.some(item=>item.type==='qqofficial.send_failed')?'发送失败':
    run.deliveries.some(item=>item.type==='qqofficial.sent')?'QQBot 已确认发送':
    submitted?`已提交 ${submitted} 条`:run.decision==='silent'?'保持沉默':'';
  heading.append(node('h3','最终结果'));
  if(delivery)heading.append(node('small',delivery,'muted'));
  result.append(heading,node('p',behaviorOutcome(run)));
  const participation=behaviorParticipation(run);
  if(participation){
    const stats=run.group_participation;
    result.append(node('small',`发言占比 · ${participation}（小啾 ${stats.self_messages} / 共 ${stats.total_messages} 条，${stats.speakers} 人发言）`,'muted'));
  }
  body.replaceChildren(result);
  const triggers=run.triggers?.length?run.triggers:run.trigger?[run.trigger]:[];
  if(triggers.length){
    const trigger=node('details',null,'behavior-payload behavior-triggers');
    trigger.append(node('summary',`触发消息 · ${triggers.length} 条`));
    for(const item of triggers)trigger.append(node('p',item.content,'behavior-trigger-content'));
    body.append(trigger);
  }
  const timeline=node('section',null,'behavior-timeline');
  const steps=behaviorSteps(record.events,record);
  timeline.append(node('h3','调用过程'));
  if(steps.length)timeline.append(...steps.map(behaviorStep));
  else timeline.append(node('p','暂无可展示的调用明细。','muted'));
  body.append(timeline);
}
async function openBehaviorDetails(row){
  const dialog=$('#behavior-dialog'),body=$('#behavior-detail-body');
  const path='/behavior/'+encodeURIComponent(row.run_id)+'/log';
  behaviorDetailController?.abort();
  const controller=new AbortController();
  behaviorDetailController=controller;
  $('#behavior-detail-meta').textContent=[date(row.created_at),behaviorKinds[row.details.trigger_kind]||'AI 调用',
    `模型调用 ${row.run.model_requests} 次`,row.run_id.slice(0,8)].join(' · ');
  $('#behavior-detail-download').href='/api'+path;
  const loading=node('p','正在加载调用记录…','muted');
  loading.setAttribute('role','status');body.replaceChildren(loading);
  if(!dialog.open)dialog.showModal();
  body.scrollTop=0;
  try{
    const record=await api(path,{signal:controller.signal});
    if(controller.signal.aborted||!dialog.open)return;
    renderBehaviorDetails(body,record);
  }catch(error){
    if(!controller.signal.aborted&&dialog.open)body.replaceChildren(node('p',error.message,'form-error'));
  }
}
$('#behavior-detail-close').onclick=()=>$('#behavior-dialog').close();
$('#behavior-dialog').addEventListener('close',()=>{
  behaviorDetailController?.abort();
  $('#behavior-detail-body').replaceChildren();
});

const notebookKinds={care:'关心',supervision:'监督',interaction:'互动'};
let expressionRequest=0;
const expressionEditDialog=$('#expression-edit-dialog');
const expressionMoveDialog=$('#expression-move-dialog');
const expressionMoveSubmit=$('#expression-move-submit');
const expressionMoveCancel=$('#expression-move-cancel');
function openExpressionMove(entry,situations){
  const form=$('#expression-move-form'),target=$('#expression-move-target');
  form.dataset.expressionId=entry.id;
  $('#expression-move-preview').textContent=entry.style;
  target.replaceChildren(new Option('选择目标情景',''),...situations.filter(group=>group.situation!==entry.situation).map(group=>
    new Option(String(group.number).padStart(2,'0')+' '+group.label,group.situation)));
  expressionMoveDialog.showModal();
}
expressionMoveCancel.onclick=()=>expressionMoveDialog.close();
expressionMoveDialog.addEventListener('cancel',event=>{if(expressionMoveSubmit.disabled)event.preventDefault();});
$('#expression-move-form').onsubmit=async event=>{
  event.preventDefault();
  const situation=$('#expression-move-target').value;
  if(!situation||expressionMoveSubmit.disabled)return;
  const path='/expressions/'+encodeURIComponent(event.currentTarget.dataset.expressionId);
  expressionMoveSubmit.disabled=expressionMoveCancel.disabled=true;
  try{
    const result=await api(path,{method:'PATCH',body:JSON.stringify({situation})});
    expressionMoveDialog.close();
    toast(result.merged?`已合并到「${result.situation}」`:`已转移到「${result.situation}」`);
    await loadExpressions();
  }catch(error){toast(error.message);}
  finally{expressionMoveSubmit.disabled=expressionMoveCancel.disabled=false;}
};
$('#expression-edit-close').onclick=()=>expressionEditDialog.close();
function renderExpressionEditor(group,situations){
  $('#expression-edit-title').textContent=String(group.number).padStart(2,'0')+' '+group.label;
  const rows=$('#expression-edit-rows');
  rows.replaceChildren();
  for(const entry of group.expressions){
    const row=node('tr'),action=node('td',null,'expression-actions');
    const change=async options=>{
      try{await api('/expressions/'+encodeURIComponent(entry.id),options);await loadExpressions();}
      catch(error){toast(error.message);}
    };
    action.append(button(entry.enabled?'停用':'启用',()=>change({
      method:'PATCH',body:JSON.stringify({enabled:!entry.enabled}),
    }),'quiet'),button('转移',()=>openExpressionMove(entry,situations),'quiet'),memoryAction('删除',async()=>{
      if(await confirmAction('删除这条表达？','这条表达会从当前情景移除。',entry.style)){
        await change({method:'DELETE',body:'{}'});
      }
    }));
    row.append(node('td',entry.style),node('td',entry.seen_count,'expression-frequency'),
      node('td',entry.enabled?'可参考':'已停用'),action);
    rows.append(row);
  }
  $('#expression-edit-empty').classList.toggle('hidden',group.expressions.length>0);
}
async function loadExpressions(){
  const request=++expressionRequest;
  const enabled=$('#expression-enabled').value;
  const result=await api('/expressions/situations?limit=20');
  if(request!==expressionRequest||activeView!=='expressions')return;
  const entries=new Map(result.items.map(group=>[group.situation,group.expressions]));
  const groups=result.situations.map(group=>({...group,expressions:entries.get(group.situation)||[]}));
  const rows=$('#expression-overview-rows');
  rows.replaceChildren();
  let groupCount=0,expressionCount=0;
  for(const group of groups){
    const expressions=enabled?group.expressions.filter(entry=>Boolean(entry.enabled)===(enabled==='true')):group.expressions;
    if(!expressions.length)continue;
    groupCount++;
    expressionCount+=expressions.length;
    const row=node('tr'),heading=node('th',null,'expression-situation');
    heading.scope='row';
    heading.append(node('span',String(group.number).padStart(2,'0'),'expression-number'),node('span',group.label));
    const preview=node('td',null,'expression-preview');
    for(const [index,entry] of expressions.entries()){
      if(index)preview.append('；');
      const phrase=node(entry.enabled?'span':'s',entry.style);
      if(!entry.enabled){phrase.title='已停用';phrase.className='muted';}
      preview.append(phrase);
    }
    const action=node('td',null,'expression-actions');
    const edit=button('编辑',()=>{
      expressionEditDialog.dataset.situation=group.situation;
      renderExpressionEditor(group,result.situations);
      expressionEditDialog.showModal();
    },'quiet');
    edit.setAttribute('aria-label','编辑 '+group.label);
    action.append(edit);
    row.append(heading,preview,action);
    rows.append(row);
  }
  if(expressionEditDialog.open){
    const group=groups.find(item=>item.situation===expressionEditDialog.dataset.situation);
    if(group)renderExpressionEditor(group,result.situations);
  }
  $('#expression-count').textContent=(enabled?'筛选结果 · ':'')+`${groupCount} 个情景 · ${expressionCount} 条表达`;
  $('#expression-empty').classList.toggle('hidden',groupCount>0);
}
$('#expression-enabled').onchange=()=>loadExpressions().catch(e=>toast(e.message));

let notebookRequest=0;
async function loadNotebook(){
  const request=++notebookRequest,result=await api('/today-notebook');
  if(request!==notebookRequest||activeView!=='notebook')return;
  const select=$('#notebook-person'),person=select.value,kind=$('#notebook-kind').value;
  select.replaceChildren(new Option('全部',''),...result.people.map(p=>new Option(p.name,p.id)));select.value=person;
  $('#notebook-day').textContent='本次睡醒：'+date(result.day_started_at)+' · 跨频道共享';
  const rows=result.items.filter(r=>(!person||r.person_id===person)&&(!kind||r.kind===kind));
  const list=$('#notebook-list');list.replaceChildren();
  for(const row of rows){
    const tr=node('tr');
    for(const text of [date(row.updated_at),result.people.find(p=>p.id===row.person_id)?.name||'未知人物',notebookKinds[row.kind]||row.kind,row.content])tr.append(node('td',text));
    list.append(tr);
  }
  $('#notebook-empty').classList.toggle('hidden',rows.length>0);
}
for(const id of ['#notebook-person','#notebook-kind'])$(id).onchange=()=>loadNotebook().catch(e=>toast(e.message));

let emotionOffset=0,emotionRequest=0;
async function loadEmotions(){
  const request=++emotionRequest,select=$('#emotion-target'),target=select.value;
  select.replaceChildren(new Option('所有对象',''),new Option('自己','self'),...people.filter(p=>p.role!=='bot').map(p=>new Option(p.names[0]||'未命名人物',p.id)));
  select.value=target;
  const params=new URLSearchParams({target,emotion:$('#emotion-kind').value,limit:'50',offset:String(emotionOffset)});
  const result=await api('/emotion-memories?'+params);
  if(request!==emotionRequest||activeView!=='emotions')return;
  const list=$('#emotion-list');list.replaceChildren();
  for(const row of result.items){
    const tr=node('tr');
    for(const text of [date(row.created_at),row.target_id?nameOf(row.target_id):'自己',row.emotion==='happy'?'开心':'不开心',row.reason||'未记录原因'])tr.append(node('td',text));
    list.append(tr);
  }
  $('#emotion-count').textContent=`共 ${result.total} 条 · 按时间倒序`;
  if(!params.get('target')&&!params.get('emotion'))$('#count-emotions').textContent=result.total;
  $('#emotion-empty').classList.toggle('hidden',result.items.length>0);
  $('#emotion-prev').disabled=emotionOffset===0;
  $('#emotion-next').disabled=emotionOffset+50>=result.total;
}
for(const id of ['#emotion-target','#emotion-kind'])$(id).onchange=()=>{emotionOffset=0;loadEmotions().catch(e=>toast(e.message));};
$('#emotion-prev').onclick=()=>{emotionOffset=Math.max(0,emotionOffset-50);loadEmotions().catch(e=>toast(e.message));};
$('#emotion-next').onclick=()=>{emotionOffset+=50;loadEmotions().catch(e=>toast(e.message));};

let diaryPage=0,diaryRequest=0;
const diariesPerPage=10;
function diaryImageCaption(kind){
  return {photo:'聊天留存照片',sticker:'聊天留存表情包'}[kind]||'小啾的 AI 插画';
}

function diaryImageUrl(day){
  return '/api/diaries/'+encodeURIComponent(day)+'/image';
}

async function loadDiaries(){
  const request=++diaryRequest;
  const result=await api('/diaries?'+new URLSearchParams({limit:diariesPerPage,offset:diaryPage*diariesPerPage}));
  if(request!==diaryRequest||activeView!=='diaries')return;
  const list=$('#diary-list');
  list.replaceChildren(...result.items.map(entry=>{
    const article=node('article',null,'diary-entry');
    article.append(node('h2',entry.day),node('p',entry.content));
    if(entry.image_kind){
      article.classList.add('has-image');
      const figure=node('figure',null,'diary-image');
      const caption=diaryImageCaption(entry.image_kind);
      const img=node('img');
      img.src=diaryImageUrl(entry.day);
      img.alt=caption;
      img.loading='lazy';
      figure.append(img,node('figcaption',caption,'muted'));
      article.append(figure);
    }
    return article;
  }));
  list.scrollTop=0;
  const pageCount=Math.ceil(result.total/diariesPerPage);
  $('#diary-count').textContent=`共 ${result.total} 篇`;
  $('#count-diaries').textContent=result.total;
  $('#diary-empty').classList.toggle('hidden',result.total>0);
  $('#diary-pages').classList.toggle('hidden',pageCount<=1);
  $('#diary-page').textContent=`第 ${diaryPage+1} / ${pageCount} 页`;
  $('#diary-prev').disabled=diaryPage===0;
  $('#diary-next').disabled=diaryPage+1>=pageCount;
}
$('#diary-prev').onclick=()=>{diaryPage=Math.max(0,diaryPage-1);loadDiaries().catch(e=>toast(e.message));};
$('#diary-next').onclick=()=>{diaryPage++;loadDiaries().catch(e=>toast(e.message));};

let memoryImagePage=0,memoryImageRequest=0,memoryImageSource='picture';
const memoryImagesPerPage=24;
function memoryImageRow(entry,reactionOptions,showReaction){
  const row=node('tr');
  const reaction=showReaction?node('td',null,'memory-image-reaction'):null;
  const description=node('td',null,'memory-image-description');
  const actions=node('td',null,'memory-image-actions');
  const path='/memory-images/'+encodeURIComponent(entry.digest);
  const original=node('a','查看原图','text-button');
  original.href='/api'+path;
  original.target='_blank';
  original.rel='noopener';
  if(reaction){
    const cell=node('td',null,'memory-image-preview');
    const preview=node('a',null,'memory-sticker-preview');
    preview.href=original.href;
    preview.target=original.target;
    preview.rel=original.rel;
    preview.setAttribute('aria-label','查看表情包原图');
    const image=node('img');
    image.alt='';
    image.loading='lazy';
    image.decoding='async';
    image.addEventListener('error',()=>preview.replaceWith(node('span','暂无图片','memory-sticker-missing')),{once:true});
    image.src=preview.href;
    preview.append(image);
    cell.append(preview);
    row.append(cell,reaction);
  }
  const showDescription=()=>{
    if(reaction){
      reaction.textContent=entry.reaction||'暂无判断';
      reaction.classList.toggle('muted',!entry.reaction);
    }
    description.textContent=entry.description||'暂无描述';
    description.classList.toggle('muted',!entry.description);
    actions.replaceChildren(original,edit,...(entry.kind==='sticker'?[]:[convert]));
  };
  function editMetadata(asSticker){
    const input=node('textarea');
    input.value=entry.description||'';
    input.maxLength=500;
    input.rows=3;
    input.setAttribute('aria-label','图片描述');
    description.replaceChildren(input);
    description.classList.remove('muted');
    let select;
    if(reaction||asSticker){
      select=node('select');
      select.setAttribute('aria-label','情绪判断');
      const placeholder=new Option('选择判断','');
      placeholder.disabled=true;
      select.append(placeholder,...reactionOptions.map(option=>new Option(option,option)));
      select.value=reactionOptions.includes(entry.reaction)?entry.reaction:(asSticker?'含义不明确':'');
      if(reaction){
        reaction.replaceChildren(select);
        reaction.classList.remove('muted');
      }else description.append(select);
    }
    const cancel=button('取消',()=>{showDescription();(asSticker?convert:edit).focus();},'text-button');
    const save=button('保存',async()=>{
      input.disabled=save.disabled=cancel.disabled=true;
      if(select)select.disabled=true;
      try{
        const updates={description:input.value};
        if(select?.value)updates.reaction=select.value;
        if(asSticker)updates.kind='sticker';
        const result=await api(path,{method:'PATCH',body:JSON.stringify(updates)});
        Object.assign(entry,result);
        if(asSticker){
          await loadMemoryImages();
          toast('已转为表情包。');
          return;
        }
        showDescription();
        edit.focus();
      }catch(error){
        input.disabled=save.disabled=cancel.disabled=false;
        if(select)select.disabled=false;
        toast(error.message);
      }
    },'text-button');
    actions.replaceChildren(original,save,cancel);
    (select||input).focus();
  }
  const edit=button(reaction?'编辑描述和判断':'编辑描述',()=>editMetadata(false),'text-button');
  const convert=button('转为表情包',()=>editMetadata(true),'text-button');
  showDescription();
  row.append(description,actions);
  return row;
}

async function loadMemoryImages(){
  const request=++memoryImageRequest;
  const params=new URLSearchParams({source:memoryImageSource,limit:memoryImagesPerPage,
    offset:memoryImagePage*memoryImagesPerPage});
  const result=await api('/memory-images?'+params);
  if(request!==memoryImageRequest||activeView!=='memory-images')return;
  const showReaction=memoryImageSource==='sticker';
  $('#memory-image-preview-heading').classList.toggle('hidden',!showReaction);
  $('#memory-image-reaction-heading').classList.toggle('hidden',!showReaction);
  const pages=Math.max(1,Math.ceil(result.total/memoryImagesPerPage));
  if(memoryImagePage>=pages){memoryImagePage=pages-1;return loadMemoryImages();}
  $('#memory-image-list').replaceChildren(...result.items.map(entry=>memoryImageRow(entry,result.reaction_options,showReaction)));
  $('#memory-image-count').textContent=`共 ${result.total} 张`;
  $('#memory-image-empty').classList.toggle('hidden',result.total>0);
  $('#memory-image-pages').classList.toggle('hidden',pages<=1);
  $('#memory-image-page').textContent=`第 ${memoryImagePage+1} / ${pages} 页`;
  $('#memory-image-prev').disabled=memoryImagePage===0;
  $('#memory-image-next').disabled=memoryImagePage+1>=pages;
}
$('#memory-image-prev').onclick=()=>{memoryImagePage--;loadMemoryImages().catch(e=>toast(e.message));};
$('#memory-image-next').onclick=()=>{memoryImagePage++;loadMemoryImages().catch(e=>toast(e.message));};
const memoryImageTabs=document.querySelectorAll('[data-image-source]');
for(const tab of memoryImageTabs)tab.onclick=()=>{
  if(memoryImageSource===tab.dataset.imageSource)return;
  memoryImageSource=tab.dataset.imageSource;
  for(const option of memoryImageTabs)option.setAttribute('aria-pressed',String(option===tab));
  memoryImagePage=0;
  loadMemoryImages().catch(e=>toast(e.message));
};

async function loadBehavior(){
  const request=++behaviorRequest;
  try{
    const result=await api('/behavior?limit=100');if(activeView!=='behavior'||request!==behaviorRequest)return;
    const list=$('#behavior-list');list.replaceChildren();
    for(const row of result.items){const run=row.run,d=row.details,tr=node('tr');tr.className='behavior-entry';tr.dataset.eventId=row.id;
      const open=()=>openBehaviorDetails(row);
      tr.onclick=event=>{if(!event.target.closest('a,button'))open();};
      const time=node('td',date(row.created_at),'behavior-time');
      const trigger=node('td',null,'behavior-trigger');
      const details=button(behaviorKinds[d.trigger_kind]||'AI 调用',open,'behavior-trigger-button');
      details.setAttribute('aria-haspopup','dialog');trigger.append(details);
      const participation=behaviorParticipation(run);
      if(participation)trigger.append(node('small',participation,'muted'));
      const tools=node('td',null,'behavior-tools');
      const final=run.tools.findLastIndex(tool=>tool.success&&behaviorTerminalTools.has(tool.name));
      const calls=run.tools.filter((_,index)=>index!==final).map(tool=>behaviorToolLabel(tool,row));
      const strip=node('div',null,'behavior-tool-strip');
      if(calls.length)strip.append(node('span',calls.join('　·　'),'behavior-tool-list'));
      const result=node('span',null,'behavior-terminal');
      const preview=behaviorShortText(behaviorOutcome(run),10);
      if(final!==-1)result.append(node('span',behaviorToolLabel(run.tools[final],row)+'：'));
      else if(calls.length)result.append(node('span','结果：'));
      result.append(node('span',preview,'behavior-preview'));
      strip.append(result);tools.append(strip);
      const state=node('td',null,'behavior-state');state.append(node('span',({running:'进行中',failed:'调用失败',cancelled:'已中断'})[run.status]||(run.decision==='silent'?'主动沉默':'完成'),'badge'));
      const sent=run.deliveries;if(sent.some(x=>x.type==='qqofficial.send_failed'))state.append(node('small','发送失败','form-error'));else if(sent.some(x=>x.type==='qqofficial.sent'))state.append(node('small','QQBot 已确认发送','muted'));else if(sent.some(x=>x.type==='bot.reply_submitted'))state.append(node('small','回复已提交','muted'));else if(run.decision==='reply')state.append(node('small','暂无发送确认','muted'));
      const log=node('td',null,'behavior-log-ref');
      const download=node('a','下载完整日志','text-button');
      download.href='/api/behavior/'+encodeURIComponent(row.run_id)+'/log';
      download.setAttribute('download','');
      log.append(download,node('small',row.run_id.slice(0,8),'muted'));
      tr.append(time,trigger,tools,state,log);list.append(tr);
    }
    $('#behavior-empty').classList.toggle('hidden',result.items.length>0);
  }catch(error){if(activeView==='behavior'&&request===behaviorRequest)toast(error.message);}
}
async function selectCollection(key) {
  clearTimeout(searchTimer); collection = key;
  renderNavigation();
  $('#add-memory').textContent = key === 'short' ? '＋ 新增临时记忆' : '＋ 新增记忆';
  const f = filters[key];
  const isEvent=key==='long'&&f.category==='event',structured=key==='long'&&['event','knowledge'].includes(f.category);
  if(structured){f.status='';f.lifecycle='all';}
  $('#memory-status').closest('label').classList.toggle('hidden',structured);
  $('#memory-lifecycle').closest('label').classList.toggle('hidden',structured);
  $('#memory-date-from').value=f.date_from || '';$('#memory-date-to').value=f.date_to || '';
  $('#date-filter-label').textContent=isEvent?'发生月份':'收录月份';
  $('#memory-filters').classList.toggle('hidden',structured);
  $('#memory-search').value=f.q; $('#memory-status').value=f.status;
  fillPeople($('#memory-person'),'所有人物',f.subject_id);
  fillSessions($('#memory-session'),'所有会话',f.session_id);
  $('#memory-session-field').classList.toggle('hidden',key !== 'short');
  const lifeOptions = key === 'short' ? [['active','有效条目'],['expired','已过期'],['all','全部未删除'],['deleted','已删除']] : [['all','现有条目'],['deleted','已删除']];
  $('#memory-lifecycle').replaceChildren(...lifeOptions.map(([value,label])=>{const o=node('option',label);o.value=value;return o;}));
  $('#memory-lifecycle').value=f.lifecycle;
  renderCategories(); updateHash(); await loadMemories();
}
function eventAccessLabel(memory){return memory.visibility==='public'?'公开':memory.access_groups?.length?memory.access_groups.join('、'):'仅管理员组';}
function memoryColumns() {
  return collection==='short'?['内容','会话','到期','操作']:filters.long.category==='event'?['发生时间','事件','人物','可见分组','操作']:['词条','详情','关联人物','权限组','操作'];
}
function syncFilterSummary() {
  const f=filters[collection],chips=[];
  if(f.date_from)chips.push(['date_from','从 '+f.date_from]);
  if(f.date_to)chips.push(['date_to','至 '+f.date_to]);
  if(f.subject_id)chips.push(['subject_id',nameOf(f.subject_id)]);
  if(f.status&&f.status!=='pending')chips.push(['status',statusNames[f.status]]);
  if(f.lifecycle!==(collection==='short'?'active':'all'))chips.push(['lifecycle',({deleted:'已删除',expired:'已过期',all:'全部未删除'})[f.lifecycle]]);
  if(f.session_id)chips.push(['session_id',sessionName(f.session_id)]);
  $('#active-filters').replaceChildren(...chips.map(([key,label])=>{
    const chip=button(label+' ×',()=>{f[key]=key==='lifecycle'?(collection==='short'?'active':'all'):'';f.offset=0;selectCollection(collection);},'filter-chip');
    chip.setAttribute('aria-label','取消筛选：'+label);return chip;
  }));
  const count=Number(Boolean(f.date_from))+Number(Boolean(f.date_to))+Number(Boolean(f.subject_id))+Number(Boolean(f.status))+Number(Boolean(f.session_id))+Number(f.lifecycle!==(collection==='short'?'active':'all'));
  $('#filter-count').textContent=count?' '+count:'';
  $('#memory-filters').classList.toggle('filtered',count>0);
  $('#memory-filter-state').classList.toggle('hidden',!hasFilters());
  const pending=overview?.collections[collection].category_pending[f.category] || 0;
  $('#pending-filter').classList.toggle('hidden',!pending&&f.status!=='pending');
  $('#pending-filter').textContent='待审'+(pending?' '+pending:'');
  $('#pending-filter').setAttribute('aria-pressed',String(f.status==='pending'));
}
async function loadMemories() {
  const request = ++memoryRequest;
  if (memoryController) memoryController.abort();
  memoryController = new AbortController();
  const f = {...filters[collection]}, requestedCollection=collection;
  syncFilterSummary();
  showMemoryPerson=Object.values(overview?.people || {}).some(p=>(p.categories[f.category] || 0)>0);
  $('#memory-body').replaceChildren(); $('#memory-empty').classList.add('hidden');
  $('#memory-columns').replaceChildren(...memoryColumns().map(label=>node('th',label)));
  $('#memory-results').setAttribute('aria-busy','true'); $('#memory-context').textContent='正在加载当前分类…';
  const params = new URLSearchParams({...f,collection:requestedCollection,limit:pageSize});
  try {
    const result = await api('/memories?' + params,{signal:memoryController.signal});
    if (request !== memoryRequest || collection !== requestedCollection) return;
    if (result.total && f.offset >= result.total) { filters[collection].offset=Math.floor((result.total-1)/pageSize)*pageSize; return loadMemories(); }
    showMemoryPerson=showMemoryPerson||result.items.some(m=>m.subject_id||m.participant_ids?.length);
    $('#memory-columns').replaceChildren(...memoryColumns().map(label=>{const th=node('th',label);th.scope='col';return th;}));
    for (const memory of result.items) renderMemoryRow(memory);
    const category=categoryNames[f.category] || f.category;
    $('#memory-context').textContent = `${collectionNames[collection]} / ${category}${f.subject_id?' / '+nameOf(f.subject_id):''} · 匹配 ${result.total} 条${f.category==='relationship'?' · 正式人物关系在「人物」维护':''}`;
    $('#memory-count').textContent = result.total ? `${f.offset+1}–${Math.min(f.offset+pageSize,result.total)} / 共 ${result.total} 条` : '0 条';
    $('#previous').disabled=f.offset===0; $('#next').disabled=f.offset+pageSize>=result.total;
    if (!result.items.length) renderEmpty();
  } catch (error) {
    if (error.name !== 'AbortError' && request === memoryRequest) {
      $('#memory-context').textContent='加载失败'; $('#memory-empty').classList.remove('hidden');
      $('#empty-title').textContent='暂时无法读取条目'; $('#empty-description').textContent=error.message;
      $('#empty-action').textContent='重新加载'; $('#empty-action').onclick=loadMemories;
    }
  } finally { if (request === memoryRequest) $('#memory-results').setAttribute('aria-busy','false'); }
}
function renderMemoryRow(memory) {
  const tr=node('tr'); tr.dataset.collection=collection; tr.dataset.category=categoryOf(memory); tr.dataset.memoryId=memory.id;
  const content=node('td',null,'content');
  if(collection==='short'&&memory.subject_id)content.append(node('span',nameOf(memory.subject_id),'memory-author'));
  const open=button('',()=>openMemory(memory),'memory-open');
  open.append(node('span',readable(memory.content),'content-preview'));
  open.setAttribute('aria-label','查看记忆：'+readable(memory.content).slice(0,80));content.append(open);
  const flags=node('div',null,'memory-flags');
  if(memory.source==='conversation_silent')flags.append(node('span','未发送','badge'));
  if(memory.source==='conversation_summary')flags.append(node('span','群聊短期摘要','badge'));
  if(memory.deleted_at)flags.append(node('span','已删除','badge deleted'));
  else if(memory.status&&memory.status!=='approved')flags.append(node('span',statusNames[memory.status],'badge '+memory.status));
  if(memory.visibility==='public'&&!['event','knowledge'].includes(memory.category))flags.append(node('span','公开','badge public'));
  if(memory.visibility==='session'&&collection==='long'&&memory.category!=='event')flags.append(node('span','仅此会话','badge'));
  if(flags.children.length)content.append(flags);
  const tools=node('td',null,'cell-tools');
  tools.append(memoryAction(memory.deleted_at?'查看':memory.status==='pending'?'审核':'编辑',()=>openMemory(memory)));
  if (!memory.deleted_at) tools.append(memoryAction('删除',()=>deleteMemory(memory),'danger'));
  if (collection === 'short') {
    const expiry=node('td',memory.expired?'已过期':new Date(memory.expires_at).toLocaleString('zh-CN',{month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false}),'cell-time');
    expiry.title=date(memory.expires_at);
    expiry.dataset.label=memory.expired?'':'到期 ';
    tr.append(content,node('td',memory.session_id?sessionName(memory.session_id):'—','cell-session'),expiry,tools);
  } else {
    tr.append(node('td',memory.category==='event'?(memory.occurred_at || '待补充'):memory.title || '未命名词条',memory.category==='event'?'cell-time':'cell-term'),content);
    const personCell=node('td',null,'cell-name');
    const ids=memory.category==='event'?(Array.isArray(memory.subject_id)?memory.subject_id:memory.participant_ids || []):memory.related_people || (memory.subject_id?[memory.subject_id]:[]);
    for(const id of ids)personCell.append(button(nameOf(id),async()=>{await changeView('people');focusPerson(id);},'text-button event-person-link'));
    if(!ids.length)personCell.textContent='—';
    tr.append(personCell);
    if(['event','knowledge'].includes(memory.category))tr.append(node('td',eventAccessLabel(memory),'cell-event-access'));
    tr.append(tools);
  }
  $('#memory-body').append(tr);
}
function renderEmpty() {
  $('#memory-empty').classList.remove('hidden');
  const f=filters[collection];
  $('#empty-title').textContent=hasFilters()?'没有符合筛选条件的条目':'还没有' + (categoryNames[f.category] || '这类条目');
  $('#empty-description').textContent=hasFilters()?'调整或清除筛选后重试。':collection==='short'&&f.category==='conversation'?'连接渠道后，消息会自动保存在这里。':'点击右上角新增记忆。';
  $('#empty-action').textContent=hasFilters()?'重置筛选':collection==='short'&&f.category==='conversation'?'查看渠道状态':'新增条目';
  $('#empty-action').onclick=hasFilters()?resetFilters:collection==='short'&&f.category==='conversation'?()=>changeView('state'):()=>openMemory();
}
function captureFilters() {
  Object.assign(filters[collection],{date_from:$('#memory-date-from').value,date_to:$('#memory-date-to').value,q:$('#memory-search').value,subject_id:$('#memory-person').value,status:$('#memory-status').value,lifecycle:$('#memory-lifecycle').value,session_id:$('#memory-session').value,offset:0});
}
function resetFilters() {
  Object.assign(filters[collection],{q:'',subject_id:'',date_from:'',date_to:'',status:'',lifecycle:collection==='short'?'active':'all',session_id:'',offset:0});
  selectCollection(collection);
}
function localDateInput(value) {
  const valueDate=new Date(value);
  return new Date(valueDate.getTime()-valueDate.getTimezoneOffset()*60000).toISOString().slice(0,16);
}
function openMemory(memory=null, draft=null) {
  eventReturnPerson=null;
  currentMemory=memory; const values=memory || draft || {};
  editingProfile=Boolean(values.in_profile);
  editingCollection=values.kind || collection;
  editingKind=editingCollection;
  $('#memory-form').reset(); $('#memory-form').dataset.dirty='false';
  $$('input,select,textarea',$('#memory-form')).forEach(e=>e.disabled=Boolean(memory?.deleted_at));
  $('#memory-kind-label').textContent=editingProfile?nameOf(values.subject_id)+' · 人物资料':collectionNames[editingCollection];
  $('#memory-title').textContent=memory?(memory.deleted_at?'查看已删除条目':memory.status==='pending'?'审核资料':editingProfile?'编辑人物资料':'编辑'+collectionNames[editingCollection]):editingProfile?'添加人物资料':'新增'+collectionNames[editingCollection];
  $('#memory-content').value=values.category==='event'?readable(values.content || ''):values.content || '';
  $('#event-time').value=values.occurred_at || '';$('#knowledge-title').value=values.title || '';
  $('#event-public').checked=values.visibility==='public';for(const input of $$('[data-event-access]'))input.checked=(values.access_groups||[]).includes(input.value);
  const defaultCategory=draft?.category || (collection===editingCollection?filters[collection].category:editingKind==='short'?'temporary':'knowledge');
  const keys=editingProfile?[values.category]:[...new Set([...categoryKeys(editingCollection),categoryOf(values) || defaultCategory])];
  $('#edit-category').replaceChildren(...keys.map(key=>{const o=node('option',categoryNames[key] || key);o.value=key;return o;}));
  $('#edit-category').value=categoryOf(values) || defaultCategory;
  $('#edit-category').disabled=Boolean(memory?.deleted_at);
  fillPeople($('#edit-subject'),'不关联人物',memory?(!Array.isArray(values.subject_id)&&values.subject_id || ''):values.subject_id || ($('#edit-category').value==='event'?'':filters[collection].subject_id));
  selectedParticipants=new Set(values.related_people || (Array.isArray(values.subject_id)?values.subject_id:values.participant_ids) || (!memory && (values.subject_id || filters[collection].subject_id)?[values.subject_id || filters[collection].subject_id]:[]));
  updateEventFields();
  $('#memory-classification').classList.toggle('hidden',editingProfile);
  if(editingProfile)$('#edit-subject').disabled=true;
  $('#edit-status').value=values.status || 'approved'; $('#edit-visibility').value=values.visibility || 'private';
  fillSessions($('#edit-session'),'选择所属会话',values.session_id || '');
  $('#expiry-field').classList.toggle('hidden',editingKind!=='short');
  $('#edit-expiry').value=editingKind==='short'?localDateInput(values.expires_at || Date.now()+(runtimeStatus?.short_memory_hours || 72)*3600000):'';
  $('#memory-meta').textContent=memory?`来源：${sourceNames[memory.source] || memory.source}\n创建：${date(memory.created_at)}\n更新：${date(memory.updated_at)}\n版本：${memory.version}\n条目 ID：${memory.id}${memory.session_id?'\n会话：'+sessionName(memory.session_id):''}${memory.message_role?'\n消息角色：'+memory.message_role:''}${memory.evidence?'\n原文证据：'+memory.evidence:''}`:'保存后保留来源与修订记录。';
  $('.source-details',$('#memory-form')).open=false;
  $('#revision-list').replaceChildren(); $('#load-revisions').disabled=!memory;
  $('#memory-save').disabled=Boolean(memory?.deleted_at); formError('#memory-error');
  updateSessionField(); $('#memory-dialog').showModal();
}
function updateSessionField() { const event=editingKind==='long'&&!editingProfile&&['event','knowledge'].includes($('#edit-category').value);$('#session-field').classList.toggle('hidden',event||$('#edit-visibility').value!=='session'); }
function updateEventFields() {
  const isEvent=!editingProfile&&editingKind==='long'&&$('#edit-category').value==='event',isKnowledge=!editingProfile&&editingKind==='long'&&$('#edit-category').value==='knowledge',structured=isEvent||isKnowledge;
  $('#knowledge-title-field').classList.toggle('hidden',!isKnowledge);$('#knowledge-title').required=isKnowledge;
  $('#edit-category').disabled=Boolean(currentMemory?.deleted_at)||(structured&&['event','knowledge'].includes(currentMemory?.category));
  $('#event-participants').classList.toggle('hidden',!structured);
  $('#event-time-field').classList.toggle('hidden',!isEvent);
  $('#event-time').required=isEvent;
  $('#edit-status').closest('label').classList.toggle('hidden',structured);
  $('#edit-visibility').closest('label').classList.toggle('hidden',structured);$('#event-access').classList.toggle('hidden',!structured);
  for(const input of $$('[data-event-access]'))input.disabled=$('#event-public').checked;
  updateSessionField();
  $('.source-details',$('#memory-form')).classList.toggle('hidden',structured);
  $('#memory-subject-field').classList.toggle('hidden',structured);
  $('#participant-chips').replaceChildren();
  for(const id of selectedParticipants){
    const chip=button(nameOf(id)+' ×',()=>{selectedParticipants.delete(id);$('#memory-form').dataset.dirty='true';updateEventFields();},'filter-chip');
    chip.setAttribute('aria-label','移除关联人物：'+nameOf(id));chip.disabled=Boolean(currentMemory?.deleted_at);$('#participant-chips').append(chip);
  }
  fillPeople($('#add-participant'),'添加人物或宠物…','');
  for(const option of [...$('#add-participant').options])if(selectedParticipants.has(option.value))option.remove();
}
async function saveMemory(event) {
  event.preventDefault(); formError('#memory-error');
  const save=$('#memory-save'); save.disabled=true;
  try {
    const body={content:$('#memory-content').value,kind:editingKind,category:$('#edit-category').value,status:$('#edit-status').value,visibility:$('#edit-visibility').value,subject_id:$('#edit-subject').value || null,session_id:$('#edit-session').value,expires_at:editingKind==='short'&&$('#edit-expiry').value?new Date($('#edit-expiry').value).toISOString():null};
    if(editingKind==='long'&&body.category==='event'&&!editingProfile){
      if(!selectedParticipants.size)throw new Error('事件至少需要关联一个人物。');
      body.subject_id=[...selectedParticipants];delete body.status;delete body.expires_at;
      body.occurred_at=$('#event-time').value.trim();
      body.visibility=$('#event-public').checked?'public':'private';body.access_groups=body.visibility==='public'?[]:$$('[data-event-access]:checked').map(input=>input.value);
    }
    if(editingKind==='long'&&body.category==='knowledge'&&!editingProfile){
      body.title=$('#knowledge-title').value.trim();body.details=body.content;body.related_people=[...selectedParticipants];body.visibility=$('#event-public').checked?'public':'private';body.access_groups=body.visibility==='public'?[]:$$('[data-event-access]:checked').map(input=>input.value);
      for(const key of ['content','status','subject_id','session_id','expires_at'])delete body[key];
    }
    if (body.visibility==='session'&&!body.session_id) throw new Error('请选择这条记忆所属的会话。');
    if(currentMemory){if(body.category==='event')body.etag=currentMemory.etag;else body.version=currentMemory.version;}
    const path=currentMemory?'/memories/'+currentMemory.id:editingProfile?'/people/'+encodeURIComponent(body.subject_id)+'/records':'/memories';
    const row=await api(path,{method:currentMemory?'PATCH':'POST',body:JSON.stringify(body)});
    $('#memory-dialog').close(); await loadOverview();
    if(row.in_profile){expandedProfiles.add(row.subject_id);await changeView(row.subject_id===runtimeStatus?.self_id?'self':'people');focusPerson(row.subject_id);toast(row.status==='quarantined'?'资料含指令特征，已隔离。':'人物资料已保存。');return;}
    if(eventReturnPerson){expandedEvents.add(eventReturnPerson);await loadPeople();focusPerson(eventReturnPerson);toast('事件已保存。');return;}
    const target=row.kind;
    collection=target; const next=filters[target]; next.category=row.category; next.offset=0;
    if(next.subject_id&&next.subject_id!==row.subject_id&&!(Array.isArray(row.subject_id)?row.subject_id:row.related_people || row.participant_ids || []).includes(next.subject_id))next.subject_id='';
    if(next.q&&!readable(row.content).toLocaleLowerCase().includes(next.q.toLocaleLowerCase()))next.q='';
    const savedMonth=((row.category==='event'?row.occurred_at:row.created_at)||'').slice(0,7);
    if((next.date_from&&(!savedMonth||savedMonth<next.date_from))||(next.date_to&&(!savedMonth||savedMonth>next.date_to))){next.date_from='';next.date_to='';}
    if(next.status&&next.status!==row.status)next.status='';
    if(target==='short')next.lifecycle=row.expires_at&&new Date(row.expires_at)<=new Date()?'expired':'active';
    else if(next.lifecycle==='deleted')next.lifecycle='all';
    await selectCollection(target);
    toast(row.status==='quarantined'?'条目含指令特征，已隔离。':'已保存至'+collectionNames[target]+' · '+(categoryNames[row.category] || row.category));
  } catch (error) { formError('#memory-error',error.message); }
  finally { save.disabled=Boolean(currentMemory?.deleted_at); }
}
function confirmAction(title, description, preview, accept='确认删除') {
  $('#confirm-title').textContent=title; $('#confirm-description').textContent=description; $('#confirm-preview').textContent=preview;
  $('#confirm-accept').textContent=accept; $('#confirm-dialog').showModal();
  return new Promise(resolve=>{confirmResolver=resolve;});
}
function resolveConfirm(value) { $('#confirm-dialog').close(); if(confirmResolver){const resolve=confirmResolver;confirmResolver=null;resolve(value);} }
async function deleteMemory(memory, personId=null) {
  const isEvent=memory.category==='event';
  if (!await confirmAction('删除这条'+(isEvent?'事件':memory.in_profile?'人物资料':collectionNames[collection])+'？',isEvent?'事件将从所有关联人物下移除。':'条目将立即退出检索。修订记录和备份仍保留，重建不会恢复它。',memory.content.slice(0,500))) return;
  try { await api(`/memories/${memory.id}?${isEvent?'etag='+encodeURIComponent(memory.etag):'version='+memory.version}`,{method:'DELETE',body:'{}'});await loadOverview();if(memory.in_profile||personId)await loadPeople();else await loadMemories();toast(isEvent?'事件已删除。':'已删除；历史版本仍可查阅。'); }
  catch(error){toast(error.message);}
}
function setSelfSection(section){
  if(!selfSections.includes(section))return;
  const changed=selfSection!==section;
  selfSection=section;
  for(const tab of $$('#self-tabs [data-self-section]')){const selected=tab.dataset.selfSection===section;tab.setAttribute('aria-selected',String(selected));tab.tabIndex=selected?0:-1;}
  for(const pane of $$('#view-self .reading-body > .self-pane'))pane.classList.toggle('hidden',pane.id!=='self-pane-'+section);
  if(changed)$('#view-self .reading-body').scrollTop=0;
  for(const menu of $$('#self-relations details[open]'))menu.open=false;
  if(activeView==='self')updateHash();
}
function appendSelfParagraphs(root,text){
  root.replaceChildren(...(text||'').split(/\n+/).filter(t=>t.trim()).map(t=>node('p',t)));
}
function renderRuleDocument(root,text,outline=null){
  root.replaceChildren();if(outline)outline.replaceChildren();
  const lines=(text||'').replace(/\r\n/g,'\n').split('\n'),sections=[];
  let current={title:'',lines:[]};
  for(let i=0;i<lines.length;i++){
    const line=lines[i].trim(),markdown=/^#{1,6}\s+(.+)$/.exec(line);
    const heading=markdown||line&&line.length<=30&&!/^[-*•\d]/.test(line)&&/^[-*•]\s/.test((lines[i+1]||'').trim())&&(i===0||!lines[i-1].trim());
    if(heading){if(current.title||current.lines.some(l=>l.trim()))sections.push(current);current={title:markdown?markdown[1]:line,lines:[]};}
    else current.lines.push(lines[i]);
  }
  if(current.title||current.lines.some(l=>l.trim()))sections.push(current);
  if(!sections.length){root.append(node('p','尚未设置行为规则。','muted'));return;}
  sections.forEach((section,index)=>{
    const block=node('section',null,'self-rule-section');
    if(section.title){const heading=node('h3',section.title);block.append(heading);if(outline){block.id='self-rule-section-'+index;outline.append(button(section.title,()=>{block.scrollIntoView({behavior:'smooth',block:'start'});},'self-rule-jump'));}}
    let list=null,paragraph=null;
    for(const raw of section.lines){const line=raw.trim(),bullet=/^[-*•]\s+(.+)$/.exec(line);if(!line){list=null;paragraph=null;continue;}
      if(bullet){paragraph=null;if(!list){list=node('ul');block.append(list);}list.append(node('li',bullet[1]));}
      else{list=null;if(!paragraph){paragraph=node('p',raw);block.append(paragraph);}else paragraph.textContent+='\n'+raw;}
    }
    root.append(block);
  });
  if(outline){const hide=outline.children.length<2;outline.classList.toggle('hidden',hide);$('#self-rules-reading').classList.toggle('without-outline',hide);}
}
function behaviorReadingText(){
  return selfProfile?.behavior_rules||selfProfile?.system_rules||'';
}
function renderToolGuide(){
  const root=$('#self-tool-usage'),outline=$('#self-tool-outline');root.replaceChildren();outline.replaceChildren();
  const guides=selfProfile?.tool_catalog||[],groups=new Map((selfProfile?.tool_groups||[]).map(g=>[g.id,g]));
  const directory=$('#self-tool-directory');
  function jump(label, target, className){
    return button(label,()=>{
      if(matchMedia('(max-width: 640px)').matches)directory.open=false;
      target.focus({preventScroll:true});
      target.scrollIntoView({block:'start',behavior:matchMedia('(prefers-reduced-motion: reduce)').matches?'instant':'smooth'});
    },'self-rule-jump '+className);
  }
  let currentGroup=null,groupRoot=root,groupLinks=outline;
  for(const guide of guides){
    if(currentGroup!==guide.group){
      currentGroup=guide.group;const group=groups.get(currentGroup);groupRoot=node('section',null,'self-tool-group');root.append(groupRoot);
      groupLinks=outline;
      if(group){
        const title=node('div',null,'self-tool-group-title'), heading=node('h2',group.title);
        heading.tabIndex=-1;
        title.append(heading);
        if(group.conditional)title.append(node('span','条件提供','self-tool-conditional'));
        groupRoot.append(title,node('p',group.description,'self-tool-group-description'));
        groupLinks=node('div',null,'self-tool-outline-branch');
        outline.append(jump(group.title,heading,'self-tool-outline-group'),groupLinks);
      }
    }
    const entry=node('section',null,'self-tool-entry');entry.id='self-tool-'+guide.name;
    const heading=node('header'),title=node('h3',guide.title||guide.name),code=node('code',guide.name);
    title.tabIndex=-1;
    heading.append(title,code);entry.append(heading,node('p',guide.description,'self-tool-description'));
    heading.append(node('span',guide.scope,'self-tool-scope'));
    if(guide.prompt_editor)heading.append(button('编辑提示词',()=>openPromptEditor({...guide.prompt_editor,label:guide.title||guide.name})));
    if(guide.availability)entry.append(node('p','提供条件：'+guide.availability,'self-tool-availability'));
    if(guide.requirements?.length){const list=node('ul',null,'self-tool-requirements');for(const requirement of guide.requirements)list.append(node('li',requirement));entry.append(list);}
    const table=node('table',null,'self-tool-parameters'),thead=node('thead'),tr=node('tr');
    for(const title of ['参数','要求','说明'])tr.append(node('th',title));thead.append(tr);table.append(thead);const body=node('tbody');
    function fields(properties,required=[],prefix=''){
      for(const [name,field] of Object.entries(properties||{})){
        const row=node('tr'),label=node('td');label.append(node('code',prefix+name));row.append(label,node('td',required.includes(name)?'必填':'可选','self-tool-required'));
        const hints=[field.description,field.enum?'可选：'+field.enum.join(' / '):'',field.maxLength?'最多 '+field.maxLength+' 字':'',field.maxItems?'最多 '+field.maxItems+' 项':'',!field.description&&!field.enum?({string:'文本',array:'列表',object:'对象',integer:'整数',boolean:'是 / 否'}[field.type]||field.type):''].filter(Boolean);
        row.append(node('td',hints.join('；')));body.append(row);
        if(field.properties)fields(field.properties,field.required,prefix+name+'.');
        if(field.items?.properties)fields(field.items.properties,field.items.required,prefix+name+'[].');
      }
    }
    fields(guide.schema.properties,guide.schema.required);table.append(body);entry.append(table);groupRoot.append(entry);
    groupLinks.append(jump(title.textContent,title,'self-tool-outline-item'));
  }

}
function renderSelfRelations(related,personId){
  const root=$('#self-relations');root.replaceChildren();
  const peers=new Map(people.filter(person=>person.id!==personId).map(person=>[person.id,{person,items:[]}]));
  for(const relation of related){
    const peer=relation.subject_id===personId?relation.object_id:relation.subject_id;
    peers.get(peer)?.items.push(relation);
  }
  const ranks={mother_of:0,father_of:1,created_by:0,maternal_grandmother_of:2,maternal_grandfather_of:3,elder_sister_of:4};
  const priority=items=>Math.min(6,...items.map(r=>ranks[r.predicate]??5)),collator=new Intl.Collator('zh-CN',{numeric:true});
  const orderedPeers = [...peers.values()].sort((left,right)=>
    (right.person.affinity??-1)-(left.person.affinity??-1) ||
    priority(left.items)-priority(right.items) || collator.compare(nameOf(left.person.id),nameOf(right.person.id)));
  for(const {person,items} of orderedPeers){
    const peer=person.id;
    const row=node('div',null,'self-peer-row');row.dataset.selfPeer=peer;
    const name=button(nameOf(peer),async()=>{await changeView('people');focusPerson(peer);},'self-peer-name');
    const identity=node('div',null,'self-peer-identity');
    const affinity=person.affinity;
    identity.append(name);
    if(Number.isInteger(affinity))identity.append(node('span',`好感度 ${affinity}/100`,'badge self-peer-affinity'));
    const summary=node('div',null,'self-peer-summary');
    if(!items.length)summary.append(node('span','暂无已记录的关系','muted self-relation-fact'));
    const symmetric={partner_of:'恋爱伴侣',spouse_of:'已婚配偶',friend_of:'朋友',close_friend_of:'闺蜜',coworker_of:'同事',primary_school_classmate_of:'小学同学',university_classmate_of:'大学同学',university_roommate_of:'大学室友',game_partner_of:'游戏 CP'};
    const directional={mother_of:['孩子','妈妈'],father_of:['孩子','爸爸'],maternal_grandmother_of:['外孙辈','姥姥'],maternal_grandfather_of:['外孙辈','姥爷'],elder_sister_of:['弟妹','姐姐'],created_by:['创造者','由我创造'],owns_pet:['饲养的宠物','饲养者']};
    for(const relation of items){const outgoing=relation.subject_id===personId;
      let label=relation.predicate==='social_calls_as'?(relation.text?(outgoing?'称为':'被称为')+'“'+relation.text+'”':'专属称呼未填写'):symmetric[relation.predicate]||directional[relation.predicate]?.[outgoing?0:1]||personRelationSentence(relation,personId);
      if(relation.predicate!=='social_calls_as'&&relation.text)label+=' · '+(outgoing?'称为':'被称为')+'“'+relation.text+'”';
      const fact=node('span',label,'self-relation-fact');if(!relation.active)fact.classList.add('muted');summary.append(fact);
    }
    const menu=node('details',null,'self-peer-manage');menu.append(node('summary','管理'));
    menu.addEventListener('toggle',()=>{if(menu.isConnected&&menu.open)for(const other of $$('#self-relations details[open]'))if(other!==menu)other.open=false;});
    const actions=node('div',null,'self-peer-actions');
    for(const relation of items)actions.append(relationItem(relation,personId));
    actions.append(button('＋ 添加关系',()=>openRelation(null,personId,peer),'quiet'));
    menu.append(actions);row.append(identity,summary,menu);root.append(row);
  }
  if(!peers.size)root.append(node('p','尚未记录相关关系。','muted'));
}
function setSelfRuleEditing(editing){
  selfRuleEditing=editing;
  $('#self-rules-reading').classList.toggle('hidden',editing);$('#self-rule-editor').classList.toggle('hidden',!editing);$('#self-rule-actions').classList.toggle('hidden',!editing);$('#edit-persona').classList.toggle('hidden',editing);
  if(!editing)renderRuleDocument($('#self-rule-document'),[behaviorReadingText(),selfProfile?.prompt_rules??$('#persona').value].filter(Boolean).join('\n\n'),$('#self-rule-outline'));
  $('#save-persona').disabled=selfRuleSaving||$('#persona').dataset.dirty!=='true';$('#cancel-persona').disabled=selfRuleSaving;
}
function renderSelfModels(models={}){
  const list=$('#self-model-list');
  list.replaceChildren(...[['planner','Flash'],['reply','正文'],['vision','图像识别']].map(([key,label])=>{
    const entry=node('div');entry.append(node('dt',label),node('dd',models[key]||'尚无记录'));
    return entry;
  }));
}
async function loadSelf() {
  const request=++selfRequest;
  $('#save-persona').disabled=true;$('#edit-persona').disabled=true;
  const [profile,persons,relations]=await Promise.all([api('/self'),api('/people'),api('/relationships')]);
  if(request!==selfRequest||activeView!=='self')return;
  moodRefreshRequest++;
  moodRefreshSignature='';
  people=sortPeople(persons);relationships=relations;selfProfile=profile;
  renderSelfModels(profile.recent_models);
  const person=people.find(p=>p.id===profile.person_id)||profile.person;
  const identity=$('#self-identity');identity.replaceChildren();$('#self-aliases').replaceChildren();$('#self-account-list').replaceChildren();
  if(person){
    identity.append(button('编辑资料',()=>openPerson(person),'self-edit-person'));
    for(const alias of profile.prompt_person_info.aliases)$('#self-aliases').append(node('span',alias,'self-alias'));
    if(!profile.prompt_person_info.aliases.length)$('#self-aliases').append(node('span','暂无别名。','muted'));
    appendSelfParagraphs($('#self-records'),profile.prompt_person_info.introduction||'暂无简介。');
    if(!runtimeStatus?.unified_person_profiles&&person.records?.length)$('#self-records').append(personRecords(person));
    for(const account of person.identities)$('#self-account-list').append(node('p',({qq:'QQ',wechat:'微信',web:'网页'}[account.platform]||account.platform)+'：'+account.external_id));
    $('#self-accounts').classList.toggle('hidden',!person.identities.length);
    renderSelfRelations(relationships.filter(r=>r.subject_id===person.id||r.object_id===person.id),person.id);
  }else{
    $('#self-records').replaceChildren(node('p','尚未关联本体资料。','muted'));$('#self-relations').replaceChildren(node('p','尚无相关关系。','muted'));$('#self-accounts').classList.add('hidden');
  }
  $('#self-add-event').disabled=!person;$('#self-add-relation').disabled=!person;
  if($('#persona').dataset.dirty!=='true'){$('#persona').value=profile.rules;$('#persona').dataset.etag=profile.rules_etag;$('#persona-save-status').textContent='';}
  $('#self-relationship-guidance').replaceChildren(...(profile.relationship_guidance||[]).map(text=>node('li',text)));
  renderToolGuide();renderPromptSections(profile.prompt_sections);updatePersonaPreview();
  $('#persona').disabled=false;$('#save-persona').disabled=false;$('#edit-persona').disabled=false;
  setSelfRuleEditing(selfRuleEditing);setSelfSection(selfSection);
  $('#self-add-event').onclick=()=>{if(person)openPersonEvent(person);};$('#self-add-relation').onclick=()=>{if(person)openRelation(null,person.id);};
  await loadSelfEvents(request);
}
function renderPromptSections(sections=[]){
  const outline=$('#self-prompt-outline');
  const article=$('#self-prompt-module');
  const selected=sections.find(section=>section.id===selfPromptModule)??sections[0];
  outline.replaceChildren(...sections.map(section=>{
    const link=button(section.title,()=>{
      selfPromptModule=section.id;
      renderPromptSections(sections);
      outline.querySelector('[aria-current="true"]')?.focus({preventScroll:true});
    },'self-prompt-link');
    link.setAttribute('aria-current',String(section===selected));
    link.setAttribute('aria-controls','self-prompt-module');
    return link;
  }));
  article.replaceChildren();
  if(!selected)return;
  article.append(node('h3',selected.title));
  for(const group of selected.groups??[{blocks:selected.blocks}]){
    const container=group.title?node('section',null,'self-prompt-group'):article;
    if(group.title)container.append(node('h4',group.title));
    for(const entry of group.blocks){
      const block=node('div',null,'self-prompt-block');
      const heading=node('div',null,'self-prompt-block-heading');
      heading.append(node(group.title?'h5':'h4',entry.label),button('编辑',()=>openPromptEditor(entry)));
      block.append(heading,node('pre',entry.text,'self-raw-text'));
      container.append(block);
    }
    if(group.title)article.append(container);
  }
}

let activePromptEdit=null;
const promptEditDialog=$('#prompt-edit-dialog');
function openPromptEditor(entry){
  activePromptEdit=entry;
  $('#prompt-edit-title').textContent=entry.label;
  $('#prompt-edit-text').value=entry.text;
  $('#prompt-edit-fields').textContent=entry.fields.length?'保留占位符 '+entry.fields.map(name=>'{'+name+'}').join('、')+'。普通花括号写成 {{ 和 }}。':'';
  $('#prompt-edit-status').textContent='';
  $('#prompt-edit-reset').disabled=!entry.customized;
  promptEditDialog.showModal();
  $('#prompt-edit-text').focus();
}
async function savePromptEdit(reset){
  const entry=activePromptEdit;
  const save=$('#prompt-edit-save'),restore=$('#prompt-edit-reset');
  if(!entry||save.disabled)return;
  save.disabled=true;restore.disabled=true;
  try{
    await api('/prompts/'+encodeURIComponent(entry.id),{method:'PUT',body:JSON.stringify({
      text:reset?null:$('#prompt-edit-text').value,etag:entry.etag})});
    promptEditDialog.close();
    if(activeView==='self')await loadSelf();
    toast(reset?'已恢复默认提示词。':'提示词已保存。');
  }catch(error){
    if(promptEditDialog.open)$('#prompt-edit-status').textContent=error.message;
    else toast(error.message);
  }finally{save.disabled=false;restore.disabled=!entry.customized;}
}
$('#prompt-edit-form').addEventListener('submit',event=>{event.preventDefault();void savePromptEdit(false);});
$('#prompt-edit-reset').onclick=()=>savePromptEdit(true);
$('#prompt-edit-close').onclick=()=>promptEditDialog.close();

function renderComposedPrompt(){
  const scenes=selfProfile?.prompt_previews??[];
  const scene=scenes.find(item=>item.id===selfPreviewScene)??scenes[0];
  const requests=scene?.requests??[];
  const request=requests.find(item=>item.id===selfPreviewRequest)??requests[0];
  for(const [selector,items,value] of [
    ['#self-preview-scene',scenes,scene?.id],['#self-preview-request',requests,request?.id],
  ]){
    const select=$(selector);
    select.replaceChildren(...items.map(item=>new Option(item.title,item.id)));
    select.value=value??'';
  }
  const [system,...messages]=request?.messages??[];
  $('#composed-persona').textContent=system?.content??'';
  $('#self-preview-messages').replaceChildren(...messages.map(({role,content})=>{
    const section=node('section',null,'self-prompt-section');
    section.append(node('h3',role[0].toUpperCase()+role.slice(1)),
      node('pre',typeof content==='string'?content:JSON.stringify(content,null,2),'self-raw-text'));
    return section;
  }));
  $('#self-preview-tools').classList.toggle('hidden',!request?.tools.length);
  $('#composed-tools').textContent=request?.tools.length?JSON.stringify(request.tools,null,2):'';
}

function updatePersonaPreview(){
  if(!selfProfile)return;
  const dirty=$('#persona').dataset.dirty==='true';
  $('#self-preview-draft').classList.toggle('hidden',!dirty);$('#self-rules-draft-dot').classList.toggle('hidden',!dirty);
  renderSelfMood();
}

let moodRefreshSignature='',moodRefreshRequest=0;
function refreshSelfMood(state){
  const signature=JSON.stringify([state.emotion_label,state.behavior?.tone,state.automatic_mood_history,state.last_change,state.emotion_day_started_at]);
  if(signature===moodRefreshSignature)return;
  moodRefreshSignature=signature;
  const request=++moodRefreshRequest;
  api('/self').then(profile=>{if(request!==moodRefreshRequest||!selfProfile)return;selfProfile={...selfProfile,mood:profile.mood,prompt_previews:profile.prompt_previews};renderSelfMood();}).catch(()=>{if(request===moodRefreshRequest)moodRefreshSignature='';});
}
function renderSelfMood(){
  const {mood} = selfProfile;
  const history = mood.history ?? [];
  const expressions = mood.self_emotions ?? [];
  renderComposedPrompt();
  $('#self-mood-label').textContent=mood.label;
  $('#self-mood-history-guidance').textContent=mood.history_guidance;
  const expressionList=$('#self-emotion-history');expressionList.replaceChildren();
  if(expressions.length){
    const entries=node('ul');
    for(const entry of expressions){
      const row=node('li'),time=node('time',date(entry.time));time.dateTime=entry.time;
      row.append(time,node('strong',entry.emotion==='happy'?'开心':'不开心'),node('span',entry.reason));entries.append(row);
    }
    expressionList.append(entries);
  }else expressionList.append(node('p','暂无对自己的情绪表达记录。','muted'));
  $('#self-emotion-day').textContent=mood.day_started_at?'本次睡醒：'+date(mood.day_started_at)+' · 以下按时间顺序展示':'本次醒来后的自动变化，按时间顺序展示';
  const list=$('#self-mood-history');
  list.replaceChildren();
  if(history.length){
    const entries=node('ul');
    for(const entry of history){
      const row=node('li'),time=node('time',date(entry.time));
      time.dateTime=entry.time;
      row.append(time,node('strong',entry.direction),node('span',entry.reason));
      entries.append(row);
    }
    list.append(entries);
  }else list.append(node('p','本次睡醒后暂无自动情绪变化。','muted'));
  $('#self-mood-tiers').replaceChildren(...mood.tiers.map((tier,index)=>{
    const row=node('div',null,'self-mood-tier'),term=node('dt');
    const next=mood.tiers[index+1];
    const range=next?`${tier.minimum} 至不足 ${next.minimum}`:`${tier.minimum}–100`;
    term.append(node('strong',tier.label),node('small',range,'muted'));
    const guidance=node('dd',tier.guidance);
    if(tier.label===mood.label){row.setAttribute('aria-current','true');guidance.id='self-mood-guidance';}
    row.append(term,guidance);
    return row;
  }));
  $('#self-affinity-tiers').replaceChildren(...mood.affinity_tiers.map(tier=>{
    const row=node('div',null,'self-mood-tier');
    row.append(node('dt',`${tier.minimum}～${tier.maximum}`),node('dd',tier.guidance));
    return row;
  }));
}

async function loadSelfEvents(request=selfRequest){
  const eventRequest=++selfEventRequest,offset=selfEventsOffset;
  $('#self-event-previous').disabled=true;$('#self-event-next').disabled=true;
  const result=await api('/self/events?'+new URLSearchParams({limit:'10',offset:String(offset)}));
  if(request!==selfRequest||eventRequest!==selfEventRequest||activeView!=='self')return;
  if(result.total&&selfEventsOffset>=result.total){selfEventsOffset=Math.floor((result.total-1)/10)*10;return loadSelfEvents(request);}
  const root=$('#self-event-body');root.replaceChildren();
  for(const memory of result.items){
    const row=node('tr');row.dataset.memoryId=memory.id;
    const body=node('td',null,'content');body.append(button(readable(memory.content),()=>openPersonEvent(selfProfile.person,memory),'memory-open'));
    const peopleCell=node('td',null,'cell-name');
    for(const id of memory.subject_id)peopleCell.append(button(nameOf(id),async()=>{if(id===selfProfile.person_id)return;await changeView('people');focusPerson(id);},'text-button event-person-link'));
    const controls=node('td',null,'cell-tools');controls.append(memoryAction('编辑',()=>openPersonEvent(selfProfile.person,memory)),memoryAction('删除',()=>deleteMemory(memory,selfProfile.person_id),'danger'));
    row.append(node('td',memory.occurred_at||'待补充','cell-time'),body,peopleCell,node('td',eventAccessLabel(memory),'cell-event-access'),controls);root.append(row);
  }
  $('#self-event-total').textContent=String(result.total);
  $('#self-event-count').textContent=result.total?`${selfEventsOffset+1}–${selfEventsOffset+result.items.length} / 共 ${result.total} 条`:'共 0 条';
  $('#self-events-empty').classList.toggle('hidden',result.total>0);
  $('#self-event-previous').disabled=selfEventsOffset===0;
  $('#self-event-next').disabled=selfEventsOffset+10>=result.total;
}

async function loadPeople() {
  [people,relationships]=await Promise.all([api('/people'),api('/relationships')]);people=sortPeople(people);
  $('#count-people').textContent=visiblePeople().length;
  if(activeView==='self')await loadSelf();else renderPeople();
}
function readable(text) {
  text=text.replace(/\{\{person:(person-[0-9a-f]{12})\}\}/g,(_,ref)=>{const p=people.find(p=>p.ref===ref||p.legacy_refs?.includes(ref));return p?nameOf(p.id):'未命名人物';});
  for(const person of people) if(person.names.length) for(const item of person.identities) text=text.replaceAll((item.platform==='qq'?'QQ':'')+item.external_id,nameOf(person.id));
  return text;
}
function relationSentence(relation) {
  const a=nameOf(relation.subject_id),b=nameOf(relation.object_id);
  const sentence={mother_of:`${a} 是 ${b} 的妈妈`,father_of:`${a} 是 ${b} 的爸爸`,created_by:`${a} 由 ${b} 创造`,social_calls_as:`${a} 对 ${b} 的专属称呼`,partner_of:`${a} 与 ${b} 是伴侣（恋爱中）`,spouse_of:`${a} 与 ${b} 是配偶（已婚）`,maternal_grandmother_of:`${a} 是 ${b} 的姥姥`,maternal_grandfather_of:`${a} 是 ${b} 的姥爷`,elder_sister_of:`${a} 是 ${b} 的姐姐`,real_family_role_of:`${a} 与 ${b} 有现实亲属关系`,owns_pet:`${a} 饲养 ${b}（宠物）`,coworker_of:`${a} 与 ${b} 是同事`,primary_school_classmate_of:`${a} 与 ${b} 是小学同学`,university_classmate_of:`${a} 与 ${b} 是大学同学`,university_roommate_of:`${a} 与 ${b} 是大学室友`,friend_of:`${a} 与 ${b} 是朋友`,game_partner_of:`${a} 与 ${b} 是游戏 CP`,close_friend_of:`${a} 与 ${b} 是闺蜜`}[relation.predicate] || `${a} → ${relation.predicate} → ${b}`;
  if(!relation.text)return relation.predicate==='social_calls_as'?sentence+'（未填写）':sentence;
  const address=`${a} 称 ${b} 为“${relation.text}”`;
  return relation.predicate==='social_calls_as'?address:sentence+'；'+address;
}
function personRelationSentence(relation,personId) {
  const outgoing=relation.subject_id===personId;
  const peer=nameOf(outgoing?relation.object_id:relation.subject_id);
  const symmetric={partner_of:`与 ${peer} 是伴侣（恋爱中）`,spouse_of:`与 ${peer} 是配偶（已婚）`,
    real_family_role_of:`与 ${peer} 有现实亲属关系`,coworker_of:`与 ${peer} 是同事`,
    primary_school_classmate_of:`与 ${peer} 是小学同学`,university_classmate_of:`与 ${peer} 是大学同学`,
    university_roommate_of:`与 ${peer} 是大学室友`,friend_of:`与 ${peer} 是朋友`,
    game_partner_of:`与 ${peer} 是游戏 CP`,close_friend_of:`与 ${peer} 是闺蜜`,
    social_calls_as:`与 ${peer} 有专属称呼关系`};
  const directional={mother_of:[`是 ${peer} 的妈妈`,`是 ${peer} 的孩子`],
    father_of:[`是 ${peer} 的爸爸`,`是 ${peer} 的孩子`],
    maternal_grandmother_of:[`是 ${peer} 的姥姥`,`有姥姥 ${peer}`],
    maternal_grandfather_of:[`是 ${peer} 的姥爷`,`有姥爷 ${peer}`],
    elder_sister_of:[`是 ${peer} 的姐姐`,`有姐姐 ${peer}`],
    created_by:[`由 ${peer} 创造`,`创造了 ${peer}`],
    owns_pet:[`饲养 ${peer}（宠物）`,`是 ${peer} 饲养的宠物`]};
  const sentence=symmetric[relation.predicate] || directional[relation.predicate]?.[outgoing?0:1] || `与 ${peer} 存在 ${relation.predicate} 关系`;
  if(!relation.text)return relation.predicate==='social_calls_as'?(outgoing?`对 ${peer} 的专属称呼（未填写）`:`有来自 ${peer} 的专属称呼（未填写）`):sentence;
  const address=outgoing?`称 ${peer} 为“${relation.text}”`:`被 ${peer} 称为“${relation.text}”`;
  return relation.predicate==='social_calls_as'?address:sentence+'（'+address+'）';
}
let qqGroups=[],qqPermissionGroups=[],qqGroupFilter='',currentQQGroup=null,qqGroupRequest=0,qqInitiativeDefault=2;
function rememberChannelLabels(channels){
  for(const channel of channels||[]){
    if(!channel.name)continue;
    const id=channel.platform==='onebot'&&channel.kind==='group'?'onebot:group:'+channel.id:channel.id;
    const platform={onebot:'QQ',wechat:'微信',qqofficial:'QQBot'}[channel.platform]||'';
    channelLabels.set(id,(platform?platform+' · ':'')+channel.name);
  }
}
async function loadQQGroups(){
  const request=++qqGroupRequest,result=await api('/conversation-channels');
  if(activeView!=='groups'||request!==qqGroupRequest)return;
  qqGroups=result.items;rememberChannelLabels(qqGroups);qqPermissionGroups=result.permission_groups;qqInitiativeDefault=result.initiative_default;renderQQGroups();
  $('#count-channels').textContent=qqGroups.length;
}
function renderQQGroups(){
  const filters=$('#qq-group-filters');filters.replaceChildren();
  const belongs=(g,value)=>!value||(value==='__none'?!g.permission_group:g.permission_group===value);
  for(const [value,label] of [['','全部'],...qqPermissionGroups.map(g=>[g,g]),['__none','未分组']]){
    const b=button(label+' · '+qqGroups.filter(g=>belongs(g,value)).length,()=>{qqGroupFilter=value;renderQQGroups();});
    b.dataset.qqGroup=value;b.setAttribute('aria-pressed',String(qqGroupFilter===value));filters.append(b);
  }
  const rows=qqGroups.filter(g=>belongs(g,qqGroupFilter));$('#qq-group-body').replaceChildren();
  for(const group of rows){
    const row=node('tr');row.dataset.qqGroupId=group.id;
    const members=node('td',null,'channel-members-cell');
    if(group.members.items.length){
      const names=node('div',null,'channel-member-names');
      for(const member of group.members.items)names.append(channelMemberName(member));
      members.append(names);
    }else if(group.members.count){
      members.append(button(`${group.members.count} 位成员`,()=>openChannelMembers(group),'quiet'));
    }else members.textContent='—';
    row.append(node('td',group.name||'未填写名称'),node('td',group.modality==='realtime_voice'?'实时语音':'文字聊天'),node('td',group.id.replace(/^(wechat:group:|onebot:private:)/,'')),members,node('td',group.permission_group||'未分组'),
      node('td',group.overview||'—','qq-group-overview'),
      node('td',group.speaker_info_mode==='members'?'全部群组成员':'仅发言人'),
      node('td',group.initiative_limit===0?'已关闭':`${group.initiative_used} / ${group.initiative_limit}`));
    const actions=node('td');
    if(group.modality==='realtime_voice'){
      const link=node('a','打开语音测试');link.href='/voice';actions.append(link);
    }else actions.append(button('编辑',()=>openQQGroup(group),'quiet'));
    row.append(actions);$('#qq-group-body').append(row);
  }
  $('#qq-group-empty').classList.toggle('hidden',rows.length>0);
  $('#qq-group-empty').textContent=qqGroups.length?'该权限组下暂无频道。':'暂无频道。点击“同步 Bot 群列表”获取已加入的群，也可手动添加。';
}
function channelMemberName(member,dialog=null){
  if(!member.person_id)return node('span',dialog?'未绑定人物':member.external_id,'hint');
  return button(member.name||'未命名人物',async()=>{
    dialog?.close();
    await changeView('people');
    if(activeView==='people')focusPerson(member.person_id);
  },'quiet');
}
let channelMembersRequest=0;
async function openChannelMembers(group){
  const request=++channelMembersRequest;
  const dialog=$('#channel-members-dialog'),status=$('#channel-members-status');
  const table=$('#channel-members-table'),body=$('#channel-members-body');
  $('#channel-members-title').textContent=group.name||'频道成员';
  $('#channel-member-account').textContent=group.platform==='wechat'?'微信内部标识':'QQ 号';
  body.replaceChildren();table.classList.add('hidden');status.textContent='正在读取成员名单…';
  dialog.showModal();
  try{
    const {items}=await api('/conversation-channels/'+encodeURIComponent(group.id)+'/members');
    if(!dialog.open||request!==channelMembersRequest)return;
    status.textContent=items.length?`已同步 ${items.length} 位成员`:'暂无成员名单，可在频道页点击「同步频道」。';
    for(const member of items){
      const row=node('tr'),person=node('td');
      person.append(channelMemberName(member,dialog));
      row.append(person,node('td',member.external_id||'—'));body.append(row);
    }
    table.classList.toggle('hidden',!items.length);
  }catch(error){if(dialog.open&&request===channelMembersRequest)status.textContent=error.message;}
}
function openQQGroup(group=null){
  currentQQGroup=group;$('#qq-group-form').reset();$('#qq-group-form').dataset.dirty='false';formError('#qq-group-error');
  $('#qq-group-title').textContent=group?'编辑频道':'新增频道';$('#qq-group-id').value=group?.id||'';$('#qq-group-id').readOnly=Boolean(group);$('#qq-group-id').pattern=group?'.*':'[1-9][0-9]{4,11}';$('#qq-group-id').maxLength=group?200:12;
  $('#qq-group-name').value=group?.name||'';$('#qq-group-overview').value=group?.overview||'';
  $('#qq-group-initiative-limit').value=group?.initiative_limit??qqInitiativeDefault;
  $('#qq-group-speaker-mode').value=group?.speaker_info_mode||'speakers';
  const select=$('#qq-group-permission');select.replaceChildren();
  select.required=!group||Boolean(group.permission_group);
  const placeholder=node('option',select.required?'请选择一个权限组':'未分组');placeholder.value='';select.append(placeholder);
  for(const name of qqPermissionGroups){const option=node('option',name);option.value=name;select.append(option);}
  select.value=group?.permission_group||'';$('#qq-group-dialog').showModal();
}
async function saveQQGroup(event){
  event.preventDefault();formError('#qq-group-error');const save=$('#qq-group-form button.primary');save.disabled=true;
  try{
    const body={name:$('#qq-group-name').value,permission_group:$('#qq-group-permission').value||null,
      overview:$('#qq-group-overview').value,initiative_limit:$('#qq-group-initiative-limit').valueAsNumber,speaker_info_mode:$('#qq-group-speaker-mode').value};
    const id=$('#qq-group-id').value;
    if(currentQQGroup)body.version=currentQQGroup.version;else body.id=id;
    const saved=await api(currentQQGroup?'/conversation-channels/'+encodeURIComponent(id):'/qq-groups',{method:currentQQGroup?'PATCH':'POST',body:JSON.stringify(body)});
    $('#qq-group-dialog').close();if(qqGroupFilter&&qqGroupFilter!==saved.permission_group)qqGroupFilter='';
    let notice='频道已保存。';
    if(body.speaker_info_mode==='members'){
      try{const sync=await api('/conversation-channels/sync',{method:'POST',body:'{}'});if(sync.failures?.length)notice+='部分成员名单未同步，可稍后点击“同步频道”。';}
      catch{notice+='成员名单暂未同步，可稍后点击“同步频道”。';}
    }
    await loadQQGroups();toast(notice);
  }catch(error){formError('#qq-group-error',error.message);}finally{save.disabled=false;}
}
$('#sync-qq-groups').onclick=async()=>{
  const button=$('#sync-qq-groups'),status=$('#qq-group-sync-status');button.disabled=true;button.textContent='同步中…';status.textContent='正在同步已连接的 QQ、微信频道…';
  try{const result=await api('/conversation-channels/sync',{method:'POST',body:'{}'});await loadQQGroups();status.textContent=`当前共 ${result.total} 个频道。${result.failures?.length?" 部分同步失败："+result.failures.join("；"):""}`;toast('频道已同步，权限组与概述已保留。');}
  catch(error){status.textContent=error.message;toast(error.message);}
  finally{button.disabled=false;button.textContent='同步频道';}
};
$('#add-qq-group').onclick=()=>openQQGroup();$('#qq-group-form').onsubmit=saveQQGroup;

function personBelongs(person,group){
  const groups=person?.groups||[];
  if(!group)return true;
  if(group==='__none')return groups.length===0;
  return groups.includes(group);
}
function visiblePeople(){
  return people.filter(p=>p.id!==runtimeStatus?.self_id);
}

function renderPeople() {
  const group=selectedPeopleGroup;
  const others=visiblePeople();
  const filtered=others.filter(p=>personBelongs(p,group))
    .sort((a,b)=>(Date.parse(b.updated_at)||0)-(Date.parse(a.updated_at)||0));
  for(const button of $$('#people-groups button')){
    const value=button.dataset.peopleGroup;
    button.setAttribute('aria-pressed',String(value===group));
    button.textContent=(value==='__none'?'未分组':value||'全部')+' · '+others.filter(p=>personBelongs(p,value)).length;
  }
  $('#people-count').textContent=`显示 ${filtered.length} / ${others.length} 位人物 · 最近更新优先`;
  $('#people-grid').replaceChildren(); $('#people-empty').classList.toggle('hidden',filtered.length>0);
  for(const person of filtered) {
    const card=node('article',null,'panel person-card'); card.dataset.personId=person.id;
    const heading=node('div',null,'person-heading'),names=node('div',null,'names');
    names.append(node('h3',nameOf(person.id)));
    if(person.entity_type==='pet')names.append(node('span','宠物','badge'));
    names.append(node('span',`好感度 ${person.affinity ?? 0}/100`,'badge'));
    heading.append(node('div',person.role==='bot'?'🐦':person.entity_type==='pet'?'🐾':nameOf(person.id).slice(0,1),'person-avatar'),names,button('编辑资料',()=>openPerson(person),'quiet'));
    card.append(heading);
    if(person.groups?.length){const tags=node('div',null,'person-group-tags');for(const group of person.groups)tags.append(node('span',group,'badge'));card.append(tags);}
    if(person.names.length>1)card.append(node('p','也叫 '+person.names.slice(1).join('、'),'person-aliases'));
    const approved=(person.records || []).find(r=>!r.deleted_at&&r.status==='approved');
    if(person.summary || approved)card.append(node('p',readable(person.summary || approved.content).replaceAll('<SEP>','\n'),'person-summary content-preview'));
    const accounts=node('details',null,'account-summary'); accounts.append(node('summary',`渠道账号 · ${person.identities.length} 个`));
    for(const item of person.identities)accounts.append(node('p',({qq:'QQ',wechat:'微信',web:'网页'}[item.platform] || item.platform)+'：'+item.external_id));
    if(person.identities.length)card.append(accounts);
    if(!runtimeStatus?.unified_person_profiles)card.append(personRecords(person));
    const priority={mother_of:0,father_of:0,created_by:1,partner_of:2,real_family_role_of:3,social_calls_as:4};
    const related=relationships.filter(r=>r.subject_id===person.id||r.object_id===person.id)
      .sort((a,b)=>Number(!a.active)-Number(!b.active)||(priority[a.predicate]??5)-(priority[b.predicate]??5));
    const section=node('section',null,'person-relations'),subheading=node('div',null,'subheading');
    subheading.append(node('h3','社交关系'+(related.length?' · '+related.length:'')),button('＋ 添加关系',()=>openRelation(null,person.id),'quiet'));section.append(subheading);
    for(const relation of related)section.append(relationItem(relation,person.id));
    card.append(section);
    card.append(personEvents(person));
    const knowledge=overview?.people[person.id]?.categories?.knowledge || 0;
    if(knowledge){const footer=node('div',null,'person-footer');footer.append(button(`相关知识 · ${knowledge}`,()=>viewPersonMemories(person.id,'knowledge'),'text-button'));card.append(footer);}
    $('#people-grid').append(card);
  }
}
function openPersonEvent(person,memory=null){
  openMemory(memory,memory?null:{kind:'long',category:'event',participant_ids:[person.id]});
  eventReturnPerson=person.id;
}
function personEvents(person) {
  const section=node('section',null,'person-events');
  const add=()=>openPersonEvent(person);
  if(!person.event_count){section.append(button('＋ 添加事件',add,'text-button'));return section;}
  const details=node('details');details.open=expandedEvents.has(person.id);
  const summary=node('summary');summary.append(node('span','相关事件'),node('small',person.event_count));details.append(summary);
  const list=node('div',null,'person-event-list');details.append(list);
  let loaded=false;
  const load=async()=>{
    if(loaded||!details.open)return;loaded=true;list.textContent='正在加载…';
    try{
      const result=await api('/people/'+encodeURIComponent(person.id)+'/events?limit=5');
      if(!details.isConnected)return;list.replaceChildren();
      for(const memory of result.items){
        const row=node('div',null,'person-event');row.dataset.eventId=memory.id;
        row.append(button(readable(memory.content),()=>openPersonEvent(person,memory),'memory-open content-preview'));
        const tools=node('div',null,'profile-record-tools');
        tools.append(node('small','发生时间：'+(memory.occurred_at || '待补充'),'hint'));
        if(memory.status&&memory.status!=='approved')tools.append(node('span',statusNames[memory.status],'badge '+memory.status));
        if(memory.visibility==='public')tools.append(node('span','公开','badge public'));
        tools.append(memoryAction('编辑',()=>openPersonEvent(person,memory)),memoryAction('删除',()=>deleteMemory(memory,person.id),'danger'));row.append(tools);list.append(row);
      }
      const actions=node('div',null,'person-event-actions');actions.append(button('＋ 添加事件',add,'text-button'),button('查看全部 '+result.total+' 条',()=>viewPersonMemories(person.id,'event'),'text-button'));list.append(actions);
    }catch(error){loaded=false;list.replaceChildren(node('p',error.message,'form-error'),button('重试',load));}
  };
  details.addEventListener('toggle',()=>{if(!details.isConnected)return;if(details.open)expandedEvents.add(person.id);else expandedEvents.delete(person.id);load();});
  section.append(details);return section;
}
function personRecords(person) {
  const records=person.records || [],active=records.filter(r=>!r.deleted_at),deleted=records.filter(r=>r.deleted_at);
  const add=()=>openMemory(null,{in_profile:true,kind:'long',category:person.entity_type==='pet'?'creature':'person',subject_id:person.id});
  if(!records.length){const empty=node('div',null,'person-records');empty.append(button('＋ 添加资料',add,'text-button'));return empty;}
  const details=node('details',null,'person-records');details.open=expandedProfiles.has(person.id);
  const summary=node('summary');summary.append(node('span','人物资料'),node('small',active.length));
  const pending=active.filter(r=>r.status==='pending').length;
  if(pending)summary.append(node('span','待审 '+pending,'badge pending'));
  details.append(summary);
  details.addEventListener('toggle',()=>{if(details.isConnected){if(details.open)expandedProfiles.add(person.id);else expandedProfiles.delete(person.id);}});
  const list=node('div',null,'profile-record-list');
  const render=record=>{
    const row=node('div',null,'profile-record');row.dataset.recordId=record.id;
    row.append(node('div',readable(record.content),'profile-record-content'));
    const tools=node('div',null,'profile-record-tools');
    if(record.deleted_at)tools.append(node('span','已删除','badge deleted'));
    else if(record.status!=='approved')tools.append(node('span',statusNames[record.status],'badge '+record.status));
    if(record.visibility==='public')tools.append(node('span','公开','badge public'));
    tools.append(memoryAction(record.deleted_at?'查看':record.status==='pending'?'审核':'编辑',()=>openMemory(record)));
    if(!record.deleted_at)tools.append(memoryAction('删除',()=>deleteMemory(record),'danger'));
    row.append(tools);return row;
  };
  for(const record of active)list.append(render(record));
  list.append(button('＋ 添加资料',add,'text-button'));
  if(deleted.length){const old=node('details',null,'deleted-records');old.append(node('summary','已删除 '+deleted.length));for(const record of deleted)old.append(render(record));list.append(old);}
  details.append(list);return details;
}
function relationItem(relation,personId) {
  const row=node('div',null,'relation-item');row.dataset.relationId=relation.id;
  const line=node('div',null,'relation-line');line.append(node('span',personRelationSentence(relation,personId),'relation-sentence'));
  row.append(line);
  if(relation.description)row.append(node('p',readable(relation.description),'relation-description'));
  if(!relation.active)row.append(node('span',(relation.deleted_source?'来源已删除':statusNames[relation.status] || '来源已停用')+'，不参与对话','badge quarantined'));
  const peer=relation.subject_id===personId?relation.object_id:relation.subject_id;
  const controls=node('div',null,'relation-controls');
  const view=button('↗',()=>focusPerson(peer),'peer');view.setAttribute('aria-label','查看 '+nameOf(peer));view.title='查看 '+nameOf(peer);
  controls.append(view,button('编辑',()=>openRelation(relation)),button('删除',()=>deleteRelation(relation),'danger'));row.append(controls);
  return row;
}
function focusPerson(id) {
  if(id===runtimeStatus?.self_id){if(activeView!=='self')changeView('self');return;}
  const person=people.find(p=>p.id===id);
  if(!personBelongs(person,selectedPeopleGroup))selectedPeopleGroup='';
  renderPeople();
  const card=$$('[data-person-id]').find(e=>e.dataset.personId===id);
  if(card){card.scrollIntoView({behavior:'smooth',block:'center'});card.classList.add('highlight');setTimeout(()=>card.classList.remove('highlight'),1800);$('button',card).focus({preventScroll:true});}
}
async function viewPersonMemories(id, category='event') {
  collection='long';setLongPage(category);Object.assign(filters.long,{category,subject_id:id,q:'',status:'',lifecycle:'all',session_id:'',offset:0});await changeView('memories');
}
function accountRow(identity={platform:'qq',external_id:''}) {
  const row=node('div',null,'account-row'),select=node('select'),input=node('input');
  for(const [value,label] of [['qq','QQ'],['wechat','微信'],['web','网页']]){const o=node('option',label);o.value=value;select.append(o);}
  select.value=identity.platform; select.setAttribute('aria-label','账号平台');input.value=identity.external_id;input.maxLength=128;input.required=true;input.setAttribute('aria-label','渠道账号');
  const update=()=>{input.placeholder=select.value==='qq'?'QQ 号码':select.value==='wechat'?'微信 wxid':'网页账号标识';if(select.value==='qq')input.pattern='[0-9]{5,12}';else input.removeAttribute('pattern');};update();select.onchange=update;
  row.append(select,input,button('×',()=>{row.remove();$('#person-form').dataset.dirty='true';},'quiet'));
  $('button',row).setAttribute('aria-label','移除这个渠道账号');$('#person-accounts').append(row);
}
function personAliasRow(value='', after=null) {
  const row=node('div',null,'alias-row'), input=node('input');
  input.value=value;
  input.maxLength=80;
  input.placeholder='输入别名';
  input.setAttribute('aria-label','别名');
  input.setAttribute('aria-describedby','person-alias-hint');
  const markEdited=()=>{$('#person-form').dataset.dirty='true';};
  const remove=button('×',()=>{
    const nearby=row.nextElementSibling || row.previousElementSibling;
    row.remove();
    markEdited();
    (nearby ? $('input',nearby) : $('#add-person-alias')).focus();
  },'quiet');
  remove.setAttribute('aria-label','删除此别名');
  remove.title='删除此别名';
  input.addEventListener('keydown',event=>{
    if(event.key!=='Enter' || event.isComposing || event.keyCode===229)return;
    event.preventDefault();
    if(!input.value.trim())return;
    const next=row.nextElementSibling;
    if(next){$('input',next).focus();return;}
    $('input',personAliasRow('',row)).focus();
  });
  input.addEventListener('paste',event=>{
    const text=event.clipboardData?.getData('text') || '';
    if(!/[\r\n]/.test(text))return;
    const aliases=text.split(/\r\n|\r|\n/).map(name=>name.trim()).filter(Boolean);
    if(!aliases.length)return;
    event.preventDefault();
    let last=row;
    if(!input.value.trim() || (input.selectionStart===0 && input.selectionEnd===input.value.length)){
      input.value=aliases.shift();
    }
    for(const alias of aliases)last=personAliasRow(alias,last);
    markEdited();
    $('input',last).focus();
  });
  row.append(input,remove);
  if(after)after.after(row);else $('#person-aliases').append(row);
  return row;
}
function openPerson(person=null) {
  currentPerson=person;$('#person-form').reset();$('#person-form').dataset.dirty='false';formError('#person-error');
  $('#person-title').textContent=person?'编辑人物资料':'新增人物';$('#person-name').value=person?.names[0] || '';
  $('#person-aliases').replaceChildren();
  for(const alias of person?.names.slice(1) || [])personAliasRow(alias);
  if(!$('#person-aliases').childElementCount)personAliasRow();
  $('#person-type').value=person?.entity_type || 'person';
  const isSelf=Boolean(person&&person.id===runtimeStatus?.self_id);
  if(isSelf)$('#person-title').textContent='编辑本体资料';
  $('#person-type').disabled=isSelf||person?.role==='owner';
  $('#person-affinity').closest('label').classList.toggle('hidden',isSelf);
  for(const input of $$('#person-groups input'))input.checked=(person?.groups||[]).includes(input.value);
  $('#person-summary').value=readable(person?.summary || '');
  const affinityInput = $('#person-affinity');
  affinityInput.value = person?.affinity ?? affinityInput.defaultValue;
  $('#person-groups').classList.toggle('hidden',isSelf);
  $('#person-groups input[value="管理员组"]').disabled=isSelf||person?.role==='owner';
  $('#person-accounts').replaceChildren();for(const item of person?.identities || [])accountRow(item);$('#person-dialog').showModal();
}
async function savePerson(event) {
  event.preventDefault();formError('#person-error');const save=$('button.primary',$('#person-form'));save.disabled=true;
  try {
    const names=[...new Set([$('#person-name'),...$$('#person-aliases input')].map(input=>input.value.trim()).filter(Boolean))];
    if(names.length>50)throw new Error('常用名和别名合计最多 50 个。');
    if(names.some(name=>[...name].length>80))throw new Error('每个名称最多 80 个字符。');
    const identities=$$('.account-row',$('#person-accounts')).map(row=>({platform:$('select',row).value,external_id:$('input',row).value.trim()}));
    if(new Set(identities.map(i=>i.platform+':'+i.external_id)).size!==identities.length)throw new Error('同一个渠道账号不需要重复绑定。');
    const body={groups:$$('#person-groups input:checked').map(i=>i.value),names,entity_type:$('#person-type').value,summary:$('#person-summary').value,affinity:Number($('#person-affinity').value),identities};
    if(currentPerson)body.etag=currentPerson.etag;
    const person=await api('/people'+(currentPerson?'/'+encodeURIComponent(currentPerson.id):''),{method:currentPerson?'PATCH':'POST',body:JSON.stringify(body)});
    $('#person-dialog').close();await loadPeople();toast('人物资料已保存。');focusPerson(person.id);
  }catch(error){formError('#person-error',error.message);}finally{save.disabled=false;}
}
function relationType() { return $('#relation-type').value==='__custom'?$('#relation-custom').value:$('#relation-type').value; }
function previewRelation() {
  const custom=$('#relation-type').value==='__custom';$('#custom-relation-field').classList.toggle('hidden',!custom);$('#relation-custom').required=custom;
  $('#relation-preview').textContent=$('#relation-subject').value&&$('#relation-object').value?relationSentence({subject_id:$('#relation-subject').value,object_id:$('#relation-object').value,predicate:relationType(),text:$('#relation-text').value.trim()}):'选择两个人物后，这里会显示关系的方向。';
}
function openRelation(relation=null,subject='',object='') {
  currentRelation=relation;$('#relation-form').reset();$('#relation-form').dataset.dirty='false';formError('#relation-error');
  $('#relation-title').textContent=relation?'编辑社交关系':'添加社交关系';fillPeople($('#relation-subject'),'选择人物',relation?.subject_id || subject);fillPeople($('#relation-object'),'选择人物',relation?.object_id || object);
  const type=relation?.predicate || 'social_calls_as';const known=[...$('#relation-type').options].some(o=>o.value===type);
  $('#relation-type').value=known?type:'__custom';$('#relation-custom').value=known?'':type;
  $('#relation-text').value=relation?.text || '';
  previewRelation();$('#relation-dialog').showModal();
}
async function saveRelation(event) {
  event.preventDefault();formError('#relation-error');const save=$('button.primary',$('#relation-form'));save.disabled=true;
  try {
    const body={subject_id:$('#relation-subject').value,object_id:$('#relation-object').value,predicate:relationType(),text:$('#relation-text').value};
    if(body.subject_id===body.object_id)throw new Error('请选择两个不同的人物。');
    if(currentRelation)body.version=currentRelation.version;
    await api('/relationships'+(currentRelation?'/'+encodeURIComponent(currentRelation.id):''),{method:currentRelation?'PATCH':'POST',body:JSON.stringify(body)});
    $('#relation-dialog').close();await loadPeople();toast('关系已保存，并已显示在两个人物下。');
  }catch(error){formError('#relation-error',error.message);}finally{save.disabled=false;}
}
async function deleteRelation(relation) {
  if(!await confirmAction('删除这条关系？','关系会从相关人物下移除，相关事件和历史记录保留。',relationSentence(relation)))return;
  try{await api(`/relationships/${encodeURIComponent(relation.id)}?version=${relation.version}`,{method:'DELETE',body:'{}'});await Promise.all([loadPeople(),loadOverview()]);toast('关系已删除。');}catch(error){toast(error.message);}
}
function renderState(state) {
  $('#mood').textContent=state.emotion_label || '平静';
  $('#home-presence').textContent=state.activity.kind==='sleep'?'正在休息':'此刻的 Phoeyain';
  $('#state-activity').textContent=state.activity.kind==='sleep'
    ? '预计 '+date(state.activity.wake_at)+' 醒来' : '醒着';
  $('#state-needs').textContent=state.last_change?.reason || '暂无新的状态变化';
  $('#initiative-status').textContent=`本周期主动发言尝试 ${state.chat?.initiatives ?? 0} 次 · 长期整理完成时换期`;
  if(selfProfile?.mood&&activeView==='self')refreshSelfMood(state);
  $('#meters').replaceChildren();
  for(const [key,label] of Object.entries({pleasure:'愉悦度',curiosity:'探索欲'})){
    const row=node('div',null,'meter'),track=node('div',null,'track'),fill=node('div',null,'fill');const value=Math.max(0,Math.min(100,state.emotion[key]));fill.style.width=value+'%';row.dataset.level=(key==='sleepiness'?value>70:value<30)?'low':'normal';track.setAttribute('role','meter');track.setAttribute('aria-label',label);track.setAttribute('aria-valuemin','0');track.setAttribute('aria-valuemax','100');track.setAttribute('aria-valuenow',String(Math.round(value))); track.append(fill);row.append(node('span',label),track,node('span',Math.round(state.emotion[key])));$('#meters').append(row);
  }
}
async function loadState(){renderState(await api('/state'));}
function connectState(){if(socket)socket.close();socket=new WebSocket(`${location.protocol==='https:'?'wss':'ws'}://${location.host}/pet/ws`);socket.onmessage=event=>{const message=JSON.parse(event.data);if(message.type==='pet.state')renderState(message.state);};}
async function closeEditor(id) {
  const dialog=$('#'+id),form=$('form',dialog);
  if(form?.dataset.dirty==='true'&&!await confirmAction('放弃尚未保存的修改？','关闭后，这次编辑的内容不会保存。','已保存的数据不会改变。','放弃修改'))return;
  dialog.close();
}
function wireTabKeyboard(container){container.addEventListener('keydown',event=>{if(!['ArrowLeft','ArrowRight','Home','End'].includes(event.key))return;const tabs=$$('button',container),index=tabs.indexOf(document.activeElement);if(index<0)return;event.preventDefault();const target=event.key==='Home'?0:event.key==='End'?tabs.length-1:(index+(event.key==='ArrowRight'?1:-1)+tabs.length)%tabs.length;tabs[target].click();$('button[aria-selected="true"]',container)?.focus();});}

function setNavigationOpen(open){
  $('.sidebar').classList.toggle('navigation-open',open);
  $('#navigation-toggle').setAttribute('aria-expanded',String(open));
  $('#navigation-toggle').setAttribute('aria-label',open?'关闭导航':'打开导航');
  $('#navigation-scrim').classList.toggle('hidden',!open);
}
$('#navigation-toggle').onclick=()=>setNavigationOpen($('#navigation-toggle').getAttribute('aria-expanded')!=='true');
$('#navigation-scrim').onclick=()=>setNavigationOpen(false);
document.addEventListener('keydown',event=>{if(event.key==='Escape'&&$('#navigation-toggle').getAttribute('aria-expanded')==='true'){setNavigationOpen(false);$('#navigation-toggle').focus();}});

// Local vector icons share a single stroke weight and stay crisp at small sizes.
const navigationIcons={
  avatar:'M3 10l9-7 9 7v10a1 1 0 0 1-1 1h-5v-7H9v7H4a1 1 0 0 1-1-1V10',
  self:'M12 3a9 9 0 1 0 9 9M12 3v9h9M8 16h.01M8 9h.01M16 16h.01',
  groups:'M4 4h16v12H9l-5 4V4M8 8h8M8 12h5',
  people:'M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2M9 11a4 4 0 1 0 0-8 4 4 0 0 0 0 8M22 21v-2a4 4 0 0 0-3-3.87M16 3.13a4 4 0 0 1 0 7.75',
  event:'M7 3v4M17 3v4M4 10h16M4 5h16v16H4V5M8 14h3M8 17h7',
  knowledge:'M3 4h7l2 2 2-2h7v16h-7l-2 2-2-2H3V4M12 6v16',
  emotions:'M20.8 4.6a5.5 5.5 0 0 0-7.8 0L12 5.7l-1.1-1.1a5.5 5.5 0 0 0-7.8 7.8L12 21l8.8-8.6a5.5 5.5 0 0 0 0-7.8',
  conversations:'M21 11.5a8.4 8.4 0 0 1-.9 3.8 8.5 8.5 0 0 1-7.6 4.7 8.4 8.4 0 0 1-3.8-.9L3 21l1.9-5.7A8.4 8.4 0 0 1 4 11.5a8.5 8.5 0 0 1 4.7-7.6A8.4 8.4 0 0 1 12.5 3H13a8.5 8.5 0 0 1 8 8v.5',
  notebook:'M7 3h13v18H7a3 3 0 0 1-3-3V6a3 3 0 0 1 3-3M7 3v18M11 8h5M11 12h5',
  behavior:'M8 6h13M8 12h13M8 18h13M3 6h.01M3 12h.01M3 18h.01'
};
for(const item of $$('.sidebar nav [data-view]')){
  item.setAttribute('aria-label',$('.nav-label',item).textContent);
  item.title=$('.nav-label',item).textContent;
  const icon=$('.nav-icon',item),path=navigationIcons[item.dataset.category||item.dataset.view];
  if(icon&&path){const svg=document.createElementNS('http://www.w3.org/2000/svg','svg'),shape=document.createElementNS(svg.namespaceURI,'path');svg.setAttribute('viewBox','0 0 24 24');svg.setAttribute('aria-hidden','true');shape.setAttribute('d',path);svg.append(shape);icon.replaceChildren(svg);}
}

$('#login-form').onsubmit=async event=>{event.preventDefault();formError('#login-error');try{await api('/login',{method:'POST',body:JSON.stringify({token:$('#token').value})});$('#token').value='';await load();}catch(error){formError('#login-error',error.message);}};
$$('.sidebar nav [data-view]').forEach(b=>b.onclick=()=>changeView(b.dataset.view,b.dataset.collection || collection,b.dataset.category));
['memory-person','memory-date-from','memory-date-to','memory-status','memory-lifecycle','memory-session'].forEach(id=>$('#'+id).onchange=()=>{clearTimeout(searchTimer);captureFilters();renderCategories();loadMemories();});
$('#pending-filter').onclick=()=>{const f=filters[collection];f.status=f.status==='pending'?'':'pending';f.offset=0;selectCollection(collection);};
document.addEventListener('click',event=>{if(!$('#memory-filters').contains(event.target))$('#memory-filters').open=false;});
$('#memory-filters').addEventListener('keydown',event=>{if(event.key==='Escape'){event.preventDefault();$('#memory-filters').open=false;$('#memory-filters summary').focus();}});
$('#memory-search').oninput=()=>{captureFilters();clearTimeout(searchTimer);searchTimer=setTimeout(loadMemories,220);};
$('#clear-memory-filters').onclick=resetFilters;
$('#previous').onclick=()=>{filters[collection].offset=Math.max(0,filters[collection].offset-pageSize);loadMemories();};
$('#next').onclick=()=>{filters[collection].offset+=pageSize;loadMemories();};
$('#add-memory').onclick=()=>openMemory(null,collection==='short'?{kind:'short',category:'temporary'}:null);
$('#memory-form').onsubmit=saveMemory;$('#edit-visibility').onchange=updateSessionField;$('#event-public').onchange=updateEventFields;
$('#edit-category').addEventListener('change',updateEventFields);
$('#add-participant').addEventListener('change',()=>{if($('#add-participant').value)selectedParticipants.add($('#add-participant').value);updateEventFields();});
$('#load-revisions').onclick=async()=>{if(!currentMemory)return;try{const revisions=await api(`/memories/${currentMemory.id}/revisions`);$('#revision-list').replaceChildren();for(const revision of revisions){const snapshot=JSON.parse(revision.snapshot_json);$('#revision-list').append(node('p',`版本 ${revision.version} · ${{create:'新建',update:'修改',delete:'删除',normalize:'格式规范化',organize:'资料整理'}[revision.operation] || revision.operation} · ${date(revision.created_at)}`,'hint'),node('pre',snapshot.content));if(snapshot.category==='event'&&snapshot.participant_ids)$('#revision-list').append(node('p','关联人物：'+(snapshot.participant_ids.map(nameOf).join('、') || '无'),'hint'));}}catch(error){formError('#memory-error',error.message);}};
for(const button of $$('#people-groups button'))button.onclick=()=>{selectedPeopleGroup=button.dataset.peopleGroup;renderPeople();};
$('#add-person').onclick=()=>openPerson();$('#add-account').onclick=()=>{accountRow();$('#person-form').dataset.dirty='true';};$('#person-form').onsubmit=savePerson;
$('#add-person-alias').onclick=()=>{
  const empty=$$('#person-aliases input').find(input=>!input.value.trim());
  (empty || $('input',personAliasRow())).focus();
};
$('#relation-form').onsubmit=saveRelation;
['relation-subject','relation-object','relation-type','relation-custom','relation-text'].forEach(id=>$('#'+id).oninput=previewRelation);
$('#swap-relation').onclick=()=>{const old=$('#relation-subject').value;$('#relation-subject').value=$('#relation-object').value;$('#relation-object').value=old;$('#relation-form').dataset.dirty='true';previewRelation();};
$$('[data-close]').forEach(b=>b.onclick=()=>closeEditor(b.dataset.close));
for(const id of ['memory-dialog','person-dialog','relation-dialog','qq-group-dialog']){const dialog=$('#'+id);dialog.addEventListener('cancel',event=>{event.preventDefault();closeEditor(id);});$('form',dialog).addEventListener('input',()=>{$('form',dialog).dataset.dirty='true';});}
$('#confirm-accept').onclick=()=>resolveConfirm(true);$('#confirm-cancel').onclick=()=>resolveConfirm(false);$('#confirm-dialog').addEventListener('cancel',event=>{event.preventDefault();resolveConfirm(false);});
$('#refresh').onclick=async()=>{const b=$('#refresh');b.disabled=true;try{people=sortPeople(await api('/people'));await Promise.all([loadOverview(),loadStatus()]);await changeView(activeView);toast('已刷新。');}catch(error){toast(error.message);}finally{b.disabled=false;}};
$('#rebuild').onclick=async()=>{const b=$('#rebuild');rebuildingIndex=true;b.disabled=true;b.querySelector('.maintenance-label').textContent='正在重建…';renderIndexHealth();try{const result=await api('/maintenance/rebuild',{method:'POST',body:'{}'});await Promise.all([loadOverview(),loadStatus()]);toast(`索引重建完成：${result.indexed} 条索引，${result.expired} 条短期记忆已过期。备份已保存。`);}catch(error){toast(error.message);}finally{b.disabled=false;b.querySelector('.maintenance-label').textContent='重建记忆索引';rebuildingIndex=false;renderIndexHealth();}};
$('#persona').oninput=()=>{$('#persona').dataset.dirty='true';$('#persona-save-status').textContent='有未保存的修改。';$('#save-persona').disabled=selfRuleSaving;updatePersonaPreview();};
$('#save-persona').onclick=async()=>{if(selfRuleSaving)return;const b=$('#save-persona'),value=$('#persona').value;selfRuleSaving=true;b.disabled=true;$('#cancel-persona').disabled=true;try{const result=await api('/profile',{method:'PUT',body:JSON.stringify({rules:value,rules_etag:$('#persona').dataset.etag})});$('#persona').dataset.etag=result.rules_etag;selfProfile={...selfProfile,...result};if($('#persona').value===value){$('#persona').dataset.dirty='false';$('#persona-save-status').textContent='已保存。';setSelfRuleEditing(false);}if(activeView==='self')await loadSelf();toast('行为规则已保存。');}catch(error){$('#persona-save-status').textContent=error.message;toast(error.message);}finally{selfRuleSaving=false;b.disabled=$('#persona').dataset.dirty!=='true';$('#cancel-persona').disabled=false;}};
$('#edit-persona').onclick=()=>{setSelfRuleEditing(true);$('#persona').focus();};
$('#cancel-persona').onclick=async()=>{if($('#persona').dataset.dirty==='true'&&!await confirmAction('放弃规则修改？','未保存的规则草稿会被丢弃，已保存的规则保持原样。','','放弃修改'))return;try{const latest=await api('/profile');selfProfile={...selfProfile,...latest};$('#persona').value=latest.rules;$('#persona').dataset.etag=latest.rules_etag;$('#persona').dataset.dirty='false';$('#persona-save-status').textContent='';setSelfRuleEditing(false);updatePersonaPreview();}catch(error){$('#persona-save-status').textContent=error.message;toast(error.message);}};
for(const tab of $$('#self-tabs [data-self-section]'))tab.onclick=()=>setSelfSection(tab.dataset.selfSection);
$('#self-preview-scene').onchange=event=>{selfPreviewScene=event.target.value;renderComposedPrompt();};
$('#self-preview-request').onchange=event=>{selfPreviewRequest=event.target.value;renderComposedPrompt();};
wireTabKeyboard($('#self-tabs'));
document.addEventListener('click',event=>{for(const menu of $$('#self-relations details[open]'))if(!menu.contains(event.target))menu.open=false;});
$('#self-event-previous').onclick=()=>{selfEventsOffset=Math.max(0,selfEventsOffset-10);loadSelfEvents().catch(e=>toast(e.message));};
$('#self-event-next').onclick=()=>{selfEventsOffset+=10;loadSelfEvents().catch(e=>toast(e.message));};

$('#logout').onclick=async()=>{try{await api('/logout',{method:'POST',body:'{}'});showLogin();}catch(error){toast(error.message);}};
wireTabKeyboard($('#category-tabs'));
$('#self-tool-directory').open=!matchMedia('(max-width: 640px)').matches;
readHash();load();

function renderIndexHealth(){
  const el=$('#index-health'),health=runtimeStatus?.index_health;
  el.dataset.state=rebuildingIndex?'running':!health?'unknown':health.needs_rebuild?'stale':'current';
  el.textContent=rebuildingIndex?'正在重建索引…':!health?'索引状态暂不可用':health.needs_rebuild?'记忆索引需要重建':'记忆索引已是最新';
  el.title=health?`有效记忆 ${health.eligible} 条 · 索引 ${health.indexed} 条 · 缺失或内容变更 ${health.missing} 条 · 失效 ${health.stale} 条 · 重复 ${health.duplicates} 条`:'刷新页面以重新检查';
  $('#rebuild').classList.toggle('primary',Boolean(health?.needs_rebuild));
}
setInterval(()=>{if(!document.hidden&&!$('#app').classList.contains('hidden'))loadStatus().catch(()=>{runtimeStatus=null;renderIndexHealth();renderConnections();});},30000);
