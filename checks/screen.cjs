// Synthetic controls and memory-only responses. No network or real credentials.
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm')
const assert = require('node:assert/strict')
const {randomUUID} = require('node:crypto')
class El {
  constructor(title='',value='') { this.value=value; this.textContent=title; this.children=[] }
  append(...items) { this.children.push(...items) }
  replaceChildren(...items){this.children=items}
  focus(){focused=this}
}
let focused=null
const elements = {}
const document = {getElementById:id=>elements[id]??=new El(),createElement:()=>new El()}
document.getElementById('send').form={}
const responses=[], calls=[]
const empty = {thread:'a',threads:[{id:'a',title:'one'}],revision:0,messages:[]}
const blank = {...empty,thread:'b',threads:[...empty.threads,{id:'b',title:'two'}]}
responses.push(empty)
const fetch=async(path, init)=>{
  calls.push({path,payload:JSON.parse(init.body),init})
  const value=responses.shift()
  if(!value) throw Error('Stopped')
  if(typeof value==='number') return {ok:false,status:value}
  return {ok:true,status:200,json:async()=>value}
}
const script=fs.readFileSync(path.join(__dirname,'..','screen.js'),'utf8')
const context={document,Option:El,location:{hash:'#synthetic-only'},crypto:{randomUUID},
  setTimeout,clearTimeout,AbortController,fetch}
const tick=()=>new Promise(done=>setImmediate(done))
async function run(){
  vm.runInNewContext(script, context)
  const {sample,send,message,chat,thread,alert,read,new:fresh}=elements
  const commit=()=>send.form.onsubmit({preventDefault(){}})
  const draft=value=>{message.value=value; message.oninput()}
  const choose=async next=>{
    responses.push(next)
    thread.value=next.thread
    await thread.onchange()
  }
  const reload=async next=>{responses.push(next); await read.onclick()}
  const receipt=()=>calls.at(-1).payload.id
  await tick()
  assert.equal(thread.value,'a')
  sample.onclick()
  assert.equal(message.value,'记住暗号：玫瑰星云')
  assert.equal(focused,message)
  const one={...empty,revision:1,messages:[{role:'user',content:message.value},{role:'assistant',content:'<literal>'}]}
  responses.push({...one,get last_id(){return receipt()}})
  commit()
  commit()
  await tick()
  assert.equal(chat.children.length,2)
  assert.equal(chat.children[1].children[1].textContent,'<literal>')
  assert.equal(message.value,'')
  sample.onclick()
  const question='刚才的暗号是什么？'
  assert.equal(message.value,question)
  await commit()
  const lost=receipt()
  assert.ok(!alert.hidden && send.disabled && message.disabled)
  assert.equal(focused,read)
  await reload({...one,pending:true})
  assert.ok(send.disabled && message.disabled && !fresh.disabled && !alert.hidden)
  await commit()
  await tick()
  assert.deepEqual(calls.map(c=>c.path),['/state','/send','/send','/state'])
  responses.push(blank)
  await fresh.onclick()
  assert.equal(thread.value,'b')
  assert.equal(message.value,'')
  assert.ok(!elements.empty.hidden && chat.hidden && !chat.children.length && !message.disabled)
  assert.equal(focused,message)
  draft('second draft')
  await reload({...blank,last_id:lost})
  assert.equal(message.value,'second draft')
  await choose({...one,pending:true})
  assert.equal(message.value,question)
  assert.ok(send.disabled)
  await reload({...one,pending:false,last_id:lost,revision:2})
  assert.equal(message.value,'')
  assert.ok(send.disabled && !message.disabled)
  await choose(blank)
  assert.equal(message.value,'second draft')
  await choose(one)
  assert.equal(message.value,'')

  // Even an identical message from another request is not a receipt.
  draft('same')
  await commit()
  const earlier=receipt()
  const same={...one,revision:3,messages:[{role:'user',content:'same'}]}
  await reload(same)
  assert.equal(message.value,'same')
  await reload({...same,last_id:randomUUID()})
  assert.equal(message.value,'same')
  draft('new draft')
  await reload({...same,last_id:earlier})
  assert.equal(message.value,'new draft')
  responses.push(409)
  await commit()
  const conflicting=receipt()
  assert.ok(!alert.hidden && send.disabled)
  await reload({...blank,last_id:conflicting})
  assert.equal(message.value,'second draft')
  await choose(same)
  assert.equal(message.value,'new draft')
  await reload({...same,last_id:conflicting})
  assert.equal(message.value,'')

  // Enter during composition and Shift+Enter cannot submit a turn.
  draft('still typing')
  let submits=0
  send.form.requestSubmit=()=>{submits++}
  for (const flags of [{isComposing:true},{keyCode:229},{shiftKey:true},{repeat:true}])
    message.onkeydown({key:'Enter',preventDefault(){},...flags})
  assert.equal(submits,0)
  message.onkeydown({key:'Enter',preventDefault(){}})
  assert.equal(submits,1)
  await reload(403)
  assert.ok(!alert.hidden && chat.hidden && elements.empty.hidden && sample.hidden)
  assert.equal(chat.children.length,0)
  assert.equal(message.value,'')
  assert.ok(send.disabled && message.disabled && fresh.disabled && thread.disabled)
  assert.equal(thread.value,'')
  await reload(blank)
  assert.equal(message.value,'')
  await choose(one)
  assert.equal(message.value,'')
  assert.ok(calls.every(c=>c.init.method==='POST' && c.init.cache==='no-store' &&
    c.init.credentials==='omit' && c.init.headers['X-Host-Key']==='synthetic-only'))
  const total=calls.length
  draft('clear this')
  vm.runInNewContext(script,{...context,location:{hash:''}})
  await tick()
  assert.equal(calls.length,total)
  assert.ok(read.disabled && message.disabled && chat.hidden && !alert.hidden)
  assert.equal(message.value,'')
  assert.equal(chat.children.length,0)
  assert.equal(responses.length,0)
  console.log('PASS: synthetic controls, receipts, pending lock, draft separation, IME, 403 and missing key')
}
run().catch(err=>{console.error(err);process.exitCode=1})
