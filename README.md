# Tharwa (ثروة)

A trading bot that runs on your own computer with **practice money**. It buys only stocks on a halal list, follows crypto trends, and shows everything on a local dashboard.

> **This is an experiment, not financial advice.** Nothing here is proven to make money. Use a paper (practice) account.

## What it does

| Strategy | What it does | Default |
|---|---|---|
| **Hold** | Owns 25 stocks from a halal list (the SPUS fund's holdings) and adjusts them once a month | On |
| **Crypto** | Follows the trend of large coins once a day, with simulated money | On |
| **Hunting** | Claude reads the news and proposes ideas; fixed rules decide the size and the exit | Off (needs a paid API key) |

## Set it up

You need:

- **Python 3.13** (3.12 also works; 3.14 does not yet). On Windows, get it from [python.org](https://www.python.org/downloads/).
- [Git](https://git-scm.com/downloads)
- A GitHub account that has been invited to this private repo
- A free [Alpaca](https://alpaca.markets) account. Use a **new paper account** with nothing in it.

### 1. Get the code

```bash
git clone https://github.com/Ali2l/tharwa.git
cd tharwa
```

The download is about 170 MB because of the optional database in `history-data/`.

### 2. Install

**Mac**

```bash
brew install python@3.13 libomp
python3.13 -m venv .venv
source .venv/bin/activate
pip install -r requirements.lock
pip install -e .
```

**Windows (PowerShell)**

```powershell
py -3.13 -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.lock
pip install -e .
```

### 3. Get your own paper keys

In Alpaca, switch to **Paper Trading**, open **API Keys** and generate a key. Copy both the key and the secret, because the secret is shown only once.

### 4. Start it

```bash
python -m mrmrktkt
```

The first start asks for your Alpaca paper keys and, if you want alerts, your Telegram bot. Keys are saved in your computer's keychain, not in this folder.

Then open **http://127.0.0.1:9000**.

The first trades happen when the US stock market is open. If the dashboard looks empty before then, that is normal.

> `mrmrktkt` is the project's old name. The code, the data folder and the setting names still use it.

## Everyday use

- **Start:** activate the environment (step 2), then run `python -m mrmrktkt`.
- **Stop:** press `Ctrl+C`.
- **Pause trading:** use the pause button on the dashboard, or `/pause` in Telegram.
- **Settings:** edit `~/.mrmrktkt/config.yaml`, then restart. The common options are in `config.example.yaml`.
- **Start over:** stop the bot and rename the `~/.mrmrktkt` folder. The next start runs the setup again.

The bot works only while your computer is on and awake.

## Optional: turn on Hunting

Hunting sends requests to Claude, which **costs real money** on your Anthropic account. The default limit is $5 a day.

1. Create a key at [console.anthropic.com](https://console.anthropic.com).
2. Set it in the terminal you start the bot from:
   - Mac: `export ANTHROPIC_API_KEY=your-key`
   - Windows: `$env:ANTHROPIC_API_KEY="your-key"`
3. In `~/.mrmrktkt/config.yaml`, set `v2.hunt.enabled: true`, then restart.

## Keep it safe

- Never put keys in this folder or in a commit. Use the keychain or environment variables.
- Keep the dashboard on `127.0.0.1`. It has no login.
- Stay in paper mode. Real money needs several deliberate settings, and the bot refuses to start if they don't agree.

## If something goes wrong

| What you see | What to do |
|---|---|
| `Library not loaded: libomp.dylib` | Mac only: run `brew install libomp` |
| `V2 requires Alpaca credentials` | The keys are missing or incomplete. Start over and enter them again. |
| `Failed to connect AlpacaBroker` | Check your internet. If that is fine, a key is probably wrong or not a paper key: start over and enter them again. |
| `Legacy positions exist and flattening is disabled` | Your Alpaca paper account already has stocks in it. Use a new paper account. |
| Windows says running scripts is disabled | Run `Set-ExecutionPolicy -Scope Process RemoteSigned`, then activate again |
| `Setup did not finish` or `Tharwa needs a config file` | Follow the steps in the message. The bot won't trade until its settings are complete. |
| Port 9000 is already in use | Change `dashboard.port` in `config.yaml` |

Logs are in `~/.mrmrktkt/logs/`.

## What is in this folder

| Folder | Contents |
|---|---|
| `mrmrktkt/` | The bot |
| `frontend/` | The dashboard. A built copy is included, so you don't need Node to run it. |
| `tests/` | Tests: `pip install -e ".[dev]"`, then `python -m pytest tests/ -q` |
| `docs/` | The dashboard API |
| `history-data/` | Optional older database for research. The bot doesn't need it. |

Developers: start with `CLAUDE.md` for the architecture.
