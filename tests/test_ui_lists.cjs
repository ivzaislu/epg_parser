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
