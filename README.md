# Article Radar

Every day hundreds of new papers appear on arXiv and in the journals of your field, and only a handful are worth
your time. **Article Radar reads them all and shows you those first.**

It collects the new papers from arXiv and from the scientific journals you follow, ranks them by how close they are
to **your** interests, and underlines the key sentence of each abstract so you can skim fast. It learns from a few
papers you like (the *seeds*) and from your 👍 / 👎 votes, and can send you the best ones every day by Telegram or
email. Everything runs on your own computer (Windows or Linux), with a small web page as the interface: no account,
no cloud, no LLM. It also works on your phone, through your own private network.

It is inspired by **[Scholar Inbox](https://www.scholar-inbox.com/)** (University of Tübingen), a free service
that recommends papers in the same spirit; see *Credits* at the end.

## Requirements
- **Windows** 10 or 11, or **Linux** (any recent distribution with a desktop; macOS should work like Linux but is
  not tested).
- [Python](https://www.python.org/downloads/) 3.9 or newer. On Windows tick "Add python.exe to PATH" when
  installing; on Ubuntu/Debian: `sudo apt install python3 python3-venv`.
- A few GB of disk for the Python packages and the language model (less on Linux, where `run.sh` installs the
  CPU-only version of torch). The first start needs the internet.

## Quick start
1. **Windows:** double-click **`run.bat`**. **Linux:** in a terminal, in this folder, run **`sh run.sh`**.
   The first time it installs what it needs (a few minutes) and opens the app in the browser.
2. A **welcome page** shows the settings the author uses, already filled in. Change what you like:
   - your arXiv categories (`quant-ph`);
   - a few **papers you like**: paste their arXiv IDs or links, 5–10 is a good start;
   - ☑ check for new papers **every day at 12:00**, also with the app closed (Windows Task Scheduler, or cron on
     Linux);
   - ☑ fetch new papers every time the app opens;
   - ☑ put an Article Radar icon on the desktop.

   Press **Start**. Nothing is set up on your system (task, icon) before that. The first download takes a few
   minutes, because it also downloads the language model, once.
3. **Vote** on the papers in **New**: 👍 Interesting or 👎 Not interested. That is all: the order improves with
   every vote, and new papers arrive by themselves.

Next time, open the app from the desktop icon (on Linux also from the applications menu), or with `run.bat` /
`run.sh`. Everything can be changed later in **Settings**.

## Everyday use
- **New**: the papers that reached the radar in the last day, best match first. **Unvoted**: the older papers you
  have not voted on yet; they wait there until you do. **⏭ Move to Unvoted** sends a paper there without a vote
  ("not now"): it does not change the ranking, and the digest leaves it out.
- **Liked**, **Discarded**, **Seeds**: what you voted and the papers you started from. **Archive**: everything stored.
- **Undo** appears for five seconds after you vote, change a vote or remove one. It restores the previous
  vote and its date. In the same list, a card that disappeared returns to its former position. Only the
  most recent vote can be undone. Your PC and phone share this history.
- When both versions are available, **arXiv** opens the preprint and **Journal** opens the published paper
  in a new tab. These links also appear in **Similar papers**. The title still opens the original source.
- You can add a seed by arXiv ID or link even when you already have the journal version. Article Radar
  reuses its local vector when the ID is linked. For a new preprint, an unambiguous matching title can
  also link the two versions unless their arXiv IDs conflict. The Seeds tab and CSV export use the stored
  paper's ID, which can start with `doi:` or `oa:`. Adding the same seed again leaves one entry.
  Use **Remove seed** in **Seeds** to keep the paper, its vote and bookmark without using it as a seed.
- **Read later** saves a paper in a separate tab and keeps it in its original list. You can also use the
  bookmark icon in **Similar papers**. Select **Saved** or **Remove** to undo a save. Saving and removing
  leave votes, ranking and digest eligibility unchanged. Voting keeps the bookmark. In **Read later**,
  choose **Recently saved** to see your latest saves first, or search and filter the full list.
- **🔍 Similar papers** finds up to ten other papers across the entire local archive, including older papers,
  seeds and papers you discarded. The number beside each result is its cosine similarity to the paper you
  opened. Closer to 1 means more similar. This uses the same vectors already loaded for ranking. It works
  offline. Each result shows your current vote or a **seed** tag. Use 👍 or 👎 to vote, or click the
  selected button again to clear your vote. **Undo** is available for five seconds, even after closing the
  dialog. Voting updates your preferences and keeps the results in similarity order. Seeds are read-only here.
- **Show more** continues the original order and match scores in **New**, **Unvoted**, **Archive**,
  **Liked**, **Discarded** and **Read later**, up to 200 papers at a time. Searches, source filters
  and sorting apply to the entire list. Votes are saved immediately. If you like another paper
  in **Similar papers** while browsing **Liked**, select **Liked** again to see it in the list.
  Click the active tab again, switch tabs, reload the page or change the search, source or sort order
  for an updated ranking. Article Radar remembers the IDs and scores of up to eight recent lists in
  memory. If a list expires, select the tab again to start fresh.
- **Fetch new** downloads the latest papers. The progress bar stops at 99% until the server confirms
  completion, then the results replace it. If the connection drops, the page retries the status check
  every three seconds. Checking progress never starts another download.
- Each tab remembers its sort order until you reload or close the page. **Read later** starts with
  your most recent saves. All other tabs start with **Best match first**. In **Liked**, **Discarded**
  and **Read later**, choose **Newest publication first** or **Oldest publication first** to sort
  by publication date. Undated papers appear last in either direction.
- Search highlights the exact phrase in titles, abstracts and author names in the open tab.
  Characters such as `%` and `_` are literal. When the abstract matches, its preview shows the
  first match in context. **Show all** reveals the full abstract with all matches highlighted.
- In every abstract the **key sentence**, the one that says what the paper does ("We present…", "Here we
  report…"), is underlined, to skim faster.
- **Low matches** defaults to 5 out of 100. Until you have a seed or liked paper ready for ranking,
  **New** shows recent arrivals regardless of score. A dash means there is no personalized score yet.
  Once the first positive example is ready, papers below your threshold wait in **Unvoted**. Set it
  to 0 to keep all recent arrivals in **New**. The digest always uses the configured threshold.

When you close the browser window the app quits by itself (a download in progress is finished first).

## Settings
| Setting | What it does | Default |
|---|---|---|
| Categories | the arXiv categories to follow | `quant-ph` |
| Journals | the journals to follow, through [OpenAlex](https://openalex.org); search and add them in Settings | a list of physics and optics journals |
| Seeds | papers you like: paste arXiv IDs or links | (from the welcome page) |
| Daily automatic fetch | a scheduled task (Windows Task Scheduler, or cron on Linux) that fetches every day, even with the app closed; if the PC was off, it runs when it is on again | every day at 12:00 |
| When the app starts | run Fetch new every time the app opens | on |
| New tab | how many days a paper stays in New | 1 |
| Low matches | below this score a paper goes to Unvoted | 5 |
| Digest | the best new papers by Telegram and/or email, after the daily fetch | on, 5 papers a day (starts once a channel is set up) |
| Desktop icon | makes the desktop icon again, e.g. if you deleted it | |
| Phone | the radar on your phone, see below | off |
| Backfill | downloads older papers (1–36 months) into the archive; safe to repeat | |
| OpenAlex API key | optional and free (openalex.org/settings/api): 10 times more journal requests per day | |

### Digest by Telegram or email
On Windows, if the existing scheduled task launches up to an hour before the time saved
in **Settings**, the windowless launcher waits until that time. Manual downloads remain
available while it waits. **Save settings** updates the time of an installed task.

The digest is sent after the daily automatic fetch, once every N days. It shows the match score, source, date,
linked title and authors. Papers you voted on, seeds, papers moved to Unvoted by hand and previously sent papers
are left out. Your low-match filter and **minimum match** apply to every pick.

**Four matches and one similar paper.** Once the classifier is active, the default five-paper digest keeps the
four best matches. The last slot goes to the remaining eligible paper most similar to your seeds and liked papers.
It is marked **Similar to your favorites** in email and Telegram. Its displayed number is still the classifier's
match score. This changes only the digest. For other sizes above one, the same rule applies to the last slot.
Before the classifier is active, for a single paper, or when all eligible papers fit, the usual match order applies.

- **Telegram:** create a bot with @BotFather, paste its token, write any message to the bot, press *Detect chat id*.
- **Email:** your provider's SMTP server (for Gmail: `smtp.gmail.com`, 587, STARTTLS, with an "app password").
- **Send a test digest now** tries your settings. Untick a channel to pause it and keep its settings.

### On the phone
The radar keeps running on this PC and the phone opens its page through **Tailscale**, a free private network that
links only your own devices (nothing is opened to the internet).
1. Settings > Phone: tick **Keep Article Radar running in the background**. It then starts when you sign in, with an
   orange radar icon next to the clock and keeps running when you close the browser.
   Clicking the icon or choosing **Open Article Radar** opens the page and starts **Fetch new**
   in the background. An active download continues without starting another one. This works even
   with fetching at startup turned off. Refreshing a browser tab does not trigger a download.
   Right-click the icon and choose **Restart** to load updated code. It waits for the current in-app
   download and pending saves, then starts the app again with the same startup settings. Refresh any
   open tabs to see changes to the page. **Quit** stops the app until you open it or sign in again.
   No administrator rights needed. (On Linux the icon needs a system tray: on GNOME, the
   *AppIndicator* extension; without it the server runs all the same.)
   The icon turns **red** while something needs a look: the last download failed, the last automatic fetch wrote an
   error in `data/auto_fetch.log`, or arXiv denied access for a while (HTTP 403). Hover over it to read what; it is
   orange again as soon as a fetch works.
2. Install Tailscale ([tailscale.com/download](https://tailscale.com/download)) on the PC and on the phone, signed in
   with the same account. In the Tailscale admin console (DNS page) switch on **MagicDNS** and **HTTPS certificates**.
   On Linux, also run once `sudo tailscale set --operator=$USER`, so that the app may share the page.
3. Settings > Phone: tick **Share it on my phone**. The address appears there, like
   `https://your-pc.your-tailnet.ts.net:8443` (port 8443, so that the plain address stays free for another app).
4. On the phone open that address in Chrome, then menu > **Add to Home screen**: Article Radar gets its own icon and
   a layout for the small screen.

The PC must be on. PC and phone share one radar: a vote on one counts on the other too. After an update of the
app, quit it from the icon and start it again, so that the server loads the new version.

## How it works
1. **Download.** Fetch new gets the recent papers from arXiv (your categories) and from your journals (OpenAlex).
   Missing abstracts are looked up on Semantic Scholar and arXiv. A journal paper and its arXiv preprint become one
   entry.
2. **Embedding.** Title and abstract of every paper become one vector of 384 numbers, with a small sentence-embedding
   model that runs on your computer (`BAAI/bge-small-en-v1.5`, through sentence-transformers). Papers on similar
   topics get similar vectors. A paper without abstract is embedded from its title.
3. **Learning what you like.** The positive examples are your seeds and your 👍; the negative ones your 👎 (a seed you
   discard counts as negative). Scores (0–100) are kept in memory and reused across tabs, searches and the
   digest within each running process. Changing votes, seeds, paper IDs or embeddings invalidates the scores,
   including changes from a restore or a scheduled download. The next list uses the updated ranking.
   There are two stages:
   - **At the start: similarity.** The average vector of your positive examples is your "interest profile"; every
     paper is scored by its cosine similarity to it (scaled to 0–100). Your 👎 are kept but not used yet: with few
     examples, subtracting them made the ranking worse.
   - **From 120 examples on (at least 5 👍 and 5 👎): a classifier.** A logistic regression (scikit-learn, classes
     balanced, C = 10) is trained on the vectors of all your positive and negative examples, and the score is its
     probability that you like the paper. Now your 👎 matter too: it learns what you do *not* want, not only what you do.

   The switch point and the settings come from a benchmark on the rating histories of 80 real Scholar Inbox users:
   with fewer examples a classifier learns noise and ranks worse than plain similarity. The approach (text embeddings
   plus a simple per-user classifier on your ratings) follows the one Scholar Inbox describes in its paper; the
   embedding model is a smaller one, to run fast on a laptop.
4. **Key sentence.** A small classifier learns the role of each sentence of an abstract (task, problem, idea, result)
   from the sentences labelled by Scholar Inbox, and the most likely "idea" is underlined. It runs in the background,
   about 4 abstracts per second; without network it falls back on phrases like "we present / here we".

What leaves your computer: the requests for papers to arXiv, OpenAlex and Semantic Scholar (for a seed, its arXiv ID,
to download it); once, at the first start, the download of the model (Hugging Face) and of the Scholar Inbox sentence
data (GitHub); and the digest, if you set one up, to Telegram or your email server. Your votes and your interest
profile never leave your computer.

## Your data
Everything lives in `data/` (not in the repository):

| File | What it is |
|---|---|
| `papers.db` | all papers, embeddings, votes, seeds and Read later bookmarks (paper IDs only) |
| `journals.csv` | the journals to follow (`enabled`, `name`, `id`, `days`), editable by hand |
| `abstract_sentences.csv`, `highlighter.pkl` | the Scholar Inbox sentence data and the classifier for the key sentence |
| `auto_fetch.log` | one line per automatic fetch (and digest) |
| `backups/radar-*.zip` | up to three compressed local copies of your reading profile |

**CSV export.** On this PC, choose a list under **Settings → Export CSV** and download a copy of your votes,
seeds, Read later list or journals. Votes and seeds are saved directly in SQLite. Older copies of
`data/feedback.csv` and `data/seeds.csv` stay untouched. Editing or deleting those files no longer changes
the database. The journals list still uses `journals.csv` as its settings file.

**Local backups.** Article Radar checks for a backup at startup, every hour while running and before a scheduled
fetch. The hourly check works even with automatic downloads disabled. Once you have a reading history, the app
creates a local ZIP if there is no backup or the latest is at least seven days old. It verifies the ZIP before
rotating older copies. Votes and seeds with dates, titles and identifiers, Read later, journals, deferred papers and
digest history are included. Archives contain personal data in plain JSON inside the ZIP. Keep them private.
Article Radar never uploads them. A backup on the same drive cannot protect against loss of that drive.

**Restore.** On this PC, open Settings → Local backups, choose the date and confirm. The restore replaces
the saved preferences and history and keeps the existing paper cache. Older backups made before Read later
leave your current bookmarks in place. Before replacing a changed journal list, the app saves a
recovery copy even when you have no reading history. It stays among the three most recent backups
even if the PC clock moves backwards. If cleanup fails after a successful restore, a warning
identifies that separate issue. Select the tab again on other devices to refresh the ranking
before loading more papers. If you have lost the database, put your ZIP in
`data/backups/` under its original name. Restoring needs no internet connection. Missing papers initially
show their saved titles. Fetch new and Backfill can recover details from the sources where available.
Abstracts, embeddings, credentials and application settings are excluded.

If **Fetch new** cannot reach any source, Article Radar uses the model already on this computer
to prepare missing scores from saved titles and any available abstracts. Title-only scores may
change when the full details arrive. If the model is missing, run **Fetch new** once online.
Offline recovery keeps completed batches, leaves the download due for retry and skips the digest.

New backups use BZIP2 compression inside the ZIP when Python supports it. Restore the ZIP directly in
Article Radar. Some desktop archive tools cannot unpack this compression method. Earlier ZIPs still work.

Running `backup_data.bat` on Windows or `python csv_export.py` on Linux exports fresh CSVs to
`databackup/` on request. For recovery, use the weekly ZIP, which includes dates and digest history.

**Settings on multiple devices.** Reopen **Settings** to refresh the schedule and any fields you
have left untouched. Saving sends only edited fields. If someone changed the same field on
another device, select **Use saved value** or **Keep my edit**, then save again. The review
hides passwords, tokens and API keys. The server checks the field again before writing.
The schedule is applied separately, so canceling a Windows prompt keeps your other saved edits.

**Saving settings.** If you edit a setting while a save is in progress, the form keeps your
latest edits and shows a reminder beside **Save settings**. Press it again to save those edits.
A **Backfill** already started uses the settings submitted when you clicked it.

Opening **Settings** refreshes the journal list unless you have unsaved journal edits.
It keeps other fields as you left them and does not start a download.
Article Radar sends the journal list only if you changed it on this page.
When two devices edit the list, **Save settings** and **Backfill** combine independent edits.
For example, one device can add a journal while the other disables a different one. If both
change the same field differently, or one removes a journal the other edited, choose the
version to keep. Canceling keeps your draft and leaves the saved settings unchanged.
**Reload from file** replaces the list on this page with the saved list.

You can edit journals during a download. The current download finishes with the list it started
with. Article Radar saves OpenAlex IDs and look-back days only for journals whose entries are
still unchanged. The next download uses your updated list.

Article Radar checks the form before saving. It writes and syncs each new file beside its destination.
When both files change, it prepares a rollback copy of the previous journal list before replacing
either file. If replacing `config.json` fails, it restores `data/journals.csv`. Each replacement is
atomic. A power loss between replacements can leave the new journal list alongside the previous
settings. If a save fails, your edits stay in the form. Close any programs holding the files open,
check disk space and permissions, then press **Save settings** again.

`config.json` holds your settings, keys and passwords. It, temporary settings files and `data/`
are in `.gitignore`. **Never commit them.**

## Details
<details><summary>How far back each journal is searched (<code>days</code> in journals.csv)</summary>

arXiv announces a paper at most about 4 days after it was submitted, so every download looks back at least 5 days.

For journals the delay is the one of OpenAlex, which creates the record of a paper some time after its publication
date: PRL, PRA or Nature are there within a day or two, while journals that date papers by issue (the 1st of the
month) can be added up to a month later. With one general window about 10% of the journal papers were missed, so each
journal has its own look-back, in the `days` column of `journals.csv`:
- **It is measured automatically** the first time a journal is downloaded: a random sample of up to 200 of its papers
  published 270 to 40 days ago, the delay that covers 99% of them **plus 1 day**, between 5 and 120 days (30 days for
  a journal with fewer than 25 papers). On papers not used for the measure, these windows catch 99.9% of the papers.
- **No extra margin for holidays**: tested on Christmas 2025, Easter and August, a longer window recovers nothing. The
  few papers missed at Christmas are dated *1 January* and created by OpenAlex months later: press **Backfill** in
  March or April to bring them back.
- Clear the cell to measure again, or type your own number. Journals that OpenAlex fills in months late and in blocks
  (IEEE Transactions on Quantum Engineering...) need a **Backfill** now and then.
</details>

<details><summary>Fast every day, deep once a week</summary>

- **Every download** is short: arXiv 5 days, each journal its own `days` (about 60 OpenAlex requests, half a minute).
- **Missed days are caught up**: if a download fails or does not run (PC off), the next one adds the missed days, up
  to 60 (`data/download_state.json`); for longer breaks use Backfill.
- A scheduled download counts as successful when arXiv or at least one journal completes its check, even
  with no new papers. When every check fails, the app reports an error, keeps the previous successful
  dates and leaves the digest due. Papers received before an interruption stay in the archive.
- **Once a week the automatic task does a deep pass**: every journal 200 days back and arXiv 14 days (about 300
  OpenAlex requests, 3-5 minutes, in the scheduled task so you do not wait for it).
- Manual, startup and scheduled downloads, first-time setup, Backfill and seed imports share an operating
  system lock. Only one can run at a time. If another download is running, the app keeps your entries on
  screen. Retry when it finishes. Setup and Backfill wait for your retry before saving any changes. You can
  still read, search, vote and save papers. A skipped automatic run leaves the last run date unchanged
  and sends no digest. Background searches for missing abstracts use a separate lock so the
  daily download can still start. Restoring a backup requires both locks.
- The files `data/download.lock` and `data/abstracts.lock` stay in place. Windows and Linux release
  the locks when the work finishes or the process exits, even after a crash. Leave both files in place.
</details>

<details><summary>The daily task by hand</summary>

The welcome page and Settings > *Install / update daily task* create a scheduled task that runs `fetch_now.py`.

Once installed, change the time in **Settings** and click **Save settings**. Saving a time when
there is no task just stores the preference. Use **Install / update daily task** to enable it.

**Windows** uses Task Scheduler. During setup or when installing, changing or removing a task,
Article Radar first tries with your usual permissions. If Windows needs approval, confirm the
prompt on this PC. A phone or background job cannot open the prompt. Canceling a time change
in Settings keeps the previous time. The app and scheduled downloads run as your usual user.
The optional command-line tools are `install_daily_task.bat 08:30` and `remove_daily_task.bat`.
Failed installations are logged in `data/task_install.log`.

**Linux:** two lines in your crontab (`crontab -l` shows them, both ending with `# Article Radar daily fetch`): one
every day at the chosen time, and one at the start of the computer that fetches only if today's run was missed
(`fetch_now.py --if-missed`). Your other cron lines are never touched. cron must be installed and running (on
Ubuntu/Debian it is; otherwise `sudo apt install cron`). cron does not run while the laptop sleeps: the next run then
catches up the missed days by itself.
</details>

<details><summary>Python environment</summary>

`run.bat` uses `C:\arxiv-radar-venv` to keep long torch paths within Windows path limits.
`run.sh` uses `~/.article-radar-venv` and installs the smaller CPU-only version of torch on Linux.

The launchers check dependencies on the first run and save the result in
`.article-radar-requirements` inside the virtual environment. Later launches skip pip when
`requirements.txt` and the environment are unchanged. If a library is missing or installation
was interrupted, run the launcher again to repair the environment. This may need internet access.

The desktop icon and **Restart** start the app directly. After an update that changes
`requirements.txt`, run `run.bat` or `sh run.sh` once. To keep the app running after closing
the browser without setting up phone access, set `"quit_on_close": false` in `config.json`.
</details>

## Credits
Article Radar is an independent project, inspired by **[Scholar Inbox](https://www.scholar-inbox.com/)**, the paper
recommendation platform of Andreas Geiger's group at the University of Tübingen. Its ideas (content-based ranking from
your ratings, the digest, the underlined key sentence) are re-implemented here from the paper and the public data; no
Scholar Inbox code is used, as it is not published. **Many thanks to the Scholar Inbox team** for the idea, for
describing it so clearly, and for publishing their data: without it this project would rank worse and would not
underline anything. If Article Radar is useful in your work, please cite their paper:

> Markus Flicke, Glenn Angrabeit, Madhav Iyengar, Vitalii Protsenko, Illia Shakun, Jovan Cicvaric, Bora Kargi,
> Haoyu He, Lukas Schuler, Lewin Scholz, Kavyanjali Agnihotri, Yong Cao, Andreas Geiger.
> **Scholar Inbox: Personalized Paper Recommendations for Scientists.** In *Proceedings of the 63rd Annual Meeting
> of the Association for Computational Linguistics (Volume 3: System Demonstrations)*, pages 307–317, Vienna, Austria,
> 2025. [ACL Anthology](https://aclanthology.org/2025.acl-demo.30/) · [arXiv:2504.08385](https://arxiv.org/abs/2504.08385)

```bibtex
@inproceedings{flicke2025scholarinbox,
  title     = {Scholar Inbox: Personalized Paper Recommendations for Scientists},
  author    = {Flicke, Markus and Angrabeit, Glenn and Iyengar, Madhav and Protsenko, Vitalii and Shakun, Illia and
               Cicvaric, Jovan and Kargi, Bora and He, Haoyu and Schuler, Lukas and Scholz, Lewin and
               Agnihotri, Kavyanjali and Cao, Yong and Geiger, Andreas},
  booktitle = {Proceedings of the 63rd Annual Meeting of the Association for Computational Linguistics (Volume 3: System Demonstrations)},
  pages     = {307--317},
  address   = {Vienna, Austria},
  publisher = {Association for Computational Linguistics},
  year      = {2025},
  url       = {https://aclanthology.org/2025.acl-demo.30/},
  eprint    = {2504.08385},
  archivePrefix = {arXiv}
}
```

**Data used** (downloaded at run time, not in this repository):
[avg-dev/scholar_inbox_datasets](https://github.com/avg-dev/scholar_inbox_datasets), licence **CC BY-NC-ND 4.0**.
The rating histories were used once, offline, to choose when the classifier takes over; `abstract_sentences.csv`
(2538 labelled sentences) trains the key-sentence classifier on your PC. Because of the licence neither the data nor
the trained classifier are distributed here.

**Also built on**, with thanks:
- **arXiv**: thank you to arXiv for use of its open access interoperability ([arXiv API](https://info.arxiv.org/help/api/)).
  Article Radar is not affiliated with or endorsed by arXiv.
- **[OpenAlex](https://openalex.org)**, the open index of scholarly works, for the journal papers: J. Priem,
  H. Piwowar, R. Orr, *OpenAlex: A fully-open index of scholarly works, authors, venues, institutions, and concepts*,
  [arXiv:2205.01833](https://arxiv.org/abs/2205.01833) (2022).
- **[Semantic Scholar](https://www.semanticscholar.org)** (Allen Institute for AI), for the missing abstracts.
- The embedding model **[BAAI/bge-small-en-v1.5](https://huggingface.co/BAAI/bge-small-en-v1.5)**: S. Xiao, Z. Liu,
  P. Zhang, N. Muennighoff, D. Lian, J.-Y. Nie, *C-Pack: Packed Resources For General Chinese Embeddings*, SIGIR 2024,
  [arXiv:2309.07597](https://arxiv.org/abs/2309.07597).
- **[sentence-transformers](https://www.sbert.net)**: N. Reimers, I. Gurevych, *Sentence-BERT: Sentence Embeddings
  using Siamese BERT-Networks*, EMNLP 2019, [arXiv:1908.10084](https://arxiv.org/abs/1908.10084).
- [Flask](https://flask.palletsprojects.com), [scikit-learn](https://scikit-learn.org), [PyTorch](https://pytorch.org),
  [pystray](https://github.com/moses-palmer/pystray), and [Tailscale](https://tailscale.com) for the phone.

## License
Article Radar is free software: you can redistribute it and/or modify it under the terms of the
**GNU General Public License, version 3** (see [`LICENSE`](LICENSE)). It comes with no warranty.

The licence covers this code only. The Scholar Inbox data keep their own licence (CC BY-NC-ND 4.0, see *Credits*)
and are not part of the repository: the app downloads them from their source for the underlined key sentence. That
licence allows **non-commercial use only**, so it applies to you too if you use Article Radar for commercial
purposes: the rest of the app (GPL) does not have this limit.
