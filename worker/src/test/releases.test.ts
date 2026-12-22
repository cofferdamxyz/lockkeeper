import { expect,it } from "vitest";
import { browser,hash,releaseTool } from "../releases";
import { resetDb,testEnv } from "./fakes";

it("binds one decision to the exact live pair and service", async()=>{
  const env=await testEnv();
  await resetDb(env);
  const service={kind:"service" as const,who:"service:test"};
  const p={origin:"https://os.test",audience:"test",founder:"founder",submitter:await hash(service.who),pair:["a","b"]};
  const latest=crypto.randomUUID();
  const unit={active:[latest,crypto.randomUUID()],latest,config:"c".repeat(64),sha256:"d".repeat(64),commit:"e".repeat(40),bindings:[]};
  const record={id:"f".repeat(32),mode:"release",source:"Cloudflare live metadata",expires:Math.floor(Date.now()/1000)+300,plan:{a:unit,b:unit}};
  const raw=JSON.stringify(record);
  const submit=(value:string)=>releaseTool(env,service,"release_submit",value,p);
  const consume=(value:string)=>releaseTool(env,service,"release_consume",value,p);
  await expect(releaseTool(env,{...service,who:"other"},"release_submit",raw,p)).rejects.toThrow();
  await expect(submit(JSON.stringify({...record,expires:1}))).rejects.toThrow();
  await expect(submit(JSON.stringify({...record,plan:{...record.plan,prod:unit}}))).rejects.toThrow();
  await submit(raw);
  await expect(submit(raw)).rejects.toThrow();
  expect((await consume(raw)).state).toBe("pending");
  const response=await browser(env,new Request(p.origin),p);
  const {row}=await response.json<{row:{challenge:string;fingerprint:string}}>();
  const post=(origin:string,decision:string,challenge=row.challenge)=>browser(env,new Request(p.origin,{
    method:"POST",headers:{origin,"sec-fetch-site":"same-origin","sec-fetch-user":"?1","sec-fetch-mode":"navigate",
    "sec-fetch-dest":"document","content-type":"application/x-www-form-urlencoded"},
    body:new URLSearchParams({challenge,decision,fingerprint:row.fingerprint}).toString(),
  }),p);
  await expect(post("null","approve")).rejects.toThrow();
  await expect(post(p.origin,"approve","stale")).rejects.toThrow();
  await post(p.origin,"approve");
  await expect(post(p.origin,"deny")).rejects.toThrow();
  await expect(consume(raw+" ")).rejects.toThrow();
  expect((await consume(raw)).state).toBe("approve");
  await expect(consume(raw)).rejects.toThrow();
  await expect(submit(raw)).rejects.toThrow();
});

import { fakeAccess } from "./fakes";
import { resetAccessKeys, verifyAccess } from "../access";

it("requires a signed OS human assertion for the founder", async () => {
  resetAccessKeys();
  const {sign, claims, fetcher} = await fakeAccess();
  const founder = "owner@example.org";
  const env = {...await testEnv(), ACCESS_AUD:"os-only", ACCESS_TEAM_DOMAIN:"https://cofferdam.cloudflareaccess.com"};
  const verify = async (extra: Record<string,unknown>) => {
    const token = await sign(claims({type:"app",sub:"person",aud:["os-only"],email:founder,...extra}));
    return verifyAccess(env,new Request("https://os.test",{headers:{"cf-access-jwt-assertion":token}}),{founder,fetcher});
  };
  await expect(verify({})).resolves.toEqual({kind:"person",who:founder});
  for(const bad of [{common_name:"service"},{email:"dev@example.org"},{aud:["worker"]},{type:"org"},{sub:""},{exp:1}])
    await expect(verify(bad)).rejects.toThrow();
  resetAccessKeys();
});

import {deliver,preferences,publicKey,notify,reports} from "../push";
it("isolates founder push, rejects arbitrary origins and removes gone endpoints",async()=>{
  const env=await testEnv();
  await resetDb(env);
  const pair=await crypto.subtle.generateKey({name:"ECDSA",namedCurve:"P-256"},true,["sign","verify"]) as CryptoKeyPair;
  env.PANEL_VAPID=JSON.stringify(await crypto.subtle.exportKey("jwk",pair.privateKey));
  expect(publicKey(env)).toHaveLength(87);
  const origin="https://os.test";
  const endpoint="https://fcm.googleapis.com/fcm/send/0123456789abcdef:abc";
  const pref=async(action:string,url=endpoint,site=origin)=>
    (await preferences(env,new Request(origin,{method:"POST",headers:{origin:site,
      "sec-fetch-site":"same-origin","content-type":"application/json","x-panel-alerts":"1"},
      body:JSON.stringify({action,endpoint:url})}),origin)).json();
  await expect(pref("on",endpoint,"https://other.test")).rejects.toThrow();
  for(const bad of ["http://localhost/","https://fcm.googleapis.com.evil.test/fcm/send/0123456789abcdef",endpoint+"?x"])
    await expect(pref("on",bad)).rejects.toThrow();
  expect(await pref("on")).toEqual({enabled:true});
  expect(await pref("on")).toEqual({enabled:true});
  await expect(pref("approve")).rejects.toThrow();
  const jobs:Promise<void>[]=[];
  const queue=(job:Promise<void>)=>jobs.push(job);
  const fake=(async()=>new Response(null,{status:201})) as typeof fetch;
  await notify(env,origin,"release",queue,fake);
  await Promise.all(jobs);
  expect((await reports(env))[0].results).toEqual(["Accepted 201"]);
  const failure=(async()=>{throw new TypeError(endpoint);}) as typeof fetch;
  await notify(env,origin,"release",queue,failure);
  await Promise.all(jobs);
  const log=await reports(env);
  expect(log[0].results).toEqual(["network failed (TypeError)"]);
  expect(JSON.stringify(log)).not.toContain(endpoint);
  await env.DB.prepare("INSERT INTO settings(key,value) VALUES (?,?)").bind("panel-report-test",JSON.stringify({at:Date.now()})).run();
  expect(await notify(env,origin,"test",queue,fake)).toBe(false);
  expect(jobs).toHaveLength(2);
  await expect(pref("test")).rejects.toThrow();
  let attempts=0;
  const redirect=(async(url,init)=>{
    attempts++;
    // Exercise actual workerd validation before simulating the remote provider.
    const request=new Request(url,init);
    expect(request.redirect).toBe("manual");
    return Response.redirect("https://other.test/",307);
  }) as typeof fetch;
  expect(await deliver(env,endpoint,origin,redirect)).toBe("Redirect refused 307");
  expect(attempts).toBe(1);
  let checked=false;
  await expect(deliver(env,endpoint,origin,(async(url,init)=>{
    expect(url).toBe(endpoint);
    expect(new Request(url,init).redirect).toBe("manual");
    expect(init?.body).toHaveLength(0);
    expect(new Headers(init?.headers).get("authorization")).toMatch(/^vapid t=.+, k=B/);
    checked=true;
    return new Response(null,{status:410});
  }) as typeof fetch)).resolves.toBe("Rejected 410");
  expect(checked).toBe(true);
  expect(await pref("status")).toEqual({enabled:false});
  await pref("on");
  expect(await pref("off")).toEqual({enabled:false});
});
