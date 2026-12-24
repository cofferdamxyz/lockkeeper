import { notify, preferences, publicKey, reports } from "./push";
import { WorkerEntrypoint, waitUntil } from "cloudflare:workers";
import { z } from "zod";
import config, { type LockkeeperConfig } from "../../lockkeeper.config";
import { verifyAccess, type Identity } from "./access";
import type { LockkeeperEnv } from "./env";
import { activeClaims, getSetting } from "./store";

type Policy = NonNullable<LockkeeperConfig["releasePanel"]>;
const key = "dev_release_v1";
const hex = (n: number) => z.string().regex(new RegExp("^[a-f0-9]{"+n+"}$"));
const unit = z.strictObject({
  active: z.tuple([z.uuid(), z.uuid()]), latest: z.uuid(), config: hex(64), commit: hex(40),
  sha256: hex(64), bindings: z.array(z.string().regex(/^[A-Z_]{1,40}$/)).max(10),
});
const schema = z.strictObject({
  id: hex(32), mode: z.literal("release"), source: z.literal("Cloudflare live metadata"),
  expires: z.number().int(), plan: z.record(z.string(),unit),
});
export async function hash(text: string) {
  return Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256",new TextEncoder().encode(text))))
    .map(n=>n.toString(16).padStart(2,"0")).join("");
}
type Row = { record: z.infer<typeof schema>; fingerprint:string; challenge:string;
  state:"pending"|"approve"|"deny"|"consumed"; decidedAt?:number; outcome?:string };
const now = () => Math.floor(Date.now()/1000);
async function swap(env:LockkeeperEnv, old:string, row:Row) {
  const q = await env.DB.prepare("UPDATE settings SET value=? WHERE key=? AND value=? AND json_extract(value,'$.record.expires') > unixepoch()")
    .bind(JSON.stringify(row),key,old).run();
  if (q.meta.changes!==1) throw Error("stale decision");
}
export async function releaseTool(env:LockkeeperEnv, who:Identity, name:string, raw:unknown, policy=config.releasePanel) {
  if (!policy || who.kind!=="service" || await hash(who.who)!==policy.submitter) throw Error("controller required");
  if (typeof raw!=="string" || raw.length>4096) throw Error("invalid record");
  const record=schema.parse(JSON.parse(raw));
  const fingerprint=await hash(raw);
  if (record.expires<=now() || record.expires>now()+610 ||
      Object.keys(record.plan).length!==2 || policy.pair.length!==2 ||
      !policy.pair.every(w=>record.plan[w] && record.plan[w].active[0]===record.plan[w].latest)) throw Error("invalid plan");
  if (name==="release_submit") {
    const row:Row={record,fingerprint,challenge:crypto.randomUUID(),state:"pending"};
    const q=await env.DB.prepare(`INSERT INTO settings(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value
      WHERE (json_extract(settings.value,'$.record.expires')<=unixepoch() OR json_extract(settings.value,'$.state')='consumed')
      AND json_extract(settings.value,'$.record.id')<>?`).bind(key,JSON.stringify(row),record.id).run();
    if(q.meta.changes!==1) throw Error("busy or duplicate");
    if(env.PANEL_VAPID) waitUntil(notify(env,policy.origin).catch(()=>console.warn("Panel notification scheduling failed")));
    return {fingerprint,state:"pending"};
  }
  const old=await getSetting(env,key);
  const row:Row=old && JSON.parse(old);
  if(name!=="release_consume" || !row || row.fingerprint!==fingerprint || row.state==="consumed") throw Error("stale request");
  const state=row.state;
  if(state==="approve" || state==="deny") await swap(env,old!,{...row,state:"consumed",outcome:state});
  return {fingerprint,state};
}

export async function browser(env:LockkeeperEnv, req:Request, policy:Policy) {
  const old=await getSetting(env,key);
  const row:Row=old && JSON.parse(old);
  const live=row && row.record.expires>now();
  if(req.method==="GET") return Response.json({
    reports: await reports(env).catch(()=>[]), pushKey: publicKey(env), row: live ? row : null, polledAt:await getSetting(env,"polled_at"),
    claims:(await activeClaims(env,new Date().toISOString())).length,
  });
  if(!live || row.state!=="pending" || req.method!=="POST" ||
      req.headers.get("origin")!==policy.origin || req.headers.get("sec-fetch-site")!=="same-origin" ||
      req.headers.get("sec-fetch-mode")!=="navigate" || req.headers.get("sec-fetch-user")!=="?1" ||
      req.headers.get("sec-fetch-dest")!=="document" ||
      req.headers.get("content-type")!=="application/x-www-form-urlencoded") throw Error("invalid submission");
  const body=await req.text();
  const form=new URLSearchParams(body);
  const decision=form.get("decision");
  if(body.length>400 || Array.from(form.keys()).length!==3 ||
      form.get("challenge")!==row.challenge || form.get("fingerprint")!==row.fingerprint ||
      (decision!=="approve" && decision!=="deny")) throw Error("invalid decision");
  await swap(env,old!,{...row,state:decision,decidedAt:now()});
  return Response.json({decision});
}

/**
 * Whether a release request is waiting for a decision, and until when. Nothing else of the record
 * leaves here: no challenge, fingerprint, commit, digest, version or binding. Null: not readable.
 */
export async function releaseWaiting(env:LockkeeperEnv): Promise<{waiting:boolean; expiresAt:string|null}|null> {
  try {
    const old=await getSetting(env,key);
    if(!old) return {waiting:false,expiresAt:null};
    const row=JSON.parse(old) as Row;
    const expires=row.record.expires;
    if(!Number.isSafeInteger(expires) || !["pending","approve","deny","consumed"].includes(row.state)) return null;
    const waiting=row.state==="pending" && expires>now();
    return {waiting,expiresAt:waiting ? new Date(expires*1000).toISOString() : null};
  } catch { return null; }
}

// Only a named inbound service binding. No public URL, MCP decision tool or publisher.
export class DevelopmentPanel extends WorkerEntrypoint<LockkeeperEnv> {
  async fetch(req:Request) {
    const policy=config.releasePanel;
    const path=policy?.origin+"/gatekeeper/custom/development";
    if(!policy || ![path,path+"/alerts"].includes(req.url) || !policy.audience || !policy.founder)
      return new Response(null,{status:404});
    try {
      const user=await verifyAccess({...this.env,ACCESS_AUD:policy.audience},req,{founder:policy.founder});
      if(user.kind!=="person" || user.who!==policy.founder) throw Error("founder required");
      if(req.url===path+"/alerts") return await preferences(this.env,req,policy.origin);
      return await browser(this.env,req,policy);
    } catch { return new Response(null,{status:403}); }
  }
}
