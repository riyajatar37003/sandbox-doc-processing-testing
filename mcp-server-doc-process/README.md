# doc-process MCP server

An MCP server that lets Claude Code (or any MCP client) do two things on a ServiceNow NextWave instance:

- **Document Q&A**: ask a question about a PDF / DOCX / PPTX / XLSX / image, and get the answer plus the agent's sandbox trace.
- **Document generation**: turn a file or pasted text into a PPTX, PDF or DOCX.

Both are asynchronous: you start a job, then poll `get_result` until it is `done`.

> **Just want the commands?** → **[`RUN.md`](RUN.md)** — exact, copy-paste commands for
> doc-qna, the judge, and doc-gen, each with the real output it produced.
> Other docs: [`TESTING.md`](TESTING.md) (the three test routes and what each covers),
> [`deck_eval_pipeline/COMMANDS.md`](deck_eval_pipeline/COMMANDS.md) (scoring a generated deck).

## 1. Setup (once)

Requires Python 3.12 and [`uv`](https://docs.astral.sh/uv/) (or plain `python3.12 -m venv`).

```bash
cd mcp-server-doc-process
uv venv .venv --python 3.12
uv pip install --python .venv/bin/python -r requirements.txt
```

Create `.env.instance` in this folder with your instance login. **Never commit this file.**

```
SNC_HOST=<instance>.servicenowlab.com
SNC_PROTOCOL=https
INSTANCE_NAME=<instance>
NW_USERNAME=<your user>
NW_PASSWORD=<your password>
OAUTH_CLIENT_ID=46e42d08770746f1802167828fcc6132
OAUTH_REDIRECT_URI=/api/snc/aiexauth/oauth/authorize
DEPLOYMENT_DOC_ID=<deployment doc sys_id>
VERIFY_SSL=false
```

Optional environment variables:

| Variable | Effect |
|---|---|
| `NW_USERNAME_POOL` | Comma-separated accounts (same password). One job runs per account at a time; default is just `NW_USERNAME`. |
| `MCP_TOKEN` | If set, every `/mcp` request must send `Authorization: Bearer <MCP_TOKEN>`. |
| `PORT` | Listen port (default 8000). |

## 2. Run the server

Leave this terminal open while you use it:

```bash
cd mcp-server-doc-process
PORT=8000 .venv/bin/python server.py
```

Check it: `curl localhost:8000/health` should print `ok`.

## 3. Add it to Claude Code

In a normal terminal (not inside Claude Code):

```bash
claude mcp add --transport http doc-process http://localhost:8000/mcp
# with MCP_TOKEN set on the server:
claude mcp add --transport http doc-process http://localhost:8000/mcp --header "Authorization: Bearer <MCP_TOKEN>"
```

- Add `-s user` to make it available in every project; without it, it is saved for the folder you ran the command from only.
- `claude mcp list` should show `doc-process ... Connected`.
- **Restart Claude Code** (or start a new session) afterwards. MCP servers are only loaded at startup, so a session that was already open will not see it.
- Run `/mcp` in Claude Code to see `doc-process` and its 4 tools.

## 4. Test it

Type these in the Claude Code chat (not as `/mcp ...` commands).

First, check the login:

```
Use doc-process check_session.
```

Ask a question about a file:

```
Use doc-process ask_document on /full/path/to/file.pdf with the question: <your question>.
Poll get_result until done and show me the answer and the saved_to path.
```

Generate a document:

```
Use doc-process generate_document with format pptx from /full/path/to/file.pdf.
Instructions: executive audience, 8 slides max, focus on key findings.
Poll get_result until done and tell me the saved_to path.
```

`format` is `pptx`, `pdf` or `docx`. No file? Paste text with the `context` argument instead of `file_path`.

## Tools

| Tool | Arguments |
|---|---|
| `check_session` | none. Logs in with each configured account. |
| `ask_document` | `question`, and one of `file_path` / `file_base64` + `file_name` / `context`; optional `include_trace` |
| `generate_document` | `format`, and one of `file_path` / `file_base64` + `file_name` / `context`; optional `instructions`, `output_dir` |
| `get_result` | `job_id`. Returns `queued`, `running`, `done` or `failed`, and the result. |

`file_path` is read on the machine running the server, so it works only when the server runs on your own laptop. Files up to 50 MB.

## Where output is saved

Everything lands in `output/` (created automatically, git-ignore it):

- `output/qna/<timestamp>__<job>.json`: one file per question: answer, the bash code the agent ran, every tool call, and the full trace.
- `output/docgen/<timestamp>__<job>/`: the generated file and one `log.json` (turn replies, bash runs, tool calls, full trace).
- `output/logs/server.log`: the server's own log.

## Troubleshooting

- **`doc-process` not in `/mcp`**: the session started before you added it. Restart Claude Code. Make sure you started it from the folder (or a subfolder) where you ran `claude mcp add`, or used `-s user`.
- **Connection failed**: the server is not running, or something else is on that port (`lsof -ti tcp:8000`). Start it, or use another `PORT` and re-add with the new URL.
- **`/mcp reconnect` says unavailable**: restart the session instead.
- **`failed` with a login error**: check `.env.instance`, then run `check_session`.
- **`failed` with `threads.create did not return a thread id ... "Internal error"`** (it worked before, now fails within a second): the server has been running for days and its OAuth token is stale. The token is fetched once at connect and never refreshed, and `check_session` still says `ok` because it only checks that the cached session exists. Fix:
  1. Find the old server: `lsof -nP -iTCP:8000 -sTCP:LISTEN`
  2. Stop it: `kill <pid>`; if it is still there after a few seconds, `kill -9 <pid>`
  3. Start a fresh one: `PORT=8000 .venv/bin/python server.py`
  4. Re-run the same request.

  If you start a new server while the old one still holds the port, it fails with `address already in use` in `output/logs/server.log` and the old one keeps answering. Also check that the port matches the URL in your MCP config (`claude mcp list`).
- **Jobs vanish after a restart**: job state is held in memory; saved results in `output/` stay.
