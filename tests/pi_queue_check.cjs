const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
let data = JSON.stringify([{id:'first', attempts:0, label:'first'}]);
let calls = 0, finish;
const messages = [];
const sandbox = {
  window:{addEventListener(){},showToast:(msg,type)=>messages.push(type)},
  document:{addEventListener(){},dispatchEvent(){}},navigator:{onLine:true},
  localStorage:{getItem:()=>data,setItem:(k,v)=>{data=v}},
  setInterval(){},setTimeout(){},CustomEvent:class {},
  fetch:()=>{calls++;return new Promise(resolve=>{finish=resolve})}
};
vm.runInNewContext(fs.readFileSync('static/js/offline_queue.js','utf8'),sandbox);
(async()=>{
  const queue=sandbox.window.OfflineQueue;
  const pending=queue.drainNow();
  await queue.drainNow();
  assert.equal(calls,1);
  data=JSON.stringify([...JSON.parse(data),{id:'second'}]);
  finish({ok:false,status:409});
  await pending;
  assert.deepEqual(JSON.parse(data),[{id:'second'}]);
  assert.deepEqual(messages,['error']);
  for (const status of [408, 429]) {
    const retry = queue.drainNow();
    finish({ok:false,status});
    await retry;
    assert.equal(JSON.parse(data)[0].id, 'second');
  }
  const recovered = queue.drainNow();
  finish({ok:true,status:200});
  await recovered;
  assert.deepEqual(JSON.parse(data), []);

})().catch(e=>{console.error(e);process.exitCode=1});
