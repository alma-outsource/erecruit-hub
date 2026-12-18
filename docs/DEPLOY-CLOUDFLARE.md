# Hosting Erecruit Hub on Cloudflare

The app runs unchanged inside a **Cloudflare Container**. A small **Worker** in front of it checks the
**Cloudflare Access** sign-in and passes each request to the container. Job history, result files and
saved inputs are copied to an **R2** bucket, because the container's disk is wiped whenever it sleeps.

```
Browser ─▶ Cloudflare Access (sign-in) ─▶ Worker (cloudflare/src/index.ts) ─▶ Container (Dockerfile)
                                                                               ├─▶ Erecruit / Google APIs
                                                                               └─▶ R2 bucket (job history)
```

| File | What it is |
|---|---|
| `Dockerfile`, `.dockerignore`, `requirements-cloudflare.txt` | The container image: built frontend + Python backend |
| `cloudflare/wrangler.jsonc` | Cloudflare config: hostname, container size, settings |
| `cloudflare/src/index.ts` | The Worker: checks the Access sign-in, keeps the container awake while jobs run |
| `backend/erecruit_hub/storage.py` | Copies job folders to R2 and restores them at start-up |

Running locally (`Erecruit Hub.bat`, `run.py`) is unchanged. R2 is used only when the `HUB_R2_*` settings
are set.

## What you need

- Access to the Cloudflare account on the **Workers Paid** plan ($5/month). Containers require it.
- Zero Trust set up with team name `outsourceapps` and Microsoft Entra ID added as a login method.
- **Docker Desktop**, installed and running, on the PC you deploy from. Wrangler builds the image locally.
- Node.js 20 or newer.

No domain is needed: testing uses the free `workers.dev` address.

## One-time setup

### 1. Install the tools and sign in to Cloudflare

```powershell
cd cloudflare
```

```powershell
npm install
```

```powershell
npx wrangler login
```

`wrangler login` opens the browser. Sign in and allow access to the account.

### 2. Create the R2 bucket and its access key

```powershell
npx wrangler r2 bucket create erecruit-hub-jobs
```

In the dashboard, go to **R2 > Manage API tokens > Create API token**. Choose **Object Read & Write**, limit it
to the `erecruit-hub-jobs` bucket, and create it. Keep the **Access Key ID** and **Secret Access Key** for
step 3.

Copy your **Account ID** from the dashboard's overview page. In `cloudflare/wrangler.jsonc`, set
`HUB_R2_ENDPOINT` to `https://<account id>.r2.cloudflarestorage.com`.

### 3. Store the secrets

Run one command for each value, and paste the value when asked. Values are stored encrypted by Cloudflare and
are never sent to the browser.

```powershell
npx wrangler secret put HUB_R2_ACCESS_KEY_ID
```

```powershell
npx wrangler secret put HUB_R2_SECRET_ACCESS_KEY
```

While testing, add **only the Erecruit test credentials**. Then even a mistaken live run can only touch
erecruitupgrade:

```powershell
npx wrangler secret put ERECRUIT_TEST_CLIENT_ID
```

```powershell
npx wrangler secret put ERECRUIT_TEST_CLIENT_SECRET
```

Add `ERECRUIT_TEST_CLIENT_ID_CF` / `ERECRUIT_TEST_CLIENT_SECRET_CF`, `ERECRUIT_USER` / `ERECRUIT_PASS` and
`GOOGLE_MAPS_API_KEY` the same way if you need them.

Use **client credentials** rather than pasted tokens. A token pasted on the Settings page is kept only in
memory and is lost each time the container sleeps.

### 4. First deploy

Start Docker Desktop, then:

```powershell
npx wrangler deploy
```

It prints the app's address, `https://erecruit-hub.<something>.workers.dev`. Opening it now shows
"Cloudflare Access is not configured". That is expected: the app stays locked until step 6.

Wrangler also prints a warning that the container scheduling mode is deprecated. That is expected; see
"Known limits" below. The first deploy can take a few minutes before the container is ready.

### 5. Turn on Cloudflare Access for the address

1. In the dashboard: **Workers & Pages > erecruit-hub > Settings > Domains & Routes**. Next to `workers.dev`,
   choose **Enable Cloudflare Access**. This creates an Access application for the address.
2. Open that application (**Manage Cloudflare Access**, or Zero Trust > Access > Applications).
3. **Policies:** keep one policy: **Allow**, rule **Emails**, with the 5 people's work email addresses.
   Use the address Entra ID has for each person, or they will sign in and then be refused.
4. **Login methods:** tick only **Microsoft Entra ID** and turn on **Instant Auth**. People then go straight
   to the Microsoft sign-in.
5. Copy the application's **Application Audience (AUD) Tag**.

The Worker also checks the sign-in itself. If Access is ever turned off for the address, the app refuses every
request instead of opening to the internet.

### 6. Finish the settings and deploy again

In `cloudflare/wrangler.jsonc`:

- `ACCESS_AUD`: the AUD tag from step 5
- `HUB_ALLOWED_HOSTS`: the hostname from step 4, without `https://`
  (for example `erecruit-hub.outsourceapps.workers.dev`)

```powershell
npx wrangler deploy
```

### 7. Try it

Open the address in a private browser window. You should go to the Microsoft sign-in, then into the app.
Check that the **Settings** page shows the test credentials as set, then switch the top bar to **Test** and
run a **Dry run**.

## Day to day

**Update the app** after pulling new code. Deploying restarts the container, so do it when no job is running:

```powershell
cd cloudflare; npx wrangler deploy
```

**Live logs** (or Workers & Pages > erecruit-hub > Logs in the dashboard):

```powershell
cd cloudflare; npx wrangler tail
```

**Change a secret:** run `npx wrangler secret put NAME` again, then redeploy.

**Who can sign in:** edit the Access policy (step 5). No redeploy is needed.

**Signing out:** the top bar shows the signed-in name and a **Sign out** button. It opens Cloudflare's
`/cdn-cgi/access/logout`, which ends the Access sign-in for the app. Jobs already running keep going. With
Instant Auth on, opening the app again while still signed in to Microsoft (Outlook, Teams in the browser)
goes straight back in without asking for a password; to make someone sign in fully again, they also sign
out of Microsoft. To end everyone's sessions at once, use Zero Trust > Access > Applications >
erecruit-hub > **Revoke existing tokens**. Running locally there is no sign-in, so there is no button.

**Who ran what:** every job records the signed-in person's name ("Run by", with their email beside it,
and "Cancelled by" if someone pressed Cancel). Job history shows it and can filter by person; **Download
log** there gives one spreadsheet of every job. The Worker takes the email from the verified Access
sign-in, looks up the person's name from Access (`/cdn-cgi/access/get-identity`, once per person), and
sends both to the app as `X-Hub-User` / `X-Hub-User-Name`, replacing any copies the browser sent. If the
name lookup fails, the email is shown instead. The app only believes those headers because the
Dockerfile sets `HUB_TRUST_USER_HEADER=1`; run locally, it records the Windows user instead. Times in the
log are in UTC on Cloudflare.

## How sleeping works

- The container starts on the first request, which takes a few seconds, and sleeps after **30 minutes**
  with no requests (`sleepAfter` in `cloudflare/src/index.ts`).
- Before it sleeps, the Worker asks the app (`/api/health`, field `active_jobs`) whether a job is queued or
  running. If one is, it stays awake. A long load keeps running after everyone closes the browser.
- Job folders are uploaded to R2 when a job is created, when it starts and when it finishes. After a sleep,
  the history, downloads and "Preview looks right – run LIVE…" all still work.

## Cost (Cloudflare prices, December 2026)

| | |
|---|---|
| Workers Paid plan | $5/month, includes 25 GiB-hours memory, 375 vCPU-minutes, 200 GB-hours disk |
| Container (`basic`: ¼ vCPU, 1 GiB, 4 GB disk) | about $0.009/hour memory + $0.001/hour disk beyond the included amounts; CPU billed only when busy |
| R2 | free up to 10 GB |
| Cloudflare Access | free plan for small teams |

Expect about **$5–7/month** if it is used during office hours and sleeps the rest of the time, and about
**$12–15/month** if it never sleeps. If large files run out of memory, change `instance_type` to
`standard-1` (4 GiB, about $33/month if it runs 24/7).

## Known limits

- **Outgoing IP addresses are not fixed.** If Erecruit's API or the Google key only accepts certain IPs,
  that has to be changed before the hosted app can call them.
- **A job can still be interrupted** by a deploy or by Cloudflare restarting the host. It then shows as
  "Interrupted (server restarted)". Rows already done are in its results. Check them, then rerun the rest.
- **One container instance** serves everyone (`max_instances: 1`). Running jobs live in that process's
  memory, so do not raise it.
- **Deprecated scheduling warning:** the newer `durable_object` scheduling mode needs features that
  `@cloudflare/containers` 0.3.7 does not have yet. Cloudflare's migration guide:
  https://developers.cloudflare.com/containers/guides/migrate-to-durable-object-scheduling-policy/
