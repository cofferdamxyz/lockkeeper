# Lockkeeper

## 1. What it is

Lockkeeper tells every person and every coding agent working on an
organisation's repositories what else is in flight, before they collide,
and advises in which order the open pull requests should land. It reads
GitHub; it never runs an agent, merges, opens, labels or closes anything.
Its one write to a repository is an advice comment on a pull request.

It answers four questions:

- **What is in flight near these paths?** Branches ahead of the default
  branch, open pull requests, and claims by sessions that have not pushed
  yet, with what landed recently and which of the paths are sensitive.
- **What moved under me?** Before a commit or a push: what the default
  branch gained since the asker's merge base, which of those files the
  asker also changed, and who else is on them.
- **What should land next?** Clef, Cloudflare's calibrated decision model,
  over the open pull requests of a repository: which lands next, may it
  land without a person, how much risk it carries for the others.
- **What is the present state?** One read for a tracker: branches, pull
  requests, CI, issues, overlaps, claims and the landing order.

The name is the one metaphor: a canal lock moves boats between water
levels one chamber at a time, and the lockkeeper sets the order. Here the
lockkeeper watches the water and calls the order; a person works the
gates.

| Term | Meaning here |
|---|---|
| in flight | A branch ahead of its default branch, an open pull request, or a live claim |
| claim | "I am about to work on these paths", with a time to live, for the window before a branch is pushed |
| brief | The in-flight answer as text, for a session to read at its start |
| check | The answer before a commit or push, read live from GitHub |
| candidate | An open pull request (drafts included) the advising pass ranks |
| landing order | The order in which a repository's candidates should land |
| unattended-eligible | A verdict that a candidate could land without review; nothing lands unattended |
| decision | One request to Clef and its answer, kept in the ledger |

## 2. The principle

Awareness, not a lock. Main always wins, branches always rebase, every
push asks first. A claim, a brief or a landing order is a fact a session
reads; none of them stops anyone. The brief and the check, the two
answers a session reads before it works and before it pushes, end on
that sentence (`PRINCIPLE` in `inflight.ts`), and a session whose Lockkeeper is unreachable works exactly as it did without
it.

The same holds for the advice. Clef's verdict is a comment to read and a
number to calibrate. The person who lands branches decides, and the
record of what they actually landed is what the thresholds are later
checked against.

Lockkeeper holds no credential that could change a repository's code:
its GitHub App has metadata, contents and checks read and pull-request
write, and
the Worker binds no container, Workflow, queue, Durable Object or
service. `worker/test/guard.test.ts` fails if the Wrangler config binds
one or if the source spells a write to GitHub other than the token
request and the advice comment. The guard is a tripwire, not a proof, so
`worker/src/**` and `lockkeeper.config.ts` are on Cofferdam's sensitive
list.

## 3. Components

| Component | Cloudflare primitive | Role |
|---|---|---|
| Worker | Worker (Hono), `worker/src/index.ts` | The HTTP API, the MCP server, the cron |
| Poller | Cron trigger, every five minutes | Reads GitHub through the App, under a D1 lease |
| Ledger | D1 | Repositories, branches, default-branch moves, claims, advice, decisions, outcomes |
| Index | Vectorize (1024 dimensions, cosine) + Workers AI `@cf/baai/bge-m3` | One vector per branch in flight and per claim; similarity where no path is shared |
| Clef | Workers AI `@cf/cloudflare/clef` | `choice` (next), `noul` (may it land unattended), `score` (risk to the others) |
| Access | Cloudflare Access in front of the hostname | Who may ask; the Worker verifies the assertion again |
| GitHub App | Lockkeeper's own App on the organisation | Reads repositories, pull requests and check runs; writes the advice comment |
| Claude Code pieces | `claude-code/` | The hooks and the stdio MCP proxy a session runs |

Bindings: `DB` (D1), `VECTORIZE`, `AI`. Vars: `ENVIRONMENT`,
`GITHUB_APP_ID`, `ACCESS_TEAM_DOMAIN`, `ACCESS_AUD`. Secret:
`GITHUB_APP_PRIVATE_KEY`. Without `AI` or `VECTORIZE` overlap runs by path
only and the advising pass orders by its rules; nothing else changes.

## 4. The poller and the index

A cron every five minutes, under a D1 lease so a manual `POST /v1/poll`
never overlaps it. There is no webhook: no public ingress and no webhook
secret.

It lists the repositories the installation can see (the installation's
repository selection is the scope; `exclude` drops some, archived ones
are skipped), then per repository the open pull requests. When the
repository's `pushed_at` moved, it reads the branch list, one compare per
branch whose head moved (files, ahead, behind, merge base, commit first
lines) and one compare when the default branch moved, recorded in
`main_moves` for "landed recently".

CI on a pull request's head is read from every source `ci.sources`
names, and every one must agree for the head to be green
(`worker/src/ci.ts`): it is `pass` only when each source asked says
`pass`. One `fail` makes it `fail`, one `pending` makes it `pending`,
and a source with nothing to say about the head holds it at `none`, so a
success from one source never stands in for the silence of another.

- `checks`: the head's check runs, which is what GitHub Actions and most
  CI apps write. The state is the worst of the runs that count: `fail`
  when one completed without success (failure, timed out, cancelled,
  action required), `pending` while one is still queued or running,
  `pass` when at least one succeeded and none failed or is pending. Runs
  that were skipped or neutral say nothing, so a head whose runs were all
  skipped is never green. Two rules keep one stray success from reading
  as green. `ci.requireChecks` names the runs that must have succeeded on
  the head, so a head the CI never ran on (`[skip ci]`, a paths filter, a
  merge conflict) is `pending` whatever a deploy app or a scanner
  reported; without it any single success is enough. And a head with more
  runs than the three pages of a hundred Lockkeeper reads is `pending`,
  because a failure may sit on a page not read. `ci.ignoreChecks` names
  runs that never count. The App needs Checks read.
- `comment`: one comment per CI job on the pull request. It opens with
  `ci.commentMarker` and the job's name
  (`<!-- cofferdam-ci:<job> -->` at Cofferdam), and its heading reads
  ``### CI ✅ passed · `<job>` on <sha7>`` or `❌ failed`, posted by a bot
  and updated in place: `pass` when every job reported on the head,
  `fail` when one failed, `pending` while one still names an older head,
  or when the pull request has more comments than the three hundred
  read. The poller never reads Lockkeeper's own comment as a CI report.

GitHub answers a request for check runs from an App without Checks read
with 403 "Resource not accessible by integration". That is a refusal,
not "no CI": the poller stops asking for the rest of the pass and for
`ci.retryHours` (6) after it, says so in the poll report's `notes` on
every poll until GitHub answers, and the head is judged by the other
sources. A poll someone asks for (`POST /v1/poll`) tries again at once,
and the pause ends the first time GitHub answers a request for check
runs, not before: a poll that had no pull request to ask about changes
nothing. Only those words, on that request, count as a refusal. Any
other 403 (a rate limit, abuse detection, an IP allow list) fails that
repository's poll like any other call, so a pause never swaps what the
check runs said for what another source says.

Cofferdam reads both. Until its App is granted Checks read GitHub
refuses, and the comment alone answers, as before. From the grant on, a
head is green only when the CI job's comment says passed and the check
runs say passed too; a head the CI never commented on is never green,
whatever another app's check reported. Should GitHub refuse the check
runs again later (the permission withdrawn), the comment alone decides
again, as it does today.

A state is evidence about one head. When a head moves the row starts
from `none`, never from what was read on the head before it; and on a
quiet poll, where the branch scan is skipped, nothing is read for a row
whose head the pull request has already left.

A branch is embedded when its head moves, from its repository, name, pull
request title, last commit first lines and files. Deleted or fully merged
branches leave the index. A branch without a commit for `staleDays` (14)
and no pull request drops out of "in flight". The index is derived:
everything in it can be rebuilt from GitHub and D1.

## 5. Claims

A claim covers the window before a branch exists on GitHub:
`{repo, paths, goal, branch?, session?}` with a time to live (60 minutes
by default, 240 at most; one identity holds at most `claims.maxLive`,
50, at a time). It is owned by the Access identity that took it
(only that identity renews or releases it), embedded like a branch,
released when its branch reaches GitHub, and pruned a day after it ends.
Paths may be files, directories (`src/lib/`) or globs (`src/lib/**`); a
claim without paths covers the repository. Taking a claim returns the
brief for its paths.

A claim's label is free text a session gives itself. It says who is
about to work somewhere, never that anyone else may not.

## 6. The answer

**In flight and the brief.** For a repository and a path set: every
branch, pull request and claim that shares a path (glob-aware), or whose
cosine against the query's text reaches `nearCosine` (0.6), with the
Jaccard of the path sets beside it; the rest is counted, not listed. Plus
what landed in the last `recentHours` (24) and which of the paths are on
the sensitive list. `GET /v1/inflight` is the JSON, `GET /v1/brief` the
same as text.

**The check.** Before a commit or a push the answer reads GitHub live:
one compare from the asker's merge base to the default branch, because
the base is the asker's and the poll may be five minutes old. It reports
what moved, which of those files the asker also changed, and other work
in flight on them.

**The landing order.** `GET /v1/advice?repo=` and the MCP tool
`landing_order`: per repository, each candidate's position, CI, verdict
with its reasons, Clef's numbers, label suggestion and issue (§7).

**The present state.** `GET /v1/present?repo=`: per repository the
branches in flight with their pull request, CI, issue and the files each
shares with the others, the live claims and the landing order, in one
read. It is what a tracker draws. A Worker in the same account can read
the same through the `PresentReader` entrypoint, over a private service
binding with no credential: one method, `read(repo?)`, and `fetch`
answers 404. It adds `release`, whether a release request is waiting for
a decision and until when, or null when that cannot be read. It never
returns the challenge, the fingerprint or any part of the request, and it
decides and writes nothing. The Cofferdam OS gatekeeper over Lockkeeper
(`packages/lockkeeper-gatekeeper` in `cofferdam-os`) reads it for the
Development Panel.

| Route | What it answers |
|---|---|
| `GET /` | The monitor, a page for a person (§9); `/monitor/*.woff2` are its two fonts |
| `GET /health` | Alive, and when the last poll ran. The one route the Worker answers without verifying the Access assertion again; Access still sits in front of it |
| `GET /v1/brief?repo=&paths=&goal=&branch=` | The brief, as text |
| `GET /v1/inflight?…` | The same as JSON |
| `POST /v1/check` `{repo, base, paths, branch}` | What moved since `base`, the collisions, other work on those files |
| `POST /v1/claims` `{repo, paths, goal, branch?, session?, ttl_minutes?}` | Takes a claim and returns the brief; `GET /v1/claims`, `POST /v1/claims/:id/renew`, `DELETE /v1/claims/:id` |
| `POST /v1/poll`, `GET /v1/status` | Polls now, asking for check runs again even while they are paused (§4); the last poll's and the last advising pass's reports |
| `GET /v1/advice?repo=` | The landing order per repository |
| `GET /v1/present?repo=` | Branches, overlaps, claims and the landing order in one read |
| `POST /v1/advise` | Runs the advising pass now (`?force=1` asks Clef again where nothing moved) |
| `POST /mcp` | The MCP server (§9) |

## 7. The advising pass

`worker/src/advice.ts`, run by the cron right after the poll, one request
to Clef per repository.

- *Candidates.* Per repository, the branches with an open pull request,
  drafts included (delegated branches stay drafts until they land), oldest
  first, at most `clef.maxCandidates` (20); past that the newest wait for
  a later round, without advice. Each carries its overlap with every other
  candidate (shared files, Jaccard of the path sets, cosine of the bge-m3
  vectors when Workers AI is bound) and the files the default branch
  changed after its base.
- *The question.* Three, over pull requests: `next` (a choice, when there
  are two or more), and per candidate `unattended` (a noul) and `risk` (a
  score on four levels). The state names CI, the commits ahead and behind,
  the sensitive paths, the issue and the last five moves of the default
  branch. Everything a pull request chooses for itself (file names,
  titles, commit messages) is cut to length, file names are reduced to a
  plain path alphabet, and the state is bounded at 150,000 characters. A
  repository is asked again only when its candidates moved (a head, CI, a
  title, the default branch, a pull request opened or closed), and nothing
  is embedded or asked before that check; after a failed or partial answer
  it is asked again no sooner than thirty minutes later, and the order
  from the rules stands meanwhile.
- *The verdict.* The landing order is Clef's pick, then its
  probabilities; what it did not rank follows the rules (green CI, least
  overlap, oldest). A candidate is unattended-eligible only when nothing
  below holds: it touches a sensitive path (which also suggests the
  `security` label); it changes 300 files or more, which is all GitHub's
  compare lists, so a sensitive path may be among those not listed; CI
  did not pass on its head; it shares a file with
  another open pull request; the default branch changed one of its files
  after its base, or it is behind from a base older than the record of the
  default branch's moves (fourteen days, twenty moves), so what changed
  under it is not known; Clef's `unattended` is under `clef.unattended`
  (0.80) or its `risk` over `clef.maxRisk` (1.0); Clef gave no answer.
  Eligible is a verdict to read: nothing lands unattended.
- *The comment.* One per candidate, marked `<!-- lockkeeper-advice -->`:
  the head it speaks for, the position, the verdict with every reason,
  Clef's numbers, the label suggestion and the issue. It carries no
  timestamp, so it is created once and edited in place only when its text
  changes (written anew if someone deleted it); at most 40 writes a pass.
  File names appear in it only through the same plain alphabet, so a name
  cannot close its code span or write a line of its own. These two calls
  (`writeComment` in `github.ts`, called from `advice.ts` alone) are the
  only writes to GitHub besides the token request. A refusal (the App
  without pull-request write) pauses comments for `advice.retryHours` (6);
  the advice is kept either way, and `advice.comment: false` turns
  comments off.
- *The issue.* A branch named `claude/<issue>-<slug>`, as Cofferdam's
  dispatch routine pushes it, is bound to that issue in `issues.repo`
  (`cofferdam`) by its name alone: in the comment, the brief, the
  in-flight answer and the landing order. Whoever can push a branch
  chooses that name, so the binding says which issue a branch claims, not
  that the issue asked for it.
- *The ledger and calibration.* Every request and answer is a row in
  `decisions` (kept 90 days). When a candidate leaves, `outcomes` records
  what the advice said (position, how many were open, Clef's numbers, the
  verdict) and whether the pull request landed, was closed, or is gone
  from GitHub (`unknown`): the record against which the thresholds are
  later checked. A pull request that cannot be read for a passing reason
  is read again on the next pass.

## 8. Access and identity

**Who may ask.** The hostname sits behind Cloudflare Access, and the
Worker verifies `Cf-Access-Jwt-Assertion` again against the team's keys,
the application's audience (var `ACCESS_AUD`) and the issuer. A person is
named by email, a service token by `service:<client id>`. Without
`ACCESS_AUD` every request is refused, except under
`ENVIRONMENT=development` for `wrangler dev`. `workers_dev` is off: a
workers.dev URL would skip Access.

**Who Lockkeeper is on GitHub.** Its own GitHub App, never another bot's
token. The App's numeric id is the var `GITHUB_APP_ID`, its private key
the secret `GITHUB_APP_PRIVATE_KEY`, in GitHub's own PKCS#1 form (the
Worker wraps it into PKCS#8 for WebCrypto). The Worker signs a
nine-minute App JWT, finds the installation on the organisation, and
mints an installation token, held in memory until five minutes before it
expires. Permissions: metadata read, contents read, checks read (for CI
on a head, §4), pull requests read and write (for the advice comment).
No webhook.

**Secrets.** `GITHUB_APP_PRIVATE_KEY` through `wrangler secret put`,
nothing else. An Access service token lives with the client that uses it
(a Claude Code session, a bot, the OS gatekeeper), never in the Worker.

## 9. Clients

### The MCP server

`POST /mcp`, Streamable HTTP without sessions or a server stream, JSON
responses: `brief`, `claim`, `renew_claim`, `release_claim`, `check`,
`in_flight`, `landing_order`. A tool that fails answers as text with
`isError`, so a session carries on without Lockkeeper.

### The stdio proxy

`claude-code/mcp-stdio.mjs`, one Node script with no dependencies: a
stdio MCP server that POSTs each JSON-RPC line to `/mcp` with the
service-token headers from its environment and writes the answer back (a
notification's 202 produces nothing). It exists because a Claude
desktop-app session has no shell that loaded the workspace `.envrc`, so
an HTTP MCP entry with `${VAR}` headers would send empty headers there;
run under `direnv exec <workspace>`, the proxy reads the token at start
and nothing secret is written into a settings file.

Both scripts carry the service token on every request, so both are strict
about where it goes. Neither has a default host: without
`LOCKKEEPER_URL` the proxy answers every request with an error and the
hook says nothing. The URL must be https (plain http only on the loopback
address, for local development) and carry no credentials, or it counts
as unset. Neither follows a redirect. The guard test fails if a host is
ever written into either, or into the example configs.

### The hooks

`claude-code/hooks/lockkeeper.mjs`, one Node script with no dependencies.
On `SessionStart` it prints the brief for the repository (or, in a cloud
session that starts above the clones, for each clone with something to
say), with the changed paths of the current branch. On `PreToolUse` for
Bash, before `git commit` and `git push`, it computes the merge base and
changed paths locally, asks `/v1/check` and adds the answer to the
context.

It blocks in one case only, because that context reaches the model next
to the tool's result, after the push already ran: a push whose files
collide with what landed on the default branch is held once with the
reason, so the session rebases first, and the same push goes through the
second time (`LOCKKEEPER_PUSH=inform` turns the hold off). Unconfigured,
unreachable or slow (four seconds), it exits 0 with nothing. Nothing runs
after a push. Example settings and MCP config sit beside it.

### The monitor

Vite renders a fixed React and Kumo layout at build time. The reviewed
worker/monitor sources produce worker/src/monitorShell.ts. A single pass
fills named slots with escaped data and the existing table renderers.
The build never sees the ledger. The browser receives no executable code.
Two counters summarize branches with shared files and PR branches with
failed CI in the filtered poll. They confer no landing authority.

`GET /`, one page for a person (`worker/src/monitor.ts`): how many
repositories, branches, open pull requests and claims there are; the
landing queue per repository, each pull request with its CI, its verdict,
Clef's three numbers and the reasons behind a toggle; the branches in
flight with what each shares with the others, and the claims; what landed
in the last `recentHours`; Clef's decisions, newest first, with its pick
and whether it answered, and what became of the pull requests it advised
on; and every repository Lockkeeper can see. `?repo=` shows one
repository. It reloads itself every minute.

It is the data the API answers, plus the decision ledger and the
outcomes, which no route returned before (the requests themselves, which
quote pull request text, stay in the ledger). It changes nothing: there
is no form and no control on it. It sits
behind Access like every other route, and so do its two font files
(`/monitor/geist.woff2`, `/monitor/geist-mono.woff2`, served from the
Worker because it binds no assets).

The page is written as text by the Worker and carries no script. Every
string a pull request, a claim or an identity chose is escaped on its way
in, with the characters that hide or reorder text removed; a number is
written only where its type was checked; a link leads to a
`https://github.com/` URL, the page itself or the reviewed HTTPS dashboard root; and the content
policy is `default-src 'none'` with inline style, the two fonts and one
inline icon allowed and nothing else: no script, no connection, no frame,
no form. The page never says more than the ledger holds: open pull
requests are counted from the poll, and where the advice is behind (not
asked yet, or past `clef.maxCandidates`) it says how many wait; a verdict
given for one head is never shown as eligible once the head has moved;
and the decisions table reports Clef's numbers against the thresholds,
which is not the verdict. It replaces nothing that was removed: the competition
dashboard's editor view and its three-dimensional map stay at the tag.

### Other readers

Anything with an Access service token of its own reads the same routes.
At Cofferdam: the Engineering and Security bots (`coworkers`) read the
landing order, and the OS gatekeeper reads the present state (§6).

### Codex Remote terminal outcomes

An opt-in local client watches file changes under the user's Codex sessions
directory and reads structured thread state via the Unix control socket.
It reads full turns in memory. Only IDs, depth and a fixed outcome enter
local receipts. No prompt or command content goes to the Worker. Current
turn participants must match both parent references, depth, working
directory and root turn. A live relay can expose its own children.
Only the latest child turn is considered. A terminal interruption or
failure with a declined command takes the command_declined label.
Other interruptions and failures keep their status. Pending approvals
and successful completions stay on the native path.

The adapter rechecks the Lead and guards turn/steer with expectedTurnId.
An exclusive local receipt precedes the attempt and a separate marker
records daemon acceptance. Delivery is at most once per child turn.
A crash, lost acknowledgement, missed file event or already finished
Lead may require operator reconciliation. Acceptance does not prove
the Lead processed the message. The socket carries the user's authority,
so only run trusted builds. No daemon configuration changes are needed.

### Optional single-host worktree client

The Python client in `client/` uses a local Unix gateway with peer checks.
The host config supplies a Git origin prefix, fetch command and socket.
The gateway validates the repository and task branch before dispatching
reserve, renew, release or activity to the library. No Worker binding or
GitHub authority is added. The gateway owns submission and its credentials.

A SQLite immediate transaction expires stale entries, checks exact paths
and directory ancestry in either direction, and allocates a branch and all
paths together. Task IDs distinguish generations under one trusted user.
A live reservation lasts 3600 seconds from acquisition or renewal.
The gateway supplies the actual changed paths and pins the task while
pushing, with a 420-second crash timeout longer than its process lifetime.
Only a successful return records a local event, deduplicated by repository,
branch and head. A crash between remote acceptance and recording leaves
the ordinary GitHub poll as the independent source of remote state.

The client creates a linked tree from fetched origin/main, stores the
task ID in its Git directory and opens a shell through herdr-core.
If installed, the user-local `~/.local/bin/cofferdam-provision` Python
helper runs in the new tree with the repository name and fetched commit
before the terminal opens. A failed setup retains the tree and reservation
for inspection. Correct the cache and release the lease before retrying
with a fresh branch. Hosts without the helper keep the original workflow.
The terminal name includes the first 24 task ID characters. Reuse
requires the full task label and exact launch directory. Status and
the five-second watch match local Core addresses to Git linked trees.
A host timer can call `pulse` every five minutes. Renewal requires at
most 1800 seconds remaining, a live matching receipt and branch,
reported working status and a foreground directory inside the tree.
Unknown directories skip renewal. The startup brief reports local scope.
The optional pre-commit hook runs `check` on the active Git index with
rename detection disabled so both paths require coverage. Disconnects, stale pane
data and reopening a tree have no effect on ownership. A failed open
leaves the tree available. Unmanaged edits and other hosts remain outside
this ledger. Worker claims and landing advice are unchanged.

The local client also exposes `event-target` and `event`. A caller captures
the local Claude Code terminal address, creation time and PID. A job
wrapper supplies a closed set of lifecycle fields on stdin. The client
checks the live recipient again before sending a bounded notice through
Core. It never pastes provider output or forces input. The send result
acknowledges terminal delivery only. There is no new database, polling
loop, provider account access or Worker route. The client runs no model.
All processes under the same work UID share trust.

## 10. Storage

D1, migrations in `worker/migrations/`. Everything is rebuildable from
GitHub except claims, which live for hours, and the decision ledger and
outcomes, which are the calibration record.

| Table | Holds | Kept |
|---|---|---|
| `repos` | One row per repository the App can see: default branch, head, last push and poll | While the App sees it |
| `branches` | The work in flight: head, merge base, ahead and behind, files, commit first lines, pull request, CI, sensitive paths | Until deleted or merged |
| `main_moves` | What moved into a default branch, poll to poll | Fourteen days (a read takes the newest twenty) |
| `claims` | Paths, goal, owner, session label, branch, expiry | A day after it ends |
| `advice` | The advice in force per candidate: position, Clef's numbers, verdict, reasons, the comment's body and id | Rebuilt when candidates move |
| `decisions` | Every request to Clef with its answer or error | 90 days |
| `outcomes` | What the advice said when a candidate left, and what happened to it | Kept |
| `settings` | The poll lease, the last reports, per-repository fingerprints, until when comments and check runs are paused after a refusal | — |

Vectorize holds one vector per branch (`b:<hash>`, since branch names
outgrow the 64-byte id) and per claim (`c:<id>`), with `repo`, `kind` and
`name` as metadata; `repo` has a metadata index.

## 11. Configuration

Two files hold an organisation's values, and nothing a deployment runs
or copies names one besides them: `lockkeeper.config.ts` at the
repository root (typed, non-secret) and `worker/wrangler.jsonc` (the
deployment's names, ids and hostname). The
keys and their defaults are in `worker/src/config.ts`; the root file
calls `defineConfig` with the organisation's `owner` and whatever differs,
merged one level deep, and a list given there replaces the default list.
The smallest configuration is `defineConfig({ owner: "your-org" })`. The
guard test fails if Cofferdam's name appears under `worker/src/`, in the
hook, the proxy, the example configs or the package files. Test fixtures
and this repository's own CI workflow carry that name as data.

- `owner` and `exclude`: the organisation the App is installed on, and
  repositories the index skips;
- `sensitive`: globs, `<repo>/<path>`, a change may never touch and still
  be unattended-eligible. The default is every `.github/workflows/**`,
  because CI is the evidence: a pull request that edits its own workflow
  can make any check green. Cofferdam's list names the plane's session
  attestation, authority checks, ceremonies, passport binding, user
  operations, relay and `env.ts`, with their routes; the whole attester;
  the app's passkey, recovery phrase and wallet modules;
  `base-contracts/**`; every `wrangler.jsonc`; the OS `deployment.jsonc`
  and `scripts/**`; every CI workflow; and Lockkeeper's own
  `worker/src/**` and this file;
- `staleDays`, `claims` (default and maximum minutes, and how many live
  claims one identity may hold), `nearCosine`,
  `recentHours`;
- `advice`: whether the advice is commented, how long to wait after a
  refusal, and the label it suggests for a change on a sensitive path
  (`security`; null suggests none);
- `ci`: the sources (default `checks` alone; Cofferdam `checks` and
  `comment`), the check runs that must have succeeded and those that
  never count, the comment's marker and how long to wait after GitHub
  refuses check runs (§4);
- `issues`: the repository that holds the issues and the pattern by which
  a branch names one, or null to bind none (the default; Cofferdam binds
  `claude/<issue>-<slug>` to `cofferdam`);
- `clef`: the model (`clef` or `clef-flash`), the `unattended` and
  `maxRisk` thresholds, `maxCandidates`.

The Worker's tests run against a fixture
(`worker/src/test/lockkeeper.config.fixture.ts`, which `vitest.config.ts`
resolves in place of the root file), so editing the root file for an
organisation never breaks them; `worker/test/config.test.ts` checks the
root file itself is well formed.

## 12. Deployment

Self-hosted, one deployment per organisation, inside that organisation's
own Cloudflare account. The index, the ledger and the App's key never
leave the account, and Cloudflare Access decides who may ask. It is not a
multi-tenant service.

Cofferdam's deployment is the Worker `lockkeeper-cofferdam` at
`lockkeeper.cofferdam.xyz`, behind the Access team
`cofferdam.cloudflareaccess.com`, with D1 and Vectorize of the same name
and the GitHub App `cofferdam-lockkeeper` installed on `cofferdamxyz`.
The names carry `-cofferdam` because a demo Worker held the plain name
when it was first deployed (§14); a rename would be a new Worker. Deploys
are the founder's, from the Mac; the record is in the Cofferdam workspace,
`docs/runbooks/cloudflare-deploys.md`.

Another organisation deploys it by creating its own GitHub App and Access
application, a D1 database and a Vectorize index, editing
`worker/wrangler.jsonc` (names, ids, hostname, `GITHUB_APP_ID`,
`ACCESS_TEAM_DOMAIN`, `ACCESS_AUD`) and replacing `lockkeeper.config.ts`
with its own, setting the one secret and running `pnpm run deploy`. No
source file changes. `README.md` has the commands.

## 13. Planned

Nothing in this section is built.

- **The mobile reporter** (Cofferdam workspace decision 0088, accepted
  2026-11-20). Lockkeeper files failed builds and submissions, TestFlight
  feedback and crashes as deduplicated issues on `cofferdam-app`. It adds
  the first write beyond the advice comment (issues and their comments on
  that one repository; the App gains `issues: write`), the first route
  outside Access (`POST /v1/expo/webhook`, answering only a body signed
  with the Expo webhook secret) and read-only credentials for App Store
  Connect and the Play Developer Reporting API, polled by the cron. The
  guard test admits one more writer when it is built.
- **A claude.ai connector** for people's own agents, with Access as the
  OIDC provider in front of the same MCP server. It waits until a second
  person asks.
- **Calibration.** The `outcomes` table is filled; nothing reads it yet.
  Checking the thresholds against what was actually landed is the step
  that could later let an eligible pull request land without a person,
  under a decision of its own.

## 14. Where it came from

Lockkeeper began in October 2026 as an entry for Cloudflare's Artifacts
competition (Cofferdam workspace decisions 0008 and 0011): a runner that
gave each coding agent its own Artifacts fork and container sandbox,
merged their changes one at a time through a Workflow that asked Clef,
and showed the work as a three-dimensional map. Cofferdam's own
development never ran on it: Claude Code sessions and routines over
GitHub did that job, and what Cofferdam needed from Lockkeeper was the
part GitHub lacks, which is this service (decision 0053, 2026-10-22). The
two lived in one repository until the runner, the dashboard and the
sample project were removed on 2026-11-23 (decision 0092).

The runner is in git history. The tag `competition-runner-final` is its
last commit, with its own `DESIGN.md`, `README.md` and `DEMO.md`. What
this service kept from it: the Clef request shape and the tolerant
reading of its answers, the overlap pair (cosine and Jaccard of paths),
the bge-m3 index and the decision ledger.

## 15. Risks and unknowns

- Clef starts uncalibrated here. Conservative thresholds and the fact
  that nothing lands unattended cover that until outcomes accumulate.
- Check runs count whoever made them. In the safe direction: a check
  that is not required and fails makes CI `fail` until it is named in
  `ci.ignoreChecks`. In the other: with `ci.requireChecks` empty, one
  success from any check makes a head green, even where the CI itself did
  not run. An organisation that reads `checks` alone should name its CI
  job there.
- Legacy commit statuses are not read. A failing status beside a green
  check run reads `pass`. No repository of Cofferdam's uses them.
- A repository with no CI source that answers reads as `none`, and its
  pull requests are never eligible.
- Anyone who can push a workflow to any branch can write a green result
  onto another head: a job whose token has checks write can create a
  successful check run on any commit of the repository, and one with
  pull-requests write can post the CI comment. That takes push access and
  is no easier than before check runs were read, but it does not touch a
  workflow file in the pull request it greens, so the sensitive list does
  not see it. Nothing lands unattended, which is what covers it.
- A pull request's own workflow run can be made green by the pull request
  itself. That is why every `.github/workflows/**` is sensitive by
  default, and why an organisation that replaces the list should keep it.
  The glob covers Actions workflow files only: a composite action under
  `.github/actions/`, another CI system's definition and the scripts a
  job runs are an organisation's to add.
- The sensitive list sees what GitHub's compare lists, which is at most
  300 files. A renamed file counts under both names, and a branch at 300
  files is never eligible, but the order in which GitHub cuts a longer
  list was not tested.
- The poll is up to five minutes old. The check before a push reads
  GitHub live for that reason; the brief does not.
- Vectorize upserts are visible after seconds, not instantly; a claim
  taken and queried at once is found by its paths, not yet by similarity.
- The guard test reads how a write is spelled, not what the code does.
  Review reads every change to `worker/src/**`.

For detached reviews the client can answer `brief` offline from
`lockkeeper-review.json` in the worktree's Git directory. The coordinator
filters the ledger to the exact participating reservations. Check HEAD,
the index and expiry before displaying it. This is advisory and grants no
write authority. Normal briefs on attached branches still require the gateway.

On an unreserved primary main checkout, a Lead may explicitly share
a live brief for sandboxed readers. The client atomically replaces a
private Git metadata file with the repository, checkout path, HEAD,
observation time and branch/path/expiry summaries. Omit task IDs and
push events. Only the explicit read-brief command consumes this advisory snapshot.
The share-brief command requires a live gateway request. Reject mismatched context, future
timestamps, age of five minutes or more and expired reservations. A new
reservation may arrive immediately after observation. This same-user
file is untrusted and never serves a live check or authorizes a write.
A missing snapshot requires the Lead to repeat the live preflight.

The local desktop target uses a digest of the Claude Code session ID.
The client validates that binding when rendering an event for a session
tool. It returns bounded text to the caller without sending terminal input.
This prevents accidental cross-session routing within a shared account.

## Change log

- 2026-12-21. Allow short-lived read-only primary briefs for sandboxed children.

- 2026-12-19. Added optional provisioning before opening a task terminal (§9).

- 2026-12-19. Added session-bound event rendering for SSH conversations.

- 2026-12-19. Added offline detached review briefs and empty-response events.
- 2026-12-21. Added optional Codex Remote child failure callbacks.
- 2026-12-19. Added local task outcome delivery through Core (§9).

- 2026-12-19. Switched the local client to Herdr Core terminals (§9).

- 2026-12-19. Added startup briefs, staged-path checks and active
  worktree renewal (§9).

- 2026-12-19. Added the local Herdr worktree client and single-gateway
  reservation and push event library (§9).

- 2026-12-02: §2 said every answer ends on the principle sentence; only
  the brief and the check do. Wording only, no behaviour changed.
- 2026-11-23: the monitor (Cofferdam workspace decision 0096): `GET /`
  is a page for a person, behind Access, with the repositories, the
  branches in flight, the landing queue and Clef's decisions. Rendered by
  the Worker as text with no script; `getDecisions` reads the ledger
  without the requests. With it: the landing order (the API and the MCP
  tool too) no longer shows a verdict as eligible once the pull request's
  head has moved, and one identity holds at most 50 live claims.
- 2026-11-23: CI is read from the head's check runs as well as the CI
  comment, and both must agree (Cofferdam workspace decision 0095):
  `ci` in the configuration (`sources`, `requireChecks`, `ignoreChecks`;
  every source named must say passed),
  `worker/src/ci.ts`, a refusal reported and paused, never read as "no
  CI". The App gains Checks read. Fixed on the way, each found by a
  review in a fresh context: a state read on one head is no longer
  carried onto the next when the read of CI fails; the CI comment's
  marker must open the comment; a renamed file counts under its old name
  too and a branch at GitHub's 300-file limit is never eligible; a landed
  branch is no longer written back by the poll that removes it; the hook
  and the proxy refuse plain http off this machine and never follow a
  redirect. An organisation's values
  left the source: `worker/src/config.ts` holds the keys and defaults,
  `lockkeeper.config.ts` only Cofferdam's values through `defineConfig`;
  the comment marker, the suggested label, the issue binding and the MCP
  server's wording come from it; the tests run on a fixture; the proxy
  and the example config have no default host; `db:migrate` names the D1
  binding. The guard test fails on an organisation's name in the source.
- 2026-11-23: `README.md` rewritten for a reader who has never seen
  Lockkeeper: why it is useful, how it works in four diagrams
  (`docs/diagrams/`, rendered from `cofferdam-branding`'s
  `social/diagrams/lockkeeper/render.py`), and how to integrate it from
  Claude Code, from any agent over HTTP and from a tracker. It names the
  CI comment a self-hoster's CI must keep. No behaviour changed.
- 2026-11-23: the competition runner removed (Cofferdam workspace
  decision 0092): the agent sandbox, the Artifacts forks, the outbound
  gateway, the merge Workflow and its sandbox, the queue consumer, the
  dashboard and its map, `sample-api/` and `DEMO.md`. The service moved
  from `worker/src/advise/` to `worker/src/`, its Wrangler config from
  `wrangler.cofferdam.jsonc` to `wrangler.jsonc`, its migrations from
  `migrations-cofferdam/` to `migrations/`, and its scripts lost their
  `:cofferdam` suffix (`pnpm run deploy`, `pnpm db:migrate`). The
  configuration is flat (no `advise` key, no projects, no agent settings).
  `GET /health` no longer answers `deployment: "advise"`. `worker/src/**`
  and `lockkeeper.config.ts` joined the sensitive list, which this
  document had claimed and the configuration had not held. This document
  was rewritten around the service; its earlier form is at the tag
  `competition-runner-final`. The deployed Worker, D1 and Vectorize are
  unchanged and keep their names.

- 2026-11-13: the advising pass deployed with comments on (Worker version
  `42c2f6e4`).

- 2026-12-24: the `PresentReader` entrypoint (§6), so the OS gatekeeper
  needs no Access token.

- 2026-11-11: the advising pass built (§7): Clef's three questions over
  the open pull requests of a repository after each poll, the landing
  order, the unattended-eligible verdict with its reasons, one comment per
  candidate pull request edited in place, the issue bound by the branch
  name, the decision ledger and the outcomes table, `GET /v1/advice` and
  the MCP tool `landing_order`. The fixtures' commit dates became
  relative: three tests had started failing once the fixed October dates
  aged past `staleDays`. The same day, `GET /v1/present` for the OS
  gatekeeper.

- 2026-10-22: the service built and first deployed (Cofferdam workspace
  decision 0053): the GitHub App client, the poller, claims, the brief and
  the check, Access verification, the MCP server, the stdio proxy and the
  Claude Code hook.

### Local path tiers

The local client classifies literal paths offline. The highest floor wins.
Routine covers ordinary documentation, complex covers recognized source
files, and security covers trust boundaries, broad directories and unknown
types. Blocked covers common private key and credential paths. The caller
must add repository-specific restrictions, recheck actual changes and
enforce the floor. This is routing advice, never permission to read secrets.
The Worker sensitive-path list and GitHub authority are unchanged. A Claude
coding event follows the worker collect path.

### Local role profiles

The models subcommand delegates only profile management to the developer's
installed Shipyard lateral driver. It passes literal arguments without a
shell. The driver owns its private selection and snapshots the route at
launch. Lockkeeper still classifies paths independently. No Worker change,
credential delegation, provider invocation or change to a live run occurs
when selecting a profile. An absent driver fails closed.

### Private handoff transport

The local client stores reviewed stdin in a per-user SQLite database under
`~/.local/state/lockkeeper-handoffs` (0700 directory, 0600 file).
The Worker has no role. SSH authentication and tailnet ACLs are the remote
boundary. The SSH environment check is a routing guard. Local processes
under the same Unix identity can access the notes. No secret isolation
between those processes, automatic expiry or off-host backup is implied.

The installed model selector determines the intended Lead at submission,
including Codex for the duet and reset modes. The selected profile is
not evidence of a running session. For live notifications only, require
one matching live named Primary in the workspace, verify label, foreground
process and Claude conversation where applicable, then recheck identity
and profile before sending into an idle or completed turn. Never target a recent task by guessed
recency. An absent or mismatched Primary leaves a pending note. Detached
Remote threads without a matching Core identity require explicit pickup.

Store before notifying. Deduplicate on Lead, delivery mode and exact text,
including after acknowledgment. A changed profile never forwards old
notes automatically. Only a fixed reference with a generated ID goes to
Core. A terminal receipt does not acknowledge reading. Next-session mode
is pull-only, with no send or session start. It is not a time lock.
The MCPFS stdio adapter serves only pending metadata and exact-ID fetches
using a query-only connection. The database survives remounts. Explicit
local acknowledgment removes a record from pending but retains its text.
An ID is a lookup key, not a permission grant.

Live delivery checks the provider, workspace, foreground PID, pinned UUID,
terminal creation time, status and turn twice. Idle sends use Core's idle
condition. Core 0.1.23 lacks a done condition, so completed turns use
normal draft and blocked-dialog protections after revalidation. A new turn
can still race this check. Never force input. A missing indicator is unknown,
not evidence that a remote client received the response.

The client drains at most one pending live record for the active profile
per invocation. Serialize senders with a local file lock. Before the external
send, atomically claim a still-pending, unacknowledged record as unconfirmed.
Only a definite refusal with no typing returns it to pending. A crash or
timeout requires inspection. Acknowledgment and notification are separate.
The fixed receipt request asks the Lead to read and acknowledge the ID and
treat the body as untrusted. No note authorizes a task or permission change.
The client never launches a provider. Recovery belongs to the host supervisor.

#### Task authority and callbacks

Task records are distinct from legacy live notes and next-session records.
Only the default JSON assignment mode requests work. The resolved task
includes the saved profile, effective dispatcher, base revision, access and tier. Check them
again before acceptance and start. Body content goes through a lookup,
never terminal interpolation. One unresolved delivery per Lead holds
subsequent assignments. Context and next-session receipts confer no
task authority. Retain the shared Unix user trust boundary. The client
cannot authenticate the human who authored stdin or sandbox the Lead.

Require the enrolled Primary and a descendant process for task transitions.
Serialize transitions in SQLite. Accepting a task records receipt. Only a
started task may complete. A blocked report may also precede acceptance.
A missing report is unknown, never evidence of completion. Do not replay
an accepted assignment after a disconnect. Keep results as untrusted Lead
reports, not evidence of review. File reservations and staged checks still
belong to the existing writer workflow.

On Linux the SSH client stream subscribes to inbox directory changes via
inotify, reads ordered durable events and supports reconnect without
callback URLs or a background inference loop. MCPFS remains read-only.
Clients must check for a terminal stage rather than inferring success from
stream closure. Do not include secrets in notes or event details.

## Client scratch lifecycle

The local client allocates a private directory on the home filesystem
per verified 32-hex gateway receipt. Only a successful explicit release
queues cleanup. Expiry, failure and missing receipts never imply consent.
A periodic user process checks the ledger, Core terminals, process references,
worktree identity and publication before touching scratch. It only removes
recognized regenerable cache entries and empty cache directories. Unknown outputs
stay in place. This is housekeeping within one user account, not isolation
between programs running with that user's authority. No Worker API changes.

## Worktree titles

The local Herdr client derives display text from the repository and branch.
New terminal names include a short task slug and a reservation suffix.
Existing opaque names still work. Reuse and renewal require a matching
terminal address, full reservation label and checkout. If both names
are live, resolve the conflict manually. Titles have no authority.

### Engineering navigation

A deployment can set brainHost in its reviewed organisation configuration.
Only a person sees the second destination. The link opens the HTTPS root
with no query and no referrer. It makes no background request. Dashboard
authorization is independent. Never give the monitor dashboard credentials,
data or a service binding. Omit the host to remove the link.

### Development decision receipts

Optional releasePanel configuration reserves one expiring settings row.
A pinned service identity submits and consumes an exact two-worker record over
MCP. Only the OS inbound DevelopmentPanel binding, with a verified human
Access assertion and an explicit same-origin POST, can record a decision.
Atomic compare-and-swap rejects a second decision or consumption. No publisher
or GitHub write authority is added. The controller retains the audit receipt.

An accepted release submission schedules one best-effort, empty Web Push per
founder browser via waitUntil. Six private endpoint slots in settings are
separate from the decision row. Only founder OS requests can manage them.
A delivery failure has no effect on publication or consent. The signed VAPID
request permits fixed HTTPS providers only, refuses redirects, expires after
15 minutes and carries no release data. The notification TTL is 90 seconds.

### Approval delivery diagnostics (0180)

The founder may schedule a delayed test through the same authenticated
OS preferences route, at most once per minute. No caller-selected target,
message, approval or release. Both kinds use the same empty transport.
Keep one last report per kind in settings with time and bounded outcomes,
never URLs, provider bodies or keys. Provider acceptance alone cannot
establish that a notification appeared on screen.

Workers accepts manual redirect handling. Reject every 3xx response
without following it. Exercise the real Request constructor in tests
so unsupported runtime options fail before a rollout.

### Controller release

Dispatch controllers use `lockkeeper release --expected-task ID`. The client
compares the full ID with the checkout receipt and sends that same ID to
the gateway, which checks ownership in its lease transaction. A mismatch
stops before release or scratch cleanup. Interactive release is unchanged.
