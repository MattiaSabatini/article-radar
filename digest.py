"""Digest of the best-ranked new papers, sent by email and/or Telegram (modelled on the Scholar Inbox digest).

It is sent right after the daily automatic fetch (fetch_now.py, run by the Windows task), but only when
the chosen number of days has passed since the last one. Once the classifier is active, the last slot
goes to the remaining paper most similar to your seeds and likes. All slots use the same eligibility
filters and minimum match score.
"""
from __future__ import annotations

import html
import json
import smtplib
import ssl
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import formatdate, make_msgid

import db
import rank

TELEGRAM_API = "https://api.telegram.org"
APP_URL = "http://127.0.0.1:5000"      # works only while the app is running
TELEGRAM_LIMIT = 3900                  # Telegram refuses messages over 4096 characters
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August",
          "September", "October", "November", "December"]


# ---- which papers, and when -----------------------------------------------------------------

def _state_file():
    return db.DB_PATH.parent / "digest_state.json"


def last_sent() -> date | None:
    try:
        return date.fromisoformat(json.loads(_state_file().read_text(encoding="utf-8")).get("last_sent", ""))
    except (OSError, ValueError):
        return None


def due(cfg: dict, today: date | None = None) -> bool:
    """Enabled, an email or a Telegram chat set up, and the chosen number of days has passed since the last digest.
    (On by default: until a channel is set up there is nothing to do, and no error in the log.)"""
    if not cfg.get("digest_enabled") or not (email_ready(cfg) or telegram_ready(cfg)):
        return False
    last = last_sent()
    return last is None or ((today or date.today()) - last).days >= max(1, int(cfg["digest_every_days"]))


def min_score(cfg: dict) -> int:
    return max(0, min(100, int(cfg.get("digest_min_score") or 0)))


def _select(good: list[dict], similarities: dict[str, float], limit: int) -> list[dict]:
    """Keep the first N-1 matches and choose the last from the rest of the eligible list."""
    if not similarities or limit == 1 or len(good) <= limit:
        return good[:limit]
    top = good[:limit - 1]
    extra = max(good[limit - 1:], key=lambda p: (similarities.get(p["id"], -1), p["published"]))
    return top + [{**extra, "similarity_pick": True}]


def pick_papers(cfg: dict, now: datetime | None = None, include_sent: bool = False) -> tuple[list[dict], int]:
    """Return up to N recommendations and the candidate count before the digest minimum."""
    now = now or datetime.now(timezone.utc)
    every = max(1, int(cfg["digest_every_days"]))
    iso = lambda days: (now - timedelta(days=days)).isoformat()
    scores, similarities = rank.digest_scores()
    skip_sent = "" if include_sent else "AND d.paper_id IS NULL"
    with db.db() as c:
        rows = c.execute(
            "SELECT p.id, p.title, p.authors, p.published, p.url, p.journal, p.source FROM papers p "
            "LEFT JOIN votes v ON v.paper_id=p.id LEFT JOIN seeds s ON s.paper_id=p.id "
            "LEFT JOIN digest_sent d ON d.paper_id=p.id "
            # p.later: moved to Unvoted by hand ("not now"), so not sent either
            f"WHERE v.paper_id IS NULL AND s.paper_id IS NULL AND p.later IS NULL {skip_sent} AND p.embedding IS NOT NULL "
            # "added": when the paper reached the radar (arXiv announces papers after they are submitted);
            # the 60-day limit on the publication date keeps old papers out, like the New tab does
            "AND ((p.source='arxiv' AND p.added>=?) OR (p.source='journal' AND p.added>=?)) AND p.published>=?",
            # a window at least as long as the interval (and 2 days for arXiv: weekends, missed days)
            (iso(max(every, int(cfg["days_back"]), 2)), iso(max(every, int(cfg["journals_days_back"]))), iso(60)),
        ).fetchall()
    low = rank.hide_below(cfg)  # what is hidden in the app is never sent either
    items = [{**dict(r), "score": int(round(scores.get(r["id"], 0.0)))} for r in rows if scores.get(r["id"], 0.0) >= low]
    items.sort(key=lambda p: (p["score"], p["published"]), reverse=True)
    minimum = min_score(cfg)
    good = [p for p in items if p["score"] >= minimum]
    return _select(good, similarities, max(1, int(cfg["digest_top_n"]))), len(items)


def mark_sent(papers: list[dict], today: date | None = None) -> None:
    with db.db() as c:
        c.executemany("INSERT OR IGNORE INTO digest_sent(paper_id, sent_on) VALUES(?,?)",
                      [(p["id"], (today or date.today()).isoformat()) for p in papers])
    _state_file().parent.mkdir(exist_ok=True)
    _state_file().write_text(json.dumps({"last_sent": (today or date.today()).isoformat()}), encoding="utf-8")


# ---- what is written (same layout as the Scholar Inbox email) ------------------------------------

def short_authors(authors: str) -> str:
    """First nine authors, then "...", then the last one."""
    names = [a.strip() for a in (authors or "").split(",") if a.strip()]
    return ", ".join(names) if len(names) <= 10 else ", ".join(names[:9]) + ", ..., " + names[-1]


def source_label(p: dict) -> str:
    """Source and date, plus the reason for the last pick when selected by similarity."""
    d = date.fromisoformat(p["published"][:10])
    label = f"{p.get('journal') or 'arXiv'} {d.year} ({MONTHS[d.month - 1]} {d.day})"
    return label + " · Similar to your favorites" if p.get("similarity_pick") else label


GREETING = "Hello,"


def _day(today: date) -> str:
    return f"{today.day:02d} {MONTHS[today.month - 1][:3]} {today.year}"


def render_email(papers: list[dict], total: int, cfg: dict, today: date | None = None) -> tuple[str, str, str]:
    """(subject, plain text, html)"""
    today = today or date.today()
    subject = f"📣 Article Radar Digest {today.day:02d}/{today.month:02d}"
    headline = f"We found {len(papers)} papers relevant to you (of {total} new)."
    text = [f"Article Radar Digest", _day(today), "", headline, "", GREETING, "",
            "Here are the most relevant papers for you:", ""]
    rows = []
    for p in papers:
        text += [f"{p['score']:>3}  {source_label(p)}", f"     {p['title']}", f"     {short_authors(p['authors'])}",
                 f"     {p['url']}", ""]
        rows.append(
            "<tr>"
            f"<td style='padding:10px 14px 10px 0;vertical-align:top;font-size:22px;font-weight:700;color:#2f5fd0;width:44px'>{p['score']}</td>"
            "<td style='padding:10px 0;border-bottom:1px solid #e1e4e9'>"
            f"<div style='font-size:12px;color:#6a7280'>{html.escape(source_label(p))}</div>"
            f"<div style='font-size:16px;font-weight:600;margin:2px 0'><a href='{html.escape(p['url'], quote=True)}' "
            f"style='color:#1c2026;text-decoration:none'>{html.escape(p['title'])}</a></div>"
            f"<div style='font-size:13px;color:#6a7280'>{html.escape(short_authors(p['authors']))}</div>"
            "</td></tr>")
    text += [f"Open Article Radar to vote (works while the app is running): {APP_URL}", "",
             "You receive this because the digest is switched on in Article Radar > Settings.",
             "To stop it, switch it off there."]
    body = (
        "<div style=\"font-family:system-ui,'Segoe UI',Arial,sans-serif;max-width:640px;margin:auto;color:#1c2026\">"
        "<h2 style='margin:0 0 2px'>Article Radar Digest</h2>"
        f"<div style='color:#6a7280;margin-bottom:14px'>{_day(today)}</div>"
        f"<p style='font-size:15px'>{html.escape(headline)}</p>"
        f"<p><a href='{APP_URL}' style='display:inline-block;background:#2f5fd0;color:#fff;padding:8px 16px;"
        "border-radius:8px;text-decoration:none'>Open Article Radar</a> "
        "<span style='font-size:12px;color:#6a7280'>(works while the app is running)</span></p>"
        f"<p>{html.escape(GREETING)}<br>Here are the most relevant papers for you:</p>"
        f"<table style='border-collapse:collapse;width:100%'>{''.join(rows)}</table>"
        "<p style='font-size:12px;color:#6a7280;margin-top:18px'>You receive this because the digest is switched on "
        "in Article Radar &gt; Settings. To stop it, switch it off there.</p></div>")
    return subject, "\n".join(text), body


def render_telegram(papers: list[dict], total: int, cfg: dict, today: date | None = None) -> list[str]:
    """One or more HTML messages, each under Telegram's size limit."""
    today = today or date.today()
    head = (f"📣 <b>Article Radar Digest</b> · {_day(today)}\n"
            f"{len(papers)} papers relevant to you (of {total} new)\n{html.escape(GREETING)}")
    blocks = [f"<b>{p['score']}</b> · {html.escape(source_label(p))}\n"
              f"<a href=\"{html.escape(p['url'], quote=True)}\">{html.escape(p['title'])}</a>\n"
              f"{html.escape(short_authors(p['authors']))}" for p in papers]
    messages, current = [], head
    for b in blocks:
        if len(current) + len(b) + 2 > TELEGRAM_LIMIT and current != head:
            messages.append(current)
            current = ""
        current = f"{current}\n\n{b}" if current else b
    messages.append(current)
    return messages


# ---- sending -----------------------------------------------------------------------------------

# each channel can be switched off without losing its settings (email_enabled / telegram_enabled)
def email_ready(cfg: dict) -> bool:
    return bool(cfg.get("email_enabled", True) and cfg.get("smtp_host") and cfg.get("email_to"))


def telegram_ready(cfg: dict) -> bool:
    return bool(cfg.get("telegram_enabled", True) and cfg.get("telegram_token") and cfg.get("telegram_chat_id"))


def send_email(cfg: dict, subject: str, text: str, html_body: str) -> None:
    msg = EmailMessage()
    msg["Subject"], msg["To"] = subject, cfg["email_to"]
    msg["From"] = cfg.get("smtp_user") or cfg["email_to"]
    msg["Date"], msg["Message-ID"] = formatdate(localtime=True), make_msgid()
    msg.set_content(text)
    msg.add_alternative(html_body, subtype="html")
    host, port, security = cfg["smtp_host"], int(cfg["smtp_port"]), cfg.get("smtp_security", "starttls")
    if security == "ssl":
        smtp = smtplib.SMTP_SSL(host, port, context=ssl.create_default_context(), timeout=30)
    else:
        smtp = smtplib.SMTP(host, port, timeout=30)
    with smtp:
        if security == "starttls":
            smtp.starttls(context=ssl.create_default_context())
        if cfg.get("smtp_user"):
            smtp.login(cfg["smtp_user"], cfg.get("smtp_password", ""))
        smtp.send_message(msg)


def _telegram(method: str, token: str, payload: dict | None = None) -> dict:
    """Call the Telegram Bot API. The token never appears in error messages."""
    req = urllib.request.Request(f"{TELEGRAM_API}/bot{token}/{method}", data=json.dumps(payload or {}).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        data = json.load(urllib.request.urlopen(req, timeout=30))
    except urllib.error.HTTPError as e:
        try:
            detail = json.load(e).get("description", "")
        except ValueError:
            detail = ""
        raise RuntimeError(f"Telegram refused the request (HTTP {e.code}) {detail}".strip()) from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise RuntimeError(f"Could not reach Telegram: {type(e).__name__}") from None
    if not data.get("ok"):
        raise RuntimeError(f"Telegram said: {data.get('description', 'unknown error')}")
    return data


def send_telegram(cfg: dict, messages: list[str]) -> None:
    for m in messages:
        _telegram("sendMessage", cfg["telegram_token"],
                  {"chat_id": cfg["telegram_chat_id"], "text": m, "parse_mode": "HTML",
                   "disable_web_page_preview": True})


def detect_chat_ids(token: str) -> list[dict]:
    """Chats that wrote to the bot recently (write anything to your bot first, then call this)."""
    seen = {}
    for u in _telegram("getUpdates", token).get("result", []):
        chat = (u.get("message") or u.get("channel_post") or {}).get("chat")
        if chat:
            seen[chat["id"]] = chat.get("title") or " ".join(filter(None, [chat.get("first_name"), chat.get("last_name")])) \
                or chat.get("username") or str(chat["id"])
    return [{"id": str(i), "name": n} for i, n in seen.items()]


def send_digest(cfg: dict, test: bool = False, today: date | None = None) -> str | None:
    """Send the digest on every configured channel. Returns a one-line report, or None if there is nothing to send.

    A test digest uses the best papers even if they were already sent, and does not change what counts as sent.
    """
    channels = [n for n, ready in (("email", email_ready(cfg)), ("Telegram", telegram_ready(cfg))) if ready]
    if not channels:
        raise RuntimeError("No channel to send the digest on: set up an email or a Telegram chat, and tick it (Settings > Digest).")
    papers, total = pick_papers(cfg, include_sent=test)
    if not papers:
        return None
    done, errors = [], []
    for name in channels:
        try:
            if name == "email":
                send_email(cfg, *render_email(papers, total, cfg, today))
            else:
                send_telegram(cfg, render_telegram(papers, total, cfg, today))
            done.append(name)
        except Exception as e:  # one channel failing must not stop the other
            errors.append(f"{name}: {e}")
    if not done:
        raise RuntimeError("; ".join(errors))
    if not test:
        mark_sent(papers, today)
    report = f"{'Test digest' if test else 'Digest'} of {len(papers)} papers (of {total}) sent by {' and '.join(done)}"
    return report + (f". Failed: {'; '.join(errors)}" if errors else "")


def maybe_send(cfg: dict, today: date | None = None) -> str | None:
    """Called after the daily fetch: sends the digest if it is enabled and due."""
    if not due(cfg, today):
        return None
    return send_digest(cfg, today=today) or (
        f"Digest due, but no new paper has a match of at least {min_score(cfg)}" if min_score(cfg)
        else "Digest due, but there are no new papers to send")
