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
})().catch(e=>{console.error(e);process.exitCode=1});
