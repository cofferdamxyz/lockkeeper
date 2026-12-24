import { beforeEach, describe, expect, it } from "vitest";

import * as worker from "../index";
import { PresentReader, readPresent } from "../reader";
import { releaseWaiting } from "../releases";
import { resetDb, testEnv } from "./fakes";

const challenge = "11111111-2222-4333-8444-555555555555";
const secrets = [challenge, "e".repeat(40), "d".repeat(64), "a".repeat(64), "f".repeat(32)];

async function seed(env: Awaited<ReturnType<typeof testEnv>>, state: string, secondsLeft: number) {
  const unit = { commit: secrets[1], sha256: secrets[2], active: [], latest: "", config: "", bindings: [] };
  const expires = Math.floor(Date.now() / 1000) + secondsLeft;
  await env.DB.prepare("INSERT INTO settings(key,value) VALUES ('dev_release_v1',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value")
    .bind(JSON.stringify({ state, challenge, fingerprint: secrets[3], record: { id: secrets[4], expires, plan: { a: unit, b: unit } } })).run();
  return new Date(expires * 1000).toISOString();
}

describe("the present reader", () => {
  let env: Awaited<ReturnType<typeof testEnv>>;
  beforeEach(async () => {
    env = await testEnv();
    await resetDb(env);
  });

  it("answers no HTTP request and has one method besides", async () => {
    expect(worker.PresentReader).toBe(PresentReader);
    expect(Object.getOwnPropertyNames(PresentReader.prototype).sort()).toEqual(["constructor", "fetch", "read"]);
    expect((await PresentReader.prototype.fetch.call({} as PresentReader)).status).toBe(404);
  });

  it("says a request is waiting and until when, and nothing else of it", async () => {
    expect(await releaseWaiting(env)).toEqual({ waiting: false, expiresAt: null });
    const expiresAt = await seed(env, "pending", 300);
    const answer = await readPresent(env);
    expect(answer.release).toEqual({ waiting: true, expiresAt });
    expect(answer.repos).toEqual([]);
    const sent = JSON.stringify(answer);
    for (const secret of secrets) expect(sent).not.toContain(secret);
  });

  it("is not waiting once decided, consumed or expired", async () => {
    for (const state of ["approve", "deny", "consumed"]) {
      await seed(env, state, 300);
      expect(await releaseWaiting(env), state).toEqual({ waiting: false, expiresAt: null });
    }
    await seed(env, "pending", -1);
    expect(await releaseWaiting(env)).toEqual({ waiting: false, expiresAt: null });
  });

  it("says it does not know rather than that nothing waits", async () => {
    for (const value of ["not json", "{}", JSON.stringify({ state: "pending", record: { expires: "soon" } }), JSON.stringify({ state: "other", record: { expires: 9999999999 } })]) {
      await env.DB.prepare("INSERT INTO settings(key,value) VALUES ('dev_release_v1',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value").bind(value).run();
      expect(await releaseWaiting(env), value).toBeNull();
    }
  });

  it("refuses a malformed repository", async () => {
    const read = (repo: unknown) => PresentReader.prototype.read.call({ env } as unknown as PresentReader, repo as string);
    for (const repo of ["", "a/b/c", "x y", 7]) await expect(read(repo)).rejects.toThrow(/repo/);
    await expect(read("nothing-here")).resolves.toMatchObject({ repos: [] });
  });
});
