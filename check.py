"""TCF Canada page watcher. Standard library only."""
import json
import os
import re
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser

SITES = {
    "Delhi": "https://afdelhi.org/tcf-exams/",
    # Home page only: replace with Kolkata's TCF Canada dates/booking page.
    "Kolkata": "https://bengale.afindia.org/",
    "Bhopal": "https://bhopal.afindia.org/product-category/exams-tcf/tcf-canada-onl-reg/",
    "Bengaluru": "https://bangalore.afindia.org/tcf-canada/",
    "Trivandrum": "https://trivandrum.afindia.org/tcf-canada-exams/",
    "Ahmedabad": "https://ahmedabad.afindia.org/tcf/",
}

STATE_FILE = "state.json"
SUMMARY_HOURS = (8, 20)  # summaries go out at 8 AM and 8 PM IST (first run after)
IST = timezone(timedelta(hours=5, minutes=30))
KEYWORDS = re.compile(
    r"tcf|regist|seat|slot|session|sold out|full|closed|book|"
    r"\b(jan|feb|mar|apr|may|june?|july?|aug|sep|oct|nov|dec)[a-z]*\b.*\d|"
    r"\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}",
    re.I,
)

# Other exams to ignore, unless the same line also says "TCF Canada".
OTHER_EXAMS = re.compile(
    r"\btef|tout[ -]public|\btcf[ \W]*(tp|q|irn)\b|qu[eé]bec|\bdelf|\bdalf",
    re.I,
)
TCF_CANADA = re.compile(r"tcf[ \W]*canada", re.I)


def wanted(line):
    if not KEYWORDS.search(line):
        return False
    return bool(TCF_CANADA.search(line)) or not OTHER_EXAMS.search(line)


class TextExtractor(HTMLParser):
    SKIP = {"script", "style", "noscript", "svg"}
    BLOCK = {"p", "div", "li", "tr", "br", "h1", "h2", "h3", "h4", "h5", "h6",
             "table", "section", "option", "button"}

    def __init__(self):
        super().__init__()
        self.parts, self.skipping = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skipping += 1
        if tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.skipping:
            self.skipping -= 1
        if tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.skipping:
            self.parts.append(data + " ")


def relevant_lines(html):
    parser = TextExtractor()
    parser.feed(html)
    lines = (" ".join(l.split()) for l in "".join(parser.parts).split("\n"))
    return sorted({l for l in lines if l and wanted(l)})


def fetch(url):
    request = urllib.request.Request(
        url, headers={"User-Agent": "Mozilla/5.0 (personal exam-date checker)"})
    with urllib.request.urlopen(request, timeout=30) as response:
        return response.read().decode("utf-8", errors="replace")


def notify(message, silent=False):
    token = os.environ["TELEGRAM_TOKEN"]
    chat_id = os.environ["TELEGRAM_CHAT_ID"]
    data = urllib.parse.urlencode(
        {"chat_id": chat_id, "text": message[:4000],
         "disable_notification": "true" if silent else "false"}).encode()
    urllib.request.urlopen(
        f"https://api.telegram.org/bot{token}/sendMessage", data, timeout=30)


def summary_slot(now):
    """Name of the most recent summary time that has passed, e.g. 2026-12-12-08."""
    passed = [h for h in SUMMARY_HOURS if now.hour >= h]
    if passed:
        return f"{now:%Y-%m-%d}-{max(passed):02d}"
    yesterday = now - timedelta(days=1)
    return f"{yesterday:%Y-%m-%d}-{max(SUMMARY_HOURS):02d}"


def main():
    try:
        with open(STATE_FILE) as f:
            state = json.load(f)
    except FileNotFoundError:
        state = {}

    now = datetime.now(IST)
    daily = state.get("_daily") or {}
    daily.setdefault("last_sent", "")
    daily["runs"] = daily.get("runs", 0) + 1
    daily.setdefault("changes", [])
    daily.setdefault("fails", {})

    report = []
    for city, url in SITES.items():
        old = state.get(city, {})
        try:
            lines = relevant_lines(fetch(url))
            if not lines:
                raise ValueError("no readable exam text on page")
        except Exception as error:
            fails = old.get("fails", 0) + 1
            print(f"{city}: FAILED ({error})")
            report.append(f"{city}: could not read page")
            daily["fails"][city] = daily["fails"].get(city, 0) + 1
            if fails == 3:
                notify(f"⚠️ {city}: failed 3 checks in a row. "
                       f"Check it yourself:\n{url}")
            state[city] = {**old, "fails": fails}
            continue

        previous = old.get("lines") if old.get("url") == url else None
        if previous is not None:
            added = [l for l in lines if l not in previous]
            removed = [l for l in previous if l not in lines]
            if added or removed:
                daily["changes"].append(city)
                changes = [f"+ {l}" for l in added[:10]]
                changes += [f"- {l}" for l in removed[:5]]
                notify(f"🔔 {city} TCF page changed\n{url}\n\n"
                       + "\n".join(changes))
        state[city] = {"url": url, "lines": lines, "fails": 0}
        print(f"{city}: OK ({len(lines)} lines)")
        report.append(f"{city}: reading OK")

    if os.environ.get("MANUAL_RUN") == "true":
        notify("✅ TCF tracker test\n" + "\n".join(report))
    elif daily["last_sent"] != summary_slot(now):
        changes = ", ".join(sorted(set(daily["changes"]))) or "none"
        fails = ", ".join(f"{c} ({n}x)" for c, n in daily["fails"].items()) or "none"
        notify(f"📋 TCF summary, {now.strftime('%d %b, %I:%M %p')}\n"
               f"Checks run: {daily['runs']} (about 48 expected per 12 hours)\n"
               f"Pages that changed: {changes}\n"
               f"Pages that could not be read: {fails}")
        daily = {"last_sent": summary_slot(now), "runs": 0,
                 "changes": [], "fails": {}}
    state["_daily"] = daily

    with open(STATE_FILE, "w") as f:
        json.dump(state, f, indent=1, ensure_ascii=False)


if __name__ == "__main__":
    sys.exit(main())
