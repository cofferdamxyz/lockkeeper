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
