# Erecruit Hub: how it works, in plain English

This guide is for anyone who wants to understand how Erecruit Hub was built, including people without a
technical background. If you are a developer, read this first, then [ARCHITECTURE.md](../ARCHITECTURE.md)
for the detailed design.

---

## 1. What it is

Erecruit Hub is a small website that runs on your own computer. It brings together every tool the team
uses to put data into **Erecruit** (our recruiting system) or check data against it:

| Tool | What it does for you |
|---|---|
| **Quick search** | Look up a company, contact or candidate by name, email or phone. |
| **Duplicate check** | Takes a list and marks every row New, Exists or Review before anything is loaded. |
| **Validate addresses** | Checks addresses with Google and the US Postal Service. |
| **New companies** | Creates companies and their contacts from a spreadsheet. |
| **Contacts to companies** | Adds contacts to companies that already exist. |
| **Positions** | Creates job positions on existing companies. |
| **Change owners** | Moves contacts or companies from one owner to another. |
| **Contact status / type / source** | Changes those fields on many contacts at once. |

You drop in a spreadsheet, preview what would happen (a **dry run**), and then run it for real (**live**).

## 2. Why it was rebuilt

Before, these tools were separate scripts in six folders. Each had its own copy of the same code and
settings, and each had to be run from a command window, one at a time. That caused real problems:

- **Slow.** Rows were processed one at a time.
- **Fragile.** Access keys (tokens) expired after about 10 minutes, so long loads stopped halfway.
- **Risky.** One script always pointed at the test system; a failed duplicate search was silently treated
  as "not a duplicate".
- **Hard to use.** Results were read from text files.

The Hub replaces all of them with **one app, one set of settings, and one screen**.

## 3. The big picture

The app has two halves that talk to each other, plus the outside systems it connects to.

```
 You, in a web browser
        │  clicks, uploads a spreadsheet
        ▼
 ┌──────────────────────┐
 │  FRONTEND            │  The screens you see: menus, forms, tables, buttons.
 │  (React website)     │  It does no data work itself; it asks the backend.
 └──────────┬───────────┘
            │  requests like "start a dry run of this file"
            ▼
 ┌──────────────────────┐
 │  BACKEND             │  The engine. Reads the spreadsheet, applies the rules,
 │  (Python server)     │  talks to Erecruit, saves results.
 └──────────┬───────────┘
            │
   ┌────────┼──────────────┬──────────────────┐
   ▼        ▼              ▼                  ▼
 Erecruit  Erecruit       Erecruit           Google Address
 WebAPI    QuickSearch    SQL copy           Validation
 (create / (find          (fast read-only    (check addresses)
  update)   duplicates)    duplicate check)
```

A restaurant is a fair comparison: the **frontend** is the dining room and the menu, the **backend** is
the kitchen, and **Erecruit** is the supplier. You never walk into the kitchen; you order from the menu
and the kitchen does the work.

Both halves run **on your computer only**. Nobody else on the network can open it.

## 4. The backend, layer by layer

The backend is organised in **layers**. Each layer only uses the layers below it, so a change in one
place does not ripple everywhere. This is the main design decision, and it fixes the "six copies of the
same code" problem.

```
  Web page / command line      ← how you start a tool
        │
  Tool list                    ← the menu of tools and what each one needs
        │
  Services (one per tool)      ← the business rules: what "duplicate" means, what to create
        │
  Clients                      ← the only code that talks to Erecruit and Google
        │
  Settings & reference data    ← passwords, server addresses, fixed IDs and lookup tables
```

| Layer | Plain-English job | Where it lives |
|---|---|---|
| **Settings** | Reads the one `.env` settings file: which server, which login. Production and Test have separate logins so test runs can never touch production. | `backend/erecruit_hub/settings.py` |
| **Reference data** | Fixed values Erecruit uses (source IDs, contact types, statuses) and lookup spreadsheets (owners, states). Stored once, not copied into every script. | `reference.py`, `lookups.py`, `data/lookups/` |
| **Clients** | The phone line to each outside system. They handle logging in, refreshing access before it expires, retrying when the connection hiccups, and not sending requests too fast. | `clients/` |
| **Services** | One file per tool, holding its rules. For example: "a company and its contacts stay together and in order", "a row we can't check is marked REVIEW, never NEW". | `services/` |
| **Jobs** | Runs a tool in the background so the screen stays responsive. It tracks progress, keeps a log, collects the results table and saves files. You can cancel a job. | `jobs.py` |
| **Web server** | The doorway the frontend knocks on: "start this job", "how is job 12 doing?". | `main.py` |
| **Command line** | The same tools without the website, for power users and automation. | `__main__.py`, `run.py` |

### What happens when you press Run

1. The frontend uploads your spreadsheet and your choices (target system, dry run or live, options).
2. The web server creates a **job** and starts it in the background, then tells the page the job number.
3. The tool's **service** reads the spreadsheet row by row and applies its rules.
4. When it needs Erecruit, it asks a **client**. In a dry run, the client writes the request down
   instead of sending it, so you can see exactly what *would* happen.
5. As rows finish, the job updates its progress, log and results table. The page shows these live,
   because the server streams updates to it.
6. At the end, the job saves the results as Excel/CSV files you can download, and keeps a history so you
   can come back to it later.

## 5. The frontend

The frontend is a set of pages, one per tool, all built the same way:

1. **Input file**: drop a spreadsheet; you get an instant preview of its rows and columns.
2. **Options**: the choices for that tool (for example, which source to use).
3. **Run**: starts a job and takes you to its page, where you watch progress and see results.

Three switches at the top of every page control behaviour everywhere:

- **Environment**: Production or Test.
- **Entity**: Outsource or Crewforce.
- **Run mode**: Dry run (preview, the default) or Live (writes for real).

## 6. Safety: how it avoids mistakes

Writing the wrong data into Erecruit is the biggest risk, so safety is built in at several levels:

- **Dry run is always the default.** Reloading the page switches Live back off.
- **Live needs you to type `LIVE`** in a confirmation box that shows where it will write and how many
  records the dry run found. The server also refuses a live run that wasn't confirmed this way.
- **Test the first record.** The confirmation box offers "Only the first record", so you can check one
  record in Erecruit before loading the rest.
- **Warnings before you run.** If a login or key the tool needs is missing, the page says so before you
  press Run.
- **Separate test credentials.** Test runs use their own logins and can never reach production by mistake.
- **Read-back.** After creating or changing a record, the tool reads it back from Erecruit to confirm it
  saved correctly.
- **Owner changes are guarded.** A record only changes owner if its current owner is the one you expect.
- **Passwords stay private.** They live only in the `.env` file on your computer; the app shows whether
  they are set, never their values.

## 7. Why it's faster

| Before | Now |
|---|---|
| One row at a time | Several rows at once (4 by default), while keeping each company's rows in order |
| Tokens expired mid-load | Access is refreshed automatically before it expires |
| Logged into search on every run | Login and recent search results are reused for a few minutes |
| Lookup spreadsheets re-read every run | Read once, re-read only when the file changes |
| A network hiccup stopped the run | Automatic retries with short pauses |

A speed limit (about 12 requests per second) keeps it safely under Erecruit's own limit, so going faster
never gets us blocked.

## 8. The technologies, in one line each

| Name | What it is | Why it's used here |
|---|---|---|
| **Python** | A programming language | The old scripts were Python, so the business rules could be carried over and checked against them. |
| **FastAPI** | A Python toolkit for building web servers | Lets the backend answer the frontend's requests with very little code. |
| **React** | A toolkit for building interactive web pages | Each screen is built from reusable pieces (cards, tables, buttons). |
| **TypeScript** | JavaScript with type checking | Catches mistakes (like a misspelled field) before the app runs. |
| **Vite** | A build tool | Turns the frontend code into files the backend can serve. |
| **Tailwind CSS** | A styling system | Consistent colours, spacing and fonts across every page; the brand colours are defined once. |
| **pytest** | A testing tool | Automated checks that the rules still work after a change. |
| **openpyxl / pdfplumber** | Libraries for Excel and PDF files | Read input spreadsheets and PDFs; write the coloured result workbooks. |
| **REST API** | A standard way for programs to talk over the web | How the Hub talks to Erecruit's WebAPI. |
| **OAuth token** | A temporary access pass | Proves to Erecruit that the Hub is allowed to make changes; renewed automatically. |
| **Server-sent events** | A one-way live feed from server to page | How the job page shows progress and log lines as they happen. |

## 9. Where things are

```
erecruit-hub/
  Erecruit Hub.bat     double-click to start the app
  .env                 your private settings (never shared or committed)
  .env.example         a template listing every setting
  data/lookups/        owner, state and position lookup spreadsheets
  var/jobs/            job history: logs, results and downloaded files
  backend/             the Python engine (section 4)
  frontend/            the screens (section 5)
  tests/               automated checks
  docs/                this guide
  ARCHITECTURE.md      the detailed design, for developers
  README.md            setup and day-to-day commands
```

## 10. How it was built (the process)

1. **Inventory.** Every old script was read to list what it did, which settings it used and where the
   copies differed.
2. **Shared foundation first.** Settings, reference data and the connections to Erecruit were written
   once, with the speed and safety fixes built in.
3. **Tools moved one by one** onto that foundation, each as a service with its rules intact.
4. **Checked against the old scripts.** The same files were run through old and new code in dry-run mode
   and the requests compared. For the company loader, all 373 requests matched exactly. The few
   deliberate differences (for example, phone numbers sent as digits) are listed in ARCHITECTURE.md.
5. **Automated tests** were added for the riskiest parts: dry runs never send anything, expired access is
   renewed, a live run without access stops before writing, and test logins are never mixed with
   production.
6. **The frontend** was built last, on top of a finished backend, so every screen uses the same tested
   engine as the command line.

## 11. Common questions

**Can it change data by accident?**
Not easily. It defaults to dry run, needs `LIVE` typed for each live run, and the server double-checks
that confirmation.

**Can other people use it?**
Today it runs on one computer for one person. Sharing it with the team would mean hosting it on a server
and adding a sign-in first.

**How do I add a new tool?**
A developer writes one new service file, adds it to the tool list, and adds one page. See "Adding a tool"
in ARCHITECTURE.md.

**What if a run fails halfway?**
The job page shows what was done and what failed, row by row, with a downloadable results file. Created
records are listed, so nothing is lost track of.
