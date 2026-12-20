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

  const cart = '/api/v1/checkout-sessions/12/items/add';
  const batch = '/api/v1/transactions/batch-return';
  const offline = async url => {
    sandbox.navigator.onLine = false;
    await assert.rejects(queue.queuedFetch(url, {method:'POST', body:'{}'}), queue.isOfflineQueuedError);
    sandbox.navigator.onLine = true;
  };
  const response = (body, status=200) => ({ok:status===200, status, json:async()=>body});
  await offline(cart);
  await offline(batch);
  const requests = [];
  sandbox.fetch = async (url, options) => {
    requests.push(url);
    assert.equal(JSON.parse(options.body).retry_serialized_only, true);
    sandbox.navigator.onLine = false;
    throw Error('link dropped');
  };
  await queue.drainNow();
  assert.deepEqual(requests, [cart]);
  assert.deepEqual(JSON.parse(data).map(item => item.attempts), [0,0]);

  sandbox.navigator.onLine = true;
  sandbox.fetch = async () => response({});
  messages.length = 0;
  await queue.drainNow();
  assert.equal(queue.getQueueLength(), 2);
  assert.deepEqual(messages, []);
  sandbox.fetch = async url => url === cart
    ? response({code:'already_in_cart',item_id:5},409)
    : response({returned:[1], skipped:[2]});
  await queue.drainNow();
  assert.equal(queue.getQueueLength(), 0);
  assert.deepEqual(messages, ['warning']);

  await offline(cart);
  sandbox.fetch = async () => response({},503);
  for (let i=0; i<5; i++) await queue.drainNow();
  assert.equal(queue.getQueueLength(), 0);
  assert.equal(messages.at(-1), 'error');
  sandbox.localStorage.setItem = () => {throw Error('full')};
  sandbox.navigator.onLine = false;
  await assert.rejects(queue.queuedFetch(cart, {}), err => err.scanNotSaved === true);
  assert.equal(queue.getQueueLength(), 0);

})().catch(e=>{console.error(e);process.exitCode=1});
