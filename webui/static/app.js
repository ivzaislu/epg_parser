'use strict';
const $=id=>document.getElementById(id);
const fmt=n=>Number(n||0).toLocaleString('ru-RU');
const size=n=>n>=1024**3?(n/1024**3).toFixed(1)+' ГиБ':(n/1024**2).toFixed(1)+' МиБ';
const el=(tag,text,cls)=>{const e=document.createElement(tag);if(text!==undefined)e.textContent=text;if(cls)e.className=cls;return e};
const titles={overview:'Обзор',sources:'Источники',channels:'Телеканалы',picons:'Пиконы',guide:'Телепрограмма',queue:'Очередь сбора',logs:'Журнал',export:'Выдача EPG',settings:'Настройки',system:'Система'};
let currentPage='overview', channelData=[], sourceData=[], status={}, guideRequest=0, refreshing=false;
let exportSelectionData=null,exportDraft={},exportDirty=false,exportSelectionBusy=false;
let libraryData=[],librarySeq=0,editingChannel=null,channelEditorBusy=false;
const channelSelection=new Set();let editingPriority=[],mergeDraft=[],mergeBusy=false;
let duplicateData=null,duplicateBusy=false,duplicateResolved=0,duplicateQuery='';
let dashboardConnected=false,lastDashboard=null;
// UI state helpers; the page window is independent of the full filtered dataset.
const listPages=new Map();
function pageWindow(rows,state){
    const size=[25,50,100].includes(state.size)?state.size:50;
    const pages=Math.max(1,Math.ceil(rows.length/size));
    const page=Math.min(pages-1,Math.max(0,state.page||0));
    return {size,pages,page,start:page*size,end:Math.min(rows.length,(page+1)*size),rows:rows.slice(page*size,(page+1)*size)};
}
function resetListPage(key){const old=listPages.get(key);if(old)old.page=0}
function paginate(key,rows,host,render){
    const state=listPages.get(key)||{page:0,size:50};
    const view=pageWindow(rows,state);state.page=view.page;state.size=view.size;listPages.set(key,state);
    host.replaceChildren();host.className='list-pager';
    const label=el('span',rows.length?fmt(view.start+1)+'–'+fmt(view.end)+' из '+fmt(rows.length):'0 записей','muted');label.setAttribute('aria-live','polite');host.append(label);
    const controls=el('div',undefined,'pager-controls');
    const size=el('select');size.setAttribute('aria-label','Строк на странице');
    for(const n of [25,50,100])size.append(option(String(n),String(n)));
    size.value=String(view.size);size.onchange=()=>{state.size=Number(size.value);state.page=0;render()};
    const prev=el('button','←','secondary'),next=el('button','→','secondary');prev.type=next.type='button';prev.setAttribute('aria-label','Предыдущая страница');next.setAttribute('aria-label','Следующая страница');
    prev.disabled=view.page===0;next.disabled=view.page>=view.pages-1;
    prev.onclick=()=>{state.page--;render()};next.onclick=()=>{state.page++;render()};
    controls.append(el('span','На странице','muted'),size,prev,el('span',(view.page+1)+' / '+view.pages),next);host.append(controls);
    return view.rows;
}
const sectionTabs=new Map();
function initFoldPanels(){
    const parents=new Map();
    for(const fold of document.querySelectorAll('details.fold-panel[id^="fold-"]')){
        const parent=fold.parentElement;
        if(!parents.has(parent))parents.set(parent,[]);
        parents.get(parent).push(fold);
    }
    for(const [parent,folds] of parents){
        const nav=el('div',undefined,'workspace-tabs section-tabs');
        nav.setAttribute('aria-label','Разделы страницы');
        const entries=folds.map(fold=>{
            const summary=fold.querySelector(':scope > summary'),heading=el('h2');
            const title=summary.firstChild?.textContent.trim()||summary.textContent.trim();
            while(summary.firstChild)heading.append(summary.firstChild);
            const panel=el('section',undefined,'panel workspace-panel section-panel');
            panel.id=fold.id;panel.append(heading);
            const body=fold.querySelector(':scope > .fold-body');
            if(body)while(body.firstChild)panel.append(body.firstChild);
            fold.replaceWith(panel);
            const button=el('button',title,'secondary');button.type='button';
            button.setAttribute('aria-controls',panel.id);nav.append(button);
            return {panel,button};
        });
        function select(id){
            for(const {panel,button} of entries){
                panel.hidden=panel.id!==id;
                button.setAttribute('aria-pressed',String(panel.id===id));
            }
            try{localStorage.setItem('epg-section:'+entries[0].panel.id,id)}catch{}
        }
        for(const {panel,button} of entries){sectionTabs.set(panel.id,select);button.onclick=()=>select(panel.id)}
        if(entries.length>1)parent.insertBefore(nav,entries[0].panel);
        let selected=entries.find(e=>e.panel.id==='fold-picons')?.panel.id||entries[0].panel.id;
        try{const saved=localStorage.getItem('epg-section:'+entries[0].panel.id);if(entries.some(e=>e.panel.id===saved))selected=saved}catch{}
        select(selected);
    }
}
function openFold(id){if(sectionTabs.has(id))sectionTabs.get(id)(id);else if($(id))$(id).open=true}
function updateFoldToolbar(){$('fold-toolbar').hidden=true}
function rememberDetails(root,attribute){
    return new Set([...root.querySelectorAll('tr['+attribute+'] details[open]')].map(d=>d.closest('tr').getAttribute(attribute)));
}
function restoreDetails(row,key,expanded){const d=row.querySelector('details');if(d&&expanded.has(key))d.open=true}

function feedback(text){$('feedback').textContent=text;$('feedback').hidden=!text}
async function api(url,opts){const r=await fetch(url,opts);if(!r.ok){let msg='HTTP '+r.status;try{msg=(await r.json()).detail||msg}catch{}throw Error(msg)}return r}
async function json(url){return (await api(url)).json()}
function option(value,text){const o=el('option',text);o.value=value;return o}
function options(select,items,all){const old=select.value;select.replaceChildren();if(all)select.append(option('','Все'));for(const item of items)select.append(option(item[0],item[1]));if([...select.options].some(o=>o.value===old))select.value=old}
function page(){const hash=location.hash.slice(1);return hash==='iptv'?'export':Object.hasOwn(titles,hash)?hash:'overview'}
function showPage(){
    const next=page();
    if(currentPage==='channels'&&next!=='channels'&&!$('channel-editor').hidden){
        closeChannelEditor();
        if(!$('channel-editor').hidden){location.hash='channels';return}
    }
    if(currentPage==='export'&&next!=='export'&&standaloneCurrent){
        if(!standaloneCanClose()){location.hash='export';return}
        closeManualProfile()
    }
    currentPage=next;for(const id of Object.keys(titles))$(id).hidden=id!==currentPage;document.querySelectorAll('nav a').forEach(a=>{if(a.dataset.page===currentPage)a.setAttribute('aria-current','page');else a.removeAttribute('aria-current')});$('page-title').textContent=titles[currentPage];updateFoldToolbar();if(currentPage==='sources')showSource();if(currentPage==='channels'||currentPage==='guide')loadChannels().catch(e=>feedback(e.message));if(currentPage==='picons')loadPicons().catch(e=>feedback(e.message));if(currentPage==='export')loadExport().catch(e=>feedback(e.message));if(currentPage==='queue'){renderQueue();loadDiagnostics().catch(e=>feedback(e.message))}if(currentPage==='logs')renderLogs()}
function applyTheme(v){if(v==='system')delete document.documentElement.dataset.theme;else document.documentElement.dataset.theme=v;try{localStorage.setItem('epg-theme',v)}catch{}}
let theme='system';try{theme=localStorage.getItem('epg-theme')||'system'}catch{}$('theme').value=theme;applyTheme(theme);$('theme').onchange=e=>applyTheme(e.target.value);
$('menu').onclick=()=>{const compact=document.body.classList.toggle('compact');$('menu').setAttribute('aria-expanded',String(!compact))};
function sourceTitle(id){return sourceData.find(s=>s.id===id)?.title||id}
function renderSources(){
    for(const s of sourceData){
        const st=status.sources?.[s.id]||s.status||{}, rec=status.recovery?.[s.id];
        const card=[...document.querySelectorAll('[data-source]')].find(x=>x.dataset.source===s.id);
        if(!card)continue;
        const live=card.querySelector('.live-source'), metrics=el('dl',undefined,'source-status-list');
        const stateLabel=!dashboardConnected?'Нет связи':!s.config.enabled?'Выключен':st.running?'Сбор данных':rec?.blocked?'Защитная остановка':rec?.retry_at?'Ожидает повтор':status.paused?'Приостановлен':'Ожидание';
        card.querySelector('.source-state').textContent=stateLabel;
        const values=[['Последний запуск',dateLabel(st.last_run)],['Интервал',s.config.interval_hours+' ч'],['Дней вперёд',s.config.days_forward]];
        if(s.catalogue_mode==='single'){
            values.push(['Каналов',1],['Часовой пояс',s.config.timezone],
                ['Последний сбор опубликованных дней без ошибок',dateLabel(st.last_publication_success)]);
            if(st.expected)values.push(['Сохранено / запрошено',fmt(st.success)+' / '+fmt(st.expected)],
                ['Нет публикации',fmt(st.missing_schedule_days||0)],['Недоступные дни',fmt(st.unavailable_schedule_days||0)],['Ошибки',fmt(st.errors||0)]);
        }
        if(rec?.retry_at)values.push(['Повтор',dateLabel(rec.retry_at)]);
        for(const [label,value] of values)metrics.append(el('dt',label),el('dd',value));
        live.replaceChildren(metrics);
        if(rec?.reason)live.append(el('p',rec.reason,'source-recovery-note'));
        const busy=!dashboardConnected||!!status.running||!!status.picons_running||!s.config.enabled;
        const b=card.querySelector('form[action^="/update/"] button');
        if(b)b.disabled=busy;
        const cat=card.querySelector('[data-catalogue-action="refresh"]');
        if(cat)cat.disabled=busy||cat.dataset.busy==='1';
    }
}
function renderSystem(s){const d=$('system-info');d.replaceChildren();for(const [k,v] of [['Версия',s.version],['Хранилище SQLite',size(s.database_bytes)],['Размер файловой системы',size(s.disk_total)],['Свободно',size(s.disk_free)],['Минимальный резерв',s.min_free_mb+' МиБ']])d.append(el('dt',k),el('dd',v));$('free-space').textContent=size(s.disk_free);$('disk-progress').value=s.disk_total?100*(1-s.disk_free/s.disk_total):0;$('disk-label').textContent='Занято '+Math.round($('disk-progress').value)+'% · всего '+size(s.disk_total)}
const diagnosticLabels={running:'В процессе',complete:'Полностью собран',cached:'Из кэша',partial:'Частично собран',region_unavailable:'Недоступен в регионе',not_published:'Нет опубликованного расписания',unavailable:'Недоступные дни',error:'Ошибка',interrupted:'Остановлен',unknown:'Причина неизвестна'};
const dayLabels={saved:'Сохранено',cached:'Из кэша',region_unavailable:'Региональный отказ',not_requested:'Не запрашивался',not_published:'Нет расписания',unavailable:'Недоступен',error:'Ошибка',stopped:'Остановка'};
function partialReason(r){if(r.status!=='partial')return null;if(r.partial_reason)return r.partial_reason;const kinds=Object.values(r.days||{}).map(d=>d.kind),missing=kinds.filter(k=>!['saved','cached'].includes(k));if(missing.includes('error'))return 'collection_error';if(missing.includes('region_unavailable'))return 'region_unavailable';if(missing.includes('unavailable'))return 'unavailable';if(missing.length&&missing.every(k=>k==='not_published')&&kinds.length===r.expected&&kinds.some(k=>['saved','cached'].includes(k)))return 'not_published';return 'unknown'}
const partialLabels={not_published:'Частично: источник ещё не опубликовал расписание',collection_error:'Частично: ошибки сбора',region_unavailable:'Частично: региональный отказ',unavailable:'Частично: недоступные дни',unknown:'Частично: причина не уточнена'};
function diagnosticMatches(r,f){if(!f)return true;if(f==='problem')return !['complete','cached'].includes(r.status);if(f.startsWith('partial:'))return r.status==='partial'&&partialReason(r)===f.slice(8);return r.status===f}
function diagnosticCell(r,fallback){const cell=el('td');cell.append(el('div',r?(partialLabels[partialReason(r)]||diagnosticLabels[r.status]||r.status):fallback));if(r){const good=r.saved===undefined?Object.values(r.days||{}).filter(x=>['saved','cached'].includes(x.kind)).length:r.saved+r.reused;cell.append(el('small',good+'/'+r.expected+' дней'));const days=Object.entries(r.days||{});if(days.length){const details=el('details');details.append(el('summary','По дням'));for(const [date,d] of days)details.append(el('div',date+' · '+(dayLabels[d.kind]||d.kind)+(d.reason?' · '+d.reason:'')));cell.append(details)}}return cell}
let queueSource='yandex',queueSignature=null;const diagnosticFilters=new Map();
function renderQueue(){const out=$('queue-output'),id=queueSource,st=status.sources?.[id]||sourceData.find(s=>s.id===id)?.status;const activeChannel=status.current?.source===id?status.current.channel:null;const signature=JSON.stringify([id,sourceTitle(id),st,activeChannel]);$('queue-fold-count').textContent=st?fmt(st.selected_ids?.length||st.channels)+' каналов':'';if(signature===queueSignature)return;queueSignature=signature;const scroll=out.querySelector('.queue-table')?.scrollTop||0;const expanded=new Set([...out.querySelectorAll('tr[data-queue-channel] details[open]')].map(d=>d.closest('tr').dataset.queueChannel));out.replaceChildren();if(!st){out.textContent='Нет данных очереди';return;}const ids=st.selected_ids||[],finished=new Set(st.finished_ids||[]);out.append(el('h3',sourceTitle(id)),el('p',fmt(st.candidate_count||st.channels)+' кандидатов · '+fmt(st.channels)+' выбрано · '+fmt(st.completed_channels)+' полных · '+fmt(st.delegated_channels)+' резервов без запроса','muted'));if(st.profile_needed!==undefined){const p=el('p','Профили EPG: '+fmt(st.profile_needed)+' кандидатов · '+fmt(st.profile_advanced_ids?.length||0)+' продвинуто в очередь','muted');out.append(p);if(st.profile_advanced_ids?.length)out.append(el('small',st.profile_advanced_ids.join(', ')))}if(st.delegated_channels){const d=el('details');d.append(el('summary','Резервы с актуальным расписанием у приоритетного участника'));for(const [cid,other] of Object.entries(st.delegated_ids||{}))d.append(el('div',id+'.'+cid+' → '+other));out.append(d)}if(!ids.length){out.append(el('p','Нет каналов в текущей / последней группе','muted'));return}const pager=el('div');out.append(pager);const visible=paginate('queue:'+id,ids,pager,()=>{queueSignature=null;renderQueue()});const table=el('table'),head=el('tr');for(const k of ['Название','ID','Результат сбора'])head.append(el('th',k));table.append(head);for(const cid of visible){const tr=el('tr'),active=activeChannel===cid;tr.dataset.queueChannel=cid;tr.append(el('td',(st.channel_names?.[cid]||cid)+(st.verified_names?.includes(cid)?'':' · не подтверждено')),el('td',cid),diagnosticCell(st.channel_results?.[cid],active?'В процессе':finished.has(cid)?'Попытка завершена, причина не сохранена':st.running?'Ожидает':'Не завершена / нет истории'));const details=tr.querySelector('details');if(details&&expanded.has(cid))details.open=true;table.append(tr)}const wrap=el('div',undefined,'table-wrap queue-table');wrap.append(table);out.append(wrap);wrap.scrollTop=scroll}
let diagnosticData=null, diagnosticSeq=0;
function renderDiagnostics(){const out=$('diagnostic-output'),scroll=out.querySelector('.table-wrap')?.scrollTop||0,expanded=rememberDetails(out,'data-diagnostic-channel');out.replaceChildren();if(!diagnosticData||diagnosticData.source!==queueSource){$('diagnostic-fold-count').textContent='';$('diagnostic-summary').textContent='Загрузка диагностики…';$('diagnostic-retry').disabled=true;return}const q=$('diagnostic-search').value.toLowerCase(),f=$('diagnostic-filter').value,all=diagnosticData.channels,rows=all.filter(r=>(r.name+' '+r.id).toLowerCase().includes(q)&&diagnosticMatches(r,f));$('diagnostic-fold-count').textContent=fmt(all.length)+' каналов';$('diagnostic-summary').textContent='Регион: '+(diagnosticData.region||'—')+' · '+diagnosticData.timezone+' · проверено '+all.length+' · по фильтру '+rows.length+' · проблем '+all.filter(r=>!['complete','cached'].includes(r.status)).length+' · отложено '+all.filter(r=>!r.retry_ready&&!r.assignment?.excluded).length;$('diagnostic-retry').disabled=diagnosticData.source!=='yandex'||!rows.some(r=>r.retry_ready&&!['complete','cached'].includes(r.status));const pager=el('div');out.append(pager);const visible=paginate('diagnostics:'+queueSource,rows,pager,renderDiagnostics);const table=el('table'),head=el('tr');for(const t of ['Канал','ID','Результат','Последняя попытка','Регион / действие'])head.append(el('th',t));table.append(head);for(const r of visible){const tr=el('tr');tr.dataset.diagnosticChannel=r.id;tr.append(el('td',r.name+(r.name_verified?'':' · не подтверждено')),el('td',r.id),diagnosticCell(r,''),el('td',r.attempted_at?new Date(r.attempted_at).toLocaleString():'—'));if(!r.retry_ready&&r.retry_after)tr.lastChild.append(el('div','Повтор после '+new Date(r.retry_after).toLocaleString(),'muted'));if(r.previous_status)tr.lastChild.append(el('small','Новый регион ещё не проверен'));const action=el('td');if(diagnosticData.source==='yandex'){const a=r.assignment||{};action.append(el('div',a.excluded?'Исключён':a.region?'Назначен: '+a.region:'Основной: '+diagnosticData.region));const b=el('button','Настроить','secondary');b.onclick=()=>openRegion(r);action.append(b)}tr.append(action);restoreDetails(tr,r.id,expanded);table.append(tr)}const wrap=el('div',undefined,'table-wrap');wrap.append(table);out.append(wrap);wrap.scrollTop=scroll;if(!rows.length)out.append(el('p','Нет результатов по выбранному фильтру','muted'))}
async function loadDiagnostics(){const source=queueSource;const seq=++diagnosticSeq;const d=await json('/api/channel-diagnostics/'+encodeURIComponent(source));if(seq!==diagnosticSeq||source!==queueSource||d.source!==source)return;diagnosticData=d;renderDiagnostics()}

function renderLogs(){const id=$('log-source').value,q=$('log-search').value.toLowerCase();const lines=id?(status.sources?.[id]?.messages||[]):(status.messages||[]);$('log-output').textContent=lines.filter(x=>x.toLowerCase().includes(q)).join('\n')||'Нет сообщений'}
function dateLabel(value){if(!value)return '—';const date=new Date(value);return Number.isNaN(date.getTime())?'—':date.toLocaleString('ru-RU',{dateStyle:'short',timeStyle:'short'})}
function durationLabel(seconds){if(seconds==null)return '—';const n=Math.max(0,Math.floor(seconds));return Math.floor(n/86400)+' д '+Math.floor(n%86400/3600)+' ч '+Math.floor(n%3600/60)+' мин'}
function setText(id,value){$(id).textContent=value}
function renderOverview(d){
    setText('total-ch',fmt(d.channels));setText('channels-covered',fmt(d.channels_with_schedule)+' с передачами');
    setText('total-events',fmt(d.programmes));setText('total-desc',d.programmes?(100*d.described/d.programmes).toFixed(1)+'%':'—');setText('desc-count',fmt(d.described)+' передач с описанием');
    setText('archive-limit',fmt(d.archive_days)+' дн.');setText('archive-range',d.first_start?'Данные с '+dateLabel(d.first_start):'Нет передач');
    for(const [id,key] of [['total-saved','success'],['total-cache','reused'],['total-skipped','skipped'],['total-errors','errors']])setText(id,fmt(status[key]));
    const root=$('overview-sources');root.replaceChildren();
    for(const s of d.sources){
        const rec=s.recovery,st=status.sources?.[s.id]||{};
        const card=el('div',undefined,'overview-source');
        const head=el('div',undefined,'overview-heading');
        const name=el('b',s.title);
        const label=!s.enabled?'Выключен':st.running?'Сбор':rec?.blocked?'Защитная остановка':rec?.retry_at?'Ожидает повтора':status.paused?'Приостановлен':'Ожидание';
        head.append(name,el('span',label,'overview-state'+(s.enabled&&rec?' is-warning':'')));
        const coverage=s.catalogue_channels!==null?fmt(s.covered_catalogue_channels)+' / '+fmt(s.catalogue_channels)+' в каталоге':fmt(s.channels_with_schedule)+' с передачами';
        card.append(head,el('div',coverage,'overview-coverage'));
        if(s.catalogue_channels>0){const bar=el('progress');bar.max=s.catalogue_channels;bar.value=s.covered_catalogue_channels;bar.setAttribute('aria-label','Покрытие каталога '+s.title);card.append(bar)}
        if(s.catalogue_channels!==null&&s.channels_with_schedule!==s.covered_catalogue_channels)card.append(el('small',fmt(s.channels_with_schedule)+' каналов с передачами всего'));
        card.append(el('p','Последний запуск: '+dateLabel(s.last_run),'muted'),el('p','Следующий запуск: '+(s.next_run?dateLabel(s.next_run):'—'),'muted'));
        if(rec)card.append(el('p',rec.reason+(rec.retry_at?' · попытка '+rec.attempts:''),'overview-warning'));
        if(st.last_run||st.running)card.append(el('small',fmt(st.success)+' сохранено · '+fmt(st.reused)+' кэш · '+fmt(st.errors)+' ошибок'));
        root.append(card);
    }
    const sys=d.system,ex=d.export,g=ex.last_generation;
    for(const [id,value] of [['overview-db',sys.database_bytes],['overview-picons',sys.picon_bytes],['overview-backups',sys.backup_bytes],['overview-ram',sys.process_rss_bytes]])setText(id,value==null?'—':size(value));
    setText('overview-cpu',sys.process_cpu_percent==null?'—':sys.process_cpu_percent+'%');setText('overview-uptime',durationLabel(sys.uptime_seconds));setText('overview-version',sys.version);
    setText('overview-gzip-size',g?size(g.gzip_bytes):'—');setText('overview-xml-size',g?size(g.xml_bytes):'—');
    setText('overview-cache-state',({ready:'Готов',empty:'Не готов',busy:'Занят'})[ex.cache_state]||'—');setText('overview-export-count',fmt(ex.channels));
    $('overview-gzip-url').value=ex.gzip_url;$('overview-xml-url').value=ex.xml_url;
    const events=$('overview-events');events.replaceChildren();
    const lines=(status.messages?.length?status.messages:Object.values(status.sources||{}).flatMap(s=>(s.messages||[]).slice(-3))).slice(-5).reverse();
    for(const line of lines)events.append(el('div',line));
    if(!lines.length)events.append(el('p','Нет сообщений за текущий / последний запуск','muted'));
    setText('overview-sampled','Статистика базы: '+dateLabel(d.sampled_at)+' · обновление до 60 секунд');
}
async function refresh(){
    if(refreshing)return;refreshing=true;
    try{
        const d=await json('/api/dashboard');status=d.status;lastDashboard=d;dashboardConnected=true;
        $('overview-connection').hidden=true;
        $('run-state').textContent=status.picons_running?'Сбор пиконов':status.stopping?'Остановка…':status.running?'Сбор данных':status.paused?'Приостановлен':'Ожидание';
        $('start').disabled=!!status.running||!!status.picons_running;$('stop').disabled=!!status.paused&&!status.picons_running;
        const c=status.current,st=c?status.sources?.[c.source]:null;
        $('current').textContent=c?[d.sources.find(s=>s.id===c.source)?.title||sourceTitle(c.source),c.name||c.channel,c.date].filter(Boolean).join(' · '):'Нет активного сбора';
        const done=(st?.success||0)+(st?.reused||0)+(st?.skipped||0)+(st?.errors||0);
        const latest=status.last_run||d.sources.map(s=>s.last_run).filter(Boolean).sort((a,b)=>Date.parse(b)-Date.parse(a))[0];
        $('progress').max=st?.expected||1;$('progress').value=done;
        $('progress-label').textContent=st?fmt(done)+' / '+fmt(st.expected)+' обработано':'Последний запуск: '+dateLabel(latest);
        renderSystem(d.system);renderOverview(d);renderSources();
        if(!sourceData.length)loadSources().catch(()=>{});
        if(currentPage==='picons')await loadPicons();if(currentPage==='queue')renderQueue();if(currentPage==='logs')renderLogs();
    }catch(e){
        dashboardConnected=false;
        $('run-state').textContent='Нет связи';$('start').disabled=true;$('stop').disabled=true;
        $('overview-connection').hidden=false;
        $('overview-connection').textContent='Нет связи с сервером. '+(lastDashboard?'Показаны последние полученные данные. ':'')+'Повторное подключение автоматически.';renderSources();
    }finally{refreshing=false}
}
const SINGLE_SOURCE_TAB='__single__';
function sourceNavigation(sources,chosen){
    const multi=sources.filter(s=>s.catalogue_mode!=='single').sort((a,b)=>{
        const order={yandex:0,tricolor:1};return (order[a.id]??2)-(order[b.id]??2)||a.id.localeCompare(b.id)
    });
    const single=sources.filter(s=>s.catalogue_mode==='single').sort((a,b)=>a.title.localeCompare(b.title,'ru'));
    const selected=chosen===SINGLE_SOURCE_TAB||sources.some(s=>s.id===chosen)?chosen:(multi[0]?.id||SINGLE_SOURCE_TAB);
    return {multi,single,selected,category:selected===SINGLE_SOURCE_TAB||single.some(s=>s.id===selected)};
}
function showSource(){
    const chosen=$('source-picker').value;
    if(chosen)try{sessionStorage.setItem('epg-source-module',chosen)}catch{}
    const nested=[...$('single-source-list').querySelectorAll('button[data-module]')];
    const isSingle=chosen===SINGLE_SOURCE_TAB||nested.some(b=>b.dataset.module===chosen);
    $('single-source-panel').hidden=!isSingle;
    document.querySelectorAll('[data-source]').forEach(card=>card.hidden=card.dataset.source!==chosen);
    for(const b of $('source-module-list').querySelectorAll('button[data-module]'))b.setAttribute('aria-pressed',String(b.dataset.module===(isSingle?SINGLE_SOURCE_TAB:chosen)));
    for(const b of nested)b.setAttribute('aria-pressed',String(b.dataset.module===chosen));
    if(currentPage==='sources'){updateFoldToolbar();const panel=[...document.querySelectorAll('[data-catalogue]')].find(p=>p.dataset.catalogue===chosen);if(panel)catalogueSummary(panel)}
}
function renderModuleList(){
    const root=$('source-module-list'),nested=$('single-source-list'),nav=sourceNavigation(sourceData,$('source-picker').value);
    root.replaceChildren();nested.replaceChildren();
    function button(s){
        const b=el('button',undefined,'secondary module-button');b.type='button';b.dataset.module=s.id;
        b.append(el('span',s.title),el('small',(s.config.enabled?'Включён':'Выключен')+' · '+s.config.interval_hours+' ч · '+(s.config.inherit_interval?'общий интервал':'свой интервал')+' · '+s.config.days_forward+' дн. вперёд'+(s.catalogue_mode==='single'?' · 1 канал':'')));return b
    }
    for(const s of nav.multi)root.append(button(s));
    const category=el('button',undefined,'secondary module-button');category.type='button';category.dataset.module=SINGLE_SOURCE_TAB;
    category.append(el('span','Одиночные'),el('small','Источников: '+fmt(nav.single.length)));root.append(category);
    for(const s of nav.single)nested.append(button(s));
    if(!nav.single.length)nested.append(el('p','Одиночные модули ещё не установлены.','muted'));
}
$('source-picker').onchange=showSource;
document.querySelectorAll('[data-source-queue]').forEach(a=>a.onclick=()=>selectQueueSource(a.dataset.sourceQueue));
document.querySelectorAll('[data-source-log]').forEach(a=>a.onclick=()=>{$('log-source').value=a.dataset.sourceLog;renderLogs()});
for(const id of ['source-module-list','single-source-list'])$(id).addEventListener('click',e=>{const b=e.target.closest('button[data-module]');if(!b)return;$('source-picker').value=b.dataset.module;showSource()});
try{const remembered=sessionStorage.getItem('epg-source-module');if([...$('source-picker').options].some(o=>o.value===remembered))$('source-picker').value=remembered}catch{}
showSource();
async function loadSources(){
    sourceData=await json('/api/sources');const picker=$('source-picker'),nav=sourceNavigation(sourceData,picker.value);
    options(picker,[...nav.multi,...nav.single].map(s=>[s.id,s.title]).concat([[SINGLE_SOURCE_TAB,'Одиночные']]),false);
    picker.value=nav.selected;renderModuleList();showSource();
    options($('channel-source'),sourceData.map(s=>[s.id,s.title]),true);
    options($('log-source'),sourceData.map(s=>[s.id,s.title]),true);
    options($('picon-list-source'),sourceData.map(s=>[s.id,s.title]),true);
    syncQueueTabs();if(currentPage==='queue'){renderQueue();await loadDiagnostics()}renderSources()
}
function renderChannels(){
    const q=$('channel-search').value.trim().toLowerCase(),source=$('channel-source').value,sort=$('channel-sort').value,filter=$('channel-custom-filter').value;
    $('channels-total').textContent=fmt(libraryData.length);
    $('channels-raw-total').textContent=fmt(libraryData.reduce((n,g)=>n+g.members.length,0));
    $('channels-alias-total').textContent=fmt(libraryData.reduce((n,g)=>n+g.aliases.length+g.tvg_ids.length,0));
    $('channels-merged-total').textContent=fmt(libraryData.filter(g=>g.members.length>1).length);
    const primary=g=>g.members.find(m=>m.id===g.primary);
    const matches=g=>(!source||g.members.some(m=>m.source===source))&&
        (!filter||(filter==='merged'?g.members.length>1:filter==='single'?g.members.length===1:filter==='custom'?g.revision>0:filter==='alias'?g.aliases.length+g.tvg_ids.length>0:!primary(g)?.name_verified))&&
        [g.name,g.id,...g.aliases,...g.tvg_ids,...g.members.flatMap(m=>[m.name,m.id])].join(' ').toLowerCase().includes(q);
    const sortKey=g=>sort==='source'?(primary(g)?.source||''):g[sort];
    const rows=libraryData.filter(matches).sort((a,b)=>sortKey(a).localeCompare(sortKey(b),'ru',{numeric:true})||a.id.localeCompare(b.id));
    $('channel-count').textContent=fmt(rows.length)+' из '+fmt(libraryData.length)+' каналов';
    const body=$('channel-rows');body.replaceChildren();
    const pageRows=paginate('channels',rows,$('channels-pager'),renderChannels);
    const selectable=pageRows.filter(canSelectChannel);
    const pickAll=$('channel-select-page');pickAll.disabled=!selectable.length;pickAll.checked=selectable.length>0&&selectable.every(g=>channelSelection.has(g.id));pickAll.indeterminate=!pickAll.checked&&selectable.some(g=>channelSelection.has(g.id));
    pickAll.onchange=()=>{for(const g of selectable){if(pickAll.checked){if(channelSelection.size<50)channelSelection.add(g.id)}else channelSelection.delete(g.id)}renderChannels()};
    updateChannelSelection();
    for(const g of pageRows){
        const member=primary(g),tr=el('tr'),pic=el('td'),name=el('td'),src=el('td'),aliases=el('td'),actions=el('td');
        const selection=el('td'),check=document.createElement('input');check.type='checkbox';check.checked=channelSelection.has(g.id);check.disabled=!canSelectChannel(g);check.setAttribute('aria-label','Выбрать '+g.name);
        check.onchange=()=>{if(check.checked){if(channelSelection.size<50)channelSelection.add(g.id)}else channelSelection.delete(g.id);renderChannels()};selection.append(check);
        pic.append(piconImg(member));
        name.append(el('b',g.name),el('small',g.id,'channel-raw-id'));
        if(g.hold)name.append(el('small','Независимый режим · контроль качества','duplicate-warning'));
        if(member?.time_offset_minutes)name.append(el('small','Поправка времени: '+(member.time_offset_minutes>0?'+':'')+fmt(member.time_offset_minutes)+' мин','duplicate-warning'));
        if(g.custom_name&&member&&g.custom_name!==member.name)name.append(el('small','У поставщика: '+member.name));
        else if(member&&!member.name_verified)name.append(el('small','Название не подтверждено'));
        for(const [i,m] of g.members.entries()){src.append(el('div',sourceTitle(m.source)+(g.members.length>1?(i===0?' · основной':' · резерв '+i):'')),el('small',m.id+(m.enabled?'':' · выключен')))}
        const total=g.aliases.length+g.tvg_ids.length;
        aliases.append(el('span',total?fmt(total):'—'));
        if(total)aliases.append(el('small',[...g.aliases,...g.tvg_ids].slice(0,2).join(', ')+(total>2?' …':'')));
        const edit=el('button','✎','secondary icon-action');edit.type='button';edit.title='Редактировать '+g.name;edit.setAttribute('aria-label',edit.title);edit.onclick=()=>openChannelEditor(g);actions.append(edit);
        if(member?.enabled&&!member.missing){const a=el('a','Программа');a.href='#guide';a.onclick=()=>{openFold('fold-guide');$('guide-search').value='';filterGuideChannels();$('guide-channel').value=member.id;$('guide-mode').value='list';renderGuide()};actions.append(a)}
        actions.className='channel-library-actions';
        tr.append(selection,pic,name,src,aliases,actions);body.append(tr)
    }
}
async function loadChannelLibrary(){
    const seq=++librarySeq;
    try{const d=await json('/api/channel-groups');if(seq!==librarySeq)return;libraryData=d.channels;for(const id of channelSelection){if(!libraryData.some(g=>g.id===id&&canSelectChannel(g)))channelSelection.delete(id)}renderChannels()}
    catch(e){if(seq===librarySeq)$('channel-count').textContent='Не удалось загрузить список: '+e.message;throw e}
}
function channelEditorError(message){const out=$('channel-editor-error');out.textContent=message;out.hidden=!message}
let editingAutoQuality=false;
function openChannelEditor(group){
    if(channelEditorBusy)return;
    if(!$('channel-editor').hidden){
        closeChannelEditor();if(!$('channel-editor').hidden)return;
    }
    editorScroll=window.scrollY;
    editingChannel=group;channelEditorError('');
    $('channel-editor-id').textContent=group.id;
    $('channel-time-offset-field').hidden=!(group.members.length===1&&group.members[0].id===group.id&&!group.members[0].missing&&['yandex','tricolor'].includes(group.members[0].source));
    $('channel-time-offset').value=String(group.members[0]?.time_offset_minutes||0);
    $('channel-editor-name').value=group.custom_name;
    $('channel-editor-name').placeholder=group.members.find(m=>m.id===group.primary)?.name||group.name;
    $('channel-editor-aliases').value=group.aliases.join('\n');
    $('channel-editor-tvg').value=group.tvg_ids.join('\n');
    editingAutoQuality=group.auto_quality===true;
    editingPriority=group.members.map(m=>m.id);renderChannelPriority();
    $('channel-priority-hint').hidden=group.members.length<2;$('channel-editor-split').hidden=group.members.length<2;
    $('channel-editor').hidden=false;
    $('channel-workspace-layout').classList.add('editor-open');
    $('channel-editor-title').textContent=group.name;
    if(matchMedia('(max-width: 1150px)').matches)$('channel-editor').scrollIntoView({block:'start'});
    $('channel-editor-name').focus({preventScroll:true});
}
function closeChannelEditor(){
    if(channelEditorBusy)return;
    const g=editingChannel;
    const dirty=g&&((!$('channel-time-offset-field').hidden&&$('channel-time-offset').value!==String(g.members[0]?.time_offset_minutes||0))||$('channel-editor-name').value!==g.custom_name||$('channel-editor-aliases').value!==g.aliases.join('\n')||$('channel-editor-tvg').value!==g.tvg_ids.join('\n')||editingPriority.join('\n')!==g.members.map(m=>m.id).join('\n')||editingAutoQuality!==(g.auto_quality===true));
    if(!dirty||confirm('Закрыть редактор без сохранения?')){hideChannelEditor();editingChannel=null}
}
let editorScroll=0;
function hideChannelEditor(){
    $('channel-editor').hidden=true;
    $('channel-workspace-layout').classList.remove('editor-open');
    if(currentPage==='channels')window.scrollTo(0,editorScroll);
}
$('channel-editor-close').onclick=closeChannelEditor;
$('channel-editor-save').onclick=async()=>{
    if(!editingChannel||channelEditorBusy)return;
    const values=id=>$(id).value.split(/\r?\n/).map(x=>x.trim()).filter(Boolean);
    const g=editingChannel,data={name:$('channel-editor-name').value,aliases:values('channel-editor-aliases'),tvg_ids:values('channel-editor-tvg'),revision:g.revision,priority:editingPriority.slice()};
    if(g.members.length>1)data.auto_quality=editingAutoQuality;
    if(!$('channel-time-offset-field').hidden){
        const input=$('channel-time-offset'),offset=Number(input.value);
        if(input.value.trim()===''||!Number.isInteger(offset)||offset<-720||offset>720){channelEditorError('Поправка: целое число минут от -720 до +720');return}
        data.time_offset_minutes=offset;
    }
    channelEditorBusy=true;channelEditorError('');
    $('channel-editor-save').disabled=true;$('channel-editor-close').disabled=true;
    for(const id of ['channel-editor-name','channel-editor-aliases','channel-editor-tvg','channel-time-offset'])$(id).disabled=true;
    try{
        const saved=await (await api('/api/channel-groups/'+encodeURIComponent(g.id),{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)})).json();
        editingChannel=null;hideChannelEditor();
        libraryData=libraryData.map(row=>row.id===saved.id?saved:row);renderChannels();
        feedback('Настройки телеканала сохранены');await loadChannelLibrary();
        if(!aliasDrafts.size){if(!$('channel-alias-dialog').hidden)await loadAliasLibrary();else aliasData=null}
    }catch(e){if(!$('channel-editor').hidden)channelEditorError(e.message);else feedback(e.message)}
    finally{channelEditorBusy=false;$('channel-editor-save').disabled=false;$('channel-editor-close').disabled=false;for(const id of ['channel-editor-name','channel-editor-aliases','channel-editor-tvg','channel-time-offset'])$(id).disabled=false}
};
function canSelectChannel(g){return !g.hold&&g.members.length>0&&g.members.some(m=>m.id===g.id)&&g.members.every(m=>!m.missing&&!m.time_offset_minutes)}
function selectedMemberCount(){return libraryData.filter(g=>channelSelection.has(g.id)).reduce((n,g)=>n+g.members.length,0)}
function updateChannelSelection(){
    const count=selectedMemberCount();
    $('channel-selected-count').textContent='Выбрано: '+fmt(channelSelection.size)+' · исходных '+fmt(count)+' / 50';
    $('channel-merge-open').disabled=channelSelection.size<2||count>50;
    $('channel-selection-clear').disabled=!channelSelection.size;
    $('channel-selected-count').parentElement.hidden=!channelSelection.size;
}
$('channel-selection-clear').onclick=()=>{channelSelection.clear();renderChannels()};
const qualityHistoryLabels={insufficient:'Недостаточно свежих данных',comparable:'Качество сопоставимо',identity_unverified:'Совпадение не подтверждено',ineligible:'Несовместимые настройки',held:'Группа под защитой',cooldown:'Пауза после смены',awaiting_independent:'Ожидание нового подтверждения',promoted:'Автоматическая смена основного',manual_switch:'Ручная смена основного',manual_order:'Ручная перестановка резервов'};
const qualityHistoryReasons={missing_disabled_excluded:'Отсутствующий, отключённый или исключённый участник',time_correction:'Индивидуальная поправка времени',incompatible_scope:'Несовместимая область или эфирная версия',no_common_current_days:'Нет двух общих свежих дней, включая сегодня',current_preferred:'Текущий основной сохраняет преимущество или разница ниже базового порога',margin_too_small:'Преимущество ниже 5 баллов',coverage_regression:'Ухудшение покрытия',scored_days_unverified:'Не все оцениваемые дни подтверждены',missing_save_stamp:'Нет отметки сохранения',stale_save_stamp:'Устаревшая отметка сохранения',invalid_save_stamp:'Некорректная отметка сохранения',independent_quality_advantage:'Два независимых подтверждения преимущества',switch_cooldown:'14-дневная пауза',need_new_independent_saves:'Нужны новые независимые сохранения',manual_priority:'Решение пользователя'};
function appendQualityHistory(root,groupId=null,changesOnly=false){
    const details=el('details'),body=el('div'),tools=el('div'),filter=el('label'),check=document.createElement('input');
    check.type='checkbox';check.checked=changesOnly;
    filter.append(check,el('span',' Только изменения приоритета'));tools.append(filter);
    details.append(el('summary',groupId?'История качества и приоритетов':'Журнал изменений качества источников'),tools,body);root.append(details);
    let seq=0,loaded=false;
    const load=async(before=null)=>{
        const token=++seq;loaded=true;
        if(before===null)body.replaceChildren();
        const loading=el('small','Загрузка…');body.append(loading);
        try{
            const params=new URLSearchParams({limit:'30',changes_only:String(check.checked)});
            if(groupId!==null)params.set('group_id',groupId);
            if(before!==null)params.set('before',String(before));
            const data=await json('/api/channel-groups/quality-history?'+params.toString());
            if(seq!==token)return;loading.remove();
            if(!data.items.length&&before===null)body.append(el('small','Нет сохранённых записей. Учёт начинается с версии 0.0.1.131.'));
            for(const item of data.items){
                const row=el('div',undefined,'channel-audit-pair');
                row.append(el('b',qualityHistoryLabels[item.status]||item.status),el('small',item.checked_at.slice(0,16).replace('T',' ')+' UTC'+(groupId===null?' · '+item.name+' · '+item.group_id:'')));
                row.append(el('small',qualityHistoryReasons[item.reason]||auditReasons[item.reason]||item.reason));
                if(item.kind==='change')row.append(el('div',item.before.join(' / ')+' → '+item.after.join(' / ')));
                if(item.recommended)row.append(el('small','Рекомендация: '+item.recommended+(item.margin!=null?' · +'+fmt(item.margin)+' балл.':'')));
                if(item.days.length)row.append(el('small','Сравнены дни: '+item.days.join(', ')));
                if(item.previous_confirmation)row.append(el('small','Предыдущее наблюдение: '+item.previous_confirmation.slice(0,16).replace('T',' ')+' UTC'));
                for(const score of item.scores)row.append(el('small',score.id+' · '+fmt(score.score)+' / 100 · покрытие '+fmt(score.coverage_percent)+'%'));
                body.append(row);
            }
            if(data.next_before!==null){const more=el('button','Показать ещё','secondary');more.type='button';more.onclick=()=>{more.remove();load(data.next_before)};body.append(more)}
        }catch(e){if(seq===token){loading.textContent=e.message;loaded=false}}
    };
    details.ontoggle=()=>{if(details.open&&!loaded)load()};
    check.onchange=()=>load();
}
function renderChannelPriority(){
    const root=$('channel-editor-members');root.replaceChildren();
    if(!editingChannel)return;
    if(editingPriority.length>1){
        const label=el('label',undefined,'channel-priority-row'),check=document.createElement('input');
        check.type='checkbox';check.checked=editingAutoQuality;check.disabled=channelEditorBusy;
        check.onchange=()=>{if(!channelEditorBusy)editingAutoQuality=check.checked};
        label.append(check,el('span','Автоматически выбирать более качественный источник'));root.append(label);
        const q=editingChannel.quality_review||{},statuses={insufficient:'Недостаточно свежих данных',comparable:'Качество сопоставимо',identity_unverified:'Совпадение расписаний требует проверки',ineligible:'Несовместимые настройки',held:'Группа под защитой',cooldown:'Пауза после смены источника',awaiting_independent:'Ожидается независимое подтверждение',promoted:'Основной источник изменён'};
        if(q.status&&statuses[q.status])root.append(el('small',statuses[q.status]+(q.margin!=null?' · '+fmt(q.margin)+' балл.':'')+(q.checked_at?' · '+q.checked_at.slice(0,16).replace('T',' ')+' UTC':'')));
        root.append(el('small','Ручная перестановка выключает автоматический режим; его можно включить снова.'));
        appendQualityHistory(root,editingChannel.id);
    }
    for(const [i,id] of editingPriority.entries()){
        const m=editingChannel.members.find(x=>x.id===id),row=el('div',undefined,'channel-priority-row'),info=el('div');
        info.append(el('b',sourceTitle(m.source)+(i===0?' · основной':' · резерв '+i)),el('small',m.id+' · '+m.name+(m.enabled?'':' · выключен')));
        row.append(info);
        for(const [delta,label] of [[-1,'↑'],[1,'↓']]){
            const b=el('button',label,'secondary');b.type='button';b.disabled=i+delta<0||i+delta>=editingPriority.length||channelEditorBusy;
            b.setAttribute('aria-label',delta<0?'Повысить приоритет':'Понизить приоритет');
            b.onclick=()=>{if(channelEditorBusy)return;[editingPriority[i],editingPriority[i+delta]]=[editingPriority[i+delta],editingPriority[i]];editingAutoQuality=false;renderChannelPriority()};row.append(b);
        }
        root.append(row)
    }
}
$('channel-editor-split').onclick=async()=>{
    if(!editingChannel||channelEditorBusy||!confirm('Разъединить все каналы? Несохранённые изменения редактора будут отброшены. Исходные данные сохранятся.'))return;
    const g=editingChannel;channelEditorBusy=true;channelEditorError('');
    $('channel-editor-split').disabled=true;$('channel-editor-save').disabled=true;$('channel-editor-close').disabled=true;
    try{
        const result=await (await api('/api/channel-groups/'+encodeURIComponent(g.id)+'/split',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({revision:g.revision})})).json();
        libraryData=libraryData.filter(x=>x.id!==g.id).concat(result.channels);editingChannel=null;hideChannelEditor();renderChannels();feedback('Каналы разъединены');await loadChannelLibrary();
        if(!aliasDrafts.size){if(!$('channel-alias-dialog').hidden)await loadAliasLibrary();else aliasData=null}
    }catch(e){if(!$('channel-editor').hidden)channelEditorError(e.message);else feedback(e.message)}
    finally{channelEditorBusy=false;$('channel-editor-split').disabled=false;$('channel-editor-save').disabled=false;$('channel-editor-close').disabled=false}
};
function qualitySummary(q){
    if(!q||!q.scores?.length)return 'Недостаточно одинаковых свежих дней для оценки качества.';
    return q.scores.map(s=>s.id+': '+s.score+' / 100 · покрытие '+s.coverage_percent+'% · описания '+s.description_percent+'% · пропуски '+s.gap_minutes+' мин').join('\n')
        +'\nРекомендация: '+q.recommended+(q.reason==='comparable_quality'?' (существенного преимущества нет)':'');
}
async function loadMergeQuality(draft){
    const out=$('channel-merge-quality'),save=$('channel-merge-save'),primary=$('channel-merge-primary');
    out.textContent='Сравнение качества исходных расписаний…';save.disabled=true;primary.disabled=true;
    try{
        const q=await (await api('/api/channel-groups/schedule-quality',{method:'POST',headers:{'Content-Type':'application/json'},
            body:JSON.stringify({groups:draft.map(g=>({id:g.id,revision:g.revision}))})})).json();
        if(mergeDraft!==draft||!$('channel-merge-dialog').open)return;
        const established=draft.some(g=>g.members.length>1);
        out.textContent=qualitySummary(q)+(established?'\nСуществующие приоритеты сохранены; изменить их можно в редакторе.':'');
        if(!established&&q.scores.length&&q.recommended)primary.value=q.recommended;
    }catch(e){if(mergeDraft===draft&&$('channel-merge-dialog').open)out.textContent='Оценка недоступна: '+e.message}
    finally{if(mergeDraft===draft){save.disabled=false;primary.disabled=draft.some(g=>g.members.length>1)}}
}
function mergeError(message){const out=$('channel-merge-error');out.textContent=message;out.hidden=!message}
function openChannelMerge(groups){
    if(mergeBusy||$('channel-merge-dialog').open)return;
    if(groups.length<2||groups.some(g=>!g||!canSelectChannel(g))||groups.reduce((n,g)=>n+g.members.length,0)>50)return;
    mergeDraft=groups;
    const root=$('channel-merge-list');root.replaceChildren();
    for(const g of mergeDraft){
        const row=el('div',g.name+' · '+g.id,'channel-merge-row');
        if(g.members.length>1)row.append(el('small',g.members.map(m=>m.id).join(' / ')));
        root.append(row)
    }
    const established=mergeDraft.filter(g=>g.members.length>1),keep=$('channel-merge-keep');
    keep.replaceChildren();
    for(const g of established.length?established:mergeDraft){const o=el('option',g.name+' · '+g.id);o.value=g.id;keep.append(o)}
    renderMergePrimary();
    mergeError('');$('channel-merge-dialog').showModal();loadMergeQuality(mergeDraft)
}
function renderMergePrimary(){
    const select=$('channel-merge-primary'),keep=mergeDraft.find(g=>g.id===$('channel-merge-keep').value);
    const previous=select.value;
    select.replaceChildren();
    const established=mergeDraft.some(g=>g.members.length>1);
    for(const m of established?keep.members.slice(0,1):mergeDraft.flatMap(g=>g.members)){
        const o=el('option',m.name+' · '+m.id);o.value=m.id;select.append(o)
    }
    if(!established&&[...select.options].some(o=>o.value===previous))select.value=previous;
    select.disabled=established||$('channel-merge-save').disabled;
}
$('channel-merge-keep').onchange=renderMergePrimary;
$('channel-merge-open').onclick=()=>openChannelMerge([...channelSelection].map(id=>libraryData.find(g=>g.id===id)));
$('channel-merge-close').onclick=()=>{if(!mergeBusy)$('channel-merge-dialog').close()};
$('channel-merge-dialog').addEventListener('cancel',e=>{if(mergeBusy)e.preventDefault()});
$('channel-merge-save').onclick=async()=>{
    if(mergeBusy)return;
    const primary=$('channel-merge-primary').value,keep=$('channel-merge-keep').value,groupIds=mergeDraft.map(g=>g.id);
    const ids=mergeDraft.flatMap(g=>g.members.map(m=>m.id));
    const established=mergeDraft.some(g=>g.members.length>1);
    const priority=established?[mergeDraft.find(g=>g.id===keep),...mergeDraft.filter(g=>g.id!==keep)].flatMap(g=>g.members.map(m=>m.id)):[primary,...ids.filter(id=>id!==primary)];
    const data={groups:mergeDraft.map(g=>({id:g.id,revision:g.revision})),keep,priority};
    mergeBusy=true;mergeError('');
    for(const id of ['channel-merge-save','channel-merge-close','channel-merge-keep','channel-merge-primary'])$(id).disabled=true;
    try{
        const group=await (await api('/api/channel-groups/merge',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)})).json();
        // Keep the duplicate workspace behind this confirmation dialog.
        // Consume every cached candidate involving an absorbed raw identity.
        const position=duplicatePosition();
        libraryData=libraryData.filter(g=>!groupIds.includes(g.id)).concat(group);
        for(const id of groupIds)channelSelection.delete(id);
        $('channel-merge-dialog').close();renderChannels();
        consumeDuplicateCandidates(ids,null,position,'Каналы объединены: '+group.name);
        consumeBatchReview(ids);
        if(!aliasDrafts.size)aliasData=null;
        feedback('Каналы объединены');await loadChannelLibrary();
    }catch(e){if($('channel-merge-dialog').open)mergeError(e.message);else feedback(e.message)}
    finally{mergeBusy=false;for(const id of ['channel-merge-save','channel-merge-close','channel-merge-keep','channel-merge-primary'])$(id).disabled=false;if($('channel-merge-dialog').open)renderMergePrimary()}
};
function remainingDuplicateItems(items,mergedIds=[],excludedPair=null){
    const removed=new Set(mergedIds);
    return items.filter(item=>{
        const a=item.left.id,b=item.right.id;
        if(removed.has(a)||removed.has(b))return false;
        return !excludedPair||!((a===excludedPair[0]&&b===excludedPair[1])||(b===excludedPair[0]&&a===excludedPair[1]))
    });
}
function duplicatePosition(){
    const dialog=$('channel-duplicates-dialog'),table=dialog.querySelector('.channel-duplicates-table');
    return {dialog:window.scrollY,top:table.scrollTop,left:table.scrollLeft}
}
function restoreDuplicatePosition(position){
    if(!position||$('channel-duplicates-dialog').hidden)return;
    const dialog=$('channel-duplicates-dialog'),table=dialog.querySelector('.channel-duplicates-table');
    window.scrollTo(0,position.dialog);table.scrollTop=position.top;table.scrollLeft=position.left
}
function duplicateStatus(message=''){
    if(!duplicateData)return;
    const d=duplicateData;
    $('channel-duplicates-status').textContent=(message?message+' · ':'')+
        'Осталось в результатах: '+fmt(d.items.length)+' · Убрано из списка: '+fmt(duplicateResolved)+
        ' · Поиск: '+(duplicateQuery||'все каналы')+' · '+d.window_start.slice(0,10)+' — '+d.window_end.slice(0,10)+' UTC'+
        (d.truncated?' · Результат ограничен, уточните поиск.':'');
    $('channel-duplicates-summary').textContent='Первоначально найдено '+fmt(d.total_candidates)+' пар · '+fmt(d.content_candidates)+' дополнительных по расписанию · '+fmt(d.fingerprint_channels)+' каналов в индексе · '+fmt(d.shift_conflicts)+' исключено из-за обозначений часового сдвига';
}
function consumeDuplicateCandidates(ids,pair,position,message){
    if(!duplicateData)return;
    const remaining=remainingDuplicateItems(duplicateData.items,ids,pair);
    duplicateResolved+=duplicateData.items.length-remaining.length;
    duplicateData={...duplicateData,items:remaining};
    duplicateStatus(message);
    // paginate() clamps the page only if the final page disappeared.
    // The filter, query, page size and scroll positions stay intact.
    if(!$('channel-duplicates-dialog').hidden){
        renderDuplicates();restoreDuplicatePosition(position);
    }
}
const duplicateLabels={strong:'Высокое совпадение',uncertain:'Частичное совпадение',insufficient:'Недостаточно данных',different:'Расписания различаются'};
function appendShiftEvidence(node,shift,left,right){
    if(!shift||!shift.minutes)return;
    const label=g=>g.name?g.name+' · '+g.id:g.id;
    const earlier=shift.minutes>0?left:right,later=shift.minutes>0?right:left;
    node.append(el('b','Сдвиг: '+fmt(Math.abs(shift.minutes))+' мин','duplicate-warning'),
        el('small','Раньше: '+label(earlier)),
        el('small','Позже: '+label(later)),
        el('small','После совмещения: '+fmt(shift.percent)+'% · '+fmt(shift.matched)+' передач'),
        el('small','Какой источник соответствует эфиру — не установлено.'));
    if(shift.examples?.length){
        const d=el('details');d.append(el('summary','Примеры сдвига (UTC)'));
        for(const x of shift.examples)d.append(el('div',left.id+': '+x.left_start.slice(0,16).replace('T',' ')+' '+x.left+' / '+right.id+': '+x.right_start.slice(0,16).replace('T',' ')+' '+x.right));
        node.append(d)
    }
}
function renderDuplicates(){
    const body=$('channel-duplicates-rows');body.replaceChildren();
    if(!duplicateData)return;
    const filter=$('channel-duplicates-filter').value;
    const items=duplicateData.items.filter(x=>!filter||(filter==='shift'?Boolean(x.schedule.shift):x.schedule.status===filter));
    for(const item of paginate('channel-duplicates',items,$('channel-duplicates-pager'),renderDuplicates)){
        const tr=el('tr'),names=el('td'),comparison=el('td'),actions=el('td'),s=item.schedule;
        for(const g of [item.left,item.right]){
            names.append(el('b',g.name),el('small',sourceTitle(g.source)+' · '+g.id));
            if(g.source_name!==g.name)names.append(el('small','У поставщика: '+g.source_name));
        }
        names.append(el('small',item.reason==='schedule'?'Найдено по расписанию, независимо от имени':item.reason==='name'?'Совпадение имени / алиаса':'Совпадение без HD / SD / UHD / 4K'));
        if(item.fingerprint)names.append(el('small',fmt(item.fingerprint.sequences)+' общих последовательностей · '+fmt(item.fingerprint.span_hours)+' ч между ними'));
        comparison.append(el('b',duplicateLabels[s.status],s.status==='different'?'duplicate-warning':''));
        if(s.percent!==null)comparison.append(el('div',fmt(s.percent)+'% после нормализации · '+fmt(s.matched)+' совпало'));
        if(s.exact_percent!==null&&s.exact_percent!==undefined)comparison.append(el('small','Прежний точный результат: '+fmt(s.exact_percent)+'%'));
        if(s.format_matches)comparison.append(el('small','Разное оформление: '+fmt(s.format_matches)));
        if(s.episode_detail_matches)comparison.append(el('small','Совпали номера серий с дополнительными подзаголовками: '+fmt(s.episode_detail_matches)));
        if(s.detail_matches)comparison.append(el('small','Дополнительные детали / порядок названия: '+fmt(s.detail_matches)));
        if(s.anchor_count!==undefined)comparison.append(el('small','Подтверждённые совпадения с длительностью: '+fmt(s.anchor_count)));
        if(s.sequence_distinct_transitions!==undefined)comparison.append(el('small','Последовательность: '+fmt(s.sequence_distinct_transitions)+' разных переходов · '+fmt(s.sequence_duration_bands)+' групп длительности · покрытие '+fmt(s.sequence_coverage_percent)+'%'));
        if(s.parts_left||s.parts_right)comparison.append(el('small','Части передач сведены в блоки: '+fmt(s.parts_left)+' / '+fmt(s.parts_right)));
        if(s.range_parts_left||s.range_parts_right)comparison.append(el('small','Блоки диапазонов серий: '+fmt(s.range_parts_left)+' / '+fmt(s.range_parts_right)));
        if(s.inferred_blocks)comparison.append(el('small','Блоки без номеров отдельных серий: '+fmt(s.inferred_blocks)+' · требуют проверки'));
        if(item.history)comparison.append(el('small','Независимые дни: '+fmt(item.history.count)+' / '+fmt(item.history.required)+(item.history.days.length?' · '+item.history.days.join(', '):'')));
        if(item.auto_blocker)comparison.append(el('small','Авто: '+(autoBlockerLabels[item.auto_blocker]||item.auto_blocker),'duplicate-warning'));
        else if(item.auto_blocker===null)comparison.append(el('small','Критерии пары выполнены; массовый план проверяет конкурентов и лимиты'));
        if(s.median_start_delta_seconds!==null&&s.median_start_delta_seconds!==undefined)comparison.append(el('small','Медианное расхождение начала: '+fmt(s.median_start_delta_seconds)+' с'));
        if(s.duration_known)comparison.append(el('small','Длительность: '+fmt(s.duration_agree)+' / '+fmt(s.duration_known)+' совпало'));
        if(s.duration_explained?.boundary)comparison.append(el('small','Обрезано на границе окна сравнения: '+fmt(s.duration_explained.boundary)));
        if(s.duration_explained?.tail_gap)comparison.append(el('small','Пропуск окончания подтверждён соседними передачами: '+fmt(s.duration_explained.tail_gap)));
        if(s.duration_explained?.adjacent)comparison.append(el('small','Окончание подтверждено соседними передачами: '+fmt(s.duration_explained.adjacent)));
        if(s.unmatched_left||s.unmatched_right){comparison.append(el('small','Не совпало: '+fmt(s.unmatched_left)+' / '+fmt(s.unmatched_right)));if(s.missing_intervals_only)comparison.append(el('small','Несопоставленные записи находятся в пробелах расписания · '+fmt(Math.round(s.unmatched_seconds/60))+' мин'));}
        if(s.shift)appendShiftEvidence(comparison,s.shift,item.left,item.right);
        const reasonLabels={episode:'Номер серии / сезона',subtitle:'Подзаголовок',duration:'Длительность',duration_boundary:'Обрезка на границе окна',duration_adjacent:'Расхождение окончания между совпавшими передачами',duration_tail_gap:'Пустой интервал до следующей совпавшей передачи',format:'Оформление названия',detail:'Дополнительные сведения',episode_detail:'Совпавшая серия с подзаголовком',reordered:'Переставленные части названия',unmatched:'Нет соответствия'};
        if(Object.keys(s.conflicts||{}).length)comparison.append(el('small',Object.entries(s.conflicts).map(([k,n])=>(reasonLabels[k]||k)+': '+n).join(' · '),'duplicate-warning'));
        if(s.differences?.length){const d=el('details');d.append(el('summary','Причины различий (UTC)'));for(const x of s.differences)d.append(el('div',(reasonLabels[x.kind]||x.kind)+': '+(x.left_start?.slice(11,16)||'—')+' '+(x.left||'—')+' / '+(x.right_start?.slice(11,16)||'—')+' '+(x.right||'—')+(x.kind.startsWith('duration')?' · окончания '+(x.left_stop?.slice(11,16)||'—')+' / '+(x.right_stop?.slice(11,16)||'—')+' · разница '+fmt(Math.round((x.duration_delta_seconds||0)/60))+' мин':'')));comparison.append(d)}
        comparison.append(el('small',fmt(s.left_count)+' / '+fmt(s.right_count)+' передач · '+fmt(s.overlap_hours)+' ч общего периода'));
        if(s.examples.length){
            const details=el('details');details.append(el('summary','Примеры передач (UTC)'));
            for(const e of s.examples)details.append(el('div',e.start.slice(0,16).replace('T',' ')+' / '+e.other_start.slice(11,16)+' · '+e.title));
            comparison.append(details);
        }
        const b=el('button','Проверить и объединить','secondary');b.type='button';
        // Even a conflicting result is reviewable through manual selection,
        // but the suggestion itself must not offer a shortcut to merge it.
        b.disabled=s.status==='different';
        b.onclick=async()=>{
            if(duplicateBusy)return;
            duplicateBusy=true;b.disabled=true;$('channel-duplicates-scan').disabled=true;
            try{
                await loadChannelLibrary();
                const pair=[item.left,item.right].map(g=>libraryData.find(row=>row.id===g.id&&row.revision===g.revision&&canSelectChannel(row)));
                if(pair.some(g=>!g)){throw Error('Каналы изменились. Повторите поиск.')}
                if(!$('channel-duplicates-dialog').hidden)openChannelMerge(pair);
            }catch(e){$('channel-duplicates-status').textContent=e.message}
            finally{duplicateBusy=false;b.disabled=s.status==='different';$('channel-duplicates-scan').disabled=false}
        };
        const x=el('button','Не объединять','secondary');x.type='button';x.onclick=async()=>{
            if(duplicateBusy||!confirm('Исключить эту пару из предложений и автообъединения?'))return;
            duplicateBusy=true;x.disabled=true;$('channel-duplicates-scan').disabled=true;
            const pair=[item.left.id,item.right.id],position=duplicatePosition();
            try{
                await setMergeExclusion(pair,true);
                consumeDuplicateCandidates([],pair,position,'Пара исключена');
            }catch(e){$('channel-duplicates-status').textContent=e.message}
            finally{duplicateBusy=false;x.disabled=false;$('channel-duplicates-scan').disabled=false}
        };
        actions.append(b,x);tr.append(names,comparison,actions);body.append(tr)
    }
    if(!items.length){const tr=el('tr'),td=el('td','Нет совпадений по выбранному фильтру','muted');td.colSpan=3;tr.append(td);body.append(tr)}
}
async function scanDuplicates(){
    if(duplicateBusy)return;
    duplicateBusy=true;$('channel-duplicates-scan').disabled=true;
    duplicateData=null;duplicateResolved=0;$('channel-duplicates-rows').replaceChildren();$('channel-duplicates-pager').replaceChildren();$('channel-duplicates-summary').textContent='';
    $('channel-duplicates-status').textContent='Сравнение локальных расписаний…';
    try{
        const q=$('channel-duplicates-query').value.trim();
        duplicateData=await json('/api/channel-groups/duplicates?q='+encodeURIComponent(q));
        duplicateQuery=q;duplicateStatus();
        resetListPage('channel-duplicates');renderDuplicates();
        restoreDuplicatePosition({dialog:0,top:0,left:0});
    }catch(e){$('channel-duplicates-status').textContent=e.message}
    finally{duplicateBusy=false;$('channel-duplicates-scan').disabled=false}
}
$('channel-duplicates-open').onclick=()=>{if(!switchChannelWorkspace('duplicates'))return;if(duplicateData){duplicateStatus();renderDuplicates()}else scanDuplicates()};
$('channel-duplicates-close').onclick=()=>switchChannelWorkspace('list');
$('channel-duplicates-scan').onclick=scanDuplicates;
$('channel-duplicates-query').addEventListener('keydown',e=>{if(e.key==='Enter'){e.preventDefault();scanDuplicates()}});
$('channel-duplicates-filter').onchange=()=>{resetListPage('channel-duplicates');renderDuplicates()};
let batchPlans=[],batchSelected=new Set(),batchBusy=false,batchReview=[],batchLoaded=false;
async function setMergeExclusion(ids,excluded){
    return (await api('/api/channel-groups/exclusions',{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({ids,excluded})})).json()
}
function batchButtons(){
    $('channel-batch-apply').disabled=batchBusy||!batchSelected.size;
    $('channel-auto-apply').disabled=batchBusy||!batchPlans.some(p=>p.auto);
    for(const id of ['channel-batch-refresh','channel-batch-select'])$(id).disabled=batchBusy
}
const autoBlockerLabels={shift_version_schedule:'Часовая версия: требуется строгое совпадение UTC',time_correction:'Индивидуальная поправка времени · отдельный канал',source_pair:'Один источник или неподдерживаемая пара',unverified_name:'Имя поставщика не подтверждено',name_or_shift:'Несовместимые названия / часовой сдвиг',renamed_pending:'Разные названия: нужны независимые подтверждения',renamed_schedule:'Разные названия: недостаточно строгого совпадения',variant_schedule:'Вариант названия: недостаточно строгого совпадения',component_size:'Слишком много участников',missing_member:'Исходный канал отсутствует',missing_link:'Нет прямого сравнения участников',excluded_link:'Пара исключена',custom_metadata:'Пользовательские настройки канала',source_scope:'Источник выключен или разные часовые пояса',region:'Региональная привязка требует проверки',schedule:'Недостаточно строгих доказательств расписания',history_pending:'Ожидаются независимые подтверждения',few_days:'Недостаточно дней исходного сбора',stale_scope:'Нет отметки сбора в текущей области',stale_data:'Устаревшие исходные расписания',fresh_overlap:'Недостаточно совпадений в отдельном свежем периоде',invalid_stamp:'Некорректная отметка сбора',member_evidence:'Недостаточно данных участника группы'};
function renderBatch(){
    const body=$('channel-batch-rows');body.replaceChildren();
    for(const [i,p] of batchPlans.entries()){
        const tr=el('tr'),pick=el('td'),check=document.createElement('input');check.type='checkbox';check.checked=batchSelected.has(i);check.disabled=batchBusy;
        check.onchange=()=>{if(check.checked)batchSelected.add(i);else batchSelected.delete(i);batchButtons()};pick.append(check);
        const info=el('td');info.append(el('b',p.name),el('small',p.ids.join(' / ')),el('small','Сохранить: '+p.keep));if(p.combination)info.append(el('small','Объединение групп · '+fmt(p.member_count)+' исходных каналов'));else if(p.extension)info.append(el('small','Расширение группы · добавить '+p.priority[p.priority.length-1]+' в резерв'));if(p.pair_count)info.append(el('small',fmt(p.pair_count)+' подтверждённых сравнений · '+fmt(p.member_count||p.ids.length)+' каналов'));
        const score=el('td');score.append(el('b',fmt(p.percent)+'% · '+fmt(p.matched)+' передач'),el('small',p.priority[0]),el('small',p.auto?(p.evidence==='name_variant'?'Вариант названия подтверждён расписанием':p.evidence==='renamed_history'?'Разные названия подтверждены историей':p.evidence==='component'?'Все участники попарно подтверждены':p.evidence==='history'?'Подтверждено независимыми наблюдениями':p.evidence==='duration_tail_gap'?'Подтверждено: пропуск окончания передачи':p.evidence==='duration_boundary'?'Подтверждено: границы передач':p.evidence==='gap'?'Подтверждено: пробел в данных':p.evidence==='sequence'?'Подтверждено последовательностью и границами':p.evidence==='contextual'?'Подтверждено длительным сравнением':'Строгое совпадение'):'Ручное подтверждение'));if(p.format_matches)score.append(el('small','Точное '+fmt(p.exact_percent)+'% · объяснено '+fmt(p.format_matches)+' различий оформления'));if(p.detail_matches)score.append(el('small','Дополнительные сведения: '+fmt(p.detail_matches)));if(p.episode_detail_matches)score.append(el('small','Совпавшие серии с подзаголовком: '+fmt(p.episode_detail_matches)));if(p.parts_left||p.parts_right)score.append(el('small','Части передач: '+fmt(p.parts_left)+' / '+fmt(p.parts_right)));if(p.history?.count||p.auto_blocker==='history_pending')score.append(el('small','Независимые дни: '+fmt(p.history.count)+' / '+fmt(p.history.required)));if(p.refuted_alternatives)score.append(el('small','Отсеяно альтернатив с другим содержанием или временем: '+fmt(p.refuted_alternatives)));if(!p.auto&&p.auto_blocker)score.append(el('small',autoBlockerLabels[p.auto_blocker]||p.auto_blocker,'duplicate-warning'));if(p.reason==='schedule')score.append(el('small','Найдено по содержанию'));if(p.reason==='variant')score.append(el('small','Вариант названия'));if(p.diagnostic?.sequence_distinct_transitions!==undefined&&p.detail_matches)score.append(el('small','Переходы: '+fmt(p.diagnostic.sequence_distinct_transitions)+' · длительности: '+fmt(p.diagnostic.sequence_duration_bands)+' · покрытие '+fmt(p.diagnostic.sequence_coverage_percent)+'%'));
        if(p.schedule_quality){const d=el('details');d.append(el('summary',p.schedule_quality.applied?'Основной по качеству EPG':'Оценка качества EPG'),el('small',qualitySummary(p.schedule_quality)));score.append(d)}
        tr.append(pick,info,score);body.append(tr)
    }
    batchButtons();renderBatchReview()
}
const reviewReasons={shifted_competitor:'Подтверждённый сдвиг: отдельное расписание, не блокирует другие пары',refuted_competitor:'Разные расписания подтверждены; не блокирует другие пары',scan_limit:'Поиск достиг лимита',batch_limit:'Следующий пакет',held:'Независимый режим',ambiguous:'Несколько кандидатов',group_review:'Нужна проверка участников группы',uncertain:'Частичное совпадение / различия метаданных',insufficient:'Недостаточно общего расписания',different:'Разные расписания',alias_limit:'Лимит алиасов'};
function renderBatchReview(){
    const body=$('channel-batch-review-rows');body.replaceChildren();
    const q=$('channel-batch-review-query').value.trim().toLowerCase(),filter=$('channel-batch-review-filter').value;
    const rows=batchReview.filter(r=>(!filter||(filter==='name'?r.match_reason==='name':filter==='shift'?Boolean(r.shift):r.status===filter))&&
        r.groups.map(g=>g.name+' '+g.id).concat(r.raw_ids).join(' ').toLowerCase().includes(q));
    $('channel-batch-review-count').textContent=fmt(rows.length)+' из '+fmt(batchReview.length)+' пар вне пакета';
    for(const r of paginate('channel-batch-review',rows,$('channel-batch-review-pager'),renderBatchReview)){
        const tr=el('tr'),names=el('td'),why=el('td'),actions=el('td');
        for(const g of r.groups)names.append(el('b',g.name),el('small',g.id));
        names.append(el('small',r.match_reason==='name'?'Совпадение имени / алиаса':r.match_reason==='quality'?'Вариант HD / SD':r.match_reason==='variant'?'Вариант названия':'По расписанию'));
        why.append(el('b',reviewReasons[r.reason]||r.reason),el('small',duplicateLabels[r.status]+' · '+(r.percent===null?'—':fmt(r.percent)+'%')+' · '+fmt(r.overlap_hours)+' ч'));
        if(r.diagnostic?.conflicts?.duration)why.append(el('small','Длительность: '+fmt(r.diagnostic.duration_agree)+' / '+fmt(r.diagnostic.duration_known)+' · конфликтов '+fmt(r.diagnostic.conflicts.duration)));
        if(r.component_blocker){
            const b=r.component_blocker;
            why.append(el('small','Группа: '+(autoBlockerLabels[b.reason]||reviewReasons[b.reason]||b.reason),'duplicate-warning'));
            if(b.raw_ids.length)why.append(el('small',b.raw_ids.join(' / ')+(b.percent===null?'':' · '+fmt(b.percent)+'%')));
        }
        if(r.competitor_count){
            const d=el('details');d.append(el('summary','Другие кандидаты: '+fmt(r.competitor_count)));
            for(const g of r.competitors)d.append(el('div',g.name+' · '+g.id));
            if(r.competitor_count>r.competitors.length)d.append(el('small','Показаны первые '+fmt(r.competitors.length)));
            why.append(d)
        }
        if(r.shift)appendShiftEvidence(why,r.shift,r.shift_left,r.shift_right);
        if(r.manual){
            const b=el('button','Проверить и объединить','secondary');b.type='button';b.disabled=batchBusy;
            b.onclick=async()=>{if(batchBusy||mergeBusy)return;batchBusy=true;b.disabled=true;
                try{await loadChannelLibrary();
                    const pair=r.groups.map(g=>libraryData.find(x=>x.id===g.id&&x.revision===g.revision&&canSelectChannel(x)));
                    if(pair.some(g=>!g))throw Error('Каналы изменились. Пересчитайте предложения.');
                    if(!$('channel-batch-dialog').hidden)openChannelMerge(pair)
                }catch(e){$('channel-batch-status').textContent=e.message}
                finally{batchBusy=false;b.disabled=false}};
            actions.append(b)
        }
        tr.append(names,why,actions);body.append(tr)
    }
}
function consumeBatchReview(ids){
    const removed=new Set(ids);
    if(!batchPlans.length&&!batchReview.length)return;
    const selected=batchPlans.filter((p,i)=>batchSelected.has(i)&&!p.ids.some(id=>removed.has(id)));
    batchPlans=batchPlans.filter(p=>!p.ids.some(id=>removed.has(id)));
    batchSelected=new Set(batchPlans.map((p,i)=>selected.includes(p)?i:-1).filter(i=>i>=0));
    batchReview=batchReview.filter(r=>!r.ids.some(id=>removed.has(id))&&!r.raw_ids.some(id=>removed.has(id)));
    if(!$('channel-batch-dialog').hidden){$('channel-batch-status').textContent=fmt(batchPlans.length)+' операций осталось · '+fmt(batchReview.length)+' вне пакета';renderBatch()}
}
$('channel-batch-review-query').oninput=()=>{resetListPage('channel-batch-review');renderBatchReview()};
$('channel-batch-review-filter').onchange=()=>{resetListPage('channel-batch-review');renderBatchReview()};
async function loadBatch(){
    if(batchBusy)return;
    batchBusy=true;batchSelected.clear();batchPlans=[];batchReview=[];renderBatch();
    $('channel-batch-status').textContent='Проверка локальных данных…';
    try{
        const [plan,history]=await Promise.all([json('/api/channel-groups/merge-plan'),json('/api/channel-groups/merge-history')]);
        batchLoaded=true;batchPlans=plan.plans;batchReview=plan.review||[];resetListPage('channel-batch-review');
        const last=plan.periodic_last;
        const attempt=plan.periodic_attempt;
        const attemptLabels={started:'Проверка начата (нет отметки о завершении)',no_fresh_data:'Недостаточно свежих данных обоих источников',source_scope:'Оба источника должны быть включены',no_new_data:'Нет новых успешно собранных расписаний',cancelled:'Сбор или проверка остановлены',recovery:'Ожидание восстановления источников',busy:'Занят поиск дубликатов',cooldown:'Интервал 6 часов ещё не прошёл',disabled:'Режим выключен',error:'Ошибка проверки (см. журнал)',completed:'Проверка завершена'};
        $('channel-batch-periodic').textContent='Периодическое автообъединение: '+(plan.periodic_enabled?'включено':'выключено')+(last?' · последняя проверка '+last.finished_at.slice(0,16).replace('T',' ')+' UTC · объединений '+fmt(last.merged)+' · расширений '+fmt(last.extensions)+' · новых наблюдений '+fmt(last.new_observations||0):' · ещё не завершалась')+(attempt&&attempt.status!=='completed'?' · '+(attemptLabels[attempt.status]||attempt.status)+' ('+attempt.at.slice(0,16).replace('T',' ')+' UTC)':'');
        $('channel-batch-status').textContent=fmt(plan.plans.length)+' операций · '+fmt(plan.plans.filter(p=>p.extension).length)+' расширений групп · '+fmt(plan.plans.filter(p=>p.auto).length)+' строгих'+' · '+fmt(batchReview.length)+' вне пакета'+(plan.scan_truncated?' · Поиск неполный, автоматический пакет заблокирован.':plan.truncated?' · Лимит пакета, повторите после обработки.':'');
        const stats=plan.statistics;
        if(stats){
            const r=stats.routing, c=stats.periodic_cumulative,a=stats.audit_cumulative,q=stats.quality_history;
            $('channel-batch-periodic').textContent+=' · Групп '+fmt(stats.groups)+' · На защите '+fmt(stats.held_groups)
                +(c?' · Завершённых запусков с начала учёта '+fmt(c.runs)+' · Автоопераций '+fmt(c.merged):' · Накопительной истории пока нет')
                +(a?' · Защитных остановок '+fmt(a.suspended)+' · Возвратов '+fmt(a.resumed):'')
                +(r.enabled?' · Сегодня/завтра: дней от другого ID '+fmt(r.from_other_id)+' из '+fmt(r.channel_days)+' · от резерва '+fmt(r.from_reserve):' · Маршрутизация выключена');
            if(q)$('channel-batch-periodic').textContent+=' · Качество: '+fmt(q.checks)+' проверок · '+fmt(q.automatic_switches)+' автоматических и '+fmt(q.manual_switches)+' ручных смен основного с начала учёта 0.0.1.131';
            for(const [source,s] of Object.entries(stats.collection)){
                if(s.delegation_recorded_runs)$('channel-batch-periodic').textContent+=' · '+source+': исключено кандидатов '+fmt(s.delegated_candidates)+' ('+fmt(s.delegation_recorded_runs)+' записей сборов)';
                if(s.limit_recorded_runs)$('channel-batch-periodic').textContent+=' · в пределах прежней очереди '+fmt(s.delegated_within_limit);
                if(s.call_recorded_runs)$('channel-batch-periodic').textContent+=' · вызовов сбора дня '+fmt(s.schedule_calls)+' ('+fmt(s.call_recorded_runs)+' записей сборов)';
            }
        }
        const ex=$('channel-batch-exclusions');ex.replaceChildren();
        if(plan.component_plans)$('channel-batch-status').textContent+=' · Операций из 3 и более записей: '+fmt(plan.component_plans);
        if(plan.combination_plans)$('channel-batch-status').textContent+=' · Объединений групп: '+fmt(plan.combination_plans);
        if(plan.refuted_competitors)$('channel-batch-status').textContent+=' · Разные расписания не блокируют: '+fmt(plan.refuted_competitors);
        if(plan.shifted_competitors)$('channel-batch-status').textContent+=' · Сдвинутые расписания не блокируют: '+fmt(plan.shifted_competitors);
        if(plan.corrected_competitors)$('channel-batch-status').textContent+=' · Каналы с поправкой не блокируют: '+fmt(plan.corrected_competitors);
        if(plan.blockers&&Object.keys(plan.blockers).length)$('channel-batch-status').textContent+=' · Причины: '+Object.entries(plan.blockers).map(([k,n])=>(autoBlockerLabels[k]||reviewReasons[k]||k)+' '+fmt(n)).join('; ');
        for(const ids of plan.exclusions){const row=el('div',undefined,'channel-priority-row'),b=el('button','Вернуть в поиск','secondary');b.type='button';b.onclick=async()=>{if(batchBusy)return;try{await setMergeExclusion(ids,false);await loadBatch()}catch(e){$('channel-batch-status').textContent=e.message}};row.append(el('div',ids.join(' / ')),b);ex.append(row)}
        if(!plan.exclusions.length)ex.append(el('small','Нет исключений'));
        const log=$('channel-batch-history');log.replaceChildren();
        for(const item of history.items){const row=el('div',undefined,'channel-priority-row'),info=el('div');info.append(el('b',item.group_id),el('small',item.members.join(' / ')),el('small',item.created_at.slice(0,16).replace('T',' ')+' UTC · '+({manual:'Вручную',batch:'Массовое',auto:'Авто',extend_manual:'Расширение вручную',extend_batch:'Расширение группы',extend_auto:'Авторасширение',combine_manual:'Объединение групп вручную',combine_batch:'Массовое объединение групп',combine_auto:'Автообъединение групп'}[item.mode]||item.mode)+(item.undone_at?' · отменено':'')));const b=el('button','Отменить','secondary');b.type='button';b.disabled=!item.can_undo;b.onclick=async()=>{if(batchBusy||!confirm('Отменить это объединение?'))return;try{await api('/api/channel-groups/merge-history/'+item.id+'/undo',{method:'POST'});await loadChannelLibrary();await loadBatch()}catch(e){$('channel-batch-status').textContent=e.message}};row.append(info,b);log.append(row)}
        if(!history.items.length)log.append(el('small','Нет операций'));
        appendQualityHistory(log,null,true);
    }catch(e){$('channel-batch-status').textContent=e.message}
    finally{batchBusy=false;renderBatch()}
}
async function applyBatch(mode){
    if(batchBusy)return;
    const plans=batchPlans.filter((p,i)=>mode==='auto'?p.auto:batchSelected.has(i));
    if(!plans.length||!confirm('Выполнить '+plans.length+' операций объединения? Проверьте версии каналов, регионы и часовые сдвиги.'))return;
    batchBusy=true;renderBatch();
    try{
        const payload={mode,plans:plans.map(({ids,groups,keep,priority})=>({ids,groups,keep,priority}))};
        const result=await (await api('/api/channel-groups/merge-batch',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)})).json();
        feedback('Выполнено объединений: '+result.channels.length);await loadChannelLibrary();
        batchBusy=false;await loadBatch();
    }catch(e){$('channel-batch-status').textContent=e.message}
    finally{batchBusy=false;renderBatch()}
}
$('channel-batch-open').onclick=()=>{if(switchChannelWorkspace('batch')&&!batchLoaded)loadBatch()};
$('channel-batch-close').onclick=()=>switchChannelWorkspace('list');
$('channel-batch-dialog').addEventListener('cancel',e=>{if(batchBusy)e.preventDefault()});
$('channel-batch-refresh').onclick=loadBatch;
$('channel-batch-select').onclick=()=>{batchSelected=new Set(batchPlans.map((p,i)=>p.auto?i:-1).filter(i=>i>=0));renderBatch()};
$('channel-batch-apply').onclick=()=>applyBatch('batch');
$('channel-auto-apply').onclick=()=>applyBatch('auto');
let auditData=null,auditBusy=false;
const auditLabels={conflict:'Конфликт',review:'Требует проверки',scope:'Разные области',insufficient:'Недостаточно данных',disabled:'Источник выключен / исключён',unchecked:'Не проверено',verified:'Строгое совпадение'};
const auditReasons={missing_member:'Исходный канал отсутствует',source_disabled_or_excluded:'Источник отключён или канал исключён',incompatible_scope:'Несовместимый часовой пояс или область сбора',no_common_fresh_days:'Нет общих свежих дней',not_enough_events:'Недостаточно передач в общем периоде',strict_match:'Согласованные передачи и длительность',time_shift:'Возможный устойчивый часовой сдвиг',different_content:'Существенно разные расписания',metadata_conflict:'Различия серий, подзаголовков или длительности',unmatched_events:'Есть передачи без соответствия',weak_evidence:'Не выполнены строгие критерии'};
function renderGroupAudit(){
    const body=$('channel-audit-rows');body.replaceChildren();
    if(!auditData)return;
    const filter=$('channel-audit-filter').value;
    const rows=auditData.groups.filter(g=>!filter||(filter==='held'?Boolean(g.hold):g.status===filter));
    for(const g of paginate('channel-audit',rows,$('channel-audit-pager'),renderGroupAudit)){
        const tr=el('tr'),info=el('td'),status=el('td'),reason=el('td');
        info.append(el('b',g.name),el('small',g.id),el('small','Основной: '+g.primary));
        if(g.hold)info.append(el('b','Независимый режим','duplicate-warning'),el('small','С '+g.hold.held_at.slice(0,16).replace('T',' ')+' UTC'));
        if(g.hold)reason.append(el('small','Ожидается строгое совпадение на новых исходных расписаниях'));
        status.append(el('b',auditLabels[g.status],['conflict','review','scope'].includes(g.status)?'duplicate-warning':''));
        if(!g.pairs.length)reason.append(el('small','Нужна новая проверка'));
        for(const p of g.pairs){
            const s=p.schedule,block=el('div',undefined,'channel-audit-pair');
            block.append(el('b',p.reserve),el('small',auditLabels[p.status]));
            if(s&&s.percent!==null)block.append(el('small',fmt(s.percent)+'% · '+fmt(s.matched)+' совпало · '+fmt(s.overlap_hours)+' ч'));
            if(p.days.length)block.append(el('small','Свежие дни: '+p.days.join(', ')));
            status.append(block);
            const why=el('div',undefined,'channel-audit-pair');why.append(el('small',p.reserve),el('div',auditReasons[p.reason]||p.reason));
            if(s?.shift)appendShiftEvidence(why,s.shift,{id:p.primary},{id:p.reserve});
            if(s?.differences?.length){const d=el('details');d.append(el('summary','Примеры различий (UTC)'));for(const x of s.differences.slice(0,6))d.append(el('div',(x.left_start?.slice(0,16).replace('T',' ')||'—')+' '+(x.left||'—')+' / '+(x.right_start?.slice(0,16).replace('T',' ')||'—')+' '+(x.right||'—')));why.append(d)}
            reason.append(why)
        }
        tr.append(info,status,reason);body.append(tr)
    }
    if(!rows.length){const tr=el('tr'),td=el('td','Нет групп по выбранному фильтру','muted');td.colSpan=3;tr.append(td);body.append(tr)}
}
async function loadGroupAudit(force=false){
    if(auditBusy)return;
    auditBusy=true;$('channel-audit-run').disabled=true;
    $('channel-audit-status').textContent=force?'Сравнение локальных исходных расписаний…':'Загрузка последнего отчёта…';
    try{
        auditData=force?await (await api('/api/channel-groups/audit',{method:'POST'})).json():await json('/api/channel-groups/audit');
        const d=auditData,c=d.counts;
        $('channel-audit-status').textContent=(d.checked_at?'Последняя проверка: '+d.checked_at.slice(0,16).replace('T',' ')+' UTC':'Проверка ещё не выполнялась')+
            (d.checked_at&&d.outdated?' · отчёт старше 24 ч':'')+' · '+fmt(d.groups.length)+' групп · '+fmt(d.held_count)+' в независимом режиме · '+fmt(c.verified)+' совпадают · '+fmt(c.conflict)+' конфликтов · '+fmt(c.review+c.scope)+' на проверку · '+fmt(c.insufficient)+' недостаточно данных'+(d.truncated?' · достигнут предел проверки':'');
        resetListPage('channel-audit');renderGroupAudit()
    }catch(e){$('channel-audit-status').textContent=e.message}
    finally{auditBusy=false;$('channel-audit-run').disabled=false}
}
$('channel-audit-open').onclick=()=>{if(switchChannelWorkspace('audit')&&!auditData)loadGroupAudit()};
$('channel-audit-close').onclick=()=>switchChannelWorkspace('list');
$('channel-audit-dialog').addEventListener('cancel',e=>{if(auditBusy)e.preventDefault()});
$('channel-audit-run').onclick=()=>loadGroupAudit(true);
$('channel-audit-filter').onchange=()=>{resetListPage('channel-audit');renderGroupAudit()};
let aliasData=null,aliasBusy=false;
const aliasSelected=new Map(),aliasDrafts=new Map();
const aliasOrigins={manual:'Вручную',provider:'Поставщик',merge:'Объединение',legacy:'Неизвестно',import:'Импорт',iptv:'IPTV'};
function aliasRows(){
    const q=$('channel-alias-query').value.trim().toLowerCase(),filter=$('channel-alias-filter').value;
    const conflicts=new Set((aliasData?.conflicts||[]).flatMap(c=>c.owners));
    return (aliasData?.channels||[]).filter(g=>
        (!filter||(filter==='suggestions'?g.suggestions.length:filter==='conflicts'?conflicts.has(g.id):filter==='without'?!g.aliases.length&&!g.tvg_ids.length:filter==='tvg'?g.tvg_ids.length:filter==='blocked'?g.blocked.length:filter==='rejected'?g.rejected?.length:filter==='drafts'?aliasDrafts.has(g.id):g.alias_records?.some(r=>r.provenance.some(p=>p.origin===filter))))&&
        [g.name,g.id,...g.aliases,...g.tvg_ids,...g.members.flatMap(m=>[m.id,m.name]),...(g.rejected||[]).map(r=>r.value)].join(' ').toLowerCase().includes(q))
}
function aliasButtons(){
    const n=[...aliasSelected.values()].reduce((sum,s)=>sum+s.size,0);
    $('channel-alias-selected').textContent='Выбрано: '+fmt(n)+' имён · '+fmt(aliasSelected.size)+' каналов из 100';
    $('channel-alias-apply').disabled=aliasBusy||!n||aliasDrafts.size>0;
    $('channel-alias-clear').hidden=!n;
    $('channel-alias-apply').hidden=!n;
    $('channel-alias-selected').hidden=!n;
    $('channel-alias-draft-clear').parentElement.hidden=!aliasDrafts.size;
    $('channel-alias-draft-status').hidden=!aliasDrafts.size;
    $('channel-alias-draft-save').disabled=aliasBusy||!aliasDrafts.size;
    $('channel-alias-draft-clear').disabled=aliasBusy||!aliasDrafts.size;
    $('channel-alias-draft-status').textContent='Подготовлено правок: '+fmt(aliasDrafts.size)+' / 100 каналов';
    for(const id of ['channel-alias-refresh','channel-alias-select','channel-alias-clear'])$(id).disabled=aliasBusy;
}
async function setAliasRejection(g,value,kind,rejected){
    if(aliasBusy||aliasDrafts.size)return;
    aliasBusy=true;renderAliasLibrary();
    try{
        await api('/api/channel-groups/aliases/reject',{method:'POST',headers:{'Content-Type':'application/json'},
            body:JSON.stringify({id:g.id,revision:g.revision,value,kind,rejected})});
        aliasBusy=false;await loadAliasLibrary()
    }catch(e){$('channel-alias-status').textContent=e.message}
    finally{aliasBusy=false;renderAliasLibrary()}
}
function renderAliasLibrary(){
    const body=$('channel-alias-rows');body.replaceChildren();
    const rows=aliasRows();
    for(const g of paginate('channel-alias',rows,$('channel-alias-pager'),renderAliasLibrary)){
        const tr=el('tr'),info=el('td'),values=el('td'),suggestions=el('td'),actions=el('td');
        info.append(el('b',g.name),el('small',g.id));
        for(const m of g.members)info.append(el('small',m.id+' · '+m.name));
        if(g.held)info.append(el('small','Независимый режим','duplicate-warning'));
        for(const [kind,title] of [['name','Имена'],['tvg_id','tvg-id']]){
            values.append(el('b',title));
            const records=(g.alias_records||[]).filter(r=>r.kind===kind);
            if(!records.length)values.append(el('small','—'));
            for(const r of records){
                const d=el('details');
                const origins=[...new Set(r.provenance.map(p=>aliasOrigins[p.origin]||p.origin))];
                d.append(el('summary',r.value+' · '+origins.join(', ')));
                for(const p of r.provenance){
                    d.append(el('small',(aliasOrigins[p.origin]||p.origin)+' · '+p.owner),
                        el('small','Добавлен: '+(p.added_at||'неизвестно')),
                        el('small','Последнее подтверждение: '+(p.last_seen_at||'неизвестно')));
                    if(p.raw_ids?.length)d.append(el('small',p.raw_ids.join(', ')));
                }
                values.append(d)
            }
        }
        const draft=aliasDrafts.get(g.id),editor=el('details');
        editor.open=!!draft;
        editor.append(el('summary',draft?'Правки подготовлены':'Изменить списки'));
        const names=document.createElement('textarea'),ids=document.createElement('textarea');
        names.rows=3;ids.rows=2;names.value=(draft?.aliases||g.aliases).join('\n');ids.value=(draft?.tvg_ids||g.tvg_ids).join('\n');
        names.disabled=ids.disabled=aliasBusy;
        const stage=()=>{
            if(!aliasDrafts.has(g.id)&&aliasDrafts.size>=100){$('channel-alias-status').textContent='Лимит 100 каналов';return}
            const parse=t=>t.value.split(/\r?\n/).map(x=>x.trim()).filter(Boolean);
            aliasDrafts.set(g.id,{id:g.id,revision:g.revision,aliases:parse(names),tvg_ids:parse(ids)});
            editor.querySelector('summary').textContent='Правки подготовлены';aliasButtons()
        };
        names.oninput=ids.oninput=stage;
        const nl=el('label','Имена, по одному в строке'),il=el('label','tvg-id, по одному в строке');
        nl.append(names);il.append(ids);editor.append(nl,il);values.append(editor);
        for(const p of g.suggestions){
            const row=el('div',undefined,'alias-suggestion'),check=document.createElement('input');
            check.type='checkbox';check.checked=aliasSelected.get(g.id)?.has(p.value)||false;check.disabled=aliasBusy;
            check.setAttribute('aria-label','Добавить '+p.value+' к '+g.name);
            check.onchange=()=>{
                if(check.checked){
                    if(!aliasSelected.has(g.id)&&aliasSelected.size>=100){check.checked=false;return}
                    if(!aliasSelected.has(g.id))aliasSelected.set(g.id,new Set());
                    aliasSelected.get(g.id).add(p.value)
                }else{const set=aliasSelected.get(g.id);set?.delete(p.value);if(!set?.size)aliasSelected.delete(g.id)}
                aliasButtons()
            };
            const reject=el('button','Отклонить','secondary');reject.type='button';reject.disabled=aliasBusy||aliasDrafts.size>0;
            reject.onclick=()=>setAliasRejection(g,p.value,'name',true);
            row.append(check,el('span',p.value),reject);suggestions.append(row)
        }
        for(const p of g.blocked)suggestions.append(el('small',p.value+' · '+(p.rejected?'Отклонено':p.conflicts.length?'Совпадает с '+p.conflicts.join(', '):g.held?'Группа приостановлена':g.incompatible?'Несовместимый или неполный состав':'Лимит алиасов'),'duplicate-warning'));
        const rejected=new Map((g.rejected||[]).map(r=>[r.kind+'\u0000'+r.normalized,r]));
        for(const r of rejected.values()){
            const line=el('div',undefined,'alias-suggestion'),b=el('button','Снять запрет','secondary');
            b.type='button';b.disabled=aliasBusy||aliasDrafts.size>0;b.onclick=()=>setAliasRejection(g,r.value,r.kind,false);
            line.append(el('span',r.value+' · отклонён'),b);suggestions.append(line)
        }
        for(const c of aliasData?.conflicts||[]){if(c.owners.includes(g.id))suggestions.append(el('small','Имя «'+c.value+'» используется: '+c.owners.filter(id=>id!==g.id).join(', '),'duplicate-warning'))}
        const b=el('button','✎','secondary icon-action');b.type='button';b.title='Редактировать '+g.name;b.setAttribute('aria-label',b.title);b.disabled=aliasBusy;
        b.onclick=async()=>{if(aliasDrafts.size){$('channel-alias-status').textContent='Сначала примените или сбросьте правки';return}try{await loadChannelLibrary();const row=libraryData.find(x=>x.id===g.id);if(!row)throw Error('Канал изменился');openChannelEditor(row)}catch(e){$('channel-alias-status').textContent=e.message}};
        actions.append(b);tr.append(info,values,suggestions,actions);body.append(tr)
    }
    if(!rows.length){const tr=el('tr'),td=el('td','Нет каналов по фильтру','muted');td.colSpan=4;tr.append(td);body.append(tr)}
    aliasButtons()
}
async function loadAliasLibrary(){
    if(aliasBusy)return;
    if(aliasDrafts.size&&!confirm('Отбросить подготовленные правки и обновить список?'))return;
    const position=window.scrollY;
    aliasDrafts.clear();aliasBusy=true;aliasSelected.clear();renderAliasLibrary();
    $('channel-alias-status').textContent='Загрузка алиасов…';
    try{
        aliasData=await json('/api/channel-groups/aliases');const c=aliasData.counts;
        $('channel-alias-status').textContent=fmt(c.channels)+' каналов · '+fmt(c.names)+' алиасов имени · '+fmt(c.tvg_ids)+' дополнительных tvg-id · '+fmt(c.suggestions)+' предложений · '+fmt(c.conflicts)+' общих имён · '+fmt(c.rejected||0)+' отклонений';
    }catch(e){$('channel-alias-status').textContent=e.message}
    finally{aliasBusy=false;renderAliasLibrary();if(currentPage==='channels'&&!$('channel-alias-dialog').hidden)window.scrollTo(0,position)}
}
$('channel-alias-open').onclick=()=>{if(!switchChannelWorkspace('alias'))return;if($('channel-alias-filter').value==='conflicts'){$('channel-alias-filter').value='';resetListPage('channel-alias')}if(!aliasData)loadAliasLibrary();else renderAliasLibrary()};
$('channel-conflicts-open').onclick=()=>{if(!switchChannelWorkspace('conflicts'))return;$('channel-alias-filter').value='conflicts';resetListPage('channel-alias');if(!aliasData)loadAliasLibrary();else renderAliasLibrary()};
$('channel-alias-close').onclick=()=>switchChannelWorkspace('list');
$('channel-alias-dialog').addEventListener('cancel',e=>{if(aliasBusy||(aliasDrafts.size&&!confirm('Отбросить подготовленные правки?')))e.preventDefault();else aliasDrafts.clear()});
$('channel-alias-refresh').onclick=loadAliasLibrary;
$('channel-alias-query').oninput=()=>{resetListPage('channel-alias');renderAliasLibrary()};
$('channel-alias-filter').onchange=()=>{resetListPage('channel-alias');renderAliasLibrary()};
$('channel-alias-clear').onclick=()=>{aliasSelected.clear();renderAliasLibrary()};
$('channel-alias-select').onclick=()=>{
    aliasSelected.clear();
    for(const g of aliasRows().filter(g=>g.suggestions.length).slice(0,100))aliasSelected.set(g.id,new Set(g.suggestions.map(p=>p.value)));
    renderAliasLibrary()
};
$('channel-alias-draft-clear').onclick=()=>{aliasDrafts.clear();renderAliasLibrary()};
$('channel-alias-draft-save').onclick=async()=>{
    if(aliasBusy||!aliasDrafts.size)return;
    const payload={channels:[...aliasDrafts.values()]};
    aliasBusy=true;renderAliasLibrary();
    try{
        const send=async path=>(await api('/api/channel-groups/aliases/'+path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)})).json();
        const plan=await send('edit-preview');
        if(!confirm('Изменить '+plan.changed+' каналов? Добавить '+plan.added+', удалить '+plan.removed+' алиасов. Удалённые имена будут отклонены.'))return;
        const result=await send('edit-batch');
        aliasDrafts.clear();feedback('Изменено каналов: '+result.changed);
        await loadChannelLibrary();aliasBusy=false;await loadAliasLibrary()
    }catch(e){$('channel-alias-status').textContent=e.message}
    finally{aliasBusy=false;renderAliasLibrary()}
};
$('channel-alias-apply').onclick=async()=>{
    if(aliasBusy||aliasDrafts.size||!aliasSelected.size||!confirm('Добавить выбранные альтернативные имена?'))return;
    const channels=aliasData.channels.filter(g=>aliasSelected.has(g.id)).map(g=>({id:g.id,revision:g.revision,names:[...aliasSelected.get(g.id)]}));
    aliasBusy=true;renderAliasLibrary();
    try{
        const result=await (await api('/api/channel-groups/aliases/apply',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({channels})})).json();
        feedback('Добавлено алиасов: '+result.added);await loadChannelLibrary();aliasBusy=false;await loadAliasLibrary()
    }catch(e){$('channel-alias-status').textContent=e.message}
    finally{aliasBusy=false;renderAliasLibrary()}
};
let transferPlan=null,transferFile=null,transferBusy=false;
const transferLabels={new:'Можно добавить',known:'Уже известно',duplicate:'Повтор в файле',unknown_channel:'Неизвестный канал',changed_members:'Состав группы изменился',missing_member:'Нет участника',rejected:'Ранее отклонено',protected_group:'Защищённая группа',name_conflict:'Конфликт имени',id_conflict:'Конфликт tvg-id',internal_id:'Внутренний ID',limit:'Лимит',accepted_conflict:'Противоречит принятому алиасу'};
function renderAliasTransfer(){
    const body=$('alias-transfer-rows');body.replaceChildren();
    $('alias-transfer-apply').hidden=!transferPlan?.applicable;
    $('alias-transfer-apply').disabled=transferBusy||aliasBusy||aliasDrafts.size>0;
    $('alias-transfer-preview').disabled=transferBusy||aliasBusy||!$('alias-transfer-file').files.length;
    $('alias-transfer-file').disabled=transferBusy;
    $('alias-transfer-close').disabled=transferBusy;
    for(const r of paginate('alias-transfer',transferPlan?.rows||[],$('alias-transfer-pager'),renderAliasTransfer)){
        const tr=el('tr'),info=el('td',r.group_id);info.append(el('small',r.kind+' · '+(r.status==='rejected'?'отказ':'алиас')));
        tr.append(info,el('td',r.value),el('td',transferLabels[r.result]||r.result));body.append(tr)
    }
}
$('alias-transfer-open').onclick=()=>{$('alias-transfer-panel').hidden=false;renderAliasTransfer()};
$('alias-transfer-close').onclick=()=>{if(!transferBusy)$('alias-transfer-panel').hidden=true};
$('alias-transfer-file').onchange=()=>{transferPlan=null;transferFile=null;$('alias-transfer-status').textContent='';resetListPage('alias-transfer');renderAliasTransfer()};
$('alias-transfer-preview').onclick=async()=>{
    if(transferBusy||aliasBusy)return;
    const file=$('alias-transfer-file').files[0];if(!file)return;
    if(file.size>4*1024*1024){$('alias-transfer-status').textContent='Файл больше 4 МиБ';return}
    const fmt=file.name.toLowerCase().endsWith('.csv')?'csv':'json';
    transferPlan=null;transferFile=null;transferBusy=true;renderAliasTransfer();
    try{
        const result=await (await api('/api/channel-groups/aliases/import-preview?fmt='+fmt,{method:'POST',body:file})).json();
        transferFile={file,fmt};transferPlan=result;resetListPage('alias-transfer');
        $('alias-transfer-status').textContent='Всего '+fmtNumber(result.total)+' · '+Object.entries(result.counts).map(([k,v])=>(transferLabels[k]||k)+': '+v).join(' · ');
    }catch(e){$('alias-transfer-status').textContent=e.message}
    finally{transferBusy=false;renderAliasTransfer()}
};
function fmtNumber(n){return fmt(n)}
$('alias-transfer-apply').onclick=async()=>{
    if(!transferPlan?.applicable||!transferFile||transferBusy||aliasBusy||aliasDrafts.size)return;
    if(!confirm('Добавить '+transferPlan.applicable+' безопасных записей? Остальные будут пропущены.'))return;
    transferBusy=true;renderAliasTransfer();
    try{
        const result=await (await api('/api/channel-groups/aliases/import-apply?fmt='+transferFile.fmt+'&token='+transferPlan.token,{method:'POST',body:transferFile.file})).json();
        transferPlan=null;transferFile=null;$('alias-transfer-status').textContent='Импортировано '+result.applied+' записей · каналов '+result.changed_channels;
        await loadAliasLibrary();await loadChannelLibrary();
    }catch(e){transferPlan=null;$('alias-transfer-status').textContent=e.message}
    finally{transferBusy=false;renderAliasTransfer()}
};
const channelWorkspaces={list:'channel-list-panel',duplicates:'channel-duplicates-dialog',batch:'channel-batch-dialog',alias:'channel-alias-dialog',conflicts:'channel-alias-dialog',audit:'channel-audit-dialog'};
let channelWorkspace='list';
const channelPositions=new Map();
function switchChannelWorkspace(next){
    if(!Object.hasOwn(channelWorkspaces,next))return false;
    if(channelWorkspace===next)return true;
    if(channelEditorBusy||mergeBusy||duplicateBusy||batchBusy||aliasBusy||auditBusy||transferBusy)return false;
    if(!$('channel-editor').hidden){closeChannelEditor();if(!$('channel-editor').hidden)return false}
    channelPositions.set(channelWorkspace,window.scrollY);
    channelWorkspace=next;
    for(const id of new Set(Object.values(channelWorkspaces)))$(id).hidden=id!==channelWorkspaces[next];
    for(const button of $('channel-workspace-tabs').querySelectorAll('button[data-workspace]'))
        button.setAttribute('aria-pressed',String(button.dataset.workspace===next));
    window.scrollTo(0,channelPositions.get(next)||0);
    return true;
}
$('channel-list-open').onclick=()=>switchChannelWorkspace('list');
for(const button of $('batch-workspace-tabs').querySelectorAll('button[data-batch-view]')){
    button.onclick=()=>{
        for(const b of $('batch-workspace-tabs').querySelectorAll('button[data-batch-view]')){
            const selected=b===button;b.setAttribute('aria-pressed',String(selected));$('batch-view-'+b.dataset.batchView).hidden=!selected;
        }
    };
}
$('channel-library-refresh').onclick=()=>loadChannels().catch(e=>feedback(e.message));
function filterGuideChannels(){const select=$('guide-channel'),selected=select.value,q=$('guide-search').value.toLowerCase();const rows=channelData.filter(c=>c.id===selected||(c.name+' '+c.id).toLowerCase().includes(q));options(select,rows.map(c=>[c.id,c.name+' · '+c.source]),false)}
$('guide-search').oninput=filterGuideChannels;
let channelsRequest=0;
async function loadChannels(){const seq=++channelsRequest;const data=await json('/api/channels');if(seq!==channelsRequest)return;channelData=data;channelData.sort((a,b)=>a.name.localeCompare(b.name,'ru',{numeric:true}));const items=channelData.map(c=>[c.id,c.name+' · '+c.source]);filterGuideChannels();const chosen=[...$('grid-channels').selectedOptions].map(o=>o.value);options($('grid-channels'),items,false);[...$('grid-channels').options].forEach((o,i)=>o.selected=chosen.length?chosen.includes(o.value):i<4);if(currentPage==='channels')await loadChannelLibrary();if(currentPage==='guide')await renderGuide()}
function displayTime(s){return s?s.slice(11,16):'—'}
function eventDescription(e){return [e.subtitle,e.category,e.rating,e.episode,e.description].filter(Boolean).join(' · ')}
function safeImage(url){try{const u=new URL(url);return u.protocol==='https:'&&!u.username&&!u.password?u.href:null}catch{return null}}
function listGuide(events,out){const ch=channelData.find(c=>c.id===$('guide-channel').value),heading=el('div',undefined,'picon-heading');heading.append(piconImg(ch),el('h3',ch?.name||''));out.append(heading);const table=el('table'),head=el('tr');for(const t of ['Начало / конец (UTC)','Передача'])head.append(el('th',t));table.append(head);for(const e of events){const tr=el('tr'),info=el('td');if($('guide-images').checked&&safeImage(e.image)){const img=el('img',undefined,'poster');img.src=safeImage(e.image);img.alt='';img.loading='lazy';img.referrerPolicy='no-referrer';info.append(img)}info.append(el('b',e.title));const description=eventDescription(e);if(description){const details=el('details');details.append(el('summary','Описание'),el('div',description,'muted'));info.append(details)}tr.append(el('td',displayTime(e.start)+' – '+displayTime(e.stop)),info);table.append(tr)}const wrap=el('div',undefined,'table-wrap');wrap.append(table);out.append(wrap)}
function gridGuide(events,ids,out){const sc=el('div',undefined,'timeline-scroll'),tl=el('div',undefined,'timeline');sc.append(tl);const header=el('div',undefined,'timeline-row'),track=el('div',undefined,'timeline-track');header.append(el('div','UTC','timeline-name'),track);for(let h=0;h<24;h++){const t=el('span',String(h).padStart(2,'0')+':00','hour');t.style.left=(h/24*100)+'%';track.append(t)}tl.append(header);const base=Date.parse($('guide-day').value+'T00:00:00Z'),day=86400000;for(const id of ids){const row=el('div',undefined,'timeline-row'),tr=el('div',undefined,'timeline-track');const c=channelData.find(c=>c.id===id),name=el('div',undefined,'timeline-name');name.append(piconImg(c),el('div',c?.name||id));row.append(name,tr);for(const e of events.filter(x=>x.channel===id)){const start=Math.max(0,Date.parse(e.start)-base),end=e.stop?Math.min(day,Date.parse(e.stop)-base):start;const p=el('button',e.stop?e.title:'','event'+(e.stop?'':' unknown'));p.style.left=(start/day*100)+'%';p.style.width=(Math.max(0,end-start)/day*100)+'%';p.title=displayTime(e.start)+' – '+displayTime(e.stop)+' '+e.title;p.setAttribute('aria-label',p.title);p.onclick=()=>feedback(p.title+' · '+eventDescription(e));tr.append(p)}tl.append(row)}out.append(sc)}
async function renderGuide(){const seq=++guideRequest,mode=$('guide-mode').value; $('grid-picker').hidden=mode!=='grid';$('guide-channel').disabled=mode==='grid';const ids=mode==='grid'?[...$('grid-channels').selectedOptions].map(o=>o.value):[$('guide-channel').value].filter(Boolean);const out=$('guide-output');out.replaceChildren();if(!ids.length||!$('guide-day').value){out.textContent='Выбери канал и дату';return}if(ids.length>8){out.textContent='Выбери не более 8 каналов';return}try{const events=await json('/api/guide?day='+encodeURIComponent($('guide-day').value)+'&ids='+encodeURIComponent(ids.join(',')));if(seq!==guideRequest)return;out.replaceChildren();if(mode==='list')listGuide(events,out);else gridGuide(events,ids,out);if(!events.length)out.append(el('p','Нет сохранённых передач на эту дату','muted'))}catch(e){if(seq===guideRequest)out.textContent=e.message}}
$('guide-day').value=new Date().toISOString().slice(0,10);for(const id of ['guide-day','guide-mode','guide-channel','grid-channels','guide-images'])$(id).onchange=renderGuide;for(const id of ['channel-search','channel-source','channel-sort','channel-custom-filter'])$(id).addEventListener('input',()=>{resetListPage('channels');renderChannels()});$('log-source').onchange=renderLogs;$('log-search').oninput=renderLogs;
$('xml-url').value=location.origin+'/epg.xml';$('gz-url').value=location.origin+'/epg.xml.gz';document.querySelectorAll('[data-copy]').forEach(b=>b.onclick=async()=>{const field=$(b.dataset.copy);try{await navigator.clipboard.writeText(field.value);feedback('Ссылка скопирована')}catch{field.select();feedback('Выделено: скопируй ссылку вручную')}});
document.querySelectorAll('form').forEach(f=>f.addEventListener('submit',async e=>{e.preventDefault();const button=f.querySelector('button');if(button)button.disabled=true;try{await api(f.action,{method:'POST',body:new URLSearchParams(new FormData(f))});if(new URL(f.action).pathname==='/settings-common'||new URL(f.action).pathname.startsWith('/settings/')){location.reload();return}feedback('Команда принята');await loadSources();await refresh()}catch(err){feedback(err.message)}finally{if(button)button.disabled=false;$('start').disabled=!dashboardConnected||!!status.running||!!status.picons_running;$('stop').disabled=!dashboardConnected||!!status.paused;renderSources()}}));


let piconOutputSize='256x256',piconOutputLoaded=false;
function libraryImageUrl(digest){
    const base='/api/picon-library/images/'+digest+'.png';
    const [w,h]=piconOutputSize.split('x');return base+'?width='+w+'&height='+h
}
function applyPiconOutput(value){
    if(!value)return;
    const size=value.width+'x'+value.height;
    if(!piconOutputLoaded||size!==piconOutputSize){
        piconOutputSize=size;piconOutputLoaded=true;
        $('picon-output-size').value=size;
        for(const node of document.querySelectorAll('[data-library-digest]')){
            const url=libraryImageUrl(node.dataset.libraryDigest);
            if(node.tagName==='IMG')node.src=url;else node.href=url
        }
    }
    $('picon-output-status').textContent='Текущая выдача: '+value.width+'×'+value.height+' · все локальные пиконы, все профили.'
}
$('picon-output-save').onclick=async()=>{
    const button=$('picon-output-save'),[width,height]=$('picon-output-size').value.split('x').map(Number);
    button.disabled=true;
    try{
        const response=await api('/api/picon-output',{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({width,height})});
        applyPiconOutput(await response.json());$('picon-output-size').value=piconOutputSize;
        piconSignature='';await loadPicons();feedback('Единый размер выдачи сохранён')
    }catch(e){feedback(e.message)}
    finally{button.disabled=false}
};
function libraryPicture(row){
    const wrap=el('span',undefined,'picon-preview'),img=el('img');
    img.src=libraryImageUrl(row.sha256);img.alt='';img.loading='lazy';img.dataset.libraryDigest=row.sha256;wrap.append(img);return wrap
}

let piconMatchPage=1,piconMatchBusy=false,piconMatchQuery='',piconMatchFilter='all';
const piconBulkSelected=new Map(),PICON_BATCH_MAX=250;
let piconBulkRows=[],piconBulkBusy=false,piconBulkReady=false;
function refreshPiconBulk(){
    const busy=piconMatchBusy||piconBulkBusy;
    $('picon-bulk-count').textContent='Выбрано: '+fmt(piconBulkSelected.size)+' / '+PICON_BATCH_MAX;
    $('picon-bulk-page').disabled=busy||!piconBulkRows.length;
    $('picon-bulk-all').disabled=busy||!piconBulkReady;
    $('picon-bulk-clear').disabled=busy||!piconBulkSelected.size;
    $('picon-bulk-apply').disabled=busy||!piconBulkSelected.size;
    $('picon-bulk-apply').textContent='Назначить выбранные ('+fmt(piconBulkSelected.size)+')';
    for(const input of document.querySelectorAll('[data-picon-bulk-id]')){
        input.checked=piconBulkSelected.has(input.dataset.piconBulkId);input.disabled=busy
    }
}
function selectPiconBulk(item,checked){
    if(checked){
        if(!piconBulkSelected.has(item.id)&&piconBulkSelected.size>=PICON_BATCH_MAX){feedback('Максимум 250 за один запуск');return}
        piconBulkSelected.set(item.id,item)
    }else piconBulkSelected.delete(item.id)
}
$('picon-bulk-page').onclick=()=>{for(const item of piconBulkRows)selectPiconBulk(item,true);refreshPiconBulk()};
$('picon-bulk-clear').onclick=()=>{piconBulkSelected.clear();refreshPiconBulk()};
$('picon-bulk-all').onclick=async()=>{
    if(piconBulkBusy||piconMatchBusy)return;
    piconBulkBusy=true;refreshPiconBulk();
    try{
        const data=await json('/api/picon-library/bulk-preview?q='+encodeURIComponent(piconMatchQuery)+'&status='+encodeURIComponent(piconMatchFilter));
        piconBulkSelected.clear();
        for(const item of data.items)selectPiconBulk(item,true);
        if(data.total>data.items.length)feedback('Выбраны первые '+fmt(data.items.length)+' из '+fmt(data.total)+'; остальные можно назначить следующим запуском')
    }catch(e){feedback(e.message)}
    finally{piconBulkBusy=false;refreshPiconBulk()}
};
$('picon-bulk-apply').onclick=async()=>{
    if(piconBulkBusy||piconMatchBusy||!piconBulkSelected.size)return;
    piconBulkBusy=true;refreshPiconBulk();
    const result=$('picon-bulk-result');result.textContent='Назначение выбранных пиконов…';
    try{
        const r=await api('/api/picon-library/assignments/batch',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({items:[...piconBulkSelected.values()]})});
        const data=await r.json();
        result.textContent='Назначено: '+fmt(data.assigned)+' · пропущено: '+fmt(data.skipped)+' · ошибок: '+fmt(data.errors)+' · удалено файлов: '+fmt(data.removed_files)+(data.cleanup_warnings?' · предупреждений очистки: '+fmt(data.cleanup_warnings):'');
        const details=data.items.filter(x=>x.status!=='assigned');
        for(const item of details)result.append(el('div',item.id+': '+item.message,'muted'));
        piconBulkSelected.clear();piconSignature='';await loadChannels();await loadPiconMatches(piconMatchPage);await loadPicons()
    }catch(e){result.textContent=e.message}
    finally{piconBulkBusy=false;refreshPiconBulk()}
};
async function changeLibraryAssignment(row,digest,button){
    if(button.disabled||piconBulkBusy)return;
    if(digest===null&&!confirm('Снять назначение «'+row.name+'»? Провайдерские пиконы при необходимости будут загружены заново.'))return;
    button.disabled=true;
    try{
        const r=await api('/api/picon-library/assignments/'+encodeURIComponent(row.id),{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({digest,revision:row.revision,expected:row.expected})});
        const data=await r.json();feedback('Назначение сохранено · удалено файлов: '+fmt(data.removed_files)+(data.cleanup_warnings.length?' · не всё удалось удалить':''));
        piconBulkSelected.delete(row.id);piconSignature='';await loadChannels();await loadPiconMatches(piconMatchPage);await loadPicons()
    }catch(e){feedback(e.message)}
    finally{button.disabled=false}
}
function providerPictures(row){
    const cell=el('td',undefined,'picon-provider-cell');
    const previews=row.provider_picons||[];
    if(!previews.length){
        cell.append(el('span',row.assigned_digest?'Заменён':'Нет локального пикона','muted'));
        return cell
    }
    const names={yandex:'Яндекс',tricolor:'Триколор'};
    for(const provider of previews){
        const item=el('div',undefined,'picon-provider-item'),wrap=el('span',undefined,'picon-preview'),img=el('img');
        img.src='/api/picon-library/provider/'+encodeURIComponent(provider.id)+'.png?v='+encodeURIComponent(provider.revision)+'&size='+piconOutputSize;
        img.alt='Провайдерский пикон';img.loading='lazy';
        img.onerror=()=>wrap.replaceChildren(el('span','Нет файла','muted'));
        wrap.append(img);
        const label=el('small',(names[provider.source]||provider.source)+' · '+provider.id);
        item.append(wrap,label);
        if(row.expected[provider.id])item.append(el('small','Остаток после замены','muted'));
        cell.append(item)
    }
    return cell
}
function assignmentChoice(row,candidate){
    const item=el('div',undefined,'channel-priority-row'),info=el('div');
    const reasons={id:'точный ID',exact:'название / алиас',orig:'вариант orig',country:'суффикс страны',quality_suffix:'суффикс качества',presentation:'оформление названия',quality:'вариант качества',family:'известный вариант названия'};
    info.append(el('div',candidate.filename),el('small','Совпадение: '+(candidate.matched_name||'ручной выбор')));
    if(candidate.reason)info.append(el('small',(reasons[candidate.reason]||candidate.reason)+(candidate.certain?'':' · требуется проверка')));
    if(candidate.group_count>1)info.append(el('small','Других групп с этим изображением: '+fmt(candidate.group_count-1)));
    if(candidate.blockers?.length)info.append(el('small',candidate.blockers.join(', ')));
    const choose=el('button',row.assigned_digest===candidate.sha256?'Повторить назначение':'Назначить','secondary');
    choose.disabled=!row.can_assign;
    choose.onclick=()=>changeLibraryAssignment(row,candidate.sha256,choose);
    item.append(libraryPicture(candidate),info,choose);return item
}
async function loadPiconMatches(page=1){
    if(piconMatchBusy)return;
    piconMatchBusy=true;
    const load=$('picon-match-load'),prev=$('picon-match-prev'),next=$('picon-match-next'),msg=$('picon-match-summary');
    load.disabled=prev.disabled=next.disabled=true;msg.textContent='Подбор по локальной коллекции…';refreshPiconBulk();
    try{
        const data=await json('/api/picon-library/matches?q='+encodeURIComponent(piconMatchQuery)+'&status='+encodeURIComponent(piconMatchFilter)+'&page='+page);
        const labels={assigned:'Свой пикон',partial:'Частично / конфликт',suggested:'Точное предложение',review:'Проверить',ambiguous:'Неоднозначно',blocked:'Защищён',not_found:'Нет совпадения'};
        msg.textContent=Object.entries(labels).map(([k,v])=>v+': '+fmt(data.counts[k]||0)).join(' · ');
        const body=$('picon-match-rows');body.replaceChildren();
        piconBulkRows=data.items.filter(row=>row.bulk_candidate).map(row=>row.bulk_candidate);piconBulkReady=true;
        for(const row of data.items){
            if(piconBulkSelected.has(row.id)){
                const old=piconBulkSelected.get(row.id);
                if(!row.bulk_candidate||JSON.stringify(old)!==JSON.stringify(row.bulk_candidate))piconBulkSelected.delete(row.id)
            }
            const tr=el('tr'),channel=el('td'),state=el('td'),options=el('td');
            if(row.bulk_candidate){
                const input=el('input');input.type='checkbox';input.dataset.piconBulkId=row.id;input.setAttribute('aria-label','Выбрать '+row.name);
                input.onchange=()=>{selectPiconBulk(row.bulk_candidate,input.checked);refreshPiconBulk()};channel.append(input)
            }
            channel.append(el('b',row.name),el('small',row.id));state.textContent=labels[row.status];
            if(Object.values(row.expected).some(Boolean)){
                if(row.assigned_digest){
                    const img=el('img');img.src='/picons/'+encodeURIComponent(Object.keys(row.expected)[0])+'.png?size='+piconOutputSize+'&v='+row.assigned_digest;img.width=96;img.alt='Назначенный пикон';state.append(img)
                }
                if(row.assigned_digest&&row.can_assign){const retry=el('button','Повторить очистку','secondary');retry.onclick=()=>changeLibraryAssignment(row,row.assigned_digest,retry);state.append(retry)}
                const clear=el('button','Снять назначение','secondary');clear.onclick=()=>changeLibraryAssignment(row,null,clear);state.append(clear)
            }
            for(const candidate of row.candidates)options.append(assignmentChoice(row,candidate));
            if(row.can_assign){
                const search=el('input');search.placeholder='Поиск другого пикона';search.value=row.name;search.maxLength=200;
                const find=el('button','Найти вручную','secondary'),results=el('div');
                find.onclick=async()=>{find.disabled=true;try{
                    const d=await json('/api/picon-library?status=transparent&limit=50&q='+encodeURIComponent(search.value));
                    results.replaceChildren();
                    for(const pic of d.items)results.append(assignmentChoice(row,{...pic,filename:pic.names[0]}));
                    if(d.total>d.items.length)results.append(el('small','Уточните поиск: найдено '+fmt(d.total)));
                    if(!d.total)results.append(el('small','Нет результатов'))
                }catch(e){feedback(e.message)}finally{find.disabled=false}};
                options.append(search,find,results)
            }
            if(row.candidate_count>row.candidates.length)options.append(el('small','Всего вариантов: '+fmt(row.candidate_count)));
            tr.append(channel,providerPictures(row),state,options);body.append(tr)
        }
        piconMatchPage=data.page;$('picon-match-page').textContent=data.page+' / '+data.pages+' · '+fmt(data.total);
        prev.disabled=data.page<=1;next.disabled=data.page>=data.pages
    }catch(e){msg.textContent=e.message}
    finally{piconMatchBusy=false;load.disabled=false;refreshPiconBulk()}
}
$('picon-match-load').onclick=()=>{
    if(piconBulkBusy||piconMatchBusy)return;
    const q=$('picon-match-query').value,filter=$('picon-match-filter').value;
    if(q!==piconMatchQuery||filter!==piconMatchFilter){piconBulkSelected.clear();piconBulkRows=[];piconBulkReady=false}
    piconMatchQuery=q;piconMatchFilter=filter;loadPiconMatches(1)
};
$('picon-match-prev').onclick=()=>{if(!piconBulkBusy)loadPiconMatches(piconMatchPage-1)};
$('picon-match-next').onclick=()=>{if(!piconBulkBusy)loadPiconMatches(piconMatchPage+1)};
let piconLibraryPage=1,piconLibraryBusy=false,piconLibraryQuery='',piconLibraryFilter='all';
async function loadPiconLibrary(page=1){
    if(piconLibraryBusy)return;
    piconLibraryBusy=true;
    const load=$('picon-library-load'),prev=$('picon-library-prev'),next=$('picon-library-next'),msg=$('picon-library-summary');
    load.disabled=prev.disabled=next.disabled=true;msg.textContent='Чтение индекса коллекции…';
    try{
        const data=await json('/api/picon-library?q='+encodeURIComponent(piconLibraryQuery)+'&status='+encodeURIComponent(piconLibraryFilter)+'&page='+page+'&limit=50');
        const s=data.summary,body=$('picon-library-rows');body.replaceChildren();
        msg.textContent=s.available?fmt(s.files_scanned)+' файлов · '+fmt(s.unique_images)+' уникальных · '+fmt(s.duplicate_files)+' дубликатов · '+fmt(s.transparent)+' прозрачных · '+fmt(s.opaque)+' непрозрачных · '+fmt(s.empty)+' пустых · '+fmt(s.invalid_files)+' повреждённых · PNG на диске: '+(s.stored_bytes/1048576).toFixed(1)+' МиБ · сэкономлено: '+(s.saved_bytes/1048576).toFixed(1)+' МиБ'+(s.truncated?' · достигнут лимит индекса':''):'Коллекция отсутствует';
        const labels={transparent:'Прозрачность есть',opaque:'Непрозрачный',empty:'Пустой',invalid:'Повреждённый'};
        for(const row of data.items){
            const tr=el('tr'),pic=el('td'),names=el('td'),info=el('td');
            if(row.sha256){
                pic.append(libraryPicture(row));
                const download=el('a','Сохранить PNG');download.href=libraryImageUrl(row.sha256);download.download=row.names[0];download.dataset.libraryDigest=row.sha256;const original=el('a','Исходный PNG');original.href='/api/picon-library/images/'+row.sha256+'.png';original.download=row.names[0];pic.append(download,original)
            }else pic.textContent='—';
            for(const name of row.names)names.append(el('div',name));
            if(row.name_count>row.names.length)names.append(el('small','Всего имён: '+fmt(row.name_count),'muted'));
            info.textContent=(row.width?row.width+'×'+row.height+' · ':'')+(labels[row.status]||row.status);
            tr.append(pic,names,info);body.append(tr)
        }
        piconLibraryPage=data.page;$('picon-library-page').textContent=data.page+' / '+data.pages+' · '+fmt(data.total)+' результатов';
        prev.disabled=data.page<=1;next.disabled=data.page>=data.pages;
    }catch(e){msg.textContent=e.message}
    finally{piconLibraryBusy=false;load.disabled=false}
}
$('picon-library-load').onclick=()=>{piconLibraryQuery=$('picon-library-query').value;piconLibraryFilter=$('picon-library-filter').value;loadPiconLibrary(1)};
$('picon-library-prev').onclick=()=>loadPiconLibrary(piconLibraryPage-1);
$('picon-library-next').onclick=()=>loadPiconLibrary(piconLibraryPage+1);
$('picon-library-optimize').onclick=async()=>{
    const button=$('picon-library-optimize'),upload=$('picon-library-import'),msg=$('picon-library-optimize-status');
    if(button.disabled||upload.disabled||piconLibraryBusy||piconMatchBusy||piconBulkBusy)return;
    button.disabled=upload.disabled=true;msg.textContent='Оптимизация хранилища…';
    try{
        const r=await api('/api/picon-library/optimize',{method:'POST',headers:{'X-EPG-Upload':'1'}});
        const data=await r.json(),a=data.assignments,i=data.imports;
        msg.textContent='Объединено копий: '+fmt(i.linked)+' · удалено неназначенных копий: '+fmt(a.removed)+' · освобождено: '+((i.saved_bytes+a.saved_bytes)/1048576).toFixed(2)+' МиБ · сохранено непроверенных/активных: '+fmt(a.retained)+' · пропущено: '+fmt(i.skipped)+' · ошибок: '+fmt(i.errors+a.errors);
        await loadPiconLibrary(piconLibraryPage);
    }catch(e){msg.textContent=e.message}
    finally{button.disabled=upload.disabled=false}
};
$('picon-library-import').onclick=async()=>{
    const input=$('picon-library-import-file'),button=$('picon-library-import'),msg=$('picon-library-import-status');
    const file=input.files[0];if(!file){msg.textContent='Выберите PNG или ZIP';return}
    if(button.disabled||piconLibraryBusy||piconMatchBusy||piconBulkBusy)return;
    if(file.size>64*1024*1024){msg.textContent='Максимум 64 МиБ';return}
    button.disabled=input.disabled=true;msg.textContent='Импорт в библиотеку…';
    try{
        const r=await api('/api/picon-library/import?filename='+encodeURIComponent(file.name),{method:'POST',headers:{'Content-Type':'application/octet-stream','X-EPG-Upload':'1'},body:file});
        const data=await r.json();
        msg.textContent='Добавлено: '+fmt(data.imported)+' · уже есть: '+fmt(data.skipped)+' · отклонено: '+fmt(data.rejected)+' · пропущено других файлов: '+fmt(data.ignored);
        for(const item of data.errors)msg.append(el('div',item.name+': '+item.reason,'muted'));
        if(data.rejected>data.errors.length)msg.append(el('div','Показаны первые '+fmt(data.errors.length)+' ошибок','muted'));
        input.value='';
        piconBulkSelected.clear();piconBulkRows=[];piconBulkReady=false;refreshPiconBulk();
        await loadPiconLibrary(piconLibraryPage);
        if($('fold-picon-matches').open)await loadPiconMatches(piconMatchPage);
    }catch(e){msg.textContent=e.message}
    finally{button.disabled=input.disabled=false}
};
let piconData=[],piconSignature='',piconLoading=false,profileLoaded=false,backgroundLoaded=false,previewUrl='',previewSeq=0;
const selectedPicons=new Set();
function currentPiconUrl(c){return c?.picon&&c.picon.startsWith('/picons/')?c.picon+'?v='+encodeURIComponent(c.picon_revision||c.processing?.last_processed_at||piconOutputSize):''}
function piconImg(c){const wrap=el('span',undefined,'picon-preview');const url=currentPiconUrl(c);if(url){const img=el('img');img.src=url;img.alt='';img.loading='lazy';img.onerror=()=>wrap.replaceChildren(el('span','—'));wrap.append(img)}else wrap.textContent='—';return wrap}
function renderPicons(){const q=$('picon-search').value.toLowerCase(),f=$('picon-filter').value,src=$('picon-list-source').value,body=$('picon-rows');body.replaceChildren();const rows=piconData.filter(c=>(!src||c.source===src||c.id.startsWith(src+'.'))&&(c.name+' '+c.id).toLowerCase().includes(q)&&(!f||(f==='missing'?!c.picon:c.kind===f)));$('picons-fold-count').textContent=fmt(piconData.length)+' каналов';for(const c of paginate('picons',rows,$('picons-pager'),renderPicons)){const tr=el('tr'),pick=el('td'),pic=el('td'),name=el('td'),state=el('td'),actions=el('td');const check=el('input');check.type='checkbox';check.checked=selectedPicons.has(c.id);check.disabled=!c.picon||c.kind==='library';check.setAttribute('aria-label','Выбрать '+c.name);check.onchange=()=>{if(check.checked)selectedPicons.add(c.id);else selectedPicons.delete(c.id);selectionCount()};pick.append(check);pic.append(piconImg(c));name.append(el('b',c.name),el('div',c.id+(c.name_verified?'':' · название не подтверждено'),'muted'));state.append(el('div',c.kind==='library'?'Свой из библиотеки':c.kind==='manual'?'Ручной':c.kind==='auto'?'Временный провайдерский':'Нет локального пикона'),el('small',c.result||''));if(c.picon&&c.kind!=='library'){const m=c.processing||{};state.append(el('div',m.width?m.width+'×'+m.height+(m.bg_removed?' · фон удалён':'')+(c.standard?' · стандарт':' · вне профиля'):'Старый пикон, не обработан','muted'));if(m.legacy_original)state.append(el('small','Исходник — ранее сохранённый PNG'));if(c.background_override)state.append(el('small','Индивидуальный фон: '+c.background_override.preset))}const input=el('input');input.type='file';input.accept='image/png,image/jpeg,image/webp';input.hidden=true;const upload=el('button',c.picon?'Заменить':'Загрузить','secondary');upload.onclick=()=>input.click();input.onchange=async()=>{if(!input.files.length)return;try{const file=input.files[0];if(file.size>2097152)throw Error('Максимум 2 МиБ');await api('/api/picons/'+encodeURIComponent(c.id),{method:'PUT',headers:{'X-EPG-Upload':'1','Content-Type':file.type||'application/octet-stream'},body:file});piconSignature='';await loadPicons();feedback('Пикон сохранён')}catch(e){feedback(e.message)}};if(c.kind==='library'){const link=el('a','Управление назначением');link.href='#picons';link.onclick=()=>{openFold('fold-picon-matches');$('picon-match-query').value=c.name;$('picon-match-load').click()};actions.append(link)}else actions.append(input,upload);if(c.picon&&c.kind!=='library'){const preview=el('button','Предпросмотр','secondary');preview.onclick=()=>comparePicon(c);const restore=el('button','Восстановить исходник','secondary');restore.onclick=()=>{if(confirm('Восстановить исходное изображение для '+c.name+'?'))runProcessing('restore',[c.id])};actions.append(preview,restore);const remove=el('button','Удалить','secondary');remove.onclick=async()=>{if(!confirm('Удалить локальный пикон '+c.name+'?'))return;try{await api('/api/picons/'+encodeURIComponent(c.id),{method:'DELETE',headers:{'X-EPG-Upload':'1'}});piconSignature='';await loadPicons()}catch(e){feedback(e.message)}};actions.append(remove)}tr.append(pick,pic,name,state,actions);body.append(tr)}}
async function loadPicons(){if(piconLoading)return;piconLoading=true;try{const d=await json('/api/picons');applyPiconOutput(d.output);$('picon-total').textContent=fmt(d.total);$('picon-local').textContent=fmt(d.local);$('picon-missing').textContent=fmt(d.total-d.local);const coverage=d.coverage;$('picon-assigned').textContent=fmt(coverage.assigned);$('picon-provider-count').textContent=fmt(coverage.provider);$('picon-coverage-note').textContent='Включённые источники · назначено: '+fmt(coverage.assigned)+' / '+fmt(d.total)+' · отсутствует назначенный файл: '+fmt(coverage.assigned_missing)+' · ручные: '+fmt(coverage.manual)+' · без назначения и локального пикона: '+fmt(coverage.unassigned_missing)+'. Для проверки содержимого выполните полную проверку.';if(!profileLoaded){applyProfile(d.profile);profileLoaded=true}if(!backgroundLoaded){applyBackground(d.background);backgroundLoaded=true}$('processing-coverage').textContent='По текущему профилю: '+fmt(d.standard)+' / '+fmt(d.local);const j=d.job;$('picon-job').textContent=(j.running?'В работе: ':'')+(j.message||'Нет запусков')+' · '+j.done+'/'+j.selected+' · '+(j.processing?'обработано ':j.names_only?'названий уточнено ':'пиконов сохранено ')+j.saved+' · не найдено '+j.missing+' · ошибок '+j.errors+' · URL распознано '+(j.recognized||0)+' · названий подтверждено '+(j.names_updated||0);$('picon-progress').max=j.selected||1;$('picon-progress').value=j.done;const source=$('picon-source').value,ready=d.download_sources?.[source]||{};$('picon-start').disabled=j.running||!!status.running||!ready.download_ready;$('names-start').disabled=source!=='yandex'||j.running||!!status.running||!ready.source_ready;const readiness=$('picon-download-status');readiness.replaceChildren();if(ready.download_ready){readiness.textContent='Источник включён · автозагрузка '+(ready.auto_picons?'включена':'выключена')}else{readiness.append(document.createTextNode('Источник выключен. Откройте '));const link=el('a','настройки источника');link.href='#sources';link.onclick=()=>{$('source-picker').value=source;showSource()};readiness.append(link)}for(const id of ['profile-save','process-all','process-outdated','process-selected','background-save','background-all','background-selected','background-reset-selected','background-upload'])$(id).disabled=j.running||!!status.running;$('name-coverage').textContent='Подтверждённые названия: '+fmt(d.verified_names)+' / '+fmt(d.total);const sig=JSON.stringify([d.output,d.channels]);if(sig!==piconSignature){piconData=d.channels;piconSignature=sig;for(const cid of selectedPicons)if(!piconData.some(c=>c.id===cid&&c.picon&&c.kind!=='library'))selectedPicons.delete(cid);selectionCount();renderPicons()}}finally{piconLoading=false}}
async function runPiconHealth(restore=false){
    const check=$('picon-health-check'),repair=$('picon-health-restore'),msg=$('picon-health-summary'),action=$('picon-health-action');
    if(check.disabled||repair.disabled)return;
    check.disabled=repair.disabled=true;msg.textContent='Проверка целостности назначений…';action.textContent='';
    $('picon-health-sources').replaceChildren();$('picon-health-problems').replaceChildren();
    try{
        if(restore){
            const r=await api('/api/picon-library/restore-assigned',{method:'POST',headers:{'X-EPG-Upload':'1'}});
            const data=await r.json();
            action.textContent='Восстановлено PNG: '+fmt(data.restored)+' · телеканалов: '+fmt(data.restored_channels)+' · оригинал недоступен: '+fmt(data.unavailable)+' · ошибок: '+fmt(data.errors);
            piconSignature='';await loadChannels();await loadPicons();
            if($('fold-picon-matches').open)await loadPiconMatches(piconMatchPage);
        }
        const data=await json('/api/picon-library/health'),c=data.channels,g=data.groups;
        msg.textContent='Собственные исправные: '+fmt(c.library)+' / '+fmt(data.total)+' ('+data.coverage_percent+'%) · логических групп: '+fmt(data.group_total)+' · полностью назначены: '+fmt(g.complete)+' · частично: '+fmt(g.partial)+' · повреждены: '+fmt(g.broken)+' · конфликт: '+fmt(g.conflict)+' · без назначения: '+fmt(g.unassigned)+' · назначений выключенных каналов: '+fmt(data.disabled_bindings)+' · назначений отсутствующих каналов: '+fmt(data.orphan_bindings)+' · проверено '+new Date(data.checked_at).toLocaleString('ru');
        const body=$('picon-health-sources');
        for(const row of data.sources){const tr=el('tr');for(const value of [row.source,row.total,row.library,row.broken,row.manual,row.provider,row.missing])tr.append(el('td',typeof value==='number'?fmt(value):value));body.append(tr)}
        const problems=$('picon-health-problems');
        if(data.problem_count){
            problems.append(el('h3','Назначенные файлы с ошибками: '+fmt(data.problem_count)));
            for(const row of data.problems)problems.append(el('div',row.name+' · '+row.id+' — '+(row.problem==='missing'?'файл отсутствует':'файл повреждён или не соответствует SHA-256')));
        }
        if(data.group_problem_count){
            problems.append(el('h3','Проблемные группы: '+fmt(data.group_problem_count)));
            const labels={broken:'ошибка файла',partial:'частичное назначение',conflict:'разные пиконы'};
            for(const row of data.group_problems)problems.append(el('div',row.name+' · '+row.id+' — '+labels[row.state]+' ('+row.assigned_members+'/'+row.members+')'));
        }
        if(data.problem_count>data.problems.length||data.group_problem_count>data.group_problems.length)problems.append(el('small','Показаны первые 100 записей каждого типа','muted'));
    }catch(e){msg.textContent=e.message}
    finally{check.disabled=repair.disabled=false}
}
$('picon-health-check').onclick=()=>runPiconHealth();
$('picon-health-restore').onclick=()=>runPiconHealth(true);
for(const id of ['picon-search','picon-filter','picon-list-source'])$(id).addEventListener('input',()=>{resetListPage('picons');renderPicons()});$('picon-refresh').onclick=()=>{piconSignature='';loadPicons().catch(e=>feedback(e.message))};$('picon-start').onclick=async()=>{try{await api('/api/picons/update',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({source:$('picon-source').value,limit:Number($('picon-limit').value),interval:Number($('picon-interval').value)})});await loadPicons();await refresh()}catch(e){feedback(e.message)}};

let iptvBusy=false,iptvPreview=null,iptvFile=null,iptvView=null,iptvViewId=null;
let iptvMatchData=null,iptvMatchRows=new Map(),iptvEditing=null,iptvChoices=new Map(),iptvProfile=null,iptvProfileRows=new Map();
const iptvProfileLabels={ready:'В индивидуальном EPG',duplicate:'Повтор того же ID',output_conflict:'Конфликт выходного ID',source_disabled:'Нет включённого источника',missing_output_id:'Нет ID или названия',suggested:'Подтвердить имя',format_suggested:'Подтвердить написание',variant_suggested:'Проверить вариант',matched_id:'Точный ID'};
function resetIptvProfile(){
    iptvProfile=null;iptvProfileRows=new Map();$('iptv-epg-profile').hidden=true;
}
function iptvProfilePath(){return '/api/iptv/playlists/'+encodeURIComponent(iptvViewId)+'/epg'}
const iptvQualityLabels={complete:'Полное и свежее EPG',incomplete:'Неполное расписание',stale:'Устаревшее',unverified:'Свежесть не подтверждена',no_data:'Нет передач в окне',none:'Нет данных',fresh:'Свежее'};
async function loadIptvProfile(){
    const id=iptvViewId;if(!id)return;
    try{
        const p=await json(iptvProfilePath());if(id!==iptvViewId)return;
        iptvProfile=p;iptvProfileRows=new Map(p.rows.map(r=>[r.index,r]));
        $('iptv-epg-profile').hidden=false;
        $('iptv-xml-url').value=p.xml_url;$('iptv-gzip-url').value=p.gzip_url;
        $('iptv-xml-link').href='/epg/profiles/'+encodeURIComponent(p.slug)+'.xml';
        $('iptv-gzip-link').href='/epg/profiles/'+encodeURIComponent(p.slug)+'.xml.gz';
        $('iptv-epg-archive').value=p.options.archive_days;$('iptv-epg-forward').value=p.options.forward_days;
        const q=p.quality;
        $('iptv-quality-summary').textContent=q?'Ближайшие '+q.window_hours+' ч · '+Object.entries(q.counts).map(([k,v])=>(iptvQualityLabels[k]||k)+': '+fmt(v)).join(' · ')+' · Не включено записей: '+fmt(q.not_exported_entries)+(q.horizon_counts?' · Вся глубина ('+q.horizon_hours+' ч): '+Object.entries(q.horizon_counts).map(([k,v])=>(iptvQualityLabels[k]||k)+': '+fmt(v)).join(' · ')+' · Выбор более полного дня: '+fmt(q.coverage_routed_ids)+' ID':''):'';
        $('iptv-epg-summary').textContent='Подобрано '+fmt(p.channels)+' уникальных ID · архив доступен до '+p.options.effective_archive_days+' дн. · '+Object.entries(p.counts).map(([k,v])=>(iptvProfileLabels[k]||iptvMatchLabels[k]||k)+': '+fmt(v)).join(' · ');
    }catch(e){if(id===iptvViewId){resetIptvProfile();$('iptv-match-summary').textContent=e.message}}
}
$('iptv-epg-save').onclick=async()=>{
    if(iptvBusy||!iptvProfile)return;
    const past=$('iptv-epg-archive'),future=$('iptv-epg-forward');
    if(!past.reportValidity()||!future.reportValidity()||past.value===''||future.value==='')return;
    iptvBusy=true;iptvButtons();
    try{
        await api(iptvProfilePath(),{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({archive_days:Number(past.value),forward_days:Number(future.value),revision:iptvProfile.options.revision})});
        await loadIptvProfile();feedback('Настройки индивидуального EPG сохранены')
    }catch(e){$('iptv-epg-summary').textContent=e.message}
    finally{iptvBusy=false;iptvButtons();renderPlaylist()}
};
$('iptv-confirm-names').onclick=async()=>{
    if(iptvBusy||!(iptvMatchData?.counts.suggested||iptvMatchData?.counts.format_suggested)||!confirm('Подтвердить все однозначные имена, варианты написания и точные ID? Это влияет только на индивидуальный EPG.'))return;
    iptvBusy=true;iptvEditing=null;iptvButtons();
    try{const r=await (await api(iptvMatchPath()+'/confirm-names',{method:'POST'})).json();await loadPlaylistMatches();feedback('Подтверждено: '+r.added)}
    catch(e){$('iptv-match-summary').textContent=e.message}
    finally{iptvBusy=false;iptvButtons();renderPlaylist()}
};
let standaloneCurrent=null,standaloneDraft=new Map(),standaloneCatalogue=[],standaloneBusy=false,standaloneDirty=false;
const standalonePath='/api/epg/profiles';
let standaloneImport=null,standaloneImportSelected=new Set(),standaloneRowSeq=0;
const STANDALONE_GROUP_LIMIT=500,STANDALONE_ID_LIMIT=2000;
function setStandaloneBusy(value){
    standaloneBusy=value;
    $('standalone-editor').inert=value;
    $('standalone-create').disabled=value||iptvBusy;
    $('epg-create-mode').disabled=value||iptvBusy;
    $('standalone-refresh').disabled=value;
}
function standaloneSelectedRows(draft,query){
    const q=query.trim().toLowerCase();
    return [...draft].filter(([,r])=>[r.name,r.group_id,r.output_id].some(v=>v.toLowerCase().includes(q)))
}
window.addEventListener('beforeunload',event=>{
    if(standaloneDirty||standaloneBusy){event.preventDefault();event.returnValue=''}
});
function standaloneGroups(){return new Set([...standaloneDraft.values()].map(r=>r.group_id))}
function appendStandaloneRow(row){standaloneDraft.set(++standaloneRowSeq,row)}
function clearStandaloneImport(){
    standaloneImport=null;standaloneImportSelected.clear();
    $('standalone-import-file').value='';$('standalone-import-result').hidden=true;$('standalone-import-status').textContent='';
    $('standalone-import-rows').replaceChildren();resetListPage('standalone-import')
}
const standaloneImportLabels={invalid_output_id:'ID нельзя сохранить без изменения',output_conflict:'Конфликт ID внутри M3U',existing:'Уже в профиле',stale_group:'Сначала подтвердите изменившийся состав канала',existing_id_conflict:'ID занят другим каналом',duplicate:'Повтор записи'};
function importLabel(status){return standaloneImportLabels[status]||iptvMatchLabels[status]||status}
function renderStandaloneImport(){
    if(!standaloneImport)return;
    const data=standaloneImport,filter=$('standalone-import-filter').value,body=$('standalone-import-rows');
    body.replaceChildren();
    const rows=data.rows.filter(r=>filter==='all'||(filter==='selectable'?r.selectable:!r.selectable));
    for(const r of paginate('standalone-import',rows,$('standalone-import-pager'),renderStandaloneImport)){
        const tr=el('tr'),pick=el('td'),info=el('td'),target=el('td'),state=el('td');
        if(r.selectable){
            const check=document.createElement('input');check.type='checkbox';check.checked=standaloneImportSelected.has(r.index);
            check.setAttribute('aria-label','Добавить '+r.name);check.onchange=()=>{
                if(check.checked)standaloneImportSelected.add(r.index);else standaloneImportSelected.delete(r.index);
                updateStandaloneImportCount()
            };pick.append(check)
        }
        info.append(el('b',r.name||'Без названия'),el('small',r.output_id||'Без ID'));
        if(r.name_fallback)info.append(el('small','ID из названия'));
        if(r.group_name)target.append(el('b',r.group_name),el('small',r.group_id));
        else for(const c of r.candidates)target.append(el('small',c.name+' · '+c.id));
        state.append(el('span',importLabel(r.status)));
        if(r.multiple_ids)state.append(el('small','Дополнительный ID того же канала'));
        tr.append(pick,info,target,state);body.append(tr)
    }
    updateStandaloneImportCount()
}
function updateStandaloneImportCount(){
    if(!standaloneImport)return;
    const d=standaloneImport;
    $('standalone-import-status').textContent=fmt(d.total)+' записей · '+Object.entries(d.counts).map(([k,v])=>importLabel(k)+': '+fmt(v)).join(' · ')+' · Отмечено '+fmt(standaloneImportSelected.size)+' · Свободно ID: '+fmt(d.remaining)+' · новых каналов: '+fmt(d.remaining_groups);
    $('standalone-import-add').disabled=!standaloneImportSelected.size;
}
$('standalone-import-file').onchange=()=>{
    standaloneImport=null;standaloneImportSelected.clear();$('standalone-import-result').hidden=true;$('standalone-import-status').textContent=''
};
$('standalone-import-preview').onclick=async()=>{
    if(standaloneBusy||iptvBusy||!standaloneCurrent)return;
    const file=$('standalone-import-file').files[0];if(!file)return;
    if(standaloneDirty){$('standalone-import-status').textContent='Сначала сохраните изменения профиля';return}
    if(file.size>4*1024*1024){$('standalone-import-status').textContent='Файл больше 4 МиБ';return}
    setStandaloneBusy(true);standaloneImport=null;standaloneImportSelected.clear();$('standalone-import-result').hidden=true;
    const id=standaloneCurrent.id,rev=standaloneCurrent.options.revision;
    $('standalone-import-file').disabled=true;$('standalone-import-preview').disabled=true;
    $('standalone-import-status').textContent='Подбор по локальной базе EPG…';
    try{
        const data=await (await api(standalonePath+'/'+encodeURIComponent(id)+'/import-preview?revision='+rev,{method:'POST',body:file})).json();
        if(standaloneCurrent?.id!==id||standaloneDirty){$('standalone-import-status').textContent='Профиль изменён. Повторите подбор после сохранения.';return}
        standaloneImport=data;standaloneImportSelected=new Set(data.rows.filter(r=>r.preselected).map(r=>r.index));
        $('standalone-import-filter').value='all';$('standalone-import-result').hidden=false;resetListPage('standalone-import');renderStandaloneImport()
    }catch(e){$('standalone-import-status').textContent=e.message}
    finally{setStandaloneBusy(false);$('standalone-import-file').disabled=false;$('standalone-import-preview').disabled=false}
};
$('standalone-import-filter').onchange=()=>{resetListPage('standalone-import');renderStandaloneImport()};
$('standalone-import-names').onclick=()=>{
    if(!standaloneImport||standaloneBusy)return;
    for(const r of standaloneImport.rows)if(r.selectable&&['suggested','format_suggested'].includes(r.status))standaloneImportSelected.add(r.index);
    renderStandaloneImport()
};
$('standalone-import-clear').onclick=()=>{standaloneImportSelected.clear();renderStandaloneImport()};
$('standalone-import-cancel').onclick=clearStandaloneImport;
$('standalone-import-add').onclick=()=>{
    if(!standaloneImport||!standaloneCurrent||standaloneBusy)return;
    const status=$('standalone-import-status');
    if(standaloneDirty||standaloneImport.profile_id!==standaloneCurrent.id||standaloneImport.revision!==standaloneCurrent.options.revision){status.textContent='Профиль изменён. Сохраните изменения и повторите подбор.';return}
    const rows=standaloneImport.rows.filter(r=>r.selectable&&standaloneImportSelected.has(r.index));
    const groups=standaloneGroups(),ids=new Set([...standaloneDraft.values()].map(r=>r.output_id.normalize('NFKC').toLowerCase()));
    if(!rows.length)return;
    if(rows.length+standaloneDraft.size>STANDALONE_ID_LIMIT){status.textContent='Максимум 2000 выходных ID. Снимите часть отметок.';return}
    for(const r of rows){
        const id=r.output_id.normalize('NFKC').toLowerCase();
        if(ids.has(id)){status.textContent='Повтор выходного ID: '+r.output_id;return}
        groups.add(r.group_id);ids.add(id)
    }
    if(groups.size>STANDALONE_GROUP_LIMIT){status.textContent='Максимум 500 логических каналов. Снимите часть отметок.';return}
    for(const r of rows)appendStandaloneRow({group_id:r.group_id,output_id:r.output_id,revision:r.revision,name:r.group_name,status:'new'});
    standaloneDirty=true;clearStandaloneImport();renderStandalone();
    $('standalone-import-status').textContent='Добавлено в черновик: '+fmt(rows.length)+'. Нажмите «Сохранить профиль».';
};
const standaloneStatus=(text)=>{$('standalone-status').textContent=text};
function standaloneLink(root,name,url,href){
    const row=el('div',undefined,'export-row'),title=el('span',name),input=el('input'),copy=el('button','Копировать','secondary'),link=el('a','Открыть','btn secondary');
    input.readOnly=true;input.value=url;input.setAttribute('aria-label',name);link.href=href;copy.type='button';
    copy.onclick=async()=>{try{await navigator.clipboard.writeText(input.value);feedback('Адрес скопирован')}catch(e){input.select();feedback('Выделен адрес для копирования')}};
    row.append(title,input,link,copy);root.append(row)
}
async function loadStandaloneList(){
    const [manual,imported]=await Promise.all([json(standalonePath),json('/api/iptv/playlists')]),host=$('standalone-list');host.replaceChildren();
    const rows=[...manual.profiles.map(p=>({...p,kind:'manual'})),...imported.playlists.map(p=>({...p,kind:'m3u'}))].sort((a,b)=>a.name.localeCompare(b.name,'ru'));
    for(const p of rows){
        const row=el('div',undefined,'channel-priority-row'),info=el('div'),b=el('button','Редактировать','secondary');
        info.append(el('b',p.name),el('small',(p.kind==='manual'?'Ручной подбор · '+fmt(p.channels)+' каналов · '+fmt(p.output_ids)+' ID':'M3U · '+fmt(p.count)+' записей')+' · '+p.slug+'.xml'));
        b.type='button';b.onclick=()=>p.kind==='manual'?openStandalone(p.id):openImportedProfile(p.id,p.name);
        row.append(info,b);
        if(p.kind==='m3u'){
            const original=el('a','Исходный M3U','btn secondary'),remove=el('button','Удалить','secondary');
            original.href='/api/iptv/playlists/'+encodeURIComponent(p.id)+'/original';original.download='playlist.m3u8';
            remove.type='button';remove.onclick=()=>deleteImportedProfile(p);row.append(original,remove)
        }
        host.append(row)
    }
    if(!rows.length)host.append(el('p','Нет профилей. Выберите способ подбора и создайте первый профиль.','muted'));
}
function closeManualProfile(){standaloneCurrent=null;standaloneDirty=false;clearStandaloneImport();$('standalone-editor').hidden=true}
function closeImportedProfile(){iptvView=null;iptvViewId=null;resetPlaylistMatches();renderPlaylist()}
async function openImportedProfile(id,name){
    if(iptvBusy||!standaloneCanClose())return;
    iptvBusy=true;iptvButtons();
    try{
        const data=await json('/api/iptv/playlists/'+encodeURIComponent(id));
        closeManualProfile();setPlaylistView(data,name,id);await loadPlaylistMatches();
        $('iptv-detail').scrollIntoView({block:'nearest'});
    }catch(e){standaloneStatus(e.message)}
    finally{iptvBusy=false;iptvButtons();renderPlaylist()}
}
async function deleteImportedProfile(p){
    if(iptvBusy||standaloneBusy||!confirm('Удалить профиль «'+p.name+'»? Исходные каналы EPG не изменятся.'))return;
    iptvBusy=true;iptvButtons();
    try{
        await api('/api/iptv/playlists/'+encodeURIComponent(p.id),{method:'DELETE'});
        if(iptvViewId===p.id)closeImportedProfile();await loadStandaloneList();standaloneStatus('Профиль удалён');
    }catch(e){standaloneStatus(e.message)}
    finally{iptvBusy=false;iptvButtons()}
}
function standaloneCanClose(){return !standaloneBusy&&(!standaloneDirty||confirm('Отбросить несохранённые изменения профиля?'))}
async function openStandalone(id,force=false){
    if(iptvBusy||standaloneBusy||(!force&&!standaloneCanClose()))return;
    setStandaloneBusy(true);standaloneStatus('Загрузка профиля…');
    try{
        const [p,c]=await Promise.all([json(standalonePath+'/'+encodeURIComponent(id)),json('/api/channel-groups')]);
        closeImportedProfile();clearStandaloneImport();standaloneCurrent=p;standaloneCatalogue=c.channels;standaloneDraft=new Map();standaloneRowSeq=0;
        for(const r of p.rows)appendStandaloneRow({group_id:r.group_id,output_id:r.output_id,revision:null,name:r.name,status:r.status,quality:r.quality});
        standaloneDirty=false;$('standalone-name').value=p.name;$('standalone-past').value=p.options.archive_days;$('standalone-future').value=p.options.forward_days;
        $('standalone-search').value='';$('standalone-selected-search').value='';resetListPage('standalone-selected');resetListPage('standalone-candidates');$('standalone-editor').hidden=false;
        const links=$('standalone-links');links.replaceChildren();
        const path='/epg/profiles/'+encodeURIComponent(p.slug)+'.xml';
        standaloneLink(links,'XMLTV',p.xml_url,path);standaloneLink(links,'XMLTV.GZ',p.gzip_url,path+'.gz');
        $('standalone-summary').textContent='В сохранённой выдаче: '+fmt(p.logical_channels)+' каналов · '+fmt(p.channels)+' ID · '+Object.entries(p.quality.counts).map(([k,v])=>(iptvQualityLabels[k]||k)+': '+fmt(v)).join(' · ')+(p.quality.horizon_counts?' · Вся глубина ('+p.quality.horizon_hours+' ч): '+Object.entries(p.quality.horizon_counts).map(([k,v])=>(iptvQualityLabels[k]||k)+': '+fmt(v)).join(' · '):'');
        renderStandalone();standaloneStatus('');
    }catch(e){standaloneStatus(e.message)}
    finally{setStandaloneBusy(false)}
}
function standaloneEligible(g){return !g.hold&&g.members.length>0&&g.members.every(m=>!m.missing&&!m.time_offset_minutes)}
function standaloneCandidates(){
    const q=$('standalone-search').value.trim().toLowerCase();
    const chosen=standaloneGroups();
    return standaloneCatalogue.filter(g=>standaloneEligible(g)&&!chosen.has(g.id)&&[g.name,g.id,...g.aliases,...g.tvg_ids,...g.members.map(m=>m.name)].join(' ').toLowerCase().includes(q))
}
function addStandalone(g){
    const groups=standaloneGroups();
    if(standaloneBusy||groups.size>=STANDALONE_GROUP_LIMIT||standaloneDraft.size>=STANDALONE_ID_LIMIT||groups.has(g.id))return;
    appendStandaloneRow({group_id:g.id,output_id:g.id,revision:g.revision,name:g.name,status:'new'});standaloneDirty=true
}
function renderStandalone(){
    const available=$('standalone-candidates'),selected=$('standalone-selected');available.replaceChildren();selected.replaceChildren();
    const matches=standaloneCandidates(),candidatePager=el('div');available.append(candidatePager);
    for(const g of paginate('standalone-candidates',matches,candidatePager,renderStandalone)){
        const row=el('div',undefined,'channel-priority-row'),info=el('div'),b=el('button','Добавить','secondary');
        info.append(el('b',g.name),el('small',g.id));b.type='button';b.onclick=()=>{addStandalone(g);renderStandalone()};row.append(info,b);available.append(row)
    }
    selected.append(el('p',fmt(standaloneGroups().size)+' / 500 каналов · '+fmt(standaloneDraft.size)+' / 2000 выходных ID'));
    const table=el('table'),head=el('thead'),hr=el('tr'),body=el('tbody');
    for(const label of ['Канал','Выходной tvg-id','Состояние','Действия'])hr.append(el('th',label));head.append(hr);table.append(head,body);selected.append(table);
    const byId=new Map(standaloneCatalogue.map(g=>[g.id,g]));
    const labels={ready:'В выдаче',new:'Не сохранено',stale:'Состав изменился',held:'Группа под защитой',source_disabled:'Источник выключен / исключён'};
    const rows=standaloneSelectedRows(standaloneDraft,$('standalone-selected-search').value);
    const pager=el('div');selected.insertBefore(pager,table);
    const shownGroups=new Set();
    for(const [rowKey,r] of paginate('standalone-selected',rows,pager,renderStandalone)){
        const first=!shownGroups.has(r.group_id);shownGroups.add(r.group_id);
        const tr=el('tr'),info=el('td'),id=el('td'),state=el('td'),actions=el('td'),input=el('input'),remove=el('button','Убрать','secondary');
        info.append(el('b',r.name),el('small',r.group_id));input.value=r.output_id;input.maxLength=200;input.setAttribute('aria-label','Выходной ID '+r.name);input.oninput=()=>{r.output_id=input.value;standaloneDirty=true};id.append(input);
        state.append(el('span',labels[r.status]||r.status));if(r.quality){
            const q=r.quality;state.append(el('small',fmt(q.coverage_percent)+'% покрытия · '+(iptvQualityLabels[q.status]||q.status)));
            if(q.horizon)state.append(el('small','Вся глубина: '+fmt(q.horizon.coverage_percent)+'% · свежие '+fmt(q.horizon.fresh_coverage_percent)+'%'));
            if(q.coverage_choices?.length)state.append(el('small','Более полный день: '+q.coverage_choices.map(c=>c.day+' · '+c.to).join('; ')));
        }
        remove.type='button';remove.onclick=()=>{if(standaloneBusy)return;standaloneDraft.delete(rowKey);standaloneDirty=true;renderStandalone()};actions.append(remove);
        const g=byId.get(r.group_id);
        if(first&&g&&standaloneEligible(g)){
            if(r.status==='stale'){
                const b=el('button','Подтвердить состав для всех ID','secondary');b.type='button';b.onclick=()=>{
                    if(standaloneBusy||!confirm('Подтвердить текущий состав '+g.name+' для всех ID профиля?'))return;
                    for(const v of standaloneDraft.values())if(v.group_id===g.id){v.revision=g.revision;v.status='new';v.quality=null}
                    standaloneDirty=true;renderStandalone()
                };actions.append(b)
            }else if(r.status!=='held'){
                const b=el('button','Добавить ID','secondary');b.type='button';b.onclick=()=>{
                    if(standaloneBusy||standaloneDraft.size>=STANDALONE_ID_LIMIT)return;
                    appendStandaloneRow({group_id:r.group_id,output_id:'',revision:r.revision,name:r.name,status:'new'});
                    standaloneDirty=true;renderStandalone()
                };actions.append(b)
            }
        }
        tr.append(info,id,state,actions);body.append(tr)
    }
}
$('standalone-search').oninput=()=>{resetListPage('standalone-candidates');renderStandalone()};
$('standalone-selected-search').oninput=()=>{resetListPage('standalone-selected');renderStandalone()};
$('standalone-add-filter').onclick=()=>{if(standaloneBusy)return;const rows=standaloneCandidates();if(rows.length+standaloneGroups().size>STANDALONE_GROUP_LIMIT||rows.length+standaloneDraft.size>STANDALONE_ID_LIMIT){standaloneStatus('Уточните фильтр: максимум 500 каналов и 2000 ID');return}if(rows.length&&confirm('Добавить '+rows.length+' каналов по фильтру?')){for(const g of rows)addStandalone(g);renderStandalone()}};
for(const id of ['standalone-name','standalone-past','standalone-future'])$(id).oninput=()=>{standaloneDirty=true};
$('standalone-close').onclick=()=>{if(standaloneCanClose())closeManualProfile()};
$('standalone-refresh').onclick=async()=>{try{await loadStandaloneList();if(standaloneCurrent&&!standaloneDirty)await openStandalone(standaloneCurrent.id)}catch(e){standaloneStatus(e.message)}};
$('standalone-create').onclick=async()=>{
    if(iptvBusy||!standaloneCanClose())return;setStandaloneBusy(true);
    try{const p=await (await api(standalonePath,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name:$('standalone-new-name').value})})).json();
        $('standalone-new-name').value='';standaloneDirty=false;await loadStandaloneList();setStandaloneBusy(false);await openStandalone(p.id,true)
    }catch(e){standaloneStatus(e.message)}finally{setStandaloneBusy(false)}
};
$('standalone-save').onclick=async()=>{
    if(standaloneBusy||!standaloneCurrent)return;
    const past=$('standalone-past'),future=$('standalone-future');
    if(!past.value||!future.value||!past.checkValidity()||!future.checkValidity()){standaloneStatus('Проверьте глубину EPG');return}
    setStandaloneBusy(true);const id=standaloneCurrent.id;
    try{await api(standalonePath+'/'+id,{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({name:$('standalone-name').value,archive_days:Number(past.value),forward_days:Number(future.value),revision:standaloneCurrent.options.revision,entries:[...standaloneDraft.values()].map(({group_id,output_id,revision})=>({group_id,output_id,revision}))})});
        standaloneDirty=false;await loadStandaloneList();setStandaloneBusy(false);await openStandalone(id,true);feedback('Профиль сохранён')
    }catch(e){standaloneStatus(e.message)}finally{setStandaloneBusy(false)}
};
$('standalone-delete').onclick=async()=>{
    if(standaloneBusy||!standaloneCurrent||!confirm('Удалить профиль и его отдельные адреса XMLTV?'))return;
    setStandaloneBusy(true);
    try{await api(standalonePath+'/'+standaloneCurrent.id+'?revision='+standaloneCurrent.options.revision,{method:'DELETE'});closeManualProfile();await loadStandaloneList();standaloneStatus('Профиль удалён')}
    catch(e){standaloneStatus(e.message)}finally{setStandaloneBusy(false)}
};

const iptvMatchLabels={bound:'Привязан',matched_id:'Точный ID',suggested:'По названию',format_suggested:'Вариант написания',variant_suggested:'HD/SD или семейство — проверить',conflict:'Противоречие ID / имён',ambiguous:'Несколько совпадений',review:'На проверку',blocked:'Заблокирован',not_found:'Нет совпадения',stale:'Привязка устарела',ignored:'Не сопоставлять'};
const iptvBlockLabels={held:'Группа под защитой',missing_member:'Нет участника',missing_channel:'Канал удалён',incompatible_version:'Разные эфирные версии',time_correction:'Ручная поправка EPG',shift_version:'Часовая версия',playlist_shift:'tvg-shift требует проверки',invalid_metadata:'Некорректные данные',rejected_name:'Имя отклонено',rejected_id:'ID отклонён'};
function iptvMatchPath(){return '/api/iptv/playlists/'+encodeURIComponent(iptvViewId)+'/matches'}
function iptvMatchButtons(){
    $('iptv-match-toolbar').hidden=!iptvViewId;
    $('iptv-match-scan').disabled=iptvBusy||!iptvViewId;
    $('iptv-confirm-names').disabled=iptvBusy||!(iptvMatchData?.counts.suggested||iptvMatchData?.counts.format_suggested);
    $('iptv-epg-save').disabled=iptvBusy||!iptvProfile;
    $('iptv-epg-archive').disabled=$('iptv-epg-forward').disabled=iptvBusy;
    $('iptv-match-auto').disabled=iptvBusy||!iptvMatchData?.counts.matched_id;
    $('iptv-match-editor').hidden=!iptvEditing;
    $('iptv-match-search').disabled=iptvBusy;
    $('iptv-match-query').disabled=iptvBusy;
    $('iptv-match-target').disabled=iptvBusy;
    $('iptv-match-confirm').disabled=iptvBusy||!iptvEditing||!iptvChoices.has($('iptv-match-target').value)||!!iptvChoices.get($('iptv-match-target').value)?.blockers.length;
    $('iptv-match-ignore').disabled=iptvBusy||!iptvEditing;
    $('iptv-match-clear').disabled=iptvBusy||!iptvEditing?.match?.binding;
    $('iptv-match-close').disabled=iptvBusy;
}
function resetPlaylistMatches(){
    iptvMatchData=null;iptvMatchRows=new Map();iptvEditing=null;iptvChoices=new Map();
    resetIptvProfile();$('iptv-match-summary').textContent='';iptvMatchButtons()
}
async function loadPlaylistMatches(){
    if(!iptvViewId)return;
    const id=iptvViewId;
    resetIptvProfile();
    $('iptv-match-summary').textContent='Сравнение с библиотекой EPG…';
    try{
        const data=await json(iptvMatchPath());
        if(id!==iptvViewId)return;
        iptvMatchData=data;iptvMatchRows=new Map(data.rows.map(r=>[r.index,r]));
        $('iptv-match-summary').textContent=Object.entries(data.counts).map(([k,v])=>(iptvMatchLabels[k]||k)+': '+fmt(v)).join(' · ');
        await loadIptvProfile();renderPlaylist()
    }catch(e){if(id===iptvViewId){iptvMatchData=null;iptvMatchRows.clear();$('iptv-match-summary').textContent=e.message;renderPlaylist()}}
    finally{iptvMatchButtons()}
}
function fillPlaylistChoices(candidates,preferred){
    iptvChoices=new Map(candidates.map(c=>[c.id,c]));
    const select=$('iptv-match-target');select.replaceChildren(option('','Выберите канал'));
    for(const c of candidates){
        const o=option(c.id,c.name+' · '+c.id+(c.blockers.length?' · '+c.blockers.map(b=>iptvBlockLabels[b]||b).join(', '):''));
        o.disabled=!!c.blockers.length;select.append(o)
    }
    if(preferred&&iptvChoices.has(preferred)&&!iptvChoices.get(preferred).blockers.length)select.value=preferred;
    renderPlaylistChoice()
}
function renderPlaylistChoice(){
    const c=iptvChoices.get($('iptv-match-target').value);
    $('iptv-match-reason').textContent=c?(c.blockers.length?c.blockers.map(b=>iptvBlockLabels[b]||b).join(' · '):'Проверьте эфирную версию и регион; подтверждение действует только для этой записи.'):'Выберите канал EPG или найдите его вручную.';
    iptvMatchButtons()
}
function editPlaylistMatch(row){
    if(iptvBusy||!iptvViewId)return;
    const match=iptvMatchRows.get(row.index);
    iptvEditing={row,match};$('iptv-match-title').textContent=row.title||row.tvg_name||('Запись '+row.index);
    $('iptv-match-note').textContent=(match?iptvMatchLabels[match.status]:'Не проверено')+(match?.binding?.name?' · '+match.binding.name:'')+(match?.truncated?' · показана часть кандидатов, используйте поиск':'');
    $('iptv-match-query').value='';
    fillPlaylistChoices(match?.candidates||[],match?.selected);
    $('iptv-match-editor').scrollIntoView({block:'nearest'})
}
async function changePlaylistMatch(action){
    if(iptvBusy||!iptvEditing||!iptvViewId)return;
    const c=iptvChoices.get($('iptv-match-target').value);
    if(action==='bind'&&(!c||c.blockers.length))return;
    if(action==='bind'&&!confirm('Подтвердить EPG «'+c.name+'» для этой записи?'))return;
    const payload={index:iptvEditing.row.index,action,group_id:action==='bind'?c.id:null,revision:action==='bind'?c.revision:null,expected:iptvEditing.match?.binding?.updated_at||null};
    iptvBusy=true;iptvButtons();
    try{
        await api(iptvMatchPath(),{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
        iptvEditing=null;await loadPlaylistMatches()
    }catch(e){$('iptv-match-reason').textContent=e.message}
    finally{iptvBusy=false;iptvButtons();renderPlaylist()}
}
$('iptv-match-scan').onclick=async()=>{if(iptvBusy)return;iptvBusy=true;iptvEditing=null;iptvButtons();try{await loadPlaylistMatches()}finally{iptvBusy=false;iptvButtons();renderPlaylist()}};
$('iptv-match-auto').onclick=async()=>{
    if(iptvBusy||!iptvMatchData?.counts.matched_id||!confirm('Привязать все однозначные известные ID? Сервер повторно проверит данные.'))return;
    iptvBusy=true;iptvEditing=null;iptvButtons();
    try{const r=await (await api(iptvMatchPath()+'/automatic',{method:'POST'})).json();await loadPlaylistMatches();feedback('Привязано: '+r.added)}
    catch(e){$('iptv-match-summary').textContent=e.message}
    finally{iptvBusy=false;iptvButtons();renderPlaylist()}
};
$('iptv-match-close').onclick=()=>{iptvEditing=null;iptvMatchButtons()};
$('iptv-match-target').onchange=renderPlaylistChoice;
$('iptv-match-confirm').onclick=()=>changePlaylistMatch('bind');
$('iptv-match-ignore').onclick=()=>changePlaylistMatch('ignore');
$('iptv-match-clear').onclick=()=>changePlaylistMatch('clear');
$('iptv-match-search').onclick=async()=>{
    const q=$('iptv-match-query').value.trim();if(!q||iptvBusy||!iptvEditing)return;
    iptvBusy=true;iptvButtons();
    try{
        const [names,ids]=await Promise.all([json('/api/channel-groups/lookup?name='+encodeURIComponent(q)),json('/api/channel-groups/lookup?tvg_id='+encodeURIComponent(q))]);
        const candidates=new Map([...names.candidates,...ids.candidates].map(c=>[c.id,c]));
        fillPlaylistChoices([...candidates.values()],null);
    }catch(e){$('iptv-match-reason').textContent=e.message}
    finally{iptvBusy=false;iptvButtons()}
};
const iptvWarnings={missing_id:'Нет tvg-id',missing_name:'Нет названия',relative_address:'Относительный адрес',address_whitespace:'Пробелы в адресе',invalid_metadata:'Некорректные метаданные'};
function iptvButtons(){
    $('iptv-preview').disabled=iptvBusy||!$('iptv-file').files.length;
    $('iptv-save').hidden=!iptvPreview;
    $('iptv-save').disabled=iptvBusy||!iptvPreview||!$('standalone-new-name').value.trim();
    for(const id of ['iptv-file','standalone-new-name','epg-create-mode','standalone-create'])$(id).disabled=iptvBusy||standaloneBusy;
    iptvMatchButtons();
}
function renderPlaylist(){
    const body=$('iptv-entries');body.replaceChildren();
    $('iptv-detail').hidden=!iptvView;
    if(!iptvView)return;
    const q=$('iptv-search').value.trim().toLowerCase(),group=$('iptv-group').value,filter=$('iptv-filter').value;
    const matchFilter=r=>{
        if(filter.startsWith('quality_')){
            const q=iptvProfileRows.get(r.index)?.quality;
            return filter==='quality_problem'?!!q&&q.status!=='complete':q?.status===filter.slice(8)
        }
        if(!filter.startsWith('match_'))return !filter||(filter==='warnings'?r.warnings.length:r.warnings.includes(filter));
        const s=iptvMatchRows.get(r.index)?.status;
        if(filter==='match_pending')return !!s&&!['bound','ignored','matched_id'].includes(s);
        if(filter==='match_id')return s==='matched_id';
        if(filter==='match_suggested')return ['suggested','format_suggested','variant_suggested'].includes(s);
        return s===filter.slice(6)
    };
    const rows=iptvView.entries.filter(r=>(!group||r.group===group)&&matchFilter(r)&&
        [r.title,r.tvg_name,r.tvg_id,r.group].join(' ').toLowerCase().includes(q));
    for(const r of paginate('iptv',rows,$('iptv-pager'),renderPlaylist)){
        const tr=el('tr'),name=el('td',r.title||r.tvg_name||'Без названия'),info=el('td',r.transport||'Не определён');
        if(r.tvg_name&&r.tvg_name!==r.title)name.append(el('small',r.tvg_name));
        if(r.tvg_shift)name.append(el('small','tvg-shift: '+r.tvg_shift));
        if(r.warnings.length)info.append(el('small',r.warnings.map(x=>iptvWarnings[x]||x).join(' · ')));
        const match=iptvMatchRows.get(r.index),target=el('td',match?iptvMatchLabels[match.status]:'—');
        if(match?.binding?.name)target.append(el('small',match.binding.name));
        const profile=iptvProfileRows.get(r.index);
        if(profile){target.append(el('small',(iptvProfileLabels[profile.status]||iptvMatchLabels[profile.status]||profile.status)+(profile.status==='ready'?' · '+profile.output_id:'')))}
        if(profile?.quality){
            const q=profile.quality;
            target.append(el('small',(iptvQualityLabels[q.status]||q.status)+' · покрытие '+q.coverage_percent+'% · свежие '+q.fresh_coverage_percent+'%'));
            target.append(el('small','Пропуски '+q.gap_minutes+' мин · '+(iptvQualityLabels[q.freshness]||q.freshness)+(q.reserve_used?' · резерв':'')+(q.missing_stops?' · без окончания: '+q.missing_stops:'')));
            if(q.horizon)target.append(el('small','Вся глубина: '+q.horizon.coverage_percent+'% · свежие '+q.horizon.fresh_coverage_percent+'%'));
            if(q.coverage_choices?.length)target.append(el('small','Более полный свежий день: '+q.coverage_choices.map(c=>c.day+' · '+c.to+' (+ '+fmt(c.gain_minutes)+' мин)').join('; ')));
        }
        if(!match?.binding?.name&&match?.selected){const c=match.candidates.find(c=>c.id===match.selected);if(c)target.append(el('small',c.name))}
        if(iptvViewId){const b=el('button',match?.binding?'Изменить':'Выбрать','secondary');b.type='button';b.disabled=iptvBusy||!iptvMatchData;b.onclick=()=>editPlaylistMatch(r);target.append(b)}
        tr.append(el('td',String(r.index)),name,el('td',r.tvg_id||'—'),el('td',r.group||'—'),info,target);body.append(tr);
    }
}
function setPlaylistView(data,title,id=null){
    iptvView=data;iptvViewId=id;resetPlaylistMatches();
    $('iptv-detail-title').textContent=title;
    $('iptv-summary').textContent=fmt(data.count)+' записей · '+fmt(data.groups)+' групп'+Object.entries(data.warnings).map(([k,v])=>' · '+(iptvWarnings[k]||k)+': '+fmt(v)).join('');
    $('iptv-search').value='';$('iptv-filter').value='';
    const groups=$('iptv-group');groups.replaceChildren(option('','Все группы'));
    for(const group of [...new Set(data.entries.map(r=>r.group).filter(Boolean))].sort((a,b)=>a.localeCompare(b)))groups.append(option(group,group));
    resetListPage('iptv');renderPlaylist();
}
async function loadPlaylists(){return loadStandaloneList()}
$('epg-create-mode').onchange=()=>{
    const m3u=$('epg-create-mode').value==='m3u';
    $('epg-m3u-create').hidden=!m3u;$('standalone-create').hidden=m3u;
    if(!m3u){
        iptvPreview=null;iptvFile=null;$('iptv-file').value='';$('iptv-import-status').textContent='';
        if(!iptvViewId)closeImportedProfile()
    }
    iptvButtons()
};
$('iptv-file').onchange=()=>{
    iptvPreview=null;iptvFile=null;
    const file=$('iptv-file').files[0];
    if(file&&!$('standalone-new-name').value.trim())$('standalone-new-name').value=file.name.replace(/\.(m3u8?)$/i,'').slice(0,120);
    if(!iptvViewId){iptvView=null;renderPlaylist()}
    $('iptv-import-status').textContent='';iptvButtons()
};
$('standalone-new-name').oninput=iptvButtons;
$('iptv-preview').onclick=async()=>{
    if(iptvBusy||!standaloneCanClose())return;
    const file=$('iptv-file').files[0];if(!file)return;
    if(file.size>4*1024*1024){$('iptv-import-status').textContent='Файл больше 4 МиБ';return}
    iptvPreview=null;iptvFile=null;iptvBusy=true;iptvButtons();
    try{
        const data=await (await api('/api/iptv/import-preview',{method:'POST',body:file})).json();
        iptvPreview=data;iptvFile=file;
        closeManualProfile();setPlaylistView(data,'Предварительный просмотр M3U');
        $('iptv-import-status').textContent='Проверено '+fmt(data.count)+' записей. Создайте профиль, если всё верно.';
    }catch(e){$('iptv-import-status').textContent=e.message}
    finally{iptvBusy=false;iptvButtons()}
};
$('iptv-save').onclick=async()=>{
    if(iptvBusy||!iptvPreview||!iptvFile||!$('standalone-new-name').value.trim())return;
    if(!standaloneCanClose()||!confirm('Создать EPG-профиль по '+iptvPreview.count+' записям M3U? Оригинал будет сохранён локально.'))return;
    iptvBusy=true;iptvButtons();
    try{
        const path='/api/iptv/import?name='+encodeURIComponent($('standalone-new-name').value.trim())+'&token='+iptvPreview.token;
        const saved=await (await api(path,{method:'POST',body:iptvFile})).json();
        const data=iptvPreview;iptvPreview=null;iptvFile=null;$('iptv-file').value='';$('standalone-new-name').value='';
        closeManualProfile();setPlaylistView(data,saved.name,saved.id);await loadPlaylistMatches();
        $('iptv-import-status').textContent='Профиль создан: '+saved.name;await loadPlaylists()
    }catch(e){$('iptv-import-status').textContent=e.message}
    finally{iptvBusy=false;iptvButtons();renderPlaylist()}
};
for(const id of ['iptv-search','iptv-group','iptv-filter'])$(id).addEventListener(id==='iptv-search'?'input':'change',()=>{resetListPage('iptv');renderPlaylist()});
$('iptv-detail-close').onclick=()=>{if(iptvBusy)return;iptvView=null;iptvViewId=null;resetPlaylistMatches();renderPlaylist()};
iptvButtons();

initFoldPanels();
if(typeof ResizeObserver!=='undefined'){
    const header=document.querySelector('.topbar'),tabs=$('channel-workspace-tabs');
    const sync=()=>{document.documentElement.style.setProperty('--topbar-height',Math.ceil(header.getBoundingClientRect().height)+'px');document.documentElement.style.setProperty('--channel-tabs-height',Math.ceil(tabs.getBoundingClientRect().height)+'px')};
    const observer=new ResizeObserver(sync);observer.observe(header);observer.observe(tabs);
}
window.addEventListener('hashchange',showPage);const params=new URLSearchParams(location.search);if(params.has('channel')&&!location.hash){location.hash='guide'}if(params.get('images')==='true')$('guide-images').checked=true;showPage();loadSources().catch(()=>{});refresh();if(params.has('channel'))loadChannels().then(()=>{openFold('fold-guide');$('guide-channel').value=params.get('channel');renderGuide()}).catch(e=>feedback(e.message));setInterval(refresh,10000);

$('names-start').onclick=async()=>{try{await api('/api/picons/update',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({names_only:true,limit:Number($('picon-limit').value),interval:Number($('picon-interval').value)})});await loadPicons();await refresh()}catch(e){feedback(e.message)}};

function selectionCount(){const text='Выбрано: '+selectedPicons.size;$('selection-count').textContent=text;$('picon-list-selected').textContent=text}
function formProfile(){const [width,height]=$('picon-size').value.split('x').map(Number);return {width,height,padding:Number($('picon-padding').value),threshold:Number($('picon-threshold').value),remove_background:$('picon-bg').checked,remove_inner_background:$('picon-inner-bg').checked,edge_matte:$('picon-edge-matte').value,crop:$('picon-crop').checked,upscale:$('picon-upscale').checked}}
function applyProfile(p){if(!p)return;$('picon-size').value=p.width+'x'+p.height;$('picon-padding').value=p.padding;$('picon-threshold').value=p.threshold;$('picon-bg').checked=p.remove_background;$('picon-inner-bg').checked=!!p.remove_inner_background;$('picon-edge-matte').value=p.edge_matte||'off';$('picon-crop').checked=p.crop;$('picon-upscale').checked=p.upscale}
async function runProcessing(mode,ids=[]){try{if(mode==='selected'&&!ids.length)throw Error('Выбери пиконы в таблице');await api('/api/picons/process',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({mode,ids})});await loadPicons();await refresh()}catch(e){feedback(e.message)}}
$('profile-save').onclick=async()=>{try{const r=await api('/api/picon-profile',{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify(formProfile())});applyProfile(await r.json());await loadPicons();feedback('Профиль сохранён. Теперь можно переобработать коллекцию.')}catch(e){feedback(e.message)}};
$('process-all').onclick=()=>runProcessing('all');$('process-outdated').onclick=()=>runProcessing('outdated');$('process-selected').onclick=()=>runProcessing('selected',[...selectedPicons]);
async function comparePicon(c){const seq=++previewSeq;try{const r=await api('/api/picons/'+encodeURIComponent(c.id)+'/preview',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({...formProfile(),background:formBackground()})});const blob=await r.blob();if(seq!==previewSeq)return;if(previewUrl)URL.revokeObjectURL(previewUrl);previewUrl=URL.createObjectURL(blob);$('comparison-title').textContent=c.name;$('comparison-original').src='/api/picons/'+encodeURIComponent(c.id)+'/original';$('comparison-current').src=c.picon+'?v='+Date.now();$('comparison-result').src=previewUrl;openFold('fold-picon-processing');$('picon-comparison').hidden=false;$('picon-comparison').scrollIntoView({block:'nearest'})}catch(e){if(seq===previewSeq)feedback(e.message)}}
$('comparison-close').onclick=()=>{previewSeq++;$('picon-comparison').hidden=true;if(previewUrl){URL.revokeObjectURL(previewUrl);previewUrl=''}};

function renderExport(d){$('export-base').value=d.base_url;$('xml-url').value=d.xml_url;$('gz-url').value=d.gzip_url;$('export-icons').textContent='Каналов: '+fmt(d.channels)+' · локальных пиконов: '+fmt(d.local_icons)+' · без пикона: '+fmt(d.missing_icons);const host=new URL(d.effective_base_url).hostname;$('export-warning').textContent=['localhost','127.0.0.1','[::1]','0.0.0.0'].includes(host)?'Адрес локальный: на другом устройстве пиконы и XMLTV могут быть недоступны.':''}
async function loadExport(){renderExport(await json('/api/export'));if(!exportDirty)await loadExportSelection();await loadStandaloneList()}
$('export-save').onclick=async()=>{try{const r=await api('/api/export',{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({base_url:$('export-base').value})});renderExport(await r.json());feedback('Адрес экспорта сохранён')}catch(e){feedback(e.message)}};
$('export-refresh').onclick=()=>loadExport().catch(e=>feedback(e.message));

for(const id of ['diagnostic-search','diagnostic-filter'])$(id).addEventListener('input',()=>{resetListPage('diagnostics:'+queueSource);renderDiagnostics()});$('diagnostic-refresh').onclick=()=>loadDiagnostics().catch(e=>feedback(e.message));function syncQueueTabs(){
    const root=$('queue-tabs');
    for(const s of sourceData){if(root.querySelector('[data-queue-source="'+s.id+'"]'))continue;const b=el('button',s.title);b.type='button';b.id='queue-tab-'+s.id;b.dataset.queueSource=s.id;b.setAttribute('role','tab');b.setAttribute('aria-controls','queue-panel');root.append(b)}
    for(const b of root.querySelectorAll('[data-queue-source]')){const active=b.dataset.queueSource===queueSource;b.setAttribute('aria-selected',String(active));b.tabIndex=active?0:-1}
    $('queue-panel').setAttribute('aria-labelledby','queue-tab-'+queueSource);
    $('diagnostic-retry').hidden=queueSource!=='yandex';$('diagnostic-region-note').hidden=queueSource!=='yandex';
}
function selectQueueSource(source){
    if(source===queueSource)return;
    diagnosticFilters.set(queueSource,[$('diagnostic-search').value,$('diagnostic-filter').value]);
    queueSource=source;queueSignature=null;diagnosticSeq++;diagnosticData=null;
    $('queue-output').replaceChildren();const filters=diagnosticFilters.get(source)||['',''];$('diagnostic-search').value=filters[0];$('diagnostic-filter').value=filters[1];
    $('region-editor').hidden=true;regionChannel=null;syncQueueTabs();renderQueue();renderDiagnostics();
    loadDiagnostics().catch(e=>{if(queueSource===source)feedback(e.message)});
}
$('queue-tabs').addEventListener('click',e=>{const b=e.target.closest('[data-queue-source]');if(b)selectQueueSource(b.dataset.queueSource)});
$('queue-tabs').addEventListener('keydown',e=>{const tabs=[...$('queue-tabs').querySelectorAll('[data-queue-source]')],i=tabs.indexOf(e.target);if(i<0)return;const next=e.key==='ArrowRight'?(i+1)%tabs.length:e.key==='ArrowLeft'?(i+tabs.length-1)%tabs.length:e.key==='Home'?0:e.key==='End'?tabs.length-1:-1;if(next<0)return;e.preventDefault();selectQueueSource(tabs[next].dataset.queueSource);tabs[next].focus()});syncQueueTabs();

let regionChannel=null;
function openRegion(r){regionChannel=r.id;const a=r.assignment||{};$('region-title').textContent=r.name+' ('+r.id+')';const city=$('region-city');city.replaceChildren();for(const [v,t] of [['','Основной / вручную'],...diagnosticData.cities.map(c=>[c.region,c.name+' · '+c.region+' · '+c.timezone])]){const opt=el('option',t);opt.value=v;city.append(opt)}city.value=a.region||'';$('region-code').value=a.region||'';$('region-zone').value=a.timezone||'';$('region-url').value=a.url||'';$('region-excluded').checked=!!a.excluded;$('region-editor').hidden=false;$('region-editor').scrollIntoView({block:'nearest'})}
$('region-city').onchange=()=>{const c=diagnosticData.cities.find(c=>c.region===$('region-city').value);$('region-code').value=c?.region||'';$('region-zone').value=c?.timezone||''};
$('region-url').onchange=()=>{try{const u=new URL($('region-url').value),m=u.pathname.match(/^\/(\d+)\/channel\//);if(u.hostname==='tv.yandex.ru'&&m){$('region-code').value=m[1];const c=diagnosticData.cities.find(c=>c.region===m[1]);$('region-city').value=c?.region||'';$('region-zone').value=c?.timezone||''}}catch{}};
async function saveRegion(update){try{if(!regionChannel)return;await api('/api/channel-region/'+encodeURIComponent(regionChannel),{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({region:$('region-code').value,timezone:$('region-zone').value,url:$('region-url').value,excluded:$('region-excluded').checked})});if(update)await api('/api/channel-refresh/'+encodeURIComponent(regionChannel),{method:'POST'});$('region-editor').hidden=true;await loadDiagnostics();await refresh();feedback(update?'Адресный сбор запущен':'Регион сохранён')}catch(e){feedback(e.message)}}
$('region-save').onclick=()=>saveRegion(false);$('region-update').onclick=()=>saveRegion(true);$('region-close').onclick=()=>{$('region-editor').hidden=true};

const backgroundChoices=[['transparent','Прозрачный'],['graphite','Графит'],['silver','Серебро'],['blue','Синий'],['glass','Стекло'],['matte','Матовый']];
function formBackground(){return {preset:$('background-preset').value,radius:Number($('background-radius').value)}}
function applyBackground(s){if(!s)return;$('background-preset').value=s.preset;$('background-radius').value=s.radius;renderBackgroundSwatches()}
function renderBackgroundSwatches(){const root=$('background-swatches');root.replaceChildren();for(const [id,title] of backgroundChoices){const b=el('button',title,'bg-swatch bg-'+id);b.setAttribute('aria-pressed',String($('background-preset').value===id));b.onclick=()=>{$('background-preset').value=id;renderBackgroundSwatches()};root.append(b)}}
$('background-preset').onchange=renderBackgroundSwatches;renderBackgroundSwatches();
async function saveBackground(cid,value){await api('/api/picon-background',{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({channel:cid,style:value})})}
$('background-save').onclick=async()=>{try{await saveBackground('',formBackground());feedback('Общий фон сохранён')}catch(e){feedback(e.message)}};
$('background-all').onclick=async()=>{try{await saveBackground('',formBackground());await runProcessing('background')}catch(e){feedback(e.message)}};
async function selectedBackground(reset){try{const ids=[...selectedPicons];if(!ids.length)throw Error('Выбери пиконы в таблице');for(const cid of ids)await saveBackground(cid,reset?null:formBackground());await runProcessing('background_selected',ids)}catch(e){feedback(e.message)}}
$('background-selected').onclick=()=>selectedBackground(false);$('background-reset-selected').onclick=()=>selectedBackground(true);
$('background-upload').onclick=async()=>{try{const file=$('background-file').files[0];if(!file)throw Error('Выбери файл');await api('/api/picon-background/custom',{method:'PUT',headers:{'X-EPG-Upload':'1','Content-Type':file.type||'application/octet-stream'},body:file});$('background-preset').value='custom';renderBackgroundSwatches();feedback('Фон сохранён. Примени выбранный стиль.')}catch(e){feedback(e.message)}};

$('diagnostic-retry').onclick=async()=>{try{if(!diagnosticData||diagnosticData.source!=='yandex')return;const q=$('diagnostic-search').value.toLowerCase(),f=$('diagnostic-filter').value;const ids=diagnosticData.channels.filter(r=>r.retry_ready&&!['complete','cached'].includes(r.status)&&(r.name+' '+r.id).toLowerCase().includes(q)&&diagnosticMatches(r,f)).slice(0,50).map(r=>r.id);if(!ids.length)throw Error('Нет готовых проблемных каналов');const r=await api('/api/channel-retry',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({ids})});const d=await r.json();feedback('Повторный сбор: '+d.selected+' каналов');await refresh()}catch(e){feedback(e.message)}};

$('picon-source').onchange=()=>loadPicons().catch(e=>feedback(e.message));

function exportPolicy(source){return exportDraft[source]||{mode:'follow',channels:{}}}
function exportSelected(row){const p=exportPolicy(row.source);if(Object.hasOwn(p.channels,row.id))return p.channels[row.id];return p.mode==='all'||(p.mode==='follow'&&!!exportSelectionData.sources.find(s=>s.id===row.source)?.collection_enabled)}
function exportVisible(){if(!exportSelectionData)return [];const src=$('export-source-filter').value,q=$('export-search').value.toLowerCase(),f=$('export-inclusion-filter').value;return exportSelectionData.channels.filter(r=>(!src||r.source===src)&&(r.name+' '+r.id).toLowerCase().includes(q)&&(!f||(f==='included')===exportSelected(r)))}
function setExportChannel(row,value){const p=exportPolicy(row.source);exportDraft[row.source]=p;if(p.mode!=='follow'&&value===(p.mode==='all'))delete p.channels[row.id];else p.channels[row.id]=value}
function markExportDirty(){exportDirty=true;renderExportSelection()}
function renderExportSelection(){
    if(!exportSelectionData)return;
    const modeList=$('export-source-modes'),counts={};modeList.replaceChildren();
    for(const r of exportSelectionData.channels){counts[r.source]=(counts[r.source]||0)+Number(exportSelected(r))}
    for(const s of exportSelectionData.sources){
        const line=el('div',undefined,'export-mode-row'),info=el('div');info.append(el('strong',s.title),el('div',fmt(counts[s.id]||0)+' / '+fmt(s.total)+' в EPG · сбор '+(s.collection_enabled?'включён':'выключен'),'muted'));line.append(info);
        const controls=el('div',undefined,'export-mode-buttons');
        for(const [mode,label] of [['follow','Как сбор'],['all','Все'],['none','Ни одного']]){
            const b=el('button',label,'secondary');b.type='button';b.disabled=exportSelectionBusy;b.setAttribute('aria-pressed',String(exportPolicy(s.id).mode===mode));
            b.onclick=()=>{exportDraft[s.id]={mode,channels:{}};markExportDirty()};controls.append(b)
        }
        line.append(controls);modeList.append(line)
    }
    const rows=exportVisible(),body=$('export-channel-rows');body.replaceChildren();
    for(const r of paginate('export',rows,$('export-pager'),renderExportSelection)){
        const tr=el('tr'),cell=el('td'),check=el('input');check.type='checkbox';check.checked=exportSelected(r);check.disabled=exportSelectionBusy;check.setAttribute('aria-label','Включить '+r.name+' ('+r.id+')');check.onchange=()=>{setExportChannel(r,check.checked);markExportDirty()};cell.append(check);
        const pic=el('td');if(r.picon){const img=el('img');img.src=currentPiconUrl(r);img.alt='';img.loading='lazy';img.className='export-picon';pic.append(img)}else pic.textContent='—';
        const name=el('td');name.append(el('div',r.name+(r.name_verified?'':' · не подтверждено')),el('small',r.id,'muted'));tr.append(cell,pic,name,el('td',r.source));body.append(tr)
    }
    if(!rows.length){const tr=el('tr'),td=el('td','Нет каналов по выбранному фильтру','muted');td.colSpan=4;tr.append(td);body.append(tr)}
    const selected=exportSelectionData.channels.filter(exportSelected).length;
    $('export-fold-count').textContent=fmt(selected)+' из '+fmt(exportSelectionData.total)+' в EPG';$('export-selection-count').textContent='В EPG: '+fmt(selected)+' из '+fmt(exportSelectionData.total)+' · по фильтру '+fmt(rows.length)+(exportDirty?' · есть несохранённые изменения':'');
    $('export-selection-save').disabled=!exportDirty||exportSelectionBusy;
    $('export-selection-discard').disabled=!exportDirty||exportSelectionBusy;
    $('export-selection-reload').disabled=exportSelectionBusy;
    $('export-select-visible').disabled=!rows.length||exportSelectionBusy;$('export-deselect-visible').disabled=!rows.length||exportSelectionBusy;
}
async function loadExportSelection(force=false){
    if(exportSelectionBusy||(!force&&exportDirty))return;
    exportSelectionBusy=true;
    try{const d=await json('/api/export/selection');exportSelectionData=d;exportDraft=JSON.parse(JSON.stringify(d.selection));exportDirty=false;options($('export-source-filter'),d.sources.map(s=>[s.id,s.title]),true);$('export-selection-message').textContent='Сохранённый состав применяется к обоим форматам XMLTV.'}
    finally{exportSelectionBusy=false;renderExportSelection()}
}
for(const id of ['export-source-filter','export-search','export-inclusion-filter'])$(id).addEventListener('input',()=>{resetListPage('export');renderExportSelection()});
for(const [id,value] of [['export-select-visible',true],['export-deselect-visible',false]])$(id).onclick=()=>{for(const r of exportVisible())setExportChannel(r,value);markExportDirty()};
$('export-selection-discard').onclick=()=>{if(exportSelectionData){exportDraft=JSON.parse(JSON.stringify(exportSelectionData.selection));exportDirty=false;renderExportSelection()}};
$('export-selection-reload').onclick=()=>{if(!exportDirty||confirm('Отменить несохранённые изменения и обновить список?'))loadExportSelection(true).catch(e=>feedback(e.message))};
$('export-selection-save').onclick=async()=>{if(exportSelectionBusy||!exportDirty)return;exportSelectionBusy=true;renderExportSelection();try{const d=await (await api('/api/export/selection',{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({selection:exportDraft})})).json();exportSelectionData=d;exportDraft=JSON.parse(JSON.stringify(d.selection));exportDirty=false;options($('export-source-filter'),d.sources.map(s=>[s.id,s.title]),true);$('export-selection-message').textContent='Состав сохранён. XMLTV и XMLTV.GZ обновлены.';renderExport(await json('/api/export'));feedback('Состав EPG сохранён')}catch(e){feedback(e.message)}finally{exportSelectionBusy=false;renderExportSelection()}};

async function catalogueSummary(panel){
    if(panel.dataset.loading==='1')return;
    panel.dataset.loading='1';
    try{
        const data=await json('/api/catalogues/'+encodeURIComponent(panel.dataset.catalogue)+'?summary=true');
        panel.querySelector('[data-catalogue-count]').textContent=fmt(data.count);
        panel.querySelector('[data-catalogue-names]').textContent=fmt(data.verified_names);
        panel.querySelector('[data-catalogue-logos]').textContent=fmt(data.logos);
        const origin={bundled:'Встроенный каталог',discovery:'Обнаружение',grouped:'Групповой ответ',import:'Импорт'};
        panel.querySelector('.catalogue-status').textContent=(origin[data.origin]||data.origin||'Нет снимка')+' · '+dateLabel(data.updated_at)+' · '+(data.scope.region?'Регион '+data.scope.region+' · ':'')+data.scope.timezone;
    }catch(e){panel.querySelector('.catalogue-status').textContent=e.message}
    finally{delete panel.dataset.loading}
}
for(const panel of document.querySelectorAll('[data-catalogue]')){
    const dialog=panel.querySelector('dialog'),err=panel.querySelector('.catalogue-editor-error');
    const editorError=message=>{if(err){err.textContent=message;err.hidden=!message}};
    if(dialog)dialog.addEventListener('cancel',e=>{e.preventDefault();if(!dialog.querySelector('[data-catalogue-action="save"]').disabled&&confirm('Закрыть редактор? Несохранённые изменения будут потеряны.'))dialog.close()});
    const fileInput=panel.querySelector('.catalogue-file');
    if(fileInput)fileInput.onchange=async()=>{try{const file=fileInput.files[0];if(!file)return;if(file.size>2*1024*1024)throw Error('Максимальный размер файла 2 МиБ');const data=JSON.parse(await file.text());panel.querySelector('.catalogue-json').value=JSON.stringify(data,null,2);editorError('')}catch(e){editorError(e.message)}finally{fileInput.value=''}};
    panel.addEventListener('click',async e=>{
        const button=e.target.closest('button[data-catalogue-action]');if(!button)return;
        const path='/api/catalogues/'+encodeURIComponent(panel.dataset.catalogue),action=button.dataset.catalogueAction,editor=panel.querySelector('.catalogue-editor'),area=panel.querySelector('.catalogue-json');
        if(action==='close'){if(!dialog.querySelector('[data-catalogue-action="save"]').disabled&&confirm('Закрыть редактор каталога? Несохранённые изменения будут потеряны.'))dialog.close();return}
        button.disabled=true;button.dataset.busy='1';
        try{
            if(action==='edit'){
                if(dialog.open)return;
                const d=await json(path);area.value=JSON.stringify(d,null,2);editorError('');dialog.showModal();area.focus();
            }else if(action==='refresh'){
                if(dialog?.open)throw Error('Сначала сохраните или закройте редактор каталога');
                panel.querySelector('.catalogue-status').textContent='Обновление каталога…';
                const d=await (await api(path+'/refresh',{method:'POST'})).json();
                feedback('Каталог обновлён: '+fmt(d.count)+' каналов');
            }else if(action==='save'){
                const data=JSON.parse(area.value);
                if(!confirm('Заменить каталог кандидатов? Расписания и пиконы останутся в базе.'))return;
                const d=await (await api(path,{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)})).json();
                dialog.close();feedback('Каталог сохранён: '+fmt(d.count)+' каналов');
            }
            await catalogueSummary(panel);await refresh();
        }catch(e){if(dialog?.open)editorError(e.message);else feedback(e.message);await catalogueSummary(panel)}
        finally{delete button.dataset.busy;button.disabled=false;renderSources()}
    });
}
