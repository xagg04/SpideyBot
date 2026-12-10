"""Discord market news bot for NQ, ES, Dow and gold. Needs only Python 3.9+."""
import json, os, re, sys, time, urllib.error, urllib.parse, urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

# ---------- Settings you can change ----------
MORNING_HOUR = 7          # daily report list, your computer's clock
WARN_MINUTES = 15         # warning before each report
CHECK_SECONDS = 180       # how often to check for headlines
MAX_PER_CHECK = 5         # most headlines posted per check
SEARCHES = [
    '("Federal Reserve" OR FOMC OR "Fed Chair" OR CPI OR PPI OR "jobs report" OR "jobless claims" OR GDP)',
    '(tariffs OR sanctions OR "military strike" OR war OR OPEC OR "oil prices" OR "Treasury yields" OR shutdown)',
    '(Nasdaq OR "S&P 500" OR "Dow Jones" OR "gold prices" OR Nvidia OR Apple OR Microsoft OR Amazon OR Broadcom)',
]
SITES = "(site:reuters.com OR site:cnbc.com OR site:apnews.com)"
# ---------------------------------------------

HERE = os.path.dirname(os.path.abspath(__file__))
HOOK_FILE = os.path.join(HERE, "webhook.txt")
STATE_FILE = os.path.join(HERE, "bot_memory.json")
CALENDAR_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
FED_URL = "https://www.federalreserve.gov/feeds/press_all.xml"
AGENT = {"User-Agent": "Mozilla/5.0 (market-news-bot)"}


def fetch(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers=AGENT), timeout=20) as r:
        return r.read()


def post(hook, text):
    body = json.dumps({"username": "Market News", "content": text[:2000],
                       "allowed_mentions": {"parse": []}}).encode()
    for _ in range(3):
        try:
            req = urllib.request.Request(hook, data=body,
                                         headers={**AGENT, "Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=20).close()
            time.sleep(1)
            return True
        except urllib.error.HTTPError as e:
            if e.code != 429:
                print("Discord refused the message:", e.code)
                return False
            time.sleep(5)
        except Exception as e:
            print("Could not reach Discord:", e)
            time.sleep(5)
    return False


def calendar_events():
    """High-impact US reports for this week."""
    out = []
    for e in json.loads(fetch(CALENDAR_URL)):
        if e.get("country") == "USD" and e.get("impact") == "High":
            out.append((datetime.fromisoformat(e["date"]), e["title"],
                        e.get("forecast") or "-", e.get("previous") or "-"))
    return sorted(out)


def stamp(when, style="t"):
    return f"<t:{int(when.timestamp())}:{style}>"   # Discord shows your local time


def morning_text(events, now):
    today = [e for e in events if e[0].astimezone().date() == now.date()]
    if not today:
        return "**Today:** no high-impact US reports on the calendar."
    return "**Today's high-impact US reports**\n" + "\n".join(
        f"- {stamp(w)} {t} (forecast {f}, previous {p})" for w, t, f, p in today)


def headlines():
    urls = [FED_URL] + [
        "https://news.google.com/rss/search?" + urllib.parse.urlencode(
            {"q": f"{s} {SITES} when:3h", "hl": "en-US", "gl": "US", "ceid": "US:en"})
        for s in SEARCHES]
    items = []
    for url in urls:
        try:
            for it in ET.fromstring(fetch(url).lstrip(b"\xef\xbb\xbf")).iter("item"):
                title = (it.findtext("title") or "").strip()
                link = (it.findtext("link") or "").strip()
                when = parsedate_to_datetime(it.findtext("pubDate"))
                if when.tzinfo is None:
                    when = when.replace(tzinfo=timezone.utc)
                if url == FED_URL:
                    title = "Federal Reserve: " + title
                items.append((when, title, link))
        except Exception as e:
            print("A news source failed:", e)
    return sorted(items)


def key(title):
    return re.sub(r"\W+", "", title.lower())[:80]


def load_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"seen": [], "warned": [], "morning": ""}


def save_state(state):
    state["seen"] = state["seen"][-3000:]
    state["warned"] = state["warned"][-200:]
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f)


def check_calendar(hook, state, events, now):
    today = now.date().isoformat()
    if now.weekday() < 5 and now.hour >= MORNING_HOUR and state["morning"] != today:
        if post(hook, morning_text(events, now)):
            state["morning"] = today
    for when, title, f, p in events:
        tag = f"{when.isoformat()} {title}"
        left = when - now
        if timedelta(0) < left <= timedelta(minutes=state.get("warn", WARN_MINUTES)) and tag not in state["warned"]:
            if post(hook, f"⚠️ **{title}** {stamp(when, 'R')} (forecast {f}, previous {p})"):
                state["warned"].append(tag)


def check_news(hook, state, now):
    sent = 0
    for when, title, link in reversed(headlines()):      # newest first
        k = key(title)
        if k in state["seen"] or now - when > timedelta(hours=state.get("lookback", 1)):
            continue
        if sent < MAX_PER_CHECK and post(hook, f"📰 {title}\n<{link}>"):
            sent += 1
        state["seen"].append(k)


def get_hook():
    if os.path.exists(HOOK_FILE):
        with open(HOOK_FILE, encoding="utf-8") as f:
            return f.read().strip()
    hook = input("Paste your Discord webhook URL and press Enter: ").strip()
    if not hook.startswith("https://discord.com/api/webhooks/"):
        raise SystemExit("That does not look like a Discord webhook URL. Run the bot again.")
    with open(HOOK_FILE, "w", encoding="utf-8") as f:
        f.write(hook)
    return hook


def run_once():
    """One check, for GitHub Actions. The webhook comes from a repository secret."""
    hook = os.environ.get("DISCORD_WEBHOOK", "").strip()
    if not hook:
        raise RuntimeError("Add a repository secret named DISCORD_WEBHOOK.")
    first = not os.path.exists(STATE_FILE)
    state = load_state()
    state["warn"], state["lookback"] = 60, 3     # GitHub can start late, so warn early
    if first and not post(hook, "✅ Market news bot is online."):
        raise RuntimeError("Could not post to Discord. Check the webhook secret.")
    now = datetime.now().astimezone()
    try:
        if time.time() - state.get("calendar_at", 0) > 3600 * 4 or "events" not in state:
            state["events"] = [[w.isoformat(), t, f, p] for w, t, f, p in calendar_events()]
            state["calendar_at"] = time.time()
    except Exception as e:
        print("Calendar problem:", e)
    if state.get("events"):
        check_calendar(hook, state, [(datetime.fromisoformat(w), t, f, p)
                                     for w, t, f, p in state["events"]], now)
    check_news(hook, state, now)
    save_state(state)


def main():
    hook = get_hook()
    if not post(hook, "✅ Market news bot is online."):
        raise SystemExit("Could not post to Discord. Delete webhook.txt and try again.")
    state, events, next_calendar = load_state(), [], 0
    print("Bot is running. Leave this window open.")
    while True:
        now = datetime.now().astimezone()
        try:
            if time.time() >= next_calendar:
                next_calendar = time.time() + 600          # retry in 10 min if it fails
                events = calendar_events()
                next_calendar = time.time() + 3600 * 4     # the feed limits frequent requests
            if events:
                check_calendar(hook, state, events, now)
        except Exception as e:
            print("Calendar problem:", e)
        try:
            check_news(hook, state, now)
            save_state(state)
        except Exception as e:
            print("News problem:", e)
        # check reports every 30s, headlines every CHECK_SECONDS
        for _ in range(CHECK_SECONDS // 30):
            time.sleep(30)
            if events:
                check_calendar(hook, state, events, datetime.now().astimezone())


if __name__ == "__main__":
    if "--once" in sys.argv:
        run_once()
        sys.exit(0)
    try:
        main()
    except KeyboardInterrupt:
        pass
    except SystemExit as e:
        input(f"{e}\nPress Enter to close.")
