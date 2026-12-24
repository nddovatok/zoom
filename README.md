# Zoom attendance scheduler

A small Python and Playwright project that checks a private meeting schedule and joins a permitted Zoom Web App session from a browser.

## Privacy model

This repository is public. GitHub always displays the repository owner and account identity. A public repository under a personal account cannot hide that ownership relationship.

The project does not store meeting invitation URLs, passcodes, participant display names, or schedules in Git. Store the complete configuration only in the repository Actions secret `ZOOM_MEETINGS_JSON`.

The attendance workflow never accepts meeting URLs or names as dispatch inputs. It does not print configuration values, browser exception text, page URLs, meeting IDs, passcodes, or participant names. It does not upload screenshots, traces, videos, or configuration artifacts. The separate validation workflow has no access to repository secrets.

GitHub Actions logs and run metadata for public repositories are visible to the public. Treat every workflow log as public output. See [GitHub's documentation on workflow logs](https://docs.github.com/en/actions/how-tos/monitor-workflows/use-workflow-run-logs) and [public repository visibility](https://docs.github.com/en/enterprise-cloud%40latest/repositories/managing-your-repositorys-settings-and-features/managing-repository-settings/setting-repository-visibility).

## Requirements

- Python 3.12 or newer
- GitHub CLI (`gh`), authenticated with permission to manage Actions secrets in this repository
- A Zoom invitation that is allowed to join through the browser

## Configure meetings

1. Clone this repository and open a terminal in the repository directory.
2. Create and activate a virtual environment.
3. Install dependencies: `python -m pip install -r requirements.txt`.
4. Install and authenticate GitHub CLI: `gh auth login`.
5. Run `python configure_meetings.py`.
6. Enter each invitation URL at the hidden prompt. The URL is not echoed to the terminal.
7. Choose either a recurring time (`HH:MM`) and weekdays, or a one-time date (`YYYY-MM-DD HH:MM`).
8. Enter duration, join lead time, late-start grace period, and the Zoom display name. Display name and separate passcode are also entered through hidden prompts.
9. The wizard sends the JSON directly to `gh secret set` through standard input. It does not write a local configuration file.

The wizard finds the target repository from the current Git working directory. Run it from the intended repository. The secret is named `ZOOM_MEETINGS_JSON`.

## Schedule format

The time zone defaults to `Europe/Kyiv`. A recurring entry has this shape:

```json
{
  "timezone": "Europe/Kyiv",
  "meetings": [
    {
      "zoom_url": "https://zoom.us/j/12345678901?pwd=REDACTED",
      "start": "09:00",
      "days": ["mon", "wed", "fri"],
      "duration_min": 60,
      "join_lead_min": 5,
      "join_grace_min": 5,
      "display_name": "Guest"
    }
  ]
}
```

For a one-time meeting, set `start` to a date and time such as `2027-01-12 09:00` and omit `days`. Keep this example redacted; never commit a real invite URL or passcode.

The supported duration is 1–180 minutes. Join lead and grace periods are each limited to 0–15 minutes. Because the workflow checks every five minutes, use a combined lead-plus-grace window of at least five minutes so a poll can land inside the window. Up to 100 meetings can be stored in one secret, subject to GitHub's secret size limit.

## Automation behavior

- The workflow polls every five minutes and checks the schedule in `Europe/Kyiv` (or the configured time zone).
- Chromium and Playwright are installed only when a meeting is due.
- The meeting URL is read only from the repository secret at runtime.
- A workflow concurrency lock prevents overlapping runs from starting duplicate browser sessions.
- One runner can attend only one meeting at a time. Simultaneous or overlapping sessions are not supported.
- Scheduled GitHub Actions can be delayed by platform load. In public repositories, scheduled workflows are automatically disabled after 60 days without repository activity; check the Actions tab if the schedule stops running. See [GitHub's schedule event documentation](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-triggers-workflows).

## Zoom limitations

The host must allow browser joining. The automation does not bypass CAPTCHA, authentication, waiting rooms, registration, or host restrictions.

## Local tests

```bash
python -m unittest discover -s tests -v
```

## Локальная панель Windows

Для обычного запуска без открытой консоли используйте файл `Запустить Zoom Attendance.bat` в корне проекта. Он запускает локальную панель через `pythonw.exe` и автоматически открывает браузер по адресу `http://127.0.0.1:8765`.

Перед первым запуском установите Python 3.12+, откройте PowerShell в папке проекта один раз и выполните `py -m pip install -r requirements.txt`. Для ручного запуска встречи положите локальный `config.json` в корень проекта (он исключён из Git). Панель не показывает URL приглашения, имя участника или код доступа. Ручной запуск доступен только при наличии локальной конфигурации. Планировщик GitHub Actions продолжает использовать секрет `ZOOM_MEETINGS_JSON` независимо от локальной панели.

Журнал хранится в `logs/zoom.log`, автоматически ротируется (до пяти архивов по 2 МБ). В панели доступны поиск, фильтр по уровню, копирование всех или отфильтрованных записей и очистка только отображения. Для остановки панели закройте её процесс через Диспетчер задач; браузерную вкладку можно закрыть отдельно.
