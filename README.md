# FlameRTS, a document agent

People upload files, ask questions in any language, and get answers with numbered sources that open the exact
passage. The agent can also build things from the documents: Word reports, Excel sheets, web pages, code.

## Run it

It uses a free model that runs on your own computer through [Ollama](https://ollama.com). There is no API key, no
account and no cost per question, and your documents never leave the computer.

**Windows:** first install what it needs. Run these in PowerShell and skip the ones you already have:

    winget install Python.Python.3.12
    winget install OpenJS.NodeJS.LTS
    winget install PostgreSQL.PostgreSQL.17

Then choose **Code > Download ZIP** on GitHub, extract it to a short folder such as `C:\FlameRTS` (Windows has trouble with
very long folder names), and double-click `start.cmd`. The first start takes several minutes: it
installs Ollama if it is missing and downloads the model (about 5 GB together). After that it also works offline. Data
is kept in `.data`; delete that folder only if you want to erase all accounts, documents and chats. After changing
`frontend/src`, delete `frontend/dist` so the page is built again.

**Share it with other people:** close the app and double-click `share.cmd`. It shows a public link and a sign-up code to
send them. The link goes through Cloudflare to your computer, works while the window is open, and is new each time.

**Docker:** install Ollama, then:

    ollama pull qwen3.5:4b
    cp .env.example .env      # then fill in POSTGRES_PASSWORD
    docker compose up --build

On Linux, Ollama must also accept connections from Docker: set `OLLAMA_HOST` to the Docker bridge address.

Open http://localhost:8000 and create the first account.

### Choosing a model

The default, `qwen3.5:4b`, suits a computer with 16 GB of memory. `qwen3.5:9b` is smarter but needs about 10 GB free. Change `OLLAMA_MODEL` in `.env` for a smaller or
bigger one; it must support tool calling. A local model is weaker than Claude at long, many-step work, so check important
figures against the numbered sources. To use the paid Claude API instead, set `AI_PROVIDER=claude` and `ANTHROPIC_API_KEY`.

## How it works

    React app  ->  FastAPI  ->  agent loop  ->  Ollama (local model) or Claude API
                      |             |
                      +-- PostgreSQL (accounts, files, search index, chats)

For each question the agent asks the model what to do, runs the tools it picks, returns the results, and repeats until
it answers or reaches 12 steps.

| Path | What is there |
|---|---|
| `backend/app/agent.py` | The agent loop, its instructions, streaming |
| `backend/app/ollama.py` | Talking to the free local model |
| `backend/app/tools.py` | What the agent can do |
| `backend/app/search.py` | Indexing and BM25 keyword search, including Thai, Chinese and Japanese |
| `backend/app/extract.py` | Reading PDF, Word, Excel, CSV and text |
| `backend/app/files.py` | Writing Word and Excel files |
| `backend/app/main.py` | The web API |
| `frontend/src/` | The web app |

## Add an ability

Write a function in `backend/app/tools.py` that takes `user_id` and its inputs, and add it to `TOOLS` with a label,
a description and an input schema. The agent can use it after a restart.

The current tools only read documents and create files inside the app. If you add one that sends, pays, changes or
deletes something, make the person confirm it in the app first. Text in an uploaded document can try to trick the
agent into calling it.

## Develop

You need Python 3.13, Node 22 and PostgreSQL 14 or newer with two databases, `agent` and `agent_test`, owned by a user
`agent` with password `agent`.

    cd backend
    python -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
    pip install -r requirements-dev.txt
    uvicorn app.main:app --reload

    cd frontend                                       # in a second terminal
    npm install
    npm run dev                                       # http://localhost:5173

    cd backend && python -m pytest                    # uses stand-ins for Ollama and Claude

## Before you open it to other people

- Put it behind an https proxy such as Caddy or nginx and set `COOKIE_SECURE=true`. If the proxy limits upload size, allow 25 MB.
- Create the first account yourself right away, because it needs no code. Then set `SIGNUP_CODE`.
- One computer answers only a few questions at a time. With the Claude API, set a monthly spend limit in its Console. `DAILY_MESSAGE_LIMIT` caps questions per person.
- Back up the `db` volume, for example with `pg_dump`. Uploaded files are in it too.
- If you switch to the Claude API, tell people that passages from their documents are sent to it.

## Known limits

- Scanned PDFs without a text layer are refused. Run OCR on them first.
- Search matches words, not meaning. The agent makes up for this by trying synonyms.
- There is no email, so no password reset or address check.
- The database tables are created on first start. Add Alembic before you change `models.py` on a server with real data.
- The login lockout is counted per server process, and behind a proxy the sign-up lockout counts everyone together.
