# Publishing this as an unsupported project

The whole point is "here it is, you're on your own." These steps push the code
public and then make the repo read-only so no one can file issues or PRs.

## 1. Fill in the license

Edit `LICENSE` and replace the copyright placeholder with your name or handle.

## 2. Create the repo and push

With the GitHub CLI (`gh`) — creates the repo and pushes in one go:

```bash
cd local-mail-mcp
git init -b main
git add .
git commit -m "local-mail-mcp: local sendmail/Postfix MCP email server"
gh repo create local-mail-mcp --public --source=. --push
```

No `gh`? Create an empty repo in the GitHub web UI, then:

```bash
cd local-mail-mcp
git init -b main
git add .
git commit -m "local-mail-mcp: local sendmail/Postfix MCP email server"
git remote add origin https://github.com/<your-username>/local-mail-mcp.git
git push -u origin main
```

## 3. Make it read-only (no issues, no PRs, no support)

```bash
gh repo archive <your-username>/local-mail-mcp
```

…or in the web UI: **Settings → Archive this repository**. Archiving keeps the
repo visible, cloneable, and forkable, but disables issues, pull requests, and
comments, and shows an "archived / read-only" banner. Combined with the
unsupported notice in the README, that's the clearest possible "fork it and go."

## Before you push — quick checks

- `LICENSE` has your name (not the placeholder).
- No secrets committed: the `.gitignore` already excludes `.venv/`,
  `__pycache__/`, `.DS_Store`, and `sasl_passwd`. Your ProtonMail token lives
  only in `/etc/postfix/sasl_passwd` on your machine — it is never part of this
  repo. Double-check with `git status` before the first commit.
