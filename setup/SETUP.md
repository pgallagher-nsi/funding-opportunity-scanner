# One-time setup

You need a Windows computer with Python 3.11 or later, the Claude desktop app, and Microsoft 365 for your
organisation. Steps 4 and 5 need someone who can approve app permissions in Microsoft Entra ID; in many
organisations that is the IT provider.

Commands are typed in PowerShell, in the scanner's folder. To open PowerShell there, open the folder in File
Explorer, right-click an empty space and choose **Open in Terminal**.

---

## 1. Install Python and download the scanner

1. Install Python 3.11 or later from https://www.python.org/downloads/ and check it with `py --version`.
2. On this repository's GitHub page, click **Code > Download ZIP**, and extract it to a local folder such as
   `C:\Tools\funding-opportunity-scanner`. Use the folder that directly contains `scan.py`; the ZIP may put
   it one level down. Avoid folders that sync to OneDrive, because `.env` will hold a secret.
3. Only if you plan to test the scoring or use the trial reports: `py -m pip install openpyxl`.

## 2. Describe your organisation

Make your own copies of the example files. Copying them this way avoids Notepad adding `.txt` to the names:

```powershell
Copy-Item settings.example.toml settings.toml
```

```powershell
Copy-Item rubric.example.md rubric.md
```

```powershell
Copy-Item .env.example .env
```

1. Open `settings.toml` in Notepad and replace the example values. Each setting is
   explained in the file. Start with `[organisation]`, `[[rules]]` and `[grantsgov]`.
2. Leave the geography filter off at first. To turn it on, fill in both `countries` (every spelling
   the sources use) and `iso3`.
3. Put a Word document describing what your organisation does (sectors, countries, past funders, size)
   in the folder, and set `capabilities_path` to its name. If it is in another folder, write the path with
   forward slashes: `"C:/Documents/capabilities.docx"`. Claude reads its text each day.
4. Open `rubric.md` and replace every `[FILL IN: ...]`.

Your copies are listed in `.gitignore`, so they are not uploaded if you put the folder on GitHub.

## 3. Get access to the sources

- **ReliefWeb**: request an appname with the form linked at https://apidoc.reliefweb.int. ReliefWeb
  reviews requests and replies by email. Until you have it, set `reliefweb = "off"`.
- **Grants.gov, World Bank, UNDP**: no key needed.
- **SAM.gov** (optional): sign in at SAM.gov and request a public API key on your Account Details
  page. The number of requests a day depends on your account's role.

Then open `.env` in Notepad and fill in `RELIEFWEB_APPNAME` and, if you
use SAM.gov, `SAM_API_KEY` and `SAM_API_KEY_CREATED` (the date you made the key).

Check the fetch now. It writes only to `runs\` on your computer:

```powershell
py scan.py fetch --force
```

The last line should start with `STATUS: OK`.

---

## 4. Register the app that sends the email and writes to SharePoint

Where: https://entra.microsoft.com > **App registrations**.

1. Click **New registration**, name it (for example "Funding opportunity scanner"), keep **Accounts in
   this organizational directory only**, and click **Register**.
2. From the **Overview** page copy the **Directory (tenant) ID** and **Application (client) ID** into
   `.env` as `AZURE_TENANT_ID` and `AZURE_CLIENT_ID`.
3. Open **Certificates & secrets > New client secret**. Copy the secret's **Value**, not the **Secret
   ID**, into `AZURE_CLIENT_SECRET`, and its expiry date into `AZURE_SECRET_EXPIRES`. The value is
   shown only once.
4. Decide how the app may send email. `Mail.Send` as an application permission lets it send as any user in
   your organisation. The safer way is for your Exchange administrator to allow only the sender's mailbox,
   with role-based access control for applications
   (https://learn.microsoft.com/en-us/exchange/permissions-exo/application-rbac). If they do, leave
   `Mail.Send` out of the next step: granted there as well, it would still cover every mailbox.
5. Open **API permissions > Add a permission > Microsoft Graph > Application permissions**. Add
   `Mail.Send` and `Lists.SelectedOperations.Selected`.
6. Click **Grant admin consent** and confirm.


Set `SENDER_EMAIL`, `RECIPIENTS` and `ALERT_EMAIL`. Use only your own address as the recipient until
the scan has run well for some days.

## 5. Create the SharePoint list and give the app access to it

Where: Graph Explorer, https://developer.microsoft.com/graph/graph-explorer, signed in with an account
that can manage the site.

**Run each query first** and consent to a permission only if the query returns **403 Forbidden**. To
consent, click your profile picture > **Consent to permissions**, search for the permission, click
**Consent** and accept. An administrator may have to do this.

1. Find the site. Method **GET**, URL
   `https://graph.microsoft.com/v1.0/sites/contoso.sharepoint.com:/sites/ExampleSite` with your own
   host and site path. Click **Run query**. Copy the `id` from the response: it has three parts
   separated by commas, and you need all three. If it returns 403, consent to `Sites.Read.All`.
2. Create the list. Method **POST**, URL `https://graph.microsoft.com/v1.0/sites/<site id>/lists`.
   Click **Request body**, paste the whole of `setup\create_list.json`, and click **Run query**.
   **Created - 201** means it worked. If it returns 403, consent to `Sites.Manage.All`.
3. From the response copy the list's `id` and `webUrl`. In `.env`, set `SHAREPOINT_SITE_ID`,
   `SHAREPOINT_LIST_ID` and `SHAREPOINT_LIST_URL` (the `webUrl`), plus the host name, site path and
   list name.
4. Give the app write access to this list only. Consent to `Sites.FullControl.All` for yourself, which
   is needed to grant access to another app. Then method **POST**, URL
   `https://graph.microsoft.com/v1.0/sites/<site id>/lists/<list id>/permissions`, body:

   ```json
   { "roles": ["write"], "grantedTo": { "application": { "id": "<AZURE_CLIENT_ID>" } } }
   ```

   **Created - 201** means it worked.

**If step 4 returns 400 or 404**, try `beta` in place of `v1.0` in the URL. If that also fails, give
access to the whole site instead: in Entra ID replace `Lists.SelectedOperations.Selected` with
`Sites.Selected`, grant admin consent again, and send this to
`https://graph.microsoft.com/v1.0/sites/<site id>/permissions`:

```json
{ "roles": ["write"], "grantedToIdentities": [ { "application": { "id": "<AZURE_CLIENT_ID>", "displayName": "Funding opportunity scanner" } } ] }
```

## 6. Finish the list in SharePoint

Where: the list, in your normal browser.

**Comments.** Add a test item, open it by clicking its title, and check that a **Comments** pane
appears. Delete the test item. If there is no pane, comments on list items may be turned off for your
tenant; ask your SharePoint administrator.

**Clickable source link.** Click the **Source link** column header > **Column settings > Format this
column > Advanced mode**. Paste the content of `setup\sourcelink_column_format.json` over what is
there and click **Save**.

**Views.** For each view below, click **+ Add view**, name it, choose **List** and click **Create**.
Then open the view's menu > **Edit current view** and set the filter and sort there, because the newer
editor does not accept `[Today]`.

| View | Filter | Sort |
|---|---|---|
| Today's scan | *Scan date* is equal to `[Today]` | *Tier*, descending |
| Strong fit, open | *Tier* is equal to `Strong fit` And *Pursuit status* is not equal to `Not pursuing` | *Deadline*, ascending |
| Closing in 14 days | *Deadline* is less than or equal to `[Today]+14` And *Deadline* is greater than or equal to `[Today]` | *Deadline*, ascending |
| Pursuing | *Pursuit status* is equal to `Pursuing` | *Deadline*, ascending |

The **Human tier** column is optional. A colleague can record there which tier they would have given; the
scanner does not read it.

*Tier* sorts alphabetically, so descending order gives Strong, Possible, Low.

## 7. Run it once by hand

Do this on a weekday, because the scan skips weekends.

1. Open a Claude Code session in the folder, in the desktop app. Paste the text between the lines of
   `TASK_PROMPT.md`, with `<FOLDER>` replaced by the folder's path and step 5 changed to
   `py scan.py publish --dry-run --send-test`.
2. Read the test email sent to `ALERT_EMAIL`, or open `runs\<date>\email.html`. Nothing has been
   written to SharePoint.
3. When it looks right, run `py scan.py publish` yourself. It creates the SharePoint items and sends
   the email to `RECIPIENTS`.
4. Test the scoring before colleagues rely on it (README, "Test the scoring").

## 8. Schedule it

Where: the Claude desktop app. The names of menus can change; the current steps are at
https://code.claude.com/docs/en/desktop-scheduled-tasks.

1. In the Code tab, click **Scheduled > New task** and choose the manual or local form.
2. Give it a name, paste the text from `TASK_PROMPT.md`, and choose this folder as the local folder. If
   there is an **Only on this computer** setting under **Advanced settings**, turn it on.
3. Choose a weekday schedule at a time when the computer is on and awake, and create the task.
4. Watch the first run. The commands and files the task needs are already allowed in
   `.claude/settings.json`, so it should not stop to ask. If it does, check what it is asking for before
   you allow it. To watch it sooner, click **Run now** on a day when nothing has been published yet: this is
   a real run, which fills the list and sends the email. On a day that is already published, or a weekend, it
   stops after the first step.

The task runs only while the app is open and the computer is awake. After a missed day, the next scan
goes back to the last successful one, up to 7 days.
