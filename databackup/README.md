# Data backup

This folder is a copy of the three files that hold your progress in Article Radar:

| File | What it holds |
|---|---|
| `seeds.csv` | your seed papers |
| `feedback.csv` | all your votes (`1` = liked, `-1` = discarded) |
| `journals.csv` | the journals you follow (`enabled` 1/0) |

These files are personal (they show what you like to read): keep them on a cloud drive, a USB stick or in a
**private** repository, never in a public one. In this repository `.gitignore` leaves them out on purpose.

## Update the backup
Double-click `backup_data.bat` in the main folder. It copies the three files from `data/` into this folder;
then copy the folder somewhere safe. (In a private repository of your own you can commit them instead: remove the
`databackup/*.csv` line from `.gitignore` there.)

## Restore (new computer, or after something went wrong)
1. Clone the repository and run `run.bat` once, so that the app is installed, then close it.
2. Copy `seeds.csv`, `feedback.csv` and `journals.csv` from this folder into the `data/` folder
   (create `data/` if it does not exist). Replace the files that are there.
3. Start the app again (`run.bat`). It reads the three files and downloads again the papers they list
   (arXiv ids), then computes their embeddings. This takes a few minutes the first time.
4. Press **Fetch new**. Papers from journals (ids starting with `doi:`) come back when they are fetched
   or backfilled again: press **Backfill** in Settings to bring back older ones. Your votes on them are
   kept in `feedback.csv` and apply as soon as the paper is downloaded.

## What is not in the backup, and why
- `config.json`: it holds your OpenAlex key, email password and Telegram token. Never upload it.
  Write down your settings (categories, days, daily time, digest) or keep a private copy of the file.
- `papers.db`: the cache of every stored paper, abstract and embedding. It is large and changes at every fetch.
  Without it you lose only the papers you never voted on (Fetch and Backfill bring most of them back) and the
  record of which papers a digest already sent, so the next digest may repeat some of them.
