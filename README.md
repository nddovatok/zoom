# Zoom Attendance

Python 3.12+, Playwright and GitHub Actions project for joining a permitted Zoom Web App meeting. The Windows interface collects meeting settings, manages GitHub CLI authentication, stores the schedule as a GitHub Actions secret and can start one selected meeting immediately on the local computer.

## Windows interface

The daily workflow is the graphical interface. You do not need to edit JSON files, run `configure_meetings.py`, or type `gh auth login`.

### One-time prerequisites

- Install Python 3.12 or newer.
- Install [GitHub CLI](https://cli.github.com/). The application uses its existing authenticated session or starts its browser-based login flow from the interface.
- Download the repository ZIP or clone it. Git is not required to run the Windows app. The launcher selects an installed Python 3.12+ interpreter and opens a fresh browser tab.

Playwright Python dependencies and the Chromium browser are checked and prepared automatically by the interface. This initial download needs internet access. The application installs missing Python packages into the Python interpreter used by the launcher.

### Start the application

Double-click **`Запустить Zoom Attendance.bat`** in the extracted repository folder. It selects Python 3.12 or newer, closes any older app process launched from that same folder, launches the local server without a visible console and opens a new browser tab. The build identifier is shown under the app title so an old tab can be distinguished from the current process.

1. Paste a whole Zoom invitation into the **Приглашение Zoom** field of a meeting card (see [Invitation recognition](#invitation-recognition)), or fill the fields by hand. The form supports weekly meetings (time plus weekdays) and one-time meetings (date and time).
2. Set the time zone, duration, early-join window, late-start grace, participant display name and optional separate passcode. Defaults and ranges match the existing script.
3. Choose which meeting should be joined immediately after saving.
4. In the GitHub section, use the existing GitHub CLI login when available. Otherwise, click **Authorize through GitHub** and confirm the one-time device code in the browser. The application never asks for a GitHub token or password.
5. Leave **Remember new sign-in on this computer** checked to keep a new CLI session for later launches. When unchecked, a new login is stored in a temporary CLI configuration and removed after the schedule is saved. If an existing GitHub CLI session is already present, it is reused and is not logged out.
6. Click **Save schedule and connect now**, or **Connect without GitHub** for a local one-off join that does not change the saved Actions schedule.

**Save schedule and connect now** validates the fields, writes the complete meeting list to the repository Actions secret `ZOOM_MEETINGS_JSON`, then starts the selected local meeting. Its start time and weekdays/date remain in the secret for future scheduled Actions runs. **Connect without GitHub** skips GitHub authentication and secret updates and only starts the selected local meeting.

**Important:** Each submission replaces the entire `ZOOM_MEETINGS_JSON` secret. Add every meeting you want to keep in the automation schedule before saving. GitHub does not let the application read the value of an existing secret back, so it cannot pre-fill the prior schedule.

The target repository is detected automatically when the app is launched from a Git clone. With a ZIP download or a folder without Git metadata, the repository field defaults to `nddovatok/zoom`; change it only when using a fork or another repository. The non-sensitive repository name is remembered by the browser for later launches. The authenticated GitHub account must have permission to manage Actions secrets in that repository. If the secret update fails, the interface shows a safe error explanation without printing the invitation URL or passcode.

### Local Zoom sign-in and joining

Use **Sign in to Zoom account** once to open Zoom's own sign-in page in a visible browser. Enter credentials only on that page, complete any verification yourself, then close the window. Later local joins reuse the saved browser profile. Installed Chrome and Edge are preferred; Playwright Chromium is used as a fallback. If the profile is already in use, close the other browser window and retry.

The private profile is stored outside the project folder: `%LOCALAPPDATA%\\ZoomAttendance\\browser-profile` on Windows, or `~/.local/share/zoom-attendance/browser-profile` elsewhere. Set `ZOOM_PROFILE_DIR` to override it. It contains session cookies and must not be shared, uploaded or committed. Delete the profile directory to sign out. A local join uses a visible browser window; GitHub Actions remains headless and cannot use this local sign-in.

## Invitation recognition

The panel reads the standard English Zoom invitation (`… is inviting you to a scheduled Zoom meeting.`) as soon as it is pasted. Pasting multi-line invitation text into the link field works too.

| Invitation line | Result |
|---|---|
| Join link (`/j/`, `/w/` or `/my/`) | Meeting link. The chat link (`/launch/jc/`) is ignored |
| `Meeting ID` / `Webinar ID` | Checked against the link |
| `Passcode` / `Password` | Passcode field |
| `Time: Dec 25, 2026 03:30 AM Kyiv` | One-time date and time, converted to the schedule time zone |
| `Topic` | Shown in the confirmation message only |

Invalid input (no Zoom link, several meetings, mismatching ID, impossible date) is rejected with a message. Recurring meetings, unknown time zone labels and other time formats import the link and passcode and ask you to set the time by hand. Invitations in other languages are not supported: at most the link is read. Duration and display name are not part of an invitation; check them before saving.

## Zoom join state and diagnostics

The local app uses a visible browser and a private persistent profile. It does not solve or bypass CAPTCHA, bot checks, authentication, registration or host restrictions. Camera and microphone permissions remain disabled; where possible the app selects Zoom's option to continue without them.

Admission is confirmed only when a Leave control and an in-meeting audio/video control are both visible, the display-name form is gone, and no Join button remains visible. Participants and Chat controls are not admission evidence. A visible Join button explicitly keeps the state in preview/pre-join. A waiting room is never reported as admission; the app waits for the host only until the configured meeting window ends.

Each browser attempt has a unique ID. The local diagnostic report records the page/frame error state, refusal classification, browser console errors, failed requests, HTTP responses with status 400+, safe page URLs and screenshot paths. Screenshots are saved under `diagnostics/screenshots/`; the attempt JSON is saved under `diagnostics/attempts/`. Form inputs and textareas are masked, but screenshots can still contain participant names, conference content or video. Inspect them before sharing. Diagnostics are local and are not uploaded automatically. Sensitive URLs, passcodes, email addresses and long numeric meeting identifiers are redacted from diagnostic text where possible.

## Automatic application updates

The app checks the stable version manifest on startup and every six hours. It pins the manifest and source ZIP to the same immutable Git commit, bounds download and extraction sizes, rejects unsafe archive paths and links, validates the archive CRC and required files, checks the version metadata and compiles the staged Python sources before installation.

The updater waits for the current app and active operations to stop, backs up every file it replaces, then installs the staged files. It starts the new app and requires the local HTTP panel to answer successfully before the update is accepted. An install or startup failure triggers rollback and an attempt to restart the previous version. If GitHub is unavailable or the download is invalid, the current version keeps running and retries later. Keep the extracted application folder writable by the current Windows account.

The update source is the public repository's `main` branch over HTTPS. This project does not publish signed release binaries; the updater verifies the commit-pinned archive structure and metadata but does not perform a publisher signature check.

## Privacy and security

- Invitation URLs, participant names, passcodes and full configuration values are not written to application logs. Browser diagnostics are redacted where possible; screenshots may still show meeting content and must be reviewed before sharing.
- The Zoom browser profile contains session cookies. It stays outside the repository and must not be shared or committed.
- Configuration is kept in memory while the local join runs and sent to `gh secret set` through standard input. The application does not create a local `config.json`.
- The local server binds to `127.0.0.1` only and uses a per-process request token.
- The log file is `logs/zoom.log`; it rotates at 2 MB and keeps up to five archived files.
- GitHub CLI stores a successful persistent login in the system credential store when available. If no credential store is available, GitHub CLI may fall back to a local plain-text config file. See the [GitHub CLI login documentation](https://cli.github.com/manual/gh_auth_login).
- This repository is public. GitHub Actions logs and run metadata are public; do not put confidential values in workflow logs.

## Current configuration schema

Each meeting uses the existing fields:

| Field | Meaning | Accepted values |
|---|---|---|
| `zoom_url` | Zoom invitation URL | HTTPS, host `zoom.us`, `zoom.com` or `zoomgov.com` |
| `start` | Start time | `HH:MM` weekly, or `YYYY-MM-DD HH:MM` once |
| `days` | Days for weekly meetings | Any non-empty combination of mon–sun; empty for one-time meetings |
| `duration_min` | Session duration | 1–180 minutes |
| `join_lead_min` | Early join window | 0–15 minutes |
| `join_grace_min` | Late-start grace | 0–15 minutes |
| `display_name` | Name shown in Zoom | Up to 64 characters; defaults to Guest |
| `passcode` | Separate meeting passcode | Optional, up to 64 characters |

The time zone defaults to `Europe/Kyiv`. The project supports up to 100 meetings, subject to the GitHub Actions secret size limit (48 KB). Because the workflow checks every five minutes, use a combined lead-plus-grace window of at least five minutes to allow a poll to land inside the window.

## Automation behavior

- The workflow asks GitHub to check the saved schedule every five minutes. GitHub does not guarantee this: runs can be delayed by hours or dropped, so a scheduled meeting can be missed. For a meeting that must not be missed, start the workflow manually or trigger `workflow_dispatch` from an external scheduler.
- To connect immediately, open **Actions → Zoom attendance → Run workflow**, keep **Connect immediately** checked and enter the meeting number (starting at 1). Uncheck it to run the normal schedule check.
- Playwright and Chromium are installed in the GitHub runner only when a meeting is due.
- The attendance workflow reads meeting settings only from the repository secret `ZOOM_MEETINGS_JSON`.
- A concurrency lock prevents overlapping scheduled browser sessions.
- One runner can attend only one meeting at a time. Simultaneous or overlapping meetings are not supported.
- Scheduled GitHub Actions can be delayed by platform load. Public repositories' scheduled workflows can be disabled after 60 days without repository activity. See [GitHub's schedule event documentation](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-triggers-workflows).

## Zoom limitations

If the invitation page has no browser link, the script clicks **Launch Meeting** and then, for standard `/j/<meeting id>` links, opens the web client at `app.zoom.us/wc/<meeting id>/join` (`/wc/join/<meeting id>` on ZoomGov). The host must allow browser joining. Local joins can reuse the signed-in browser profile; GitHub Actions runs as a headless guest and cannot use that profile. Zoom may require sign-in, CAPTCHA, registration or host admission. The automation does not bypass those requirements.

## Logs and tests

The local panel includes severity filtering, text search, copy-all and copy-filtered actions, plus a clear-display control that does not delete the log file. Browser failures produce a per-attempt JSON report and diagnostic screenshots under `diagnostics/`. They include the refusal classification and captured console/network/HTTP errors when available.

Run the tests with:

```bash
python -m unittest discover -s tests -v
```

The legacy `configure_meetings.py` setup wizard remains available for terminal-based configuration, but is not required when using the Windows interface.
