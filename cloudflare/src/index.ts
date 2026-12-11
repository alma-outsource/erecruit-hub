/**
 * Cloudflare front door for Erecruit Hub.
 *
 * Every request: check the Cloudflare Access login, then hand the request to the single "hub"
 * container, which runs the unchanged FastAPI app (Dockerfile at the repo root).
 *
 * Why one named instance: jobs live in the Python process's memory while they run, so all users
 * must reach the same process. Why the Access check here too: the app has no login of its own, so
 * if the Access policy were ever removed or the hostname changed, this check still refuses
 * everyone instead of opening the app to the internet.
 */
import { Container, getContainer } from "@cloudflare/containers";
import type { DurableObject } from "cloudflare:workers";
import { createRemoteJWKSet, jwtVerify } from "jose";

export interface Env {
  HUB: DurableObjectNamespace<HubContainer>;
  // vars (wrangler.jsonc)
  ACCESS_TEAM_DOMAIN: string; // https://<team>.cloudflareaccess.com
  ACCESS_AUD: string; // the Access application's "Application Audience (AUD) Tag"
  HUB_ALLOWED_HOSTS: string; // the public hostname, e.g. hub.example.com
  [key: string]: unknown; // secrets passed through to the container (see PASS_THROUGH)
}

// Variables handed to the Python app. Set the secret ones with `wrangler secret put NAME`;
// any that are not set are simply left out (the app shows them as "not configured").
const PASS_THROUGH = [
  "ERECRUIT_CLIENT_ID", "ERECRUIT_CLIENT_SECRET", "ERECRUIT_CLIENT_ID_CF", "ERECRUIT_CLIENT_SECRET_CF",
  "ERECRUIT_TOKEN", "ERECRUIT_TOKEN_CF",
  "ERECRUIT_TEST_CLIENT_ID", "ERECRUIT_TEST_CLIENT_SECRET", "ERECRUIT_TEST_CLIENT_ID_CF",
  "ERECRUIT_TEST_CLIENT_SECRET_CF", "ERECRUIT_TEST_TOKEN", "ERECRUIT_TEST_TOKEN_CF",
  "ERECRUIT_USER", "ERECRUIT_PASS", "GOOGLE_MAPS_API_KEY",
  "ERECRUIT_HOST", "ERECRUIT_HOST_CF", "ERECRUIT_TEST_HOST", "ERECRUIT_TEST_HOST_CF",
  "HUB_ROW_WORKERS", "HUB_JOB_WORKERS", "HUB_WEBAPI_RATE", "HUB_QS_RATE", "HUB_REQUEST_TIMEOUT",
  "HUB_ALLOWED_HOSTS", "HUB_TRUST_USER_HEADER",
  "HUB_R2_ENDPOINT", "HUB_R2_BUCKET", "HUB_R2_ACCESS_KEY_ID", "HUB_R2_SECRET_ACCESS_KEY",
];

export class HubContainer extends Container<Env> {
  defaultPort = 8080;
  // Sleep after 30 minutes with no requests and no running job (see onActivityExpired).
  sleepAfter = "30m";

  constructor(ctx: DurableObject["ctx"], env: Env) {
    super(ctx, env);
    const vars: Record<string, string> = {};
    for (const name of PASS_THROUGH) {
      const v = env[name];
      if (typeof v === "string" && v !== "") vars[name] = v;
    }
    this.envVars = vars;
  }

  /**
   * The idle timer ran out. A load can run for a long time with nobody watching (browser closed),
   * so ask the app first and stay awake while any job is queued or running.
   */
  override async onActivityExpired(): Promise<void> {
    try {
      // localhost is always an allowed Host for the app's request guard.
      const res = await this.containerFetch("http://localhost/api/health");
      const health = (await res.json()) as { active_jobs?: number };
      if ((health.active_jobs ?? 0) > 0) {
        console.log(`Staying awake: ${health.active_jobs} job(s) still running`);
        this.renewActivityTimeout();
        return;
      }
    } catch (e) {
      console.log(`Health check failed, letting the container sleep: ${e}`);
    }
    await this.stop();
  }
}

// JWKS fetchers are cached per team domain for the life of the isolate.
const jwks = new Map<string, ReturnType<typeof createRemoteJWKSet>>();

// Header carrying the signed-in person's email to the app, which records it on every job ("Run by").
// The Worker always deletes any copy the browser sent and sets it only from the verified sign-in,
// so nobody can run a job under someone else's name.
const USER_HEADER = "X-Hub-User";
// The person's display name (e.g. "Alma Alvarado"), URI-encoded so accents survive the HTTP header.
const NAME_HEADER = "X-Hub-User-Name";

interface Who { email: string; name: string }

// email -> display name, for the life of the isolate. "" = lookup failed; the app then shows the email.
const names = new Map<string, string>();

/**
 * The sign-in token carries the email but not the name. Access's get-identity endpoint returns the
 * full identity from Microsoft Entra, including the name. Looked up once per person and cached.
 */
async function displayName(issuer: string, token: string, email: string): Promise<string> {
  const known = names.get(email);
  if (known !== undefined) return known;
  let name = "";
  try {
    const res = await fetch(`${issuer}/cdn-cgi/access/get-identity`, {
      headers: { cookie: `CF_Authorization=${token}` },
    });
    if (res.ok) {
      const id = (await res.json()) as { name?: unknown };
      if (typeof id.name === "string") name = id.name.trim();
    }
    console.log(`Name lookup for ${email}: ${name ? "found" : `none (HTTP ${res.status})`}`);
  } catch (e) {
    console.log(`Name lookup for ${email} failed: ${e}`);
  }
  names.set(email, name);
  return name;
}

/** Returns who is signed in (verified), or a Response refusing the request. */
async function accessCheck(request: Request, env: Env): Promise<Response | Who> {
  if (!env.ACCESS_TEAM_DOMAIN || !env.ACCESS_AUD) {
    // Fail closed: never serve the app without a login in front of it.
    return new Response("Cloudflare Access is not configured (ACCESS_TEAM_DOMAIN / ACCESS_AUD).", { status: 500 });
  }
  const token = request.headers.get("Cf-Access-Jwt-Assertion");
  if (!token) return new Response("Sign-in required.", { status: 403 });
  const issuer = env.ACCESS_TEAM_DOMAIN.replace(/\/+$/, "");
  let keys = jwks.get(issuer);
  if (!keys) {
    keys = createRemoteJWKSet(new URL(`${issuer}/cdn-cgi/access/certs`));
    jwks.set(issuer, keys);
  }
  try {
    const { payload } = await jwtVerify(token, keys, { issuer, audience: env.ACCESS_AUD });
    const email = typeof payload.email === "string" ? payload.email.toLowerCase() : "";
    const name = typeof payload.name === "string" && payload.name.trim()
      ? payload.name.trim() : email ? await displayName(issuer, token, email) : "";
    return { email, name };
  } catch {
    return new Response("Sign-in is not valid. Reload the page to sign in again.", { status: 403 });
  }
}

export default {
  async fetch(request: Request, env: Env): Promise<Response> {
    const who = await accessCheck(request, env);
    if (who instanceof Response) return who;
    const headers = new Headers(request.headers);
    headers.delete(USER_HEADER);
    headers.delete(NAME_HEADER);
    if (who.email) headers.set(USER_HEADER, who.email);
    if (who.name) headers.set(NAME_HEADER, encodeURIComponent(who.name));
    return getContainer(env.HUB, "hub").fetch(new Request(request, { headers }));
  },
} satisfies ExportedHandler<Env>;
