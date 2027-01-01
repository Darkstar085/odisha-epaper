# Odisha E-Paper

Downloads daily e-papers from nine Odisha newspapers and posts them to Telegram through GitHub Actions.

## Newspapers

| Paper | Edition | Source |
| --- | --- | --- |
| Samaja | Bhubaneswar | Native PDF pages |
| Sambad | Bhubaneswar | Page images |
| Dharitri | Bhubaneswar | Page images |
| Pragativadi | Twin City | Page images |
| Prameya | Bhubaneswar | Page images |
| Dinalipi | Bhubaneswar | Direct PDF |
| Odisha Bhaskar | Bhubaneswar | Direct PDF or page images |
| Sanchar | Bhubaneswar | Direct PDF or page images |
| Swadhikar | Odisha | Direct PDF |

## How it works

A Cloudflare Worker triggers the GitHub Actions workflow daily at 10:00 AM IST (`04:30 UTC`) and relays requests to hosts that block runner IPs (`epaper.pragativadi.com`, `epaper.sanchar.live`).

For each paper, `main.py`:

- Skips editions already recorded in `state.json` for the current IST date.
- Downloads the PDF directly or assembles validated page images into a PDF in page order.
- Compresses PDFs over 48 MB down toward a 45 MB target (converting supported color images to progressive JPEG while preserving vector text and spot-color notices) so each edition uploads as a single file under Telegram's 50 MB Bot API limit.
- Checks the file SHA-256 against the last sent edition to avoid reposting stale files. Duplicate matches are skipped without locking the date, so late uploads get picked up on the next run.
- Uploads to Telegram with retry and `retry_after` handling, then updates `state.json`.

## Run locally

Install Python 3.11+ dependencies:

```bash
pip install -r requirements.txt
```

Set your Telegram credentials, then run the pipeline:

```bash
export TELEGRAM_BOT_TOKEN="your-bot-token"
export TELEGRAM_CHAT_ID="@your_channel_or_chat_id"
python main.py
```

If your network cannot reach `epaper.pragativadi.com` or `epaper.sanchar.live`, also set `EPAPER_RELAY_URL` and `EPAPER_RELAY_TOKEN` to point at your Cloudflare Worker relay.

## Telegram

Get daily editions directly in Telegram:

[![Join Telegram](https://img.shields.io/badge/Telegram-Join%20%40odisha__newspaper-26A5E4?style=for-the-badge&logo=telegram&logoColor=white)](https://t.me/odisha_newspaper)

## Recommended viewer

To read downloaded PDFs on Android, use [Docora](https://github.com/Darkstar085/Docora), an offline document viewer built with a native Rust engine.

## Disclaimer

All newspaper content belongs to its respective publisher. This repository is for personal and educational automation only.
