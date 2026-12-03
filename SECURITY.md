# Security policy

nf-sluice launches pipelines that start paid cloud resources and read research data, so security reports are very welcome.

## Reporting a vulnerability

Please **do not open a public issue**. Report it privately through GitHub instead: go to the repository's **Security** tab and choose **Report a vulnerability**.

Include what you found, how to reproduce it and what an attacker could do with it. You should get a reply within a week. Once a fix is released, you'll be credited in the changelog unless you'd rather not be.

## Supported versions

nf-sluice is young: only the latest release gets security fixes.

## How nf-sluice protects itself

- **Without sign-in** (`SLUICE_AUTH=none`, the local default), every caller is an admin. The app therefore only answers requests addressed to `localhost`, which stops DNS-rebinding attacks from web pages, and it refuses cross-origin writes. Keep it bound to `127.0.0.1` and use an SSH tunnel to reach it from elsewhere. `SLUICE_ALLOWED_HOSTS` adds other names, but anyone who can reach them can launch pipelines.
- **With sign-in** (`SLUICE_AUTH=iap`), every request must carry a Google Identity-Aware Proxy token. The token is verified against Google's keys and against `SLUICE_IAP_AUDIENCE`, and the app refuses to start without that audience. Roles (viewer, operator, admin) decide who can launch or change things, and actions are recorded in an audit log.
- **With single sign-on** (`SLUICE_AUTH=oidc`), people sign in through your OpenID Connect provider (authorization code flow with PKCE, state and nonce). The session is an HMAC-signed, HTTP-only, SameSite cookie that expires after `SLUICE_SESSION_HOURS`. Cross-origin writes are refused, so the cookie can't be used for cross-site request forgery.
- **Machine-to-machine endpoints** (`/internal/*`) only run on the separate ingest service in cloud mode, where Cloud Run IAM checks the caller. Locally they accept loopback callers only, and head-job callbacks also need a per-run secret.
- **Browsing is limited** to the buckets and folders in `SLUICE_STORAGE_ROOTS`.
- **Pipeline reports** (Nextflow's HTML files) are served in a sandbox, so a report can't act as the signed-in user.

## What is out of scope

nf-sluice runs whatever pipeline you point it at, with the permissions of its service account. A malicious pipeline can do anything that account can, so only add pipelines you trust, and give the head-job service account only the access it needs.
