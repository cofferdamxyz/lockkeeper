import test from 'node:test'
import assert from 'node:assert/strict'
import { randomUUID } from 'node:crypto'
import { mkdtempSync, readdirSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { delivery, reconcile } from './codex-callbacks.mjs'

function fixture() {
  const threads = new Map(), events = []
  const cwd = '/project', rootTurnId = randomUUID()
  function add(parent, status = 'inProgress', items = []) {
    const id = randomUUID()
    const depth = 1 + (parent?.source?.subAgent.thread_spawn.depth ?? 0)
    const thread = { id, cwd, parentThreadId:parent?.id,
      source:parent && {subAgent:{thread_spawn:{parent_thread_id:parent.id,depth}}},
      status:{type:status === 'inProgress' ? 'active' : 'idle'},
      turns:[{id:parent ? randomUUID() : rootTurnId, rootTurnId,status,items}] }
    parent?.turns[0].items.push({type:'subAgentActivity',agentThreadId:id})
    threads.set(id,thread)
    return thread
  }
  const lead = add()
  const scan = overrides => reconcile({root:lead.id,cwd,observe:()=>{},
    read:id=>threads.get(id),deliver:e=>events.push(e),...overrides})
  return {lead,add,events,scan,threads}
}

const denied = {type:'commandExecution',status:'declined',command:'PRIVATE'}

test('relay and leaf outcomes reach only the current Lead, once across restarts', async t => {
  const {lead,add,scan} = fixture()
  const relay = add(lead)
  add(relay,'interrupted',[denied])
  add(lead,'interrupted')
  add(lead,'failed')
  add(lead,'completed')
  add(lead,'inProgress',[denied])
  const dir = mkdtempSync(join(tmpdir(),'callbacks-'))
  t.after(()=>rmSync(dir,{recursive:true}))
  const messages = []
  const call = (method,p) => {
    assert.equal(method,'turn/steer')
    assert.equal(p.threadId,lead.id)
    assert.equal(p.expectedTurnId,lead.turns[0].id)
    messages.push(p.input[0].text)
    return {turnId:p.expectedTurnId}
  }
  for (let i=0;i<2;i++) await scan({deliver:delivery(dir,call)})
  assert.equal(messages.length,3)
  assert.match(messages[0],/depth=2 .*outcome=command_declined/)
  assert.match(messages[1],/depth=1 .*outcome=interrupted/)
  assert.match(messages[2],/outcome=failed/)
  assert.doesNotMatch(messages.join(''),/PRIVATE/)
  assert.equal(readdirSync(dir).length,6)
})

test('wrong parent, source, depth, project and stale turns are ignored',async()=>{
  const {lead,add,scan,events} = fixture()
  add(lead,'failed').parentThreadId = randomUUID()
  add(lead,'failed').source.subAgent.thread_spawn.parent_thread_id = randomUUID()
  add(lead,'failed').source.subAgent.thread_spawn.depth = 2
  add(lead,'failed').cwd = '/other'
  add(lead,'failed').turns[0].rootTurnId = randomUUID()
  add(add(add(lead)),'failed')
  await scan()
  assert.deepEqual(events,[])
})

test('turn replacement before delivery cancels steering',async()=>{
  const {lead,add,scan,events} = fixture()
  add(lead,'failed')
  await scan({observe:t=>{if(t!==lead) lead.turns[0].id=randomUUID()}})
  assert.deepEqual(events,[])
})

test('unavailable child leaves siblings eligible',async()=>{
  const {lead,add,scan,events,threads} = fixture()
  threads.delete(add(lead).id)
  const sibling = add(lead,'interrupted')
  await assert.rejects(scan(),AggregateError)
  assert.equal(events[0].id,sibling.id)
})

test('ambiguous acknowledgement never replays automatically', async t=>{
  const {lead,add,scan} = fixture()
  add(lead,'failed')
  const dir = mkdtempSync(join(tmpdir(),'callbacks-'))
  t.after(()=>rmSync(dir,{recursive:true}))
  let calls=0
  const deliver = delivery(dir,()=>{ calls++; return {turnId:randomUUID()} })
  await assert.rejects(scan({deliver}),AggregateError)
  await scan({deliver})
  assert.equal(calls,1)
  assert.equal(readdirSync(dir).length,1)
})
