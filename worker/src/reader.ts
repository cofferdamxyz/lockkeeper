import { WorkerEntrypoint } from "cloudflare:workers";

import config from "../../lockkeeper.config";
import { repoName } from "./claims";
import type { LockkeeperEnv } from "./env";
import { present, type Present } from "./present";
import { releaseWaiting } from "./releases";

/** The present state, and whether a release request is waiting (null when that is not readable). */
export interface PresentWithRelease extends Present {
  release: { waiting: boolean; expiresAt: string | null } | null;
}

export async function readPresent(env: LockkeeperEnv, repo?: string): Promise<PresentWithRelease> {
  const [state, release] = await Promise.all([present(env, repo), releaseWaiting(env)]);
  return { ...state, release };
}

/**
 * The present state for one other Worker of the same account, over a named inbound service binding.
 * No public URL and no credential: a caller holds the binding or it does not. Read-only, with one
 * method: it cannot take or release a claim, record a decision or see one's challenge.
 */
export class PresentReader extends WorkerEntrypoint<LockkeeperEnv> {
  async fetch(): Promise<Response> {
    return new Response(null, { status: 404 });
  }

  async read(repo?: string): Promise<PresentWithRelease> {
    return readPresent(this.env, repo === undefined ? undefined : repoName(repo, config.owner));
  }
}
