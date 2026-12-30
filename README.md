# Vocab

A private web app for one person. It turns new words into words you understand on sight, and some of them into words you use without thinking. It also keeps a permanent catalogue of every word you save.

You run it on your own computer or server with Docker and open it in a browser, on a computer or a phone.

## Start it

You need Docker with Compose 2.30 or newer.

```bash
cp .env.example .env
```

```bash
docker compose up -d --build
```

Open <http://localhost:8000>. Every setting is optional, but do set `TIMEZONE` in `.env`: it decides when a new day starts, and the default is UTC.

## Use it

1. **Add words**, one at a time or as a list, and choose what they are for, or let AI decide.
2. **Give them definitions.** Write them yourself or use AI (see below). You do not have to do this first: when you study, the app asks for a missing one as it comes up.
3. **Study** what Today shows. Short daily sessions work best.

**Words** is your catalogue. Search it, or filter it by purpose, tag, word type (noun, phrasal verb, idiom and so on) and theme (general, technical, politics and so on). AI sets the type and up to 3 themes, and you can change them when you edit a word.

## AI

AI writes definitions and examples, classifies words by type and theme, and gives feedback on your sentences and free writing. It is optional: you can write definitions and judge your work yourself.

**With the Claude or ChatGPT plan you already have.** This is the default and needs no API key.

1. Open **Ask AI** and copy the prompt, or download it as `PROMPT.md`. One prompt covers up to 15 words, 10 sentences and 2 pieces of free writing, and classifies up to 60 words you already had.
2. Paste it into a new chat.
3. Paste the answer back, look through the preview and save what you agree with.

You do not have to wait for a batch. While studying, a typed meaning has its own **Copy prompt** button: AI tells you whether you had it, and you press the button. A sentence has one too, with a box for the answer.

The answer you paste back is treated as untrusted. Every item is checked on its own, answers to something you have edited since are refused, and a cut-off answer still yields its complete items. AI never overwrites your own text. Essay questions come from a built-in list, and rewritten sentences are saved but not checked.

**With a Claude API key.** The app asks by itself, so **Ask AI** leaves the menu and feedback comes straight away. The words, sentences and writing you submit are sent to the Claude API, which charges for each request, separately from any Claude plan. The default model needs an API organisation with 30-day data retention. To use another, set `AI_MODEL`.

## Settings in `.env`

| Setting | What it does |
|---|---|
| `TIMEZONE` | Decides when a new day starts, for example `Europe/London` |
| `APP_PASSWORD` | Asks for a password. Required before opening the app to other devices |
| `BIND_ADDRESS` | `127.0.0.1` (default) is this computer only, `0.0.0.0` is your network too |
| `PORT` | The port to open in the browser, 8000 by default |
| `ALLOWED_HOSTS` | Only without a password: extra names the app may be opened under |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | One reminder a day, only when something is due |
| `ANTHROPIC_API_KEY`, `AI_MODEL` | The paid API route described above |

Write values exactly as they are, without quotes and without comments on the same line. A password must not start with a quotation mark or contain `${`. If it contains a `$`, Docker may warn about an unset variable, which you can ignore. Then apply them:

```bash
docker compose up -d
```

Daily numbers, gaps and the reminder time are on the Settings page of the app instead.

**Telegram:** create a bot with `@BotFather`, send it any message, then find your chat ID in `https://api.telegram.org/bot<token>/getUpdates`.

### Use it on your phone

Set `APP_PASSWORD` and `BIND_ADDRESS=0.0.0.0`, then open `http://<your computer's IP address>:8000` on the same network. The computer has to be on.

The app does not encrypt its traffic. Outside a trusted home network, use a private network such as Tailscale or put the app behind HTTPS. Do not expose the port to the internet directly.

## How it works

Every word has a purpose. With **Let AI decide**, AI chooses between Recognise and Use by the standard of the [Singapore-Cambridge GCE A-Level General Paper](https://www.seab.gov.sg/gce-a-level/a-level-syllabuses-examined-for-school-candidates-2026/) (syllabus 8881): Use if a candidate aiming for the top language band should be able to write the word in an essay, Recognise if understanding it in a passage is enough. The syllabus has no word list, so this is AI's judgement. Until it has decided, you study the word as a Recognise word.

To change it, use **Move to Use**, **Move to Recognise** or **Pause reviews** (which keeps your progress) on the word's page.

| | Recognise | Use | Just save |
|---|---|---|---|
| Goal | Understand it when reading | Write and say it yourself | Keep it on record |
| Practice | Recall the meaning | Recall the meaning and the word, write sentences, free writing | None |
| Gaps in days | 1, 3, 7, 12, 18, 30, 60, 60, 60, 120, 180, 365, then every 365 | 1, 2, 4, 7, 12, 18, 30, then every 30, or every 60 once internalised | |
| New per day | 10 | 1 | |

- **First day:** you recall the meaning correctly twice in a row.
- **A miss** is asked again that session and the next day, then carries on two steps lower.
- **Daily limit:** at most 200 reviews. After a break the rest wait, and new words pause until you catch up.

Use words are strict:

- **Recalling the meaning** counts only if your answer had every key idea.
- **Recalling the word** starts once you have recalled the meaning on a later day. Spelling must be exact.
- **Sentences** start two days after you have recalled the meaning on two later days, with at most 4 a day. On a quiet day you can also write extra ones, which count too. The word must be used correctly and naturally, show that you know it, and fit the situation: “He was obdurate” does not pass. Only your first attempt for a word each day counts.
- **Free writing** is a short discursive essay, offered weekly: you weigh both sides of a question and conclude. The question does not name your words. The app shows which ones you reached for, and you confirm the ones you used correctly.

A Use word is **internalised** when all of this is true:

1. You recalled its meaning three times in a row after gaps of 30 days or more.
2. You recalled the word itself in the same way.
3. You wrote three good sentences, in different situations and on different days.
4. You used it unprompted on two different days, in free writing or in real life. Log real life on the word's page.

That takes about four and a half months if you keep to the schedule. A later miss takes the label away until you have earned it again.

### Why it works this way

Recalling beats rereading, spacing beats cramming, and feedback makes both work better: these are well supported by meta-analyses ([Rowland 2014](https://pubmed.ncbi.nlm.nih.gov/25150680/), [Kim & Webb 2022](https://doi.org/10.1111/lang.12479)). Understanding and producing a word are partly separate skills ([Webb 2009](https://doi.org/10.3138/cmlr.65.3.441)). Writing sentences at first sight can hurt learning a new word's form ([Barcroft 2004](https://doi.org/10.1191/0267658304sr233oa)), so they come later. The exact gaps, thresholds and definition of "internalised" are design choices, not research findings.

## Your data

Everything is in one SQLite file in the `vocab-data` Docker volume, with 14 daily backups beside it. Those are on the same disk, so save a copy elsewhere now and then:

```bash
docker compose cp vocab:/data/backups ./vocab-backups
```

You can also export from the Settings page. `docker compose down -v` deletes the volume, with all your words and their backups.

## Develop

With Python 3.13:

```bash
pip install -r requirements-dev.txt
```

```bash
python -m pytest
```

| File in `app/` | What it holds |
|---|---|
| `study.py` | The learning rules |
| `text.py` | Matching words in text |
| `labels.py` | The lists of word types and themes |
| `exchange.py` | Writing prompts and checking pasted answers |
| `ai.py` | The optional Claude API calls |
| `main.py` | The pages |
| `db.py`, `config.py`, `background.py` | Storage and default numbers, `.env` settings, backups and reminders |
