# funding-opportunity-scanner

A weekday scan of public funding and consultancy listings. Python scripts collect new listings from up
to five sources, Claude rates how well each one fits your organisation, and the results go into a
SharePoint list and a daily email. It also has tools to measure whether Claude's ratings agree with your
own.

It runs as a scheduled task in the Claude desktop app, on your own computer.

## What you get

1. **A daily email** with the new listings in three tiers: Strong fit, Possible fit and Low relevance.
   Strong and Possible listings show the donor, the contracting organisation, countries, maximum
   funding, deadline and a one-sentence reason. Low relevance listings go in a short table.
2. **A SharePoint list** with one item per listing, where colleagues comment, take ownership and record
   whether you are pursuing it.
3. **Run folders** on your computer with the listings each scan collected, their scores, and those the
   geography filter left out.
4. **Evaluation workbooks** (optional) that compare Claude's tiers with those of one or two colleagues.

## Sources

| Source | What is fetched | Key needed | Example setting |
|---|---|---|---|
| ReliefWeb | Consultancies and tenders | Approved appname, on request | live |
| Grants.gov | Listings from the agencies you name | None | live |
| World Bank | Requests for expressions of interest, consulting services | None | trial |
| UNDP | Procurement notices, worldwide or for one region or country | None | off |
| SAM.gov | US federal contract notices, filtered by agency, country and service code | Personal API key | off |

You set each source to one of three modes in `settings.toml`:

- **live**: fetched, scored, written to SharePoint and emailed.
- **trial**: fetched and scored in a separate folder and never published, so you can judge a source
  before colleagues see it.
- **off**: not fetched.

## How it works

1. **Fetch.** The script collects listings posted since each source was last scanned successfully, up to
   7 days back, and skips those it has already published. If you turn the geography filter on, listings
   clearly outside your focus countries are left out and counted.
2. **Score.** Claude reads your rubric, your capabilities document and the listings, and gives each one a
   tier, a reason, and the donor, countries and funding stated in the text.
3. **Validate.** The script checks Claude's answers. Every listing must have a score, and a funding amount
   must come with a quote that appears word for word in the listing. Claude gets two chances to correct
   errors. Your top-tier rules are applied here: a listing that meets one is always Strong fit. With the
   geography filter on, a listing that had no country field is left out at this point if Claude found that
   all of the work is outside your focus countries.
4. **Publish.** The script writes the SharePoint items and sends the email. Running it again on the same
   day does not create duplicates.
5. **Trial sources** are then fetched, scored and validated in the same way, without the publish step.

If fetching, validating or publishing fails, the task emails an alert to the address you set, and the next
scan covers the missed days, up to the 7-day limit. The alert goes through the same Microsoft app as the
daily email, so if that app stops working, for example because its secret expired, no alert arrives. Treat
a weekday without an email as a failure (unless you set it as a holiday). Problems with trial sources appear
only in the task's reply.

## Safeguards

- Listings come from public websites and could contain text aimed at an AI. The prompt and the rubric tell
  Claude to treat them only as data. The permissions file pre-approves only the commands and files that the
  scan needs, and blocks Claude's file tools from reading or changing `.env`.
- A listing is never dropped for its tier. Low relevance listings stay in the email and the list, so a
  wrong rating can be seen and corrected.
- A donor that Claude names but the script cannot find in the listing produces a warning. With `PILOT=1`,
  these warnings appear in the email, along with every tier that a rule changed.
- Listings left out by the geography filter are saved with the reason, and the email says how many there
  were. SAM.gov is the exception: its notices are filtered by agency, place and service code as they are
  fetched, and those that do not match are not recorded.
- A misspelt or incomplete setting stops the scan with a message.
- The trial code never connects to Microsoft 365, and the publish step refuses listings from a source that
  is not set to live.

## Requirements

- Windows, with Python 3.11 or later. The daily scan uses only Python's standard library. The evaluation
  and trial reports also need `openpyxl`. The commands use Windows' `py` launcher; `TASK_PROMPT.md` says
  what to change on macOS or Linux, where this has not been tested.
- The Claude desktop app and a Claude plan that includes Claude Code. Claude reads every new listing in
  full, so the usage grows with the number of listings. The computer must be on and awake at the scheduled
  time.
- Microsoft 365, with someone who can register an app and approve its permissions in Entra ID.
- A ReliefWeb appname and a SAM.gov key if you use those sources. Request your own; none are included.

## Set up

Follow [setup/SETUP.md](setup/SETUP.md). In short, you copy three example files and fill them in:

| Copy | To | What it holds |
|---|---|---|
| `settings.example.toml` | `settings.toml` | Sources, focus countries, top-tier rules, agencies, holidays |
| `rubric.example.md` | `rubric.md` | Your sectors, countries and tier definitions, as instructions to Claude |
| `.env.example` | `.env` | Keys, email addresses and SharePoint ids |

You also add a Word document describing what your organisation does. The `.gitignore` file lists all four,
so they stay out of anything you push to GitHub.

## Use

The scheduled task runs everything. To run a step yourself (between `fetch` and `validate`, Claude has to
score the listings; see `TASK_PROMPT.md`):

```powershell
py scan.py fetch                          # collect new live listings into runs\<date>\
py scan.py validate                       # check Claude's scores in runs\<date>\scores.json
py scan.py publish --dry-run              # build runs\<date>\email.html and send nothing
py scan.py publish --dry-run --send-test  # also email that preview to ALERT_EMAIL
py scan.py publish                        # write to SharePoint and send the email
```

After a trial of some weeks:

```powershell
py scan.py trial-review   # eval\trial_review.xlsx: about 20 listings to rate without seeing Claude's tiers
py scan.py trial-report   # eval\trial_report.xlsx: volume per source, and agreement with your ratings
```

To publish a source, change it to `live` in `settings.toml`. Listings from its trial are not published
afterwards, apart from any that fall in the first live scan's window.

## Test the scoring

Do this before colleagues rely on the tiers, and again whenever you change the rubric or the rules. Every
command writes to the `eval` folder.

1. Collect past listings:
   `py scan.py fetch --since 2027-02-01 --until 2027-04-01 --sources reliefweb grantsgov --no-state --out eval/pool.json`
   (use your own dates). For Grants.gov listings that have since closed, add
   `--gg-statuses "forecasted|posted|closed|archived"`.
2. `py scan.py goldset` picks up to 70 varied listings. Rate each one S, P or L in `gold_set.xlsx`,
   following `rubric.md`, before you see any of Claude's tiers. Links to closed listings may no longer work;
   `py scan.py listingtext` saves the text of all of them to `eval/listing_text.html`.
3. `py scan.py secondrater` makes a blank copy in a different order for a second person. When both are
   done, `py scan.py reconcile` lists the disagreements for the two of you to settle.
4. `py scan.py evalinput --split dev` writes the listings you may use to improve the rubric. Open a session
   in this folder in the desktop app's Code tab and ask Claude to score `eval/runs/dev_candidates.json` following `rubric.md`, using
   `eval/capabilities.txt` as the capabilities text, and to save `eval/runs/dev_a.json`. Then run
   `py scan.py eval --split dev --scores eval/runs/dev_a.json`.
5. When the rubric is final, do the same with `--split test`, the listings held back until now. Score them
   three times in separate sessions, then run
   `py scan.py eval --scores eval/runs/test_a.json eval/runs/test_b.json eval/runs/test_c.json`.
6. `py scan.py reviewsheet` makes a sheet for checking the extracted facts and reasons by hand. Run the
   `eval` command again afterwards to include it.

The report compares the results with these targets. They are working thresholds set for this tool, not an
outside standard.

| Check | Target |
|---|---|
| Listings you rated Strong that Claude rated Low | 0 |
| Listings you rated Low that Claude rated Strong | 10% at most |
| Same tier as you | 80% at least |
| Weighted kappa (agreement that counts a two-tier gap as worse than a one-tier gap) | No more than 0.10 below the agreement between your two raters |
| Same tier in repeated runs | 90% at least |
| Facts match the listing | 95% at least |
| Reason is sound | 90% at least, on 20 or more listings |

## Limits

- Tiers are a first read. Open the original listing before you act on it, including for the deadline and
  eligibility.
- The scan finds only what these sources publish and your settings let through. It does not replace funder
  websites or your own contacts.
- If a live source is down, that day's scan stops and you get an alert. If the source stays down, set it to
  `off` so that the others continue, and back to `live` later: it then catches up by itself. If the gap grows
  beyond 7 days, the oldest listings are missed unless you collect them: run
  `py scan.py fetch --since 2027-02-01` with your own date, have Claude score the listings, then run `validate`
  and `publish --force`. This sends another email.
- The World Bank's notices interface is public but its options are not formally documented, and UNDP notice
  pages are read as web pages. Either can change without warning.
- With SAM.gov's smallest daily allowance, the scan may take several days to catch up, and some notices are
  scored on their title alone. The email says when days are left over.
- The geography filter depends on the country names in your settings. In the first weeks, check what it leaves out: `excluded.json` in each run folder, and
  `excluded_after_scoring` at the end of `final.json`.
- Claude receives the listings, the text of your capabilities document, your rubric (which asks for your
  largest budget and annual revenue) and your top-tier rules. Leave out anything you would not share with it.
- You are responsible for following each source's terms. The World Bank publishes this data under CC BY 4.0.
  Read UNDP's terms of use before you share its notices by email, and ReliefWeb's before you request an
  appname.
- Check all outputs before relying on them.

## Run the tests

```powershell
py -m unittest discover -s tests
```

The tests use an invented organisation (`tests/settings_test.toml`) and invented listings, and make no
network calls.

## License

MIT. See [LICENSE](LICENSE).
