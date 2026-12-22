#!/usr/bin/env node
// Optional local adapter. Never runs a model, starts a turn or answers an approval.
import { mkdirSync, realpathSync, watch, writeFileSync } from 'node:fs'
import { homedir } from 'node:os'
import { join } from 'node:path'
import { once } from 'node:events'
import WebSocket from 'ws'

const uuid = /^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$/
const last = t => t.turns.at(-1)
const live = t => t.status.type === 'active' && last(t)?.status === 'inProgress'
const valid = id => typeof id === 'string' && uuid.test(id)

export function failure(turn) {
  if (!['interrupted', 'failed'].includes(turn.status)) return null
  // Interrupting a pending approval can also mark the command declined.
  return turn.items.some(x => x.type === 'commandExecution' && x.status === 'declined')
    ? 'command_declined' : turn.status
}

function participants(turn) {
  return new Set(turn.items.flatMap(x => {
    if (x.type === 'subAgentActivity') return [x.agentThreadId]
    if (x.type === 'collabAgentToolCall') return x.receiverThreadIds || []
    return []
  }).filter(valid))
}

export async function reconcile({ root, cwd, read, observe, deliver }) {
  const lead = await read(root)
  if (lead.id !== root || lead.parentThreadId || lead.cwd !== cwd || !valid(root))
    throw Error('wrong lead')
  observe(lead)
  if (!live(lead) || !valid(last(lead).id)) return
  const turn = last(lead).id
  const visited = new Set([root])
  const errors = []
  async function visit(parent, depth) {
    for (const id of participants(last(parent))) {
      if (visited.has(id)) continue
      try {
        const child = await read(id)
        const spawn = child.source?.subAgent?.thread_spawn
        const v = last(child)
        if (child.id !== id || child.cwd !== cwd || child.parentThreadId !== parent.id ||
            spawn?.parent_thread_id !== parent.id || spawn.depth !== depth ||
            v?.rootTurnId !== turn || !valid(v.id)) continue
        visited.add(id)
        observe(child)
        const reason = failure(v)
        if (reason) {
          const current = await read(root)
          if (!live(current) || last(current).id !== turn) return
          await deliver({ root, turn, id, childTurn: v.id, reason, depth })
        } else if (live(child) && depth < 2) await visit(child, depth + 1)
      } catch (err) {
        errors.push(err) // Keep unrelated siblings observable.
      }
    }
  }
  await visit(lead, 1)
  if (errors.length) throw new AggregateError(errors)
}

export function delivery(dir, call) {
  return async event => {
    const {root, turn, id, childTurn, reason, depth} = event
    const receipt = join(dir, [root, turn, id, childTurn].join('.'))
    try {
      writeFileSync(receipt, JSON.stringify(event), {flag:'wx', mode:0o600})
    } catch (err) {
      if (err.code === 'EEXIST') return
      throw err
    }
    // At most once. An ambiguous transport failure must not steer twice.
    const text = '[Lockkeeper callback] depth=' + depth + ' child=' + id +
      ' turn=' + childTurn + ' outcome=' + reason +
      '. Stop waiting for this child. Report the blocker and preserve partial work. ' +
      'No approval, retry or publication authorized.'
    const reply = await call('turn/steer', {
      threadId: root, expectedTurnId: turn, input:[{type:'text', text, text_elements:[]}]
    })
    if (reply.turnId !== turn) throw Error('unconfirmed delivery')
    writeFileSync(receipt + '.accepted', 'accepted\n', {flag:'wx', mode:0o600})
    console.log('accepted', reason, id, childTurn)
  }
}

async function connect(home) {
  const ws = new WebSocket('ws+unix://' + join(home, 'app-server-control/app-server-control.sock') + ':/',
    { handshakeTimeout: 4000, maxPayload: 16*1024*1024, perMessageDeflate: false })
  const pending = new Map()
  let seq = 0
  ws.on('message', raw => {
    let msg
    try { msg = JSON.parse(raw) } catch { ws.terminate(); return }
    // Never handle server requests, particularly approvals.
    if (!msg.method && pending.has(msg.id)) pending.get(msg.id)(msg)
  })
  ws.on('error', () => ws.terminate())
  ws.on('close', () => {
    for (const done of pending.values()) done({error:true})
  })
  await once(ws, 'open')
  function call(method, params) {
    return new Promise((resolve, reject) => {
      const id = ++seq
      const timer = setTimeout(() => pending.get(id)?.({error:true}), 8000)
      pending.set(id, msg => {
        pending.delete(id)
        clearTimeout(timer)
        if (msg.error) reject(Error('RPC failed'))
        else resolve(msg.result)
      })
      ws.send(JSON.stringify({id, method, params}))
    })
  }
  await call('initialize', {clientInfo:{name:'lockkeeper_callbacks',version:'1'},
    capabilities:{experimentalApi:true}})
  ws.send(JSON.stringify({method:'initialized'}))
  return {ws, call}
}

async function run(root, seconds) {
  if (!valid(root) || !Number.isInteger(seconds) || seconds < 10 || seconds > 3600)
    throw Error('expected Lead UUID and lifetime in seconds')
  process.umask(0o077)
  const home = join(homedir(), '.codex')
  const dir = join(homedir(), '.local/state/lockkeeper/codex-callbacks')
  mkdirSync(dir, {recursive:true, mode:0o700})
  const sessions = realpathSync(join(home, 'sessions')) + '/'
  const {ws, call} = await connect(home)
  const readers = new Map()
  ws.once('close', () => process.exit(1))
  const read = async threadId => (await call('thread/read',{threadId,includeTurns:true})).thread
  const deliver = delivery(dir,call)
  let busy = false, dirty = false, timer
  function wake() {
    dirty = true
    if (!busy && !timer) timer = setTimeout(scan, 200)
  }
  function observe(path) {
    if (!path.startsWith(sessions) || !path.endsWith('.jsonl')) throw Error('wrong source')
    if (readers.has(path)) return
    const listener = watch(path, wake)
    listener.on('error', () => process.exit(1))
    readers.set(path,listener)
    dirty = true // Close the gap between reading and registering a new file.
  }
  async function scan() {
    timer = null
    busy = true
    dirty = false
    const wanted = new Set()
    try {
      await reconcile({root,cwd:process.cwd(),read,deliver,observe:t=>{
        const path = realpathSync(t.path)
        observe(path)
        wanted.add(path)
      }})
      for (const [path, listener] of readers) {
        if (!wanted.has(path)) { listener.close(); readers.delete(path) }
      }
    } catch {
      console.error('Callback check failed. Check daemon and receipts.')
      if (!readers.size) process.exit(1)
    } finally {
      busy = false
      if (dirty) wake()
    }
  }
  setTimeout(() => process.exit(0), seconds * 1000)
  await scan()
  console.log('watching',root,seconds)
}

if (import.meta.main) run(process.argv[2], Number(process.argv[3])).catch(() => {
  console.error('Cannot start Lockkeeper callbacks. Verify arguments and Codex daemon.')
  process.exit(1)
})
