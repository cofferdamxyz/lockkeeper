import { bindings, defineConfig, triggers } from "cf/config";

// Lockkeeper: awareness and landing advice over GitHub (DESIGN.md). It binds nothing that could
// run an agent or merge: no container, Workflow, queue, Durable Object, assets or service.
// The Worker, D1 and Vectorize names below are Cofferdam's deployed resources (first deployed
// 2026-10-22, when a demo Worker held the plain name); a rename would be a new Worker.
// Deploy from the Mac: `direnv exec .. pnpm run deploy` (from lockkeeper/).
export default defineConfig({
	worker: {
		name: "lockkeeper-cofferdam",
		compatibilityDate: "2026-09-15",
		compatibilityFlags: [
			"nodejs_compat",
		],
		entrypoint: "src/index.ts",
		// Only the Access-protected hostname: a workers.dev URL would skip Access (the Worker still refuses it).
		workersDev: false,
		previewUrls: false,
		observability: {
			enabled: true,
		},
		domains: [
			"lockkeeper.cofferdam.xyz",
		],
		// The poller: GitHub every five minutes, no public ingress, no webhook secret.
		triggers: [
			triggers.scheduled({
				schedule: "*/5 * * * *",
			}),
		],
		env: {
			ENVIRONMENT: bindings.text("production"),
			// Set after the founder creates the GitHub App (its numeric App ID; not a secret).
			GITHUB_APP_ID: bindings.text("5420783"),
			ACCESS_TEAM_DOMAIN: bindings.text("https://cofferdam.cloudflareaccess.com"),
			// The Access application's AUD tag (Zero Trust -> Access -> Applications -> lockkeeper). Empty: every request is refused.
			ACCESS_AUD: bindings.text("19686bd1266bfab6d8e37eab2d961758383a44d238823551326b3f2dc0050fd8"),
			GITHUB_APP_PRIVATE_KEY: bindings.secret(),
			// Migrations live in ./migrations (the default --dir for `cf d1 migrations apply`).
			DB: bindings.d1({
				name: "lockkeeper-cofferdam",
				id: "c0ab35c8-9e4b-4d2e-98ed-b637aecff31b",
			}),
			VECTORIZE: bindings.vectorize({
				name: "lockkeeper-cofferdam",
			}),
			AI: bindings.ai({}),
		},
	},
});
