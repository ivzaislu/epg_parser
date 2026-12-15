const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const source=fs.readFileSync('webui/static/app.js','utf8');
const start=source.indexOf('function pageWindow('),end=source.indexOf('function resetListPage(',start);
assert(start>=0&&end>start);
const pageWindow=vm.runInNewContext(source.slice(start,end)+';pageWindow');
const rows=Array.from({length:299},(_,i)=>i);
for(const size of [25,50,100]){
    const first=pageWindow(rows,{page:0,size});
    assert.equal(first.rows.length,size);
    const last=pageWindow(rows,{page:999,size});
    assert.equal(last.page,last.pages-1);
    assert.equal(last.end,299);
    assert.equal(last.rows.at(-1),298);
}
assert.equal(pageWindow([],{page:10,size:50}).pages,1);
assert.equal(pageWindow([],{page:10,size:50}).page,0);
assert.equal(pageWindow(rows,{page:-1,size:9}).size,50);
assert.equal(pageWindow(rows.slice(0,5),{page:5,size:50}).rows.length,5);
console.log('Pagination window tests passed');


// The duplicate review keeps unrelated candidates after a manual merge or
// rejection, including alternative candidates sharing a consumed raw ID.
const pruneStart=source.indexOf('function remainingDuplicateItems(');
const pruneEnd=source.indexOf('function duplicatePosition(',pruneStart);
assert(pruneStart>=0&&pruneEnd>pruneStart);
const remaining=vm.runInNewContext(source.slice(pruneStart,pruneEnd)+';remainingDuplicateItems');
const candidates=[['a','b'],['a','c'],['d','b'],['e','f'],['g','h']].map(([a,b])=>({left:{id:a},right:{id:b}}));
assert.deepEqual(remaining(candidates,['a','b']).map(x=>x.left.id),['e','g']);
assert.equal(remaining(candidates,[],['b','a']).length,4);
assert.equal(remaining(candidates,[],['b','a'])[0],candidates[1]);
assert.equal(candidates.length,5);
// Regression: confirmation is stacked on the existing dialog, not opened
// after closing the review. The cached list is consumed without rescanning.
const duplicateStart=source.indexOf('function renderDuplicates(');
const duplicateEnd=source.indexOf('async function scanDuplicates(',duplicateStart);
const duplicateRender=source.slice(duplicateStart,duplicateEnd);
assert(duplicateRender.includes("if(!$('channel-duplicates-dialog').hidden)openChannelMerge(pair)"));
assert(!duplicateRender.includes("$('channel-duplicates-dialog').close()"));
assert(!duplicateRender.includes('await scanDuplicates()'));
const saveStart=source.indexOf("$('channel-merge-save').onclick=async()=>{");
const saveEnd=source.indexOf('function remainingDuplicateItems(',saveStart);
const mergeSave=source.slice(saveStart,saveEnd);
assert(mergeSave.includes('consumeDuplicateCandidates(ids,null,position'));
assert(!mergeSave.includes('resetListPage'));
assert(!mergeSave.includes('scanDuplicates'));
console.log('Duplicate review session tests passed');

const html=fs.readFileSync('webui/index.html','utf8');
for(const view of ['duplicates','alias','audit','batch']){
    assert(html.includes('<section hidden id="channel-'+view+'-dialog"'));
    assert(!html.includes('<dialog id="channel-'+view+'-dialog"'));
}
assert(html.includes('<section hidden id="channel-editor"'));
assert(html.includes('<dialog id="channel-merge-dialog"'));
const ids=[...html.matchAll(/\bid="([^"]+)"/g)].map(m=>m[1]);
assert.equal(new Set(ids).size,ids.length);
const switchStart=source.indexOf('function switchChannelWorkspace(');
const switchEnd=source.indexOf("$('channel-list-open').onclick",switchStart);
const switchSource=source.slice(switchStart,switchEnd);
const panels={list:'channel-list-panel',duplicates:'channel-duplicates-dialog',batch:'channel-batch-dialog',alias:'channel-alias-dialog',conflicts:'channel-alias-dialog',audit:'channel-audit-dialog'};
const nodes=Object.fromEntries([...new Set(Object.values(panels)), 'channel-editor'].map(id=>[id,{hidden:id!=='channel-list-panel'}]));
const buttons=Object.keys(panels).map(workspace=>({dataset:{workspace},setAttribute(k,v){this[k]=v}}));
nodes['channel-workspace-tabs']={querySelectorAll:()=>buttons};
let y=120;
const context={channelWorkspaces:panels,channelWorkspace:'list',channelPositions:new Map(),$:id=>nodes[id],
    channelEditorBusy:false,mergeBusy:false,duplicateBusy:false,batchBusy:false,aliasBusy:false,auditBusy:false,transferBusy:false,
    closeChannelEditor:()=>{},window:{get scrollY(){return y},scrollTo:(x,v)=>{y=v}}};
const switchView=vm.runInNewContext(switchSource+';switchChannelWorkspace',context);
assert.equal(switchView('alias'),true);
assert.equal(nodes['channel-list-panel'].hidden,true);
assert.equal(nodes['channel-alias-dialog'].hidden,false);
assert.equal(buttons.find(b=>b.dataset.workspace==='alias')['aria-pressed'],'true');
y=350;
assert.equal(switchView('list'),true);
assert.equal(y,120);
assert.equal(switchView('alias'),true);
assert.equal(y,350);
context.aliasBusy=true;
assert.equal(switchView('audit'),false);
context.aliasBusy=false;
nodes['channel-editor'].hidden=false;
assert.equal(switchView('audit'),false);
assert.equal(nodes['channel-alias-dialog'].hidden,false);
console.log('Workspace navigation tests passed');

const selectedStart=source.indexOf('function standaloneSelectedRows(');
const selectedEnd=source.indexOf("window.addEventListener('beforeunload'",selectedStart);
assert(selectedStart>=0&&selectedEnd>selectedStart);
const selectedRows=vm.runInNewContext(source.slice(selectedStart,selectedEnd)+';standaloneSelectedRows');
const draft=new Map([[1,{name:'News',group_id:'yandex.1',output_id:'first'}],[2,{name:'News',group_id:'yandex.1',output_id:'second'}],[3,{name:'Sport',group_id:'tricolor.2',output_id:'sport'}]]);
assert.equal(selectedRows(draft,' news ').length,2);
assert.equal(selectedRows(draft,'SECOND')[0][0],2);
assert.equal(selectedRows(draft,'tricolor.2')[0][0],3);
assert.equal(selectedRows(draft,'').length,3);
assert.equal(draft.size,3);
assert(source.includes("paginate('standalone-selected',rows,pager,renderStandalone)"));
assert(source.includes("paginate('standalone-candidates',matches,candidatePager,renderStandalone)"));
assert(source.includes("$('standalone-editor').inert=value"));
console.log('Profile filtering and pagination tests passed');

// Assign or replace a ready-made picon without a second confirmation.
(async()=>{
    const begin=source.indexOf('async function changeLibraryAssignment('),end=source.indexOf('function providerPictures(',begin);
    assert(begin>=0&&end>begin);
    const calls=[],messages=[];let confirmations=0;
    const context={piconBulkBusy:false,piconBulkSelected:new Map(),confirm:()=>{confirmations++;return false},api:async(url,options)=>{calls.push(JSON.parse(options.body));return {json:async()=>({removed_files:3,cleanup_warnings:[]})}},feedback:message=>messages.push(message),fmt:String,piconSignature:'old',piconMatchPage:1,loadChannels:async()=>{},loadPiconMatches:async()=>{},loadPicons:async()=>{}};
    const change=vm.runInNewContext(source.slice(begin,end)+';changeLibraryAssignment',context);
    const row={id:'demo.1',name:'Demo',revision:0,expected:{'demo.1':null}},button={disabled:false},digest='a'.repeat(64);
    await change(row,digest,button);
    assert.equal(confirmations,0);assert.equal(calls.length,1);assert.equal(calls[0].digest,digest);assert.equal(button.disabled,false);
    await change(row,null,button);assert.equal(confirmations,1);assert.equal(calls.length,1);
    button.disabled=true;await change(row,digest,button);assert.equal(calls.length,1);
    console.log('One-click picon assignment tests passed');
})().catch(error=>{console.error(error);process.exitCode=1});

const iconStart=source.indexOf('function currentPiconUrl('),iconEnd=source.indexOf('function piconImg(',iconStart);
assert(iconStart>=0&&iconEnd>iconStart);
const iconUrl=vm.runInNewContext(source.slice(iconStart,iconEnd)+';currentPiconUrl',{piconOutputSize:'256x256'});
assert.equal(iconUrl({picon:'/picons/demo.1.png',picon_revision:'abc-96x96'}),'/picons/demo.1.png?v=abc-96x96');
assert.equal(iconUrl({picon:'/picons/demo.1.png',picon_revision:'def-96x96'}),'/picons/demo.1.png?v=def-96x96');
assert.equal(iconUrl({picon:'',logo:'https://example.org/old.png'}),'');


const sourceNavStart=source.indexOf("const SINGLE_SOURCE_TAB=");
const sourceNavEnd=source.indexOf('function showSource()',sourceNavStart);
assert(sourceNavStart>=0&&sourceNavEnd>sourceNavStart);
const sourceNav=vm.runInNewContext(source.slice(sourceNavStart,sourceNavEnd)+';sourceNavigation');
const sources=[{id:'tricolor',title:'Триколор',catalogue_mode:'grouped'},{id:'ostwest',title:'OstWest',catalogue_mode:'single'},{id:'yandex',title:'Яндекс',catalogue_mode:'independent'}];
assert.equal(sourceNav(sources,'ostwest').category,true);
assert.equal(sourceNav(sources,'ostwest').selected,'ostwest');
assert.equal(sourceNav(sources,'__single__').category,true);
assert.equal(sourceNav(sources,'obsolete').selected,'yandex');
assert.equal(sourceNav(sources,'yandex').category,false);
assert.equal(sourceNav(sources,'yandex').multi.map(s=>s.id).join(','),'yandex,tricolor');
assert.equal(sourceNav(sources,'yandex').single.map(s=>s.id).join(','),'ostwest');
assert.equal(sourceNav([],'').selected,'__single__');
console.log('Single source navigation tests passed');
