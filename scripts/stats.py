"""Builds dist/stats.svg from the GitHub GraphQL API: commits and contributions of the current calendar year, streaks since the account was created and a weekly chart.

Run by .github/workflows/profile.yml. Needs GITHUB_TOKEN in the environment; uses the standard library only.
"""
import datetime as dt
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

LOGIN = os.environ.get("PROFILE_LOGIN", "YannickMagayane")
QUERY = """query($login: String!) { user(login: $login) {
  createdAt followers { totalCount }
  repositories(ownerAffiliations: OWNER, privacy: PUBLIC, first: 100, isFork: false) { totalCount nodes { stargazerCount } }
  contributionsCollection {
    totalCommitContributions totalPullRequestContributions totalIssueContributions
    totalPullRequestReviewContributions restrictedContributionsCount
    commitContributionsByRepository(maxRepositories: 100) { repository { isPrivate } contributions { totalCount } }
    contributionCalendar { totalContributions weeks { contributionDays { date contributionCount } } }
  } } }"""


YEAR_QUERY = """query($login: String!, $from: DateTime!, $to: DateTime!) { user(login: $login) {
  contributionsCollection(from: $from, to: $to) {
    totalCommitContributions totalPullRequestContributions totalPullRequestReviewContributions restrictedContributionsCount
    commitContributionsByRepository(maxRepositories: 100) { repository { isPrivate } contributions { totalCount } }
    contributionCalendar { totalContributions weeks { contributionDays { date contributionCount } } }
  } } }"""


def graphql(token, query, variables):
    body = json.dumps({"query": query, "variables": variables}).encode()
    req = urllib.request.Request("https://api.github.com/graphql", body,
                                 {"Authorization": f"bearer {token}", "Content-Type": "application/json", "User-Agent": "profile-stats"})
    with urllib.request.urlopen(req, timeout=30) as r:
        data = json.load(r)
    if "errors" in data:
        sys.exit(f"GraphQL error: {data['errors'][0].get('message', 'unknown')}")
    return data["data"].get("user") or data["data"].get("viewer")


def fetch(token):
    """Profile data, plus one query per calendar year since the account was created (the API caps a range at one year)."""
    user = graphql(token, QUERY, {"login": LOGIN})
    start = int(user["createdAt"][:4])
    now = dt.datetime.now(dt.timezone.utc)
    years = []
    for year in range(start, now.year + 1):
        to = min(now, dt.datetime(year, 12, 31, 23, 59, 59, tzinfo=dt.timezone.utc))
        cc = graphql(token, YEAR_QUERY, {"login": LOGIN, "from": f"{year}-01-01T00:00:00Z", "to": to.strftime("%Y-%m-%dT%H:%M:%SZ")})["contributionsCollection"]
        years.append(cc)
    user["years"], user["since"] = years, start
    try:
        calendar = {}
        for year in range(start, now.year + 1):
            calendar.update(calendar_days(f"?from={year}-01-01&to={year}-12-31"))
        calendar.update(calendar_days())
        user["calendar"] = {d: n for d, n in calendar.items() if d <= now.strftime("%Y-%m-%d") or n}
    except Exception as e:  # the page layout may change: fall back to the API's UTC days
        print("calendar page not read:", type(e).__name__)
    return user


def rest(token, url):
    req = urllib.request.Request(url, headers={"Authorization": f"bearer {token}", "User-Agent": "profile-stats",
                                               "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r), r.headers.get("Link", "")


def pages(token, url):
    while url:
        items, link = rest(token, url)
        yield from items
        nxt = [p.split(";")[0].strip("<> ") for p in link.split(",") if 'rel="next"' in p]
        url = nxt[0] if nxt else None


def private_commits(token, year):
    """Counts this year's commits authored by LOGIN on the default branch of each private repository the token can read.
    Returns None when the token cannot read commits (no Contents permission)."""
    total, readable = 0, 0
    for repo in pages(token, "https://api.github.com/user/repos?visibility=private&per_page=100"):
        url = (f"https://api.github.com/repos/{repo['full_name']}/commits?author={LOGIN}"
               f"&since={year}-01-01T00:00:00Z&until={year}-12-31T23:59:59Z&per_page=100")
        try:
            total += sum(1 for _ in pages(token, url))
            readable += 1
        except urllib.error.HTTPError as e:
            if e.code not in (403, 404, 409):  # 409: empty repository
                raise
    return total if readable else None


def calendar_days(query=""):
    """Day counts exactly as the public profile calendar shows them (it uses the profile's time zone, the API uses UTC)."""
    req = urllib.request.Request(f"https://github.com/users/{LOGIN}/contributions{query}", headers={"User-Agent": "profile-stats"})
    with urllib.request.urlopen(req, timeout=30) as r:
        page = r.read().decode("utf-8", "replace")
    ids = dict(re.findall(r'data-date="(\d{4}-\d\d-\d\d)" id="(contribution-day-component-[\d-]+)"', page))
    tips = dict(re.findall(r'for="(contribution-day-component-[\d-]+)"[^>]*>([^<]+)<', page))
    days = {}
    for date, cell in ids.items():
        m = re.match(r"(\d+) contribution", tips.get(cell, ""))
        days[date] = int(m.group(1)) if m else 0
    return days


def streaks(days):
    """Current streak (today may still be empty) and longest streak, in days."""
    longest = run = 0
    for d in days:
        run = run + 1 if d["contributionCount"] else 0
        longest = max(longest, run)
    current = 0
    tail = days[:-1] if days and not days[-1]["contributionCount"] else days
    for d in reversed(tail):
        if not d["contributionCount"]:
            break
        current += 1
    return current, longest


def render(u):
    cc = u["contributionsCollection"]
    weeks = cc["contributionCalendar"]["weeks"]
    days = [d for w in weeks for d in w["contributionDays"]]
    all_days = sorted({d["date"]: d for y in u["years"] for w in y["contributionCalendar"]["weeks"] for d in w["contributionDays"]}.values(), key=lambda d: d["date"])
    if u.get("calendar"):
        all_days = [{"date": d, "contributionCount": n} for d, n in sorted(u["calendar"].items())]
    current, longest = streaks(all_days)
    stars = sum(n["stargazerCount"] for n in u["repositories"]["nodes"])
    latest = u["years"][-1]
    year = u["since"] + len(u["years"]) - 1
    year_days = [d for w in latest["contributionCalendar"]["weeks"] for d in w["contributionDays"]]
    if u.get("calendar"):
        year_days = [d for d in all_days if d["date"].startswith(str(year))]
    active = sum(1 for d in year_days if d["contributionCount"])
    public_commits = latest["totalCommitContributions"] - sum(
        r["contributions"]["totalCount"] for r in latest.get("commitContributionsByRepository", []) if r["repository"]["isPrivate"])
    hidden = latest["restrictedContributionsCount"] > 0
    if hidden and u.get("private_commits") is not None:
        commits, commit_label = public_commits + u["private_commits"], "commits"
    else:
        commits, commit_label = latest["totalCommitContributions"], "public commits" if hidden else "commits"
    tiles = [(f"{commits:,}", f"{commit_label}, in {year}"),
             (f"{cc['contributionCalendar']['totalContributions']:,}", "contributions, in the last year"),
             (f"{active}", f"active days, in {year}"),
             (f"{current} d", "current streak"),
             (f"{longest} d", "longest streak"),
             (f"{latest['totalPullRequestContributions'] + latest['totalPullRequestReviewContributions']:,}", f"PRs and reviews, in {year}")]
    W, H = 1000, 300
    out = []
    for i, (num, label) in enumerate(tiles):
        x, y = 30 + (i % 3) * 152, 70 + (i // 3) * 104
        out.append(f'<g opacity="0"><animate attributeName="opacity" from="0" to="1" begin="{.15 * i:.2f}s" dur=".5s" fill="freeze"/>'
                   f'<rect x="{x}" y="{y}" width="140" height="92" rx="12" fill="#38BDF8" fill-opacity=".07" stroke="#38BDF8" stroke-opacity=".3"/>'
                   f'<text x="{x + 14}" y="{y + 42}" class="n">{num}</text>'
                   f'<text x="{x + 14}" y="{y + 66}" class="l">{label.split(", ")[0]}</text>'
                   f'<text x="{x + 14}" y="{y + 81}" class="l">{label.split(", ")[1] if ", " in label else ""}</text></g>')
    counts = [sum(d["contributionCount"] for d in w["contributionDays"]) for w in weeks][-52:]
    top = max(counts) or 1
    cx, cw, ch, base = 500, 470, 170, 244
    bw = cw / len(counts)
    for i, c in enumerate(counts):
        h = max(2, ch * c / top)
        out.append(f'<rect x="{cx + i * bw:.1f}" y="{base - h:.1f}" width="{bw - 2:.1f}" height="{h:.1f}" rx="2" fill="url(#bar)">'
                   f'<animate attributeName="height" from="0" to="{h:.1f}" begin="{.4 + .012 * i:.2f}s" dur=".6s" fill="freeze"/>'
                   f'<animate attributeName="y" from="{base}" to="{base - h:.1f}" begin="{.4 + .012 * i:.2f}s" dur=".6s" fill="freeze"/></rect>')
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%b %d, %Y")
    private = cc["restrictedContributionsCount"]
    note = f"includes {private:,} private contributions · " if private else ""
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}" role="img" aria-label="GitHub activity in {year}: {tiles[0][0]} {commit_label}, {tiles[1][0]} contributions in the last year, {active} active days, current streak {current} days, longest streak {longest} days, {stars} star{'s' if stars != 1 else ''}">
<style>text{{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}}.n{{font:700 26px system-ui,-apple-system,'Segoe UI',sans-serif;fill:#F8FAFC}}.l{{font-size:11.5px;fill:#7DD3FC}}.h{{font-size:13px;letter-spacing:1.6px;fill:#38BDF8}}.s{{font-size:11px;fill:#64748B}}</style>
<defs><linearGradient id="bar" x1="0" y1="1" x2="0" y2="0"><stop offset="0" stop-color="#1D4ED8"/><stop offset="1" stop-color="#22D3EE"/></linearGradient></defs>
<rect x="1" y="1" width="{W - 2}" height="{H - 2}" rx="18" fill="#0b1220" stroke="#1e3a8a" stroke-opacity=".6"/>
<text x="30" y="44" class="h">GITHUB ACTIVITY · {year}</text>
<text x="{cx}" y="44" class="h">CONTRIBUTIONS PER WEEK · LAST 12 MONTHS</text>
<line x1="{cx}" y1="{base + .5}" x2="{cx + cw}" y2="{base + .5}" stroke="#334155"/>
{''.join(out)}
<text x="{cx}" y="{base + 22}" class="s">{note}updated automatically · {stamp}</text>
</svg>"""


def main():
    token = os.environ.get("GITHUB_TOKEN")
    if not token:
        sys.exit("GITHUB_TOKEN is not set")
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "dist")
    out.mkdir(parents=True, exist_ok=True)
    kinds = {"github_pat_": "fine-grained personal token", "ghp_": "classic personal token", "ghs_": "GitHub Actions token", "gho_": "OAuth token"}
    print("token type:", next((v for k, v in kinds.items() if token.startswith(k)), "unknown"))
    try:
        private_repos = graphql(token, "query { viewer { repositories(privacy: PRIVATE) { totalCount } } }", {})["repositories"]["totalCount"]
    except SystemExit:
        private_repos = 0
    print("private repositories the token can open:", private_repos)
    try:
        req = urllib.request.Request("https://api.github.com/user/repos?visibility=private&per_page=100",
                                     headers={"Authorization": f"bearer {token}", "User-Agent": "profile-stats"})
        with urllib.request.urlopen(req, timeout=30) as r:
            print("private repositories over REST:", len(json.load(r)))
    except Exception as e:  # diagnostic only
        print("REST check failed:", type(e).__name__, getattr(e, "code", ""))
    user = fetch(token)
    year = dt.datetime.now(dt.timezone.utc).year
    user["private_commits"] = private_commits(token, year) if private_repos else None
    print("private commits counted over REST:", user["private_commits"])
    by_repo = user["contributionsCollection"]["commitContributionsByRepository"]
    private = sum(r["contributions"]["totalCount"] for r in by_repo if r["repository"]["isPrivate"])
    print(f"visible repositories with commits: {len(by_repo)}, private: {sum(r['repository']['isPrivate'] for r in by_repo)}, "
          f"private commits: {private}, restricted contributions: {user['contributionsCollection']['restrictedContributionsCount']}")
    (out / "stats.svg").write_text(render(user), encoding="utf-8")
    print(f"wrote {out / 'stats.svg'}")


if __name__ == "__main__":
    main()
