import { waitUntil } from "cloudflare:workers";
import type { LockkeeperEnv } from "./env";

const enc = new TextEncoder();
const b64 = (bytes: Uint8Array) => btoa(String.fromCharCode(...bytes))
  .replaceAll("+","-").replaceAll("/","_").replaceAll("=","");
const part = (value: object) => b64(enc.encode(JSON.stringify(value)));
const prefix = "panel-push:";
export function publicKey(env: LockkeeperEnv) {
  if (!env.PANEL_VAPID) return null;
  const {x,y} = JSON.parse(env.PANEL_VAPID);
  const bytes = (s:string) => Uint8Array.from(atob(s.replaceAll("-","+").replaceAll("_","/")), c=>c.charCodeAt(0));
  return b64(new Uint8Array([4,...bytes(x),...bytes(y)]));
}

function validate(endpoint: unknown): asserts endpoint is string {
  if(typeof endpoint !== "string" || endpoint.length>2048 ||
    !/^https:\/\/(?:fcm\.googleapis\.com\/(?:fcm|wp)\/send|web\.push\.apple\.com|updates\.push\.services\.mozilla\.com\/wpush\/v[12])\/[A-Za-z0-9_:.=-]{16,}$/.test(endpoint)
    || new URL(endpoint).href!==endpoint) throw Error("unsupported provider");
}

export async function deliver(env:LockkeeperEnv, endpoint:string, origin:string, send:typeof fetch=fetch) {
  validate(endpoint);
  let stage="signing";
  try {
    const key=await crypto.subtle.importKey("jwk",JSON.parse(env.PANEL_VAPID!),
      {name:"ECDSA",namedCurve:"P-256"},false,["sign"]);
    const input=part({typ:"JWT",alg:"ES256"})+"."+part({
      aud:new URL(endpoint).origin, exp:Math.floor(Date.now()/1000)+900, sub:origin
    });
    const signature=await crypto.subtle.sign({name:"ECDSA",hash:"SHA-256"},key,enc.encode(input));
    const token=input+"."+b64(new Uint8Array(signature));
    stage="network";
    const response=await send(endpoint,{method:"POST",redirect:"manual",signal:AbortSignal.timeout(5000),
      headers:{Authorization:"vapid t="+token+", k="+publicKey(env),TTL:"90",Urgency:"high"},body:new Uint8Array(0)});
    if(response.status>=300 && response.status<400) return "Redirect refused "+response.status;
    if(response.status===410 || response.status===404) await remove(env,endpoint);
    return response.ok ? "Accepted "+response.status : "Rejected "+response.status;
  } catch (error) {
    const name=error instanceof Error ? error.name : "";
    return stage+" failed"+(["DataError","TypeError","OperationError","TimeoutError","AbortError","InvalidAccessError"].includes(name)?" ("+name+")":"");
  }
}
async function remove(env:LockkeeperEnv, endpoint:string) {
  await env.DB.prepare("DELETE FROM settings WHERE key GLOB 'panel-push:*' AND value=?").bind(endpoint).run();
}

type Kind = "test" | "release";
const reportKey = (kind:Kind) => "panel-report-"+kind;
export async function reports(env:LockkeeperEnv) {
  const rows=await env.DB.prepare("SELECT value FROM settings WHERE key IN ('panel-report-test','panel-report-release') ORDER BY key").all<{value:string}>();
  return rows.results.map(row=>JSON.parse(row.value));
}

// A single replaceable report per kind. No subscription URLs, responses or release data.
export async function notify(env:LockkeeperEnv, origin:string, kind:Kind="release",
    defer:(job:Promise<void>)=>void=waitUntil, send:typeof fetch=fetch) {
  if(!env.PANEL_VAPID) return false;
  const key=reportKey(kind);
  const at=Date.now();
  const pending=JSON.stringify({kind,at,results:["Pending"]});
  const write=await env.DB.prepare(`INSERT INTO settings(key,value) VALUES (?,?)
    ON CONFLICT(key) DO UPDATE SET value=excluded.value
    WHERE ?='release' OR json_extract(settings.value,'$.at') <= ?`)
    .bind(key,pending,kind,at-60000).run();
  if(write.meta.changes!==1) return false;
  async function run() {
    if(kind==="test") await new Promise(resolve=>setTimeout(resolve,12000));
    let results:string[];
    try {
      const rows=await env.DB.prepare("SELECT value FROM settings WHERE key GLOB 'panel-push:*' ORDER BY key LIMIT 6").all<{value:string}>();
      results=await Promise.all(rows.results.map(({value})=>deliver(env,value,origin,send).catch(()=>"Invalid endpoint")));
    } catch {results=["Subscription lookup failed"];}
    await env.DB.prepare("UPDATE settings SET value=? WHERE key=? AND value=?")
      .bind(JSON.stringify({kind,at,results}),key,pending).run();
  }
  defer(run().catch(()=>console.warn("Panel delivery report failed")));
  return true;
}

// Called only after the dedicated OS founder assertion has been verified.
export async function preferences(env:LockkeeperEnv, req:Request, origin:string) {
  if(req.method!=="POST" || req.headers.get("origin")!==origin ||
    req.headers.get("sec-fetch-site")!=="same-origin" || req.headers.get("content-type")!=="application/json" ||
    req.headers.get("x-panel-alerts")!=="1" || !env.PANEL_VAPID) throw Error("invalid request");
  const body=await req.text();
  if(body.length>2400) throw Error("invalid length");
  const {action,endpoint}=JSON.parse(body);
  if(action==="test" && endpoint===undefined) {
    const scheduled=await notify(env,origin,"test");
    return Response.json({scheduled,enabled:false});
  }
  validate(endpoint);
  const id=prefix+b64(new Uint8Array(await crypto.subtle.digest("SHA-256",enc.encode(endpoint))));
  if(action==="off") await remove(env,endpoint);
  else if(action==="on") {
    await env.DB.prepare("INSERT OR IGNORE INTO settings(key,value) SELECT ?,? WHERE (SELECT COUNT(*) FROM settings WHERE key GLOB 'panel-push:*') < 6")
      .bind(id,endpoint).run();
  } else if(action!=="status") throw Error("invalid action");
  const enabled=!!await env.DB.prepare("SELECT 1 FROM settings WHERE key=? AND value=?").bind(id,endpoint).first();
  return Response.json({enabled});
}
