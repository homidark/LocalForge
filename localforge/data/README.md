# OAuth client files

Optional Google and GitHub sign-in reads local client files from this folder:

- `google_client.json` — desktop OAuth client (`installed` block with
  `client_id` and `client_secret`).
- `github_client.json` — GitHub OAuth App / Device Flow client ID, for example
  `{"client_id": "..."}`.

These files are intentionally ignored by git so credentials are not published.
Provide them at build time, or set environment variables instead:

- `LOCALFORGE_GOOGLE_CLIENT_ID`
- `LOCALFORGE_GOOGLE_CLIENT_SECRET`
- `LOCALFORGE_GITHUB_CLIENT_ID`

Guest mode works fully offline without any client files or environment
variables. See `localforge/account.py` for details.
