# FCA Handbook Atlas

A small tool that downloads the FCA Handbook from the FCA API into a database on your own computer.
You can then browse it, search it, and see how provisions and glossary terms refer to each other in a web page.

- The handbook data is **not** included here. You download your own copy.
- It is an experiment. It is not an official FCA product. For accurate information, use the [FCA Handbook website](https://www.handbook.fca.org.uk/).

![Graph of provisions and glossary terms](images/graph_example.png)

## What you need

- **Python 3.10 or newer.** Get it from [python.org](https://www.python.org/downloads/). Tested with 3.13.
- **An FCA Handbook API token.** Request one from the FCA Handbook API portal: https://handbook.fca.org.uk/handbook-api.
  Tokens expire, so you may need a new one later.
- **About 600 MB of disk space** for the full handbook.
- **Several hours** for the first full download, because the API is called once per chapter. This was the case when the project was written (17 December 2026). The API may have changed since, so the first run will show how long it really takes.

> **Checked on 17 December 2026** (the project was created on 16 December 2026). The FCA may change the free-access terms, the token rules, or the API itself. Check the portal and the FCA's terms before you rely on the details in this file.

## Install

Open a terminal in the project folder, then run:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
copy .env.example .env
```

Open `.env` in a text editor and paste your token after `FCA_API_TOKEN=`. Keep this file private.

## Run

```powershell
.\.venv\Scripts\python.exe -m fca update    # download and load the handbook
.\.venv\Scripts\python.exe -m fca web       # open the web page at http://127.0.0.1:8765
```

You can also start the download from the web page. Run `fca web`, then open http://127.0.0.1:8765/update and start it there. It does the same job as `update`.

- `update` can be stopped at any time with Ctrl+C. Run it again and it carries on where it stopped.
- `update --max 100` downloads at most 100 chapters in one run.
- `load` rebuilds the database from the files already on disk, without calling the API.
- `status` shows how far the download has got.

The web page has four pages:

- **Home:** what the project is, and how much of the handbook you have loaded.
- **Download:** download and load the handbook, or parts of it.
- **Browse:** read the handbook and search it.
- **Graph:** see how provisions and glossary terms refer to each other.

## Where things are

| Path | What it is |
|---|---|
| `.env` | your token and settings (never share or publish this file) |
| `data/raw/` | the downloaded JSON files |
| `data/db/fca.db` | the SQLite database |

## Querying the database

```sql
SELECT node_id, name FROM provision WHERE name LIKE 'COBS 4.1%';
SELECT node_id, term FROM term WHERE term LIKE '%client%';
SELECT node_id FROM text_fts WHERE text_fts MATCH 'conflicts of interest';
```

## Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

## Licence

The code is released under the MIT licence (see [LICENSE](LICENSE)). You may use it freely, including commercially, as long as the copyright notice is kept.
The FCA Handbook text is not part of this project. See the licence note on the Home page.
