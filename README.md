# AI Radar

[Live page](https://artemoffm8.github.io/ai-radar/) (in Russian) · [На русском](README.ru.md) · [Update history](https://github.com/artemoffM8/ai-radar/commits/gh-pages/)

AI Radar follows 12 projects on GitHub and the model catalog on OpenRouter. Every six hours a Python program collects new data and publishes a static page. It has no third-party dependencies.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/page-dark.png">
  <img src="docs/page-light.png" width="700" alt="AI Radar page with stars, the latest release and a chart for two projects">
</picture>

## What the page shows

- **GitHub projects:** stars, growth over 7 days, the latest stable release and a chart.
- **OpenRouter models:** new this week, price changes and free models.

## How it works

| File | What it does |
| --- | --- |
| [bot.py](bot.py) | Schedule, Telegram commands and alerts |
| [sources.py](sources.py) | Requests to GitHub and OpenRouter |
| [model.py](model.py) | History format, merging and price comparison |
| [page.py](page.py) | HTML page and SVG charts |
| [publish.py](publish.py) | Commits to the `gh-pages` branch through the Git Data API |
| [net.py](net.py) | HTTP with a list of allowed hosts |

### A failed source never turns into zeros

When GitHub or OpenRouter is down, the page keeps the previous numbers and their date. One failing project does not stop the others from updating. [Tests](tests/test_failures.py)

### History lives next to the page

There is no database. Observations are stored in `history.json` on the `gh-pages` branch. If the branch changes during a write, the program reads it again, adds its own observation and retries, up to five attempts in total. It never force-pushes and never overwrites a damaged history file. [Tests](tests/test_history.py)

### GitHub API requests are used sparingly

The program reads the release feed first. It calls the API only when the feed has changed or the last check is more than a day old.

### The token reaches one repository

Other projects are requested without a token. A redirect to another address drops the `Authorization` header. The tests fail if the token appears in any other request. [Tests](tests/test_net.py)

### The page notices when the program stops

Static HTML cannot know that on its own. A small script compares the update time with the reader's clock and shows a warning after 13 hours.

## Run the tests

You need Python 3.12 or newer. There is nothing to install.

```bash
python3 -m unittest discover -s tests -t .
```

All 129 tests run offline. An in-memory stub with recorded public responses replaces GitHub, OpenRouter and Telegram.

## Run your own copy

1. Create a bot with [@BotFather](https://t.me/BotFather) and find your numeric Telegram ID.
2. Set the variables and start the program:

   ```bash
   export BOT_TOKEN="your-bot-token"
   export OWNER_CHAT_ID="your-id"
   python3 -B bot.py
   ```

3. Send `/refresh` to the bot. The page arrives as a file. This step needs no GitHub token.

To publish the page, set your repository in `REPO` ([publish.py](publish.py)) and your page address in `LINK` ([bot.py](bot.py)) and `UA` ([sources.py](sources.py)). Then set `GITHUB_TOKEN` with write access to the contents of that repository only, and enable GitHub Pages for the `gh-pages` branch.

The project list is in [projects.txt](projects.txt). Some tests check the original list and repository name, so they need the same change.

## Known limits

- The bot answers a single owner.
- If Telegram asks the bot to wait for more than a minute, the reply to a command is lost. Failure alerts wait and are sent later.
- An absurd price such as `1e1000000` fails the whole update instead of one model.
- The page, the specification and the code comments are in Russian.

[Specification](docs/SPEC.md) · [MIT License](LICENSE)

This project is not affiliated with GitHub, OpenRouter or the projects it lists.
