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
assert(duplicateRender.includes("if($('channel-duplicates-dialog').open)openChannelMerge(pair)"));
assert(!duplicateRender.includes("$('channel-duplicates-dialog').close()"));
assert(!duplicateRender.includes('await scanDuplicates()'));
const saveStart=source.indexOf("$('channel-merge-save').onclick=async()=>{");
const saveEnd=source.indexOf('function remainingDuplicateItems(',saveStart);
const mergeSave=source.slice(saveStart,saveEnd);
assert(mergeSave.includes('consumeDuplicateCandidates(ids,null,position'));
assert(!mergeSave.includes('resetListPage'));
assert(!mergeSave.includes('scanDuplicates'));
console.log('Duplicate review session tests passed');
