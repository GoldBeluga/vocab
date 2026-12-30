# Vocab

A private, self-hosted app for turning new words into words you understand on sight, and some of them into words you use without thinking. It is also a permanent catalogue of every word you save.

## Start it

You need Docker.

```bash
cp .env.example .env
```

Open `.env` and set at least `TIMEZONE`. Then:

```bash
docker compose up -d --build
```

Open <http://localhost:8000>.

| Optional | What it adds | Setting in `.env` |
|---|---|---|
| Claude API key | Asks AI automatically instead of by copy and paste. Billed separately from any Claude plan | `ANTHROPIC_API_KEY` |
| Telegram bot | One reminder a day, only when something is due | `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` |
| Password | Needed before you open the app to other devices | `APP_PASSWORD`, then `BIND_ADDRESS=0.0.0.0` |

After changing `.env`, run `docker compose up -d` again.

### Using AI with the plan you already have

No API key is needed. Open **Ask AI**, copy the prompt (or download `PROMPT.md`), paste it into Claude or ChatGPT, and paste the answer back. One prompt covers up to 15 words, 10 sentences and 2 pieces of free writing.

The answer is treated as untrusted. Every item is checked on its own, answers to something you have edited since are refused, a cut-off answer still yields its complete items, and nothing is saved until you have seen it and agreed. Your own text is never overwritten. You can always write definitions and judge sentences yourself instead.

**With an API key**, the words, sentences and writing you submit are sent to the Claude API, which charges for each request. The default model also needs an API organisation with 30-day data retention. To use another model, set `AI_MODEL`.

**Telegram:** create a bot with `@BotFather`, send it any message, then find your chat ID in `https://api.telegram.org/bot<token>/getUpdates`.

**Values in `.env`** are used exactly as written: no quotes, no comments on the same line. This needs Docker Compose 2.30 or newer.

**Other devices:** traffic is not encrypted by the app itself. On anything but a trusted home network, put it behind HTTPS or a private network such as Tailscale.

## How it works

Every word has a purpose, which you can change at any time:

| | Recognise | Use | Just save |
|---|---|---|---|
| Goal | Understand it when reading | Write and say it yourself | Keep it on record |
| Practice | Recall the meaning | Meaning, word, sentences, free writing | None |
| Gaps in days | 1, 3, 7, 12, 18, 30, 60, 60, 60, 120, 180, then yearly | 1, 2, 4, 7, 12, 18, 30, then monthly; every 60 once internalised | |
| New per day | 10 | 1 | |

- **First day:** you recall a word correctly twice.
- **A miss** is asked again that session and the next day, then carries on two steps lower.
- **Use words are strict.** Spelling must be exact, every key idea must be in your answer, and only your first attempt at a sentence each day counts. It must also show that you know the word and fit the situation: “He was obdurate” does not pass.
- **Sentences** start once you have recalled the meaning on two later days. There are at most 4 a day.
- **Free writing** is offered weekly. The prompt does not name your words; the app checks which ones you reached for.

A Use word is **internalised** when all of this is true:

1. You recalled its meaning three times in a row after gaps of 30 days or more.
2. You recalled the word itself in the same way.
3. You wrote three good sentences, in different situations and on different days.
4. You used it unprompted on two different days.

That takes about four and a half months at the earliest. A later miss takes the label away.

Gaps, daily numbers and the reminder time are on the Settings page.

### Why it works this way

Recalling beats rereading, spacing beats cramming, and feedback makes both work better: these are well supported by meta-analyses ([Rowland 2014](https://pubmed.ncbi.nlm.nih.gov/25150680/), [Kim & Webb 2022](https://doi.org/10.1111/lang.12479)). Understanding and producing a word are partly separate skills ([Webb 2009](https://doi.org/10.3138/cmlr.65.3.441)). Writing sentences at first sight can hurt learning a new word's form ([Barcroft 2004](https://doi.org/10.1191/0267658304sr233oa)), so they come later. The exact gaps, thresholds and definition of "internalised" are design choices, not research findings.

## Your data

Everything is in one SQLite file in the `vocab-data` Docker volume, with a copy for each of the last 14 days beside it. Those copies are on the same disk, so save one elsewhere now and then:

```bash
docker compose cp vocab:/data/backups ./vocab-backups
```

You can also export from the Settings page. `docker compose down -v` deletes the volume and all your words.

## Develop

```bash
pip install -r requirements-dev.txt
```

```bash
python -m pytest
```

`app/study.py` holds the learning rules, `app/text.py` matches words in text, `app/exchange.py` writes prompts and checks pasted answers, `app/ai.py` makes the optional Claude API calls, `app/main.py` serves the pages.
