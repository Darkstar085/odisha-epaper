# Odisha E-Paper

Downloads daily e-papers from nine Odisha newspapers and posts them to Telegram through GitHub Actions.

## Newspapers

- Samaja (Bhubaneswar)
- Sambad (Bhubaneswar)
- Dharitri (Bhubaneswar)
- Pragativadi (Twin City)
- Prameya (Bhubaneswar)
- Dinalipi (Bhubaneswar)
- Odisha Bhaskar (Bhubaneswar)
- Sanchar (Bhubaneswar)
- Swadhikar (Odisha)

## How it works

A Cloudflare Worker triggers the daily GitHub Actions workflow and relays requests to hosts that block runner IPs (`epaper.pragativadi.com`, `epaper.sanchar.live`).

For each paper, `main.py`:

- Skips editions already recorded in `state.json` for the current IST date.
- Downloads the PDF directly or assembles validated page images into a PDF in page order.
- Compresses PDFs over 48 MB down toward a 45 MB target (converting CMYK/Flate images to sRGB JPEG while preserving vector text) so each edition uploads as a single file under Telegram's 50 MB Bot API limit.
- Checks the file SHA-256 against the last sent edition to avoid reposting stale files. Duplicate matches are skipped without locking the date, so late uploads get picked up on the next run.
- Uploads to Telegram with retry and `retry_after` handling, then updates `state.json`.

## Telegram

Daily editions are posted at https://t.me/odisha_newspaper.

## Disclaimer

All newspaper content belongs to its respective publisher. This repository is for personal and educational automation only.
